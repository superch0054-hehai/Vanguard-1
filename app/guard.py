#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看板守卫：三条"建议人工暂停"的提示规则（demo 版）。

**只提示，绝不发设备命令。** 阈值全部是模块常量 —— demo 阶段不做配置系统。

规则
----
1. 保持率低：已完成 ≥5 圈，末圈 ÷ 第 4 圈 < 50%；
2. 容量骤降：上一完成圈容量比前一圈掉 >10%；
3. 工步超时：当前工步已运行 > 同工步历史中位数 ×2，且 ≥30 分钟
   （连续 2 次采样才报，避免抖动）。

倍率段排除
----------
末圈放电电流与第 4 圈（基准圈）相差 >20% 时，规则 1/2 **不报**
（高倍率段容量本来就会掉一截，不能当衰减）。数值仍照常显示在卡片上。

口径来源
--------
分圈/容量/保持率全部复用 `probe.group_cycles` / `probe.soh_preview`，
与页面、报告同一口径；`steps.csv` 的 `steptime` 是毫秒，这里换算成秒。
"""
from __future__ import annotations

import csv
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import probe

RETENTION_LOW_PCT = 50.0       # 保持率低于这个值 → 建议暂停
RETENTION_MIN_CYCLES = 5       # 少于这个圈数不判（基准圈是第 4 圈）
CAP_DROP_PCT = 10.0            # 单圈容量比上圈掉超过这个比例 → 提示
OVERRUN_FACTOR = 2.0           # 工步运行超过历史中位数的倍数 → 提示
OVERRUN_FLOOR_S = 1800.0       # 少于 30 分钟不报（短工步抖动没意义）
RATE_BLOCK_TOL = 0.20          # 放电电流与基准圈相差超过 20% → 视为倍率段
DEBOUNCE = 2                   # 工步超时需连续命中几次
CONTEXT_TTL_S = 60.0           # 守卫上下文缓存（桶更新后最多 60 秒生效）


@dataclass
class Context:
    """一个测试的静态背景（从 steps.csv 算出，按 TTL 缓存）。"""
    available: bool = False
    retention: float | None = None
    cycle_count: int = 0
    same_rate_block: bool = True
    last_drop_pct: float | None = None
    step_seconds: dict[tuple[str, str], float] = field(default_factory=dict)


def _f(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _steptype(row: dict[str, Any]) -> str:
    return str(row.get("steptype") or "").strip().lower()


def _load_steps(path: Path) -> list[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _mean_discharge_ma(block: list[dict[str, Any]]) -> float | None:
    """该圈放电工步的平均电流（mA）。没有放电行返回 None。"""
    vals = []
    for row in block:
        if _steptype(row) not in probe.DISCHARGING_STEPTYPES:
            continue
        cur = _f(row.get("startcurr"))
        if cur is not None:
            vals.append(abs(cur) * 1000.0)
    return sum(vals) / len(vals) if vals else None


def build_context(ddir: Path, finished_hint: bool | None = None) -> Context:
    """从桶里的 steps.csv 算守卫背景；数据不够就返回 available=False（不报）。

    `finished_hint`：桶里没有 finished 标记时的兜底（采集器在跑测试时传 False，
    让末圈按"进行中"剔除，避免把还在写的半圈当容量骤降）。
    """
    steps = _load_steps(Path(ddir) / "steps.csv")
    if not steps:
        return Context()
    finished = probe.bucket_finished(Path(ddir))
    if finished is None:
        finished = finished_hint
    soh = probe.soh_preview(steps, finished=finished)
    if not soh.get("available"):
        return Context()

    ctx = Context(available=True,
                  retention=soh.get("capacity_retention_pct"),
                  cycle_count=int(soh.get("cycle_count") or 0))

    curve = [x for x in (soh.get("retention_curve") or []) if "dis_cap" in x]
    if len(curve) >= 2 and curve[-2].get("dis_cap"):
        prev = float(curve[-2]["dis_cap"])
        last = float(curve[-1]["dis_cap"])
        if prev > 0:
            ctx.last_drop_pct = (prev - last) / prev * 100.0

    blocks = probe.group_cycles(steps)
    if blocks and len(blocks) >= probe.RETENTION_BASELINE_CYCLE:
        last_ma = _mean_discharge_ma(blocks[-1])
        base_ma = _mean_discharge_ma(blocks[probe.RETENTION_BASELINE_CYCLE - 1])
        if last_ma and base_ma:
            ctx.same_rate_block = abs(last_ma - base_ma) / base_ma <= RATE_BLOCK_TOL
        else:
            ctx.same_rate_block = False
    else:
        ctx.same_rate_block = False

    buckets: dict[tuple[str, str], list[float]] = {}
    for row in steps:
        stype = _steptype(row)
        sid = str(row.get("stepid") or "")
        ms = _f(row.get("steptime"))
        if stype and sid and ms and ms > 0:
            buckets.setdefault((stype, sid), []).append(ms / 1000.0)
    ctx.step_seconds = {key: statistics.median(vals)
                        for key, vals in buckets.items() if vals}
    return ctx


_CACHE: dict[str, tuple[float, Context]] = {}


def context_for(data_dir: Path, channel: str, testid: str,
                ttl: float = CONTEXT_TTL_S,
                finished_hint: bool | None = None) -> Context:
    key = f"{channel}|{testid}|{finished_hint}"
    now = time.monotonic()
    hit = _CACHE.get(key)
    if hit is not None and now - hit[0] < ttl:
        return hit[1]
    ddir = Path(data_dir) / f"channel={channel}" / f"testid={testid}"
    ctx = build_context(ddir, finished_hint=finished_hint)
    _CACHE[key] = (now, ctx)
    return ctx


def clear_cache() -> None:
    _CACHE.clear()


def evaluate(row: dict[str, Any], ctx: Context,
             state: dict[str, int] | None = None) -> list[dict[str, str]]:
    """给一行快照算告警。`state` 是每通道的连续命中计数（工步超时去抖）。"""
    state = state if state is not None else {}
    alerts: list[dict[str, str]] = []
    if not ctx.available:
        return alerts

    if ctx.same_rate_block:
        if (ctx.retention is not None
                and ctx.cycle_count >= RETENTION_MIN_CYCLES
                and ctx.retention < RETENTION_LOW_PCT):
            alerts.append({
                "level": "critical",
                "text": (f"容量保持率 {ctx.retention:.0f}%（基准第 "
                         f"{probe.RETENTION_BASELINE_CYCLE} 圈）低于 "
                         f"{RETENTION_LOW_PCT:.0f}%，建议人工暂停"),
            })
        if (ctx.last_drop_pct is not None
                and ctx.last_drop_pct > CAP_DROP_PCT):
            alerts.append({
                "level": "warn",
                "text": f"上一圈容量比前一圈下降 {ctx.last_drop_pct:.0f}%，建议核对",
            })

    stype = str(row.get("stepType") or "").strip().lower()
    sid = str(row.get("stepId") or "").strip()
    elapsed = _f(row.get("stepTimeS"))
    base = ctx.step_seconds.get((stype, sid)) if stype and sid else None
    if base and elapsed is not None:
        limit = max(OVERRUN_FLOOR_S, base * OVERRUN_FACTOR)
        key = f"overrun:{stype}:{sid}"
        if elapsed > limit:
            state[key] = state.get(key, 0) + 1
            if state[key] >= DEBOUNCE:
                alerts.append({
                    "level": "warn",
                    "text": (f"当前工步已运行 {int(elapsed / 60)} 分钟，"
                             f"超过该工步历史中位数 {int(base / 60)} 分钟的 "
                             f"{OVERRUN_FACTOR:g} 倍"),
                })
        else:
            state[key] = 0
    return alerts
