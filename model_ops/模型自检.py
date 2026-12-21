#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模型服务自检 —— 换完模型 / 切完容器，跑这一条就知道它**能不能给报告链路用**。

    python3 模型自检.py                  # 全项：在服务什么 + 旧名别名 + 关思考 + 速度
    python3 模型自检.py status           # 只看 /v1/models 与端口
    python3 模型自检.py alias            # 只用模型名 Qwen3.6-35B-A3B-W4A8 发一次请求
    python3 模型自检.py thinking         # 关思考是否生效（**最容易翻车的一项**）
    python3 模型自检.py bench            # 固定短提示的生成速度（tok/s）
    python3 模型自检.py prefill          # ≈2.5 万字长提示的首字延迟（报告链路那个量级）
    python3 模型自检.py --url http://10.201.9.180:12345/v1 --model Qwen3.6-35B-A3B-W4A8

为什么要有它（都是踩过的）：
  · **别名**：启动参数里挂了模型名 Qwen3.6-35B-A3B-W4A8，报告链路（write_ai_sections.py）
    请求的就是旧名。哪天别名被去掉而代码没改，报告会在调模型那一步 404 —— 这里先探出来。
  · **关思考**：开启思考时若 reasoning-parser 未配置，思考内容可能混进正文；服务端已加 reasoning-parser。
    `finish_reason=length`（同样 2 分 58 秒，开思考回答 0 字符、关思考 4865 字符）。
    这一项**必须**在服务端关（见 启动_qwen36.sh 的 --default-chat-template-kwargs）。
  · **prefill**：报告链路每次要送 ~2.5 万字提示，预填充快慢直接决定那一步的体感。

退出码：0 = 全项通过；1 = 有项没过（照上面提示改）。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

URL = "http://127.0.0.1:12345/v1"
MODEL = "Qwen3.6-35B-A3B-W4A8"
ALIAS = MODEL

_argv = [a for a in sys.argv[1:] if not a.startswith("--")]
for _i, _a in enumerate(sys.argv[1:]):
    if _a == "--url" and _i + 2 <= len(sys.argv[1:]):
        URL = sys.argv[_i + 2].rstrip("/")
    if _a == "--model" and _i + 2 <= len(sys.argv[1:]):
        MODEL = sys.argv[_i + 2]
WHAT = _argv[0] if _argv else "all"

fails: list[str] = []


def ok(cond: bool, label: str, extra: str = "") -> bool:
    print(("  PASS  " if cond else "  FAIL  ") + label + (f"   <- {extra}" if extra else ""))
    if not cond:
        fails.append(label)
    return cond


def post(body: dict, stream: bool = False, timeout: int = 300):
    body = dict(body, stream=stream)
    req = urllib.request.Request(URL + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def models() -> list[str]:
    with urllib.request.urlopen(URL + "/models", timeout=10) as r:
        return [m["id"] for m in json.load(r)["data"]]


def ask(text: str, model: str | None = None, max_tokens: int = 64, **kw) -> dict:
    with post({"model": model or MODEL, "messages": [{"role": "user", "content": text}],
               "max_tokens": max_tokens, **kw}) as r:
        return json.load(r)


def t_status() -> None:
    ids = models()
    print(f"  /v1/models → {ids}")
    ok(bool(ids), "服务在响应 /v1/models")
    ok(MODEL in ids, f"在服务的模型列表里有 {MODEL}", str(ids))


def t_alias() -> None:
    try:
        d = ask("只回答两个字：收到", model=ALIAS, max_tokens=32,
                chat_template_kwargs={"enable_thinking": False})
        served = d.get("model")
        content = (d["choices"][0]["message"].get("content") or "").strip()
        ok(bool(content), f"模型名 {ALIAS} 可请求", f"实际由 {served} 回答")
    except Exception as exc:                                     # noqa: BLE001
        ok(False, f"模型名 {ALIAS} 可请求", f"{type(exc).__name__}: {exc}")


def t_thinking() -> None:
    """默认开启思考：请求应返回 reasoning_content；正文也应正常给出。"""
    d = ask("用一句话说明钠离子电池硬碳负极的储钠机理。", max_tokens=1024)
    ch = d["choices"][0]
    msg = ch["message"]
    content = (msg.get("content") or "").strip()
    reasoning = (msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
    ok(bool(reasoning) and bool(content) and len(content) > 10,
       "思考模式生效：返回 reasoning 且正文正常",
       f"content {len(content)} 字 / reasoning {len(reasoning)} 字 / "
       f"finish={ch.get('finish_reason')}")


def _stream_ttft(body: dict, timeout: int = 300) -> tuple[float, int, float]:
    """流式请求 → (首字秒, 输出 token 数, 总秒)。"""
    t0 = time.time()
    ttft = None
    ntok = 0
    with post(body, stream=True, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                ev = json.loads(payload)
            except json.JSONDecodeError:
                continue
            delta = (ev.get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning"):
                ntok += 1
                if ttft is None:
                    ttft = time.time() - t0
    return (ttft if ttft is not None else -1.0), ntok, time.time() - t0


def t_bench() -> None:
    body = {"model": MODEL, "messages": [{"role": "user",
            "content": "用一段话说清：为什么半电池的首圈库伦效率常常低于 100%。"}],
            "max_tokens": 200}
    ttft, ntok, total = _stream_ttft(body)
    ok(ttft > 0 and ntok > 20, "能正常出字",
       f"首字 {ttft:.2f}s / {ntok} token / 共 {total:.1f}s / "
       f"≈{ntok / max(total - ttft, 1e-6):.0f} tok·s⁻¹")


def t_prefill() -> None:
    para = ("本次测试采用扣式半电池，工作电极为硬碳，参比与对电极为金属钠片；"
            "电解液为基础电解液与添加 1 wt% 添加剂两组，隔膜为玻璃纤维。")
    prompt = ("以下是实验记录片段，请只回答最后一句。" + para * 260
              + "\n\n请用一句话总结：两组样品的差别在哪里？")
    body = {"model": MODEL, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 32}
    ttft, _ntok, total = _stream_ttft(body)
    ok(0 < ttft < 120, "长提示（≈2.5 万字）能出首字",
       f"提示 {len(prompt)} 字 / 首字 {ttft:.1f}s / 共 {total:.1f}s")


TASKS = {"status": t_status, "alias": t_alias, "thinking": t_thinking,
         "bench": t_bench, "prefill": t_prefill}


def main() -> int:
    print(f"模型自检：{URL}  模型名 {MODEL}")
    todo = list(TASKS) if WHAT == "all" else [WHAT]
    for name in todo:
        fn = TASKS.get(name)
        if fn is None:
            print(f"  （不认识的自检项 {name}；可选：{' / '.join(TASKS)}）")
            return 2
        print(f"\n── {name} ──")
        try:
            fn()
        except urllib.error.URLError as exc:
            ok(False, f"{name}：连不上 {URL}", str(exc))
    print()
    if fails:
        print(f"结论：❌ {len(fails)} 项没过 —— " + "；".join(fails))
        return 1
    print("结论：✅ 全项通过，报告链路可以用这台模型")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
