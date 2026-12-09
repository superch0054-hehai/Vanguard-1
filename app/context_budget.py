#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上下文预算估算（只读、只记账、**不拦截**）。

为什么要有它：QwenPaw 的 `resolve_context_window` 可能把静态目录里的
`("qwen3.8", 1_000_000)` 当成窗口（显式 `max_input_length` 没标 configured 时尤其
容易中招），而 vLLM 实际只开 131072。平台这一侧至少要把"这一轮大概用了多少 /
压缩点在哪"记下来：出现 400、回答被截断时，能直接排除/确认"是不是上下文撞墙"。

★ 它**只是估算**：按字符数折 token，不跑真 tokenizer；也**拦不住 QwenPaw 把超长
  上下文发给 vLLM**（那一层不在本仓库，改不了）。`level="warn"` 只表示"估算值已
  超过 0.8×max_model_len"，不是错误，不阻断回答。读不到模型端口时 `level="unknown"`，
  **不猜**窗口，也不影响这一轮问答。

读法：GET /v1/models（默认 http://127.0.0.1:12345），取所有正 `max_model_len` 的
**最小值** —— 多模型时以最小窗口为准，免得按大窗口估出来的"没事"骗自己。
可用环境变量 `CONTEXT_MODEL_BASE` 覆盖地址（测试/换端口用；默认值不变）。

用法::

    python3 app/context_budget.py --check --json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:12345"   # vLLM（不是 QwenPaw 的 8088）
HTTP_TIMEOUT = 2.0                        # 只是记账：本机/局域网，慢成这样就不等了
COMPACTION_RATIO = 0.8
FIXED_OVERHEAD = 2000                     # 系统提示 + 工具 schema + 历史骨架的固定开销
OTHER_CHAR_RATIO = 0.3                    # 非 CJK 字符的粗略 token/字符比

# CJK 汉字（含扩展 A / 兼容区 / 扩展 B+）与 CJK 标点：按 1 token/字估算。
# 不追求 tokenizer 精度 —— 只是"到没到压缩点"的量级判断。
_CJK_RANGES = (
    (0x3000, 0x303F),      # CJK 符号和标点
    (0x3400, 0x4DBF),      # 扩展 A
    (0x4E00, 0x9FFF),      # 基本区
    (0xF900, 0xFAFF),      # 兼容汉字
    (0x20000, 0x2FA1F),    # 扩展 B+
)


def _default_base() -> str:
    return (os.environ.get("CONTEXT_MODEL_BASE", "").strip() or DEFAULT_BASE)


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in _CJK_RANGES)


def read_max_model_len(base: str | None = None, timeout: float = HTTP_TIMEOUT) -> int | None:
    """GET `/v1/models`，取所有正 `max_model_len` 的最小值；失败/坏 JSON → None。

    ★ 只认正整数（bool 不算）；一条合法值都没有也算读不到 —— 不拿 128k 之类的
      默认值补齐（那正是"不猜"的意思）。
    """
    url = (base or _default_base()).rstrip("/") + "/v1/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            doc = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        # 连不上 / 超时 / 坏 JSON / 不是 UTF-8：都当作"读不到"，绝不抛给调用方
        return None

    if isinstance(doc, dict):
        items = doc.get("data")
        if not isinstance(items, list):
            items = doc.get("models") if isinstance(doc.get("models"), list) else []
    elif isinstance(doc, list):
        items = doc
    else:
        return None

    values: list[int] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        value = item.get("max_model_len")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            values.append(value)
    return min(values) if values else None


def compaction_point(max_model_len: int) -> int:
    """压缩点 = 0.8 × 窗口（131072 → 104858）。

    ★ 计划把 131072 的压缩点定为 104858；`int(0.8 * 131072)` 会因浮点截断得到
      104857。这里四舍五入，保持与计划示例一致（差 1 个 token 不影响判断）。
    """
    return int(round(COMPACTION_RATIO * int(max_model_len)))


def estimate_tokens(text) -> int:
    """粗估文本 token：CJK 1/字、其他 0.3/字，加固定开销 2000，向上取整。"""
    s = str(text or "")
    cjk = sum(1 for ch in s if _is_cjk(ch))
    other = len(s) - cjk
    return int(math.ceil(cjk * 1.0 + other * OTHER_CHAR_RATIO + FIXED_OVERHEAD))


def check(text) -> dict:
    """读窗口并估算这一轮：`{max_model_len, budget, estimated, level}`。

    `level`：读不到窗口 → `"unknown"`（`max_model_len/budget` 为 None，不猜）；
    估算 > 压缩点 → `"warn"`；否则 `"ok"`。
    """
    max_model_len = read_max_model_len()
    estimated = estimate_tokens(text)
    if max_model_len is None:
        return {"max_model_len": None, "budget": None,
                "estimated": estimated, "level": "unknown"}
    budget = compaction_point(max_model_len)
    return {"max_model_len": max_model_len, "budget": budget,
            "estimated": estimated,
            "level": "warn" if estimated > budget else "ok"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="上下文预算估算（只读，不拦截）")
    ap.add_argument("--check", action="store_true", help="读 /v1/models 并估算（默认行为）")
    ap.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = ap.parse_args(argv)

    result = check("")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result["level"] == "unknown":
            print("上下文：读不到 /v1/models（unknown，不猜窗口）")
        else:
            print(f"上下文：窗口 {result['max_model_len']} / 压缩点 {result['budget']} / "
                  f"估算 {result['estimated']} → {result['level']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
