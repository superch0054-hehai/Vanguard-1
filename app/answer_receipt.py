#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据回执：把本轮工具返回拼成「依据 / 口径 / 范围 / 说明」。

★ 为什么要有它（2026-12-11 用户定的 B 方案）：
  只靠提示词让模型列全字段，不保证每次都齐；而工具返回里本来就有
  dataset_id / 通道 / 测试号 / 圈数 / 保持率 / 基线圈。于是：
    · 模型只写「结论 + 下一步」（短、顺口）；
    · 平台在回答后追加一段固定格式的回执，字段从工具返回**确定性**解析。
  这样数字和范围不依赖模型自觉，闲聊也不会被拖长。

★ 三条硬规矩：
  1. 只解析工具返回；解析不到就**不写**，绝不猜、绝不补一个看起来合理的数。
  2. 不出现文件路径；不把工具返回的整段原文贴回去。
  3. `ok=False` 的调用不生成回执（失败就是失败，别写成依据）。

★ 输出纯文本（聊天区是 white-space:pre-wrap），形如：

    —— 数据回执 ——
    依据 · 10-1 / 385：109 圈，保持率 89.41%（基线第 4 圈）
    口径 · 保持率 = 末圈放电容量 ÷ 第 4 圈；进行中末圈已剔除
    范围 · 仅 10-1；未覆盖其他通道
    说明 · 无

  没有可解析内容时返回空串，由调用方决定不追加。
"""
from __future__ import annotations

import re

_TITLE = "—— 数据回执 ——"

_CHANNEL_RE = re.compile(r"通道\s*([^（\s]+)\s*（测试编号\s*([^）]+)）")
_CYCLES_RE = re.compile(r"共\s*(\d+)\s*圈")
_RET_RE = re.compile(r"容量保持率\s*([0-9.]+)\s*%")
_BASELINE_RE = re.compile(r"基线：第\s*(\d+)\s*圈")
_CYCLE_BASELINE_RE = re.compile(r"(?:基线：第|基准第)\s*(\d+)\s*圈")
_DATASET_RE = re.compile(r"dataset_id=([^\s｜]+)")
_VERSION_RE = re.compile(r"数据集版本（临时：采集时间）\s*=\s*([^｜\n]+?)\s*(?:｜|$)")
_SHOWN_RE = re.compile(r"显示\s*(\d+)\s*/\s*(\d+)\s*圈")
_FILTERED_RE = re.compile(r"筛选第\s*(\d+)\s*[–-]\s*(\d+)\s*圈，显示\s*(\d+)\s*圈")
_DROPPED_RE = re.compile(r"进行中的末圈（第\s*(\d+)\s*圈）已剔除")
_BELOW_BASELINE_RE = re.compile(r"还没跑到第\s*(\d+)\s*圈")
_QUERY_HIT_RE = re.compile(r"命中\s*(\d+)\s*份")
_QUERY_TOTAL_RE = re.compile(r"共\s*(\d+)\s*份数据集")
_QUERY_SHOWN_RE = re.compile(r"显示\s*(\d+)\s*/\s*(\d+)")
_QUERY_NONE_RE = re.compile(r"没有命中任何数据集|还没有采集到任何数据集")


def _clean(value) -> str:
    return str(value if value is not None else "").strip()


def _filters(args) -> str:
    if not isinstance(args, dict):
        return ""
    keys = ("instrument", "channel", "testid", "since", "until")
    parts = [f"{k}={_clean(args.get(k))}" for k in keys if _clean(args.get(k))]
    return "、".join(parts)


def _cell(output: str, args) -> dict | None:
    m = _CHANNEL_RE.search(output)
    if m is None:
        # 形状不完整（比如测试桩只给了一句保持率）：通道可以退回工具参数，
        # 但圈数/保持率仍必须**从返回里解析**；一个字段都解析不到就整条不要。
        ch = _clean((args or {}).get("channel"))
        testid = ""
        if not ch:
            return None
    else:
        ch, testid = m.group(1), m.group(2)
    cycles = _CYCLES_RE.search(output)
    ret = _RET_RE.search(output)
    baseline = _BASELINE_RE.search(output)
    if cycles is None and ret is None:
        return None
    return {
        "channel": ch,
        "testid": testid or "",
        "cycles": int(cycles.group(1)) if cycles else None,
        "retention": ret.group(1) if ret else None,
        "baseline": int(baseline.group(1)) if baseline else None,
        "caveat": _cell_caveat(output),
    }


def _cell_caveat(output: str) -> str:
    if "上一份" in output:
        return "工具注明这是上一份测试的数（最新一份还没到基准圈或没有数据）"
    if "还没跑到第" in output or "未到基准圈" in output:
        return "数据还没跑到基准圈，保持率暂不计算"
    if "化成" in output:
        return "第 1 圈是化成（预充），保持率基准是第 4 圈"
    return ""


def _cycles(output: str, args) -> dict | None:
    ds = _DATASET_RE.search(output)
    total = _CYCLES_RE.search(output)
    if ds is None and total is None:
        return None
    version = _VERSION_RE.search(output)
    baseline = _CYCLE_BASELINE_RE.search(output)
    shown = _SHOWN_RE.search(output)
    filtered = _FILTERED_RE.search(output)
    dropped = _DROPPED_RE.search(output)
    below = _BELOW_BASELINE_RE.search(output)
    return {
        "dataset_id": ds.group(1) if ds else "",
        "version": version.group(1).strip() if version else "",
        "total": int(total.group(1)) if total else None,
        "baseline": int(baseline.group(1)) if baseline else None,
        "shown": int(shown.group(1)) if shown else None,
        "shown_total": int(shown.group(2)) if shown else None,
        "filtered": (filtered.groups() if filtered else None),
        "dropped": int(dropped.group(1)) if dropped else None,
        "below_baseline": int(below.group(1)) if below else None,
    }


def _query(output: str, args) -> dict | None:
    hit = _QUERY_HIT_RE.search(output)
    total = _QUERY_TOTAL_RE.search(output)
    if hit is None and total is None and not _QUERY_NONE_RE.search(output):
        return None
    n = int(hit.group(1)) if hit else (int(total.group(1)) if total else 0)
    shown = _QUERY_SHOWN_RE.search(output)
    return {
        "filters": _filters(args),
        "total": n,
        "shown": int(shown.group(1)) if shown else n,
    }


def _request(output: str, args) -> dict | None:
    if not isinstance(args, dict):
        return None
    names = ("ds_a", "ds_b", "ds_c", "ds_d")
    channels = [_clean(args.get(k)) for k in names]
    if not any(channels):
        channels = [_clean(args.get(k)) for k in ("ch_a", "ch_b", "ch_c", "ch_d")]
    if not any(channels):
        # 工具参数名也可能是 a/b/c/d；只取真的给了的，不猜。
        channels = [_clean(args.get(k)) for k in ("a", "b", "c", "d")]
    channels = [c for c in channels if c]
    if not channels:
        return None
    started = "已把请求交给平台" in output
    if not started and "登记" not in output:
        return None
    return {"channels": channels, "note": "需在页面上点「开始生成」确认"}


def _join(items: list[str]) -> str:
    return "；".join(x for x in items if x)


def build_receipt(tool_calls) -> str:
    """把本轮工具调用拼成回执；没有可解析内容返回 ''。"""
    cells, cycles, queries, requests = [], [], [], []
    for info in tool_calls or []:
        if not isinstance(info, dict):
            continue
        if info.get("ok") is False:
            continue
        tool = _clean(info.get("tool"))
        output = _clean(info.get("output"))
        args = info.get("args") if isinstance(info.get("args"), dict) else {}
        if not output:
            continue
        if tool == "lab_cell_summary":
            item = _cell(output, args)
            if item:
                cells.append(item)
        elif tool == "lab_cycle_metrics":
            item = _cycles(output, args)
            if item:
                cycles.append(item)
        elif tool in ("lab_query_datasets", "lab_list_datasets"):
            item = _query(output, args)
            if item:
                queries.append(item)
        elif tool == "lab_request_report":
            item = _request(output, args)
            if item:
                requests.append(item)

    evidence: list[str] = []
    standard: list[str] = []
    scope: list[str] = []
    notes: list[str] = []

    # 报告登记是"这一轮的动作"，优先于前面的查数（查数只是它之前的核对）。
    if requests:
        r = requests[-1]
        evidence.append("依据 · 通道 " + " / ".join(r["channels"]) + "；请求已登记")
        scope.append("这是一条登记，不是已开始生成")
        notes.append(r["note"])
    elif cells:
        seen = set()
        for c in cells:
            key = (c["channel"], c["testid"])
            if key in seen:
                continue
            seen.add(key)
            head = c["channel"] + (f" / {c['testid']}" if c["testid"] else "")
            bits = []
            if c["cycles"] is not None:
                bits.append(f"{c['cycles']} 圈")
            if c["retention"] is not None:
                base = f"（基线第 {c['baseline']} 圈）" if c["baseline"] else ""
                bits.append(f"保持率 {c['retention']}%{base}")
            evidence.append(f"依据 · {head}：{_join(bits) if bits else '工具已返回摘要'}")
            if c["caveat"]:
                notes.append(c["caveat"])
        bases = sorted({c["baseline"] for c in cells if c["baseline"]})
        if bases:
            standard.append(f"保持率 = 末圈放电容量 ÷ 第 {bases[0]} 圈")
        standard.append("进行中末圈已剔除")
        channels = sorted({c["channel"] for c in cells})
        scope.append(f"仅 {('、'.join(channels))}；未覆盖其他通道")
    elif cycles:
        c = cycles[-1]
        bits = []
        if c["total"] is not None:
            bits.append(f"共 {c['total']} 圈")
        if c["version"]:
            bits.append(f"版本 {c['version']}")
        evidence.append("依据 · 数据集 " + (c["dataset_id"] or "（工具未给 id）")
                        + ("；" + _join(bits) if bits else ""))
        if c["baseline"]:
            standard.append(f"保持率 = 末圈放电容量 ÷ 第 {c['baseline']} 圈")
        if c["dropped"]:
            standard.append("进行中末圈已剔除")
        if c["filtered"]:
            scope.append(f"筛选第 {c['filtered'][0]}–{c['filtered'][1]} 圈，"
                         f"显示 {c['filtered'][2]} 圈")
        elif c["shown"] is not None and c["shown_total"] is not None:
            scope.append(f"本次读取 {c['shown']}/{c['shown_total']} 圈（按上限等距抽样）")
        else:
            scope.append("本次读取整份数据集")
        if c["dropped"]:
            notes.append(f"进行中的末圈（第 {c['dropped']} 圈）已剔除")
        if c["below_baseline"]:
            notes.append(f"数据还没跑到第 {c['below_baseline']} 圈（基准圈），保持率暂不计算")
    elif queries:
        q = queries[-1]
        evidence.append("依据 · " + (f"筛选 {q['filters']}；" if q["filters"] else "无筛选；")
                        + f"命中 {q['total']} 份")
        scope.append(f"显示 {q['shown']}/{q['total']} 份")
        if q["total"] == 0:
            notes.append("没有命中任何数据集")

    if not evidence:
        return ""

    lines = [_TITLE] + evidence
    if standard:
        lines.append("口径 · " + _join(standard))
    if scope:
        lines.append("范围 · " + _join(scope))
    lines.append("说明 · " + (_join(sorted(set(notes))) if notes else "无"))
    return "\n".join(lines)
