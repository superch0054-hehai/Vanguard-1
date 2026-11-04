# -*- coding: utf-8 -*-
"""编排：P 块 + L 块（mock 或真调模型）+ 校验/重试/降级 → report_data.json。

工作台用法：
    run(metrics_path, out_path, mock=False, emit=callback)
emit 会收到 block / token / subprogress / log 事件，供 SSE 推给浏览器。
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# ★ 35B 报告租约（两个报告族共用同一个文件）
_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.append(str(_ROOT))   # ★ append：别遮住 app/pipeline 里的同名模块（validate）
import report_lease
import p_blocks
import l_blocks
import validate as V

MODEL_BASE = os.environ.get("MODEL_BASE", "http://10.201.9.180:12345/v1")
MODEL = os.environ.get("MODEL_NAME", "Qwen3.6-35B-A3B-W4A8")
TIMEOUT = 180

L_ORDER = ["L11", "L12", "L31", "L31B", "L32", "L33", "L34", "L35", "L36",
           "L42A", "L42B", "L42C", "L43A", "L43B", "L43C", "L43D", "L51", "L52"]

DEGRADE = {
    "L11": "本次在基础电解液中加入 1 wt% PBSF，用 CV/EIS/LSV 回答是否成膜、动力学有无帮助、阳极能撑到多少伏。",
    "L12": "本次对比 CV 峰电流/峰位、Randles–Sevcik、EIS 的 Rs/Rf/Rct、还原 LSV 与氧化 LSV 五项。",
    "L31": "两组 CV 回线形状一致，氧化峰集中在低电位区，回线在高电位端闭合。",
    "L31B": "该项差异处于样品波动范围内，需平行样复测确认。",
    "L32": "该项差异处于样品波动范围内，需平行样复测确认。",
    "L33": "该项差异处于样品波动范围内，需平行样复测确认。",
    "L34": "该项差异处于样品波动范围内，需平行样复测确认。",
    "L35": "该项差异处于样品波动范围内，需平行样复测确认。",
    "L36": "该项差异处于样品波动范围内，需平行样复测确认。",
    "L42A": "该机制为推测，需 XPS/DRT 等表征验证。",
    "L42B": "该机制为推测，需 XPS/DRT 等表征验证。",
    "L42C": "该机制为推测，需 XPS/DRT 等表征验证。",
    "L43A": "样品：补平行样，记录开路电位与荷电状态。",
    "L43B": "方法：EIS 延伸到低频，氧化 LSV 换实际正极复测。",
    "L43C": "配方：做浓度梯度并与常用成膜剂复配。",
    "L43D": "表征：用 XPS/TOF-SIMS、ICP、SEM 看界面与形貌。",
    "L51": "样品数与测试体系有限，结论需平行样复测确认。",
    "L52": "该添加剂适合硬碳侧成膜，高电压应用需进一步验证。",
}


def _noop(_event):
    pass


def chat_stream(user, max_tokens=600, emit=None, bid=None, model_base=None, model=None):
    """逐字流式调用 vLLM，返回完整文本。"""
    emit = emit or _noop
    body = {"model": model or MODEL, "temperature": 0.2, "max_tokens": max_tokens,
            "stream": True,
            "messages": [{"role": "system", "content": l_blocks.SYSTEM_PROMPT},
                         {"role": "user", "content": user}]}
    req = urllib.request.Request(
        (model_base or MODEL_BASE) + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    parts = []
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            ch = (obj.get("choices") or [{}])[0]
            delta = (ch.get("delta") or {}).get("content")
            if not delta and ch.get("text"):
                delta = ch["text"]
            if delta:
                parts.append(delta)
                emit({"type": "token", "block": bid, "delta": delta})
    return "".join(parts)


def user_prompt(bid, inp, errors=None):
    s = (f"【块】{bid}\n"
         f"【输入】{json.dumps(inp, ensure_ascii=False)}\n"
         f"【要求】{l_blocks.L_PROMPTS[bid]}\n"
         f"【示例】{l_blocks.MOCK_L[bid]}")
    if errors:
        s += "\n【上次错误】" + "；".join(errors) + "\n请只改这些点，重写一遍。"
    return s


def clean(text):
    t = text.strip()
    t = re.sub(r"^\s*[-*]\s*", "", t)
    t = re.sub(r"\s*\n+\s*", "", t)
    return t


def format_block(bid, text):
    if bid == "L12":
        parts = [p.strip() for p in re.split(r"(?<=。)", text) if p.strip()]
        return "<ul>" + "".join(f"<li>{p}</li>" for p in parts) + "</ul>"
    if bid in ("L42A", "L43A"):
        return f"<ul><li>{text}</li>"
    if bid in ("L42B", "L43B", "L43C"):
        return f"<li>{text}</li>"
    if bid in ("L42C", "L43D"):
        return f"<li>{text}</li></ul>"
    return f"<p>{text}</p>"


def _mock_stream(text, emit, bid):
    """mock 也逐字吐，方便演示进度与字流效果（放慢到肉眼可见）。"""
    step = 6
    for i in range(0, len(text), step):
        emit({"type": "token", "block": bid, "delta": text[i:i + step]})
        time.sleep(0.018)


def run(metrics_path, out_path, mock=False, only=None, emit=None,
        model_base=None, model=None):
    emit = emit or _noop
    m = json.load(open(metrics_path, encoding="utf-8"))
    p = p_blocks.render_all(m)
    tables = p_blocks.tables(m)
    inputs = l_blocks.build_inputs(m)

    order = only or L_ORDER
    blocks = dict(p)
    degraded, failed = [], []

    emit({"type": "assembly",
          "blocks": list(p.keys()) + list(order),
          "l_blocks": list(order),
          "p_blocks": list(p.keys()),
          "tables": list(tables.keys()),
          "figures": 4})

    for i, bid in enumerate(order, 1):
        inp = inputs[bid]
        emit({"type": "block", "block": bid, "status": "start",
              "index": i, "total": len(order)})
        if mock:
            text = l_blocks.MOCK_L[bid]
            _mock_stream(text, emit, bid)
            errs = V.validate(bid, text, inp)
            if errs:
                failed.append({"block": bid, "errors": errs, "text": text})
                emit({"type": "log", "text": f"[mock 校验] {bid}: {'；'.join(errs)}"})
                emit({"type": "validation", "block": bid, "errors": errs})
            blocks[bid] = format_block(bid, text)
            emit({"type": "block", "block": bid, "status": "done",
                  "degraded": False, "errors": errs})
            emit({"type": "subprogress", "stage": "ai", "done": i, "total": len(order)})
            continue

        text = None
        errs = []
        for attempt in range(3):
            lease = None
            try:
                # ★ 只在真正调 35B 的这几秒里持租约：读完就放，另一份报告能接着写
                lease = report_lease.acquire(
                    "donghua", str(out_path),
                    wait_s=float(os.environ.get("REPORT_LEASE_WAIT_S", "3600")))
                text = clean(chat_stream(user_prompt(bid, inp, errs if attempt else None),
                                         emit=emit, bid=bid,
                                         model_base=model_base, model=model))
            except report_lease.LeaseBusy as e:
                emit({"type": "log", "text": f"35B 报告租约等待失败：{e}"})
                raise
            except Exception as e:
                errs = [f"调用失败：{type(e).__name__}"]
                emit({"type": "log", "text": f"{bid} 调用失败：{type(e).__name__}"})
                continue
            finally:
                if lease is not None:
                    report_lease.release(lease)
            errs = V.validate(bid, text, inp)
            if not errs:
                break
            emit({"type": "validation", "block": bid,
                  "attempt": attempt + 1, "errors": errs})
            emit({"type": "log", "text": f"{bid} 校验未过：{'；'.join(errs)}，重写"})
        if errs:
            text = DEGRADE[bid]
            degraded.append({"block": bid, "errors": errs})
            emit({"type": "validation", "block": bid, "degraded": True,
                  "errors": errs})
            emit({"type": "log", "text": f"{bid} 降级为固定句"})
        blocks[bid] = format_block(bid, text)
        emit({"type": "block", "block": bid, "status": "done",
              "degraded": bool(errs), "errors": errs})
        emit({"type": "subprogress", "stage": "ai", "done": i, "total": len(order)})

    today = datetime.date.today()
    meta = {
        "title": m["project"]["title"],
        "subtitle": m["project"]["subtitle"],
        "date": m["project"]["date"],
        "meta_spans": (
            f"<span>体系：{m['project']['system_cv_eis']}（CV/EIS）；{m['project']['system_lsv']}（LSV）</span>"
            f"<span>变量：STD vs 1 wt% PBSF</span>"
            f"<span>报告日期：{today.year} 年 {today.month} 月 {today.day} 日</span>"),
        "note": (
            f"CV n={m['n']['cv']}、EIS n={m['n']['eis']}、LSV n={m['n']['lsv']}，未做平行样统计检验；"
            "CV/EIS 的差异只作趋势，LSV 三颗方向一致才下结论。EIS 四状态均在开路下测，"
            "跨阶段比较仅作参考。原始 .dat 解码已用软件导出的 .txt 逐点对账（见 2.3）。"),
    }

    data = {
        "meta": meta,
        "blocks": blocks,
        "figures": {str(i): f"assets/fig_{n}.png" for i, n in
                    [(1, "cv"), (2, "eis"), (3, "lsv_red"), (4, "lsv_ox")]},
        "tables": tables,
        "flags": {"mock": bool(mock), "degraded": degraded, "failed": failed,
                  "n": m["n"], "fit_ok": m["flags"]["fit_ok"]},
    }
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    json.dump(data, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    emit({"type": "log", "text": f"撰写完成：{len(blocks)} 块，降级 {len(degraded)} 块"})
    return data


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--metrics", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    run(args.metrics, args.out, mock=args.mock, only=args.only,
        emit=lambda e: print(e.get("type"), e.get("block", ""), e.get("text", "")) if e["type"] != "token" else None)
    print("written", args.out)
