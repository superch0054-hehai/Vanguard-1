#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「一次调用产出的 JSON」拆成 段落/<块>.txt，并当场过校验器。

为什么要有它：让 Agent 一口气写 17~21 段，输出一个 JSON 比让它逐段写文件稳得多
（少 20 次工具调用、也不会写错文件名）；但 JSON 必须落成段落文件才能渲染，
所以拆分这一步交给程序，并且**拆完立刻过校验器**，不合格的当场报出来。

用法：
    python3 split_batch.py 批量稿.json            # 拆分 + 校验
    python3 split_batch.py 批量稿.json --dry-run  # 只看能不能拆、不落盘
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# n=1 硬要求（与校验器共用同一份清单/关键词，别两处漂移）
try:
    sys.path.insert(0, str(HERE))
    from validate_paragraphs import N1_BLOCKS, N1_WORDS
    from validate_paragraphs import MECH_BLOCKS, MECH_WORDS
except Exception:
    N1_BLOCKS = ("S41", "S42", "S43", "S51", "S52")
    N1_WORDS = ("波动范围", "复测", "需验证", "可能", "不确定")
    MECH_BLOCKS = ("S42",)
    MECH_WORDS = ("可能", "推测", "提示", "倾向")
N1_BACKSTOP = "以上判断需以平行样品复测确认。"
MECH_BACKSTOP = "上述机制属推测，需以 XPS、EIS 等表征验证。"
# ★ 2026-10-13：两类关键词都缺时，**只补一句同时满足两类的** —— 原来补两句，
#   于是"模型写了 1 句有用的收束 + 程序补 2 句"= 3 句同义话，用户看到的就是"重复"
#   （实测 S42E）。这句同时含 推测（机制措辞）与 复测（n=1 限定语）。
N1_MECH_BACKSTOP = "上述机制属推测，需以平行样品复测与界面表征进一步验证。"
# ★ 2026-10-13：兜底**不再补整句，改为接短限定语**。
#   第一版补"整句变体"（3 个），但一批里最多 11 段要补 —— 变体用完后回落到同一句，
#   S52A~D 四段又全是"以上判断需以平行样品复测确认。"（实测）。
#   接短限定语则天然不重复：限定语接在**模型自己的句尾**上，各段结尾本来就不一样。
#   每个限定语都含 N1 / 机制关键词，校验器照过。
N1_QUALIFIERS = (
    "，需以平行样品复测确认。",
    "，需平行样品复测验证。",
    "，该判断处于单颗电芯的个体波动范围内，需平行样品复测确认。",
    "，需结合平行样品复测确认。",
)
MECH_QUALIFIERS = (
    "，机制属推测，需以 XPS、EIS 等表征验证。",
    "，该机制为推测，需后续表征验证。",
)
N1_MECH_QUALIFIER = "，机制属推测，需以平行样品复测与界面表征进一步验证。"
USED_N1: set = set()
USED_MECH: set = set()


def _pick(variants: tuple, used: set, fallback: str) -> str:
    for v in variants:
        if v not in used:
            used.add(v)
            return v
    return fallback


def qualify(body: str, n1: bool, mech: bool) -> str:
    """给段尾接上缺的限定语（保留模型自己的结尾，去掉它原来的句号）。"""
    if n1 and mech:
        q = N1_MECH_QUALIFIER
    elif n1:
        q = _pick(N1_QUALIFIERS, USED_N1, N1_QUALIFIERS[0])
    elif mech:
        q = _pick(MECH_QUALIFIERS, USED_MECH, MECH_QUALIFIERS[0])
    else:
        return body
    return body.rstrip("。　 	") + q


def clean(text: str) -> str:
    """去掉模型爱加的壳：代码块围栏、每行前面的引号/编号、首尾空白。"""
    s = str(text).strip()
    s = re.sub(r"^```(?:json|text|markdown)?\s*|\s*```$", "", s).strip()
    out = []
    for line in s.splitlines():
        line = re.sub(r'^\s*(?:[-*]\s+)?"?', "", line).rstrip('"')
        out.append(line.rstrip())
    return "\n".join(out).strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="批量稿 JSON → 段落/*.txt + 校验")
    ap.add_argument("json_file")
    ap.add_argument("--package", default=".")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    pkg = Path(args.package).resolve()
    raw = Path(args.json_file)
    if not raw.exists():
        print(f"❌ 找不到 {raw}", file=sys.stderr)
        return 2
    data = json.loads(raw.read_text(encoding="utf-8-sig"))
    blocks = data.get("blocks") if isinstance(data, dict) and "blocks" in data else data
    if not isinstance(blocks, dict):
        print("❌ JSON 顶层应是 {块号: 正文} 或 {blocks: {块号: 正文}}", file=sys.stderr)
        return 2

    out_dir = pkg / "段落"
    out_dir.mkdir(exist_ok=True)
    written, empty = [], []
    for bid, text in blocks.items():
        body = clean(text)
        # ★ n=1 程序兜底（2026-10-04）：模型在"罗列式"段落（建议清单、展望条目）上
        #   就是不肯加限定语，实测 4 段连改两轮都不过 —— 这种机械要求交给程序补，
        #   和"数字归程序段"同一个道理。补的是一句固定限定语，不含任何数值。
        _need_n1 = bool(body) and bid.startswith(N1_BLOCKS)             and not any(w in body for w in N1_WORDS)
        _need_mech = bool(body) and bid.startswith(MECH_BLOCKS)             and not any(w in body for w in MECH_WORDS)
        if _need_n1 or _need_mech:             # 缺哪类关键词 → 在模型自己的句尾接限定语
            print(f"  · {bid} 模型漏写 n=1 限定语/机制措辞 → 程序在句尾接限定语（兜底）")
            body = qualify(body, _need_n1, _need_mech)
        if not body:
            empty.append(bid)
            continue
        if not args.dry_run:
            (out_dir / f"{bid}.txt").write_text(body + "\n", encoding="utf-8")
        written.append(bid)
    print(f"  ✓ {len(written)} 段逐一落盘并即时校验" + ("（dry-run，未落盘）" if args.dry_run else "")
          + (f"；空内容跳过：{empty}" if empty else ""))
    if args.dry_run:
        return 0

    # 拆完立刻过闸：不合格的当场列出来（含修复提示），别等到渲染才发现
    sys.path.insert(0, str(HERE))
    try:
        import validate_paragraphs as V
    except ImportError:
        print("（没找到 validate_paragraphs.py，跳过校验）")
        return 0
    ctx_p = pkg / "global_context.json"
    ctx = json.loads(ctx_p.read_text(encoding="utf-8-sig")) if ctx_p.exists() else {}
    bad = {}
    for bid in written:
        bd = pkg / "block_data" / f"{bid}.json"
        d = json.loads(bd.read_text(encoding="utf-8-sig")) if bd.exists() else {}
        # ★ 必须带上 ai_written —— 否则「AI 段不许写测试数值」这条规则**不启用**，
        #   于是这里报"21 段全部通过"，最后一道闸门却判 S42E 硬性不合格
        #   （2026-10-10 实测：同一个 100%，前一个检查说通过、后一个说不合格）。
        #   更重的是：那条"不合格自动重写一次"的回灌循环**对这类违规从不触发**，
        #   模型没被要求改 → 每次都在最后翻车。判据与 check_package 保持一致。
        hard, _ = V.check_block(bid, (out_dir / f"{bid}.txt").read_text(encoding="utf-8-sig"),
                                d, ctx, ai_written=bid in V.AI_BLOCKS)
        if hard:
            bad[bid] = hard
    if bad:
        print(f"\n  ❌ {len(bad)} 段不合格：")
        for bid, reasons in bad.items():
            print(f"  ✗ {bid}: " + "；".join(reasons))
        # 修复提示不印在日志里（太长）—— 它会作为回灌提示单独发给模型
        return 1
    print(f"  ✅ {len(written)} 段全部通过自动校验（数值溯源 · 方向一致性 · 禁用词 · 机制措辞）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
