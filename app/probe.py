#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Neware 通讯一键体检 + SOH 数据可行性预览。

按协议顺序逐步验证 8 个环节，每步给出明确的 PASS / FAIL / WARN 与证据，
最后用 downloadStepLayer 的工步层数据直接算一遍 SOH 指标，验证
"数据能不能支撑 SOH 报告"这件事。

用法
----
    # 本机管道（需管理员权限运行，且 BTS Client 也以管理员启动）
    python probe.py --transport pipe

    # 跨机 TCP
    python probe.py --transport tcp --host 192.168.1.20

    # 指定通道 / 指定历史测试
    python probe.py --transport tcp --host 192.168.1.20 \\
        --channel 25-41-1-1 --testid 11

输出：控制台逐项结果 + probe_report.json（完整证据与原始片段）
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import traceback
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from analysis_data import value as measurement_value

# ★ 设备客户端是**可选依赖**：报告链路（figures/report_pack）只需要下面的纯常量，
#   而共享目录里**绝不允许出现 neware_client**（它能 start/stop，等于把停测试的能力交给 Agent）。
#   所以这里改成可选导入：拿不到客户端时，报告照算，只有 probe 的联网体检功能不可用。
try:                                            # pragma: no cover - 取决于运行位置
    from neware_client import (
        CHARGING_STEPTYPES,
        DEVTYPE_NAMES,
        DISCHARGING_STEPTYPES,
        STEPTYPE_NAMES,
        Channel,
        NewareClient,
        NewareError,
        PIPE_CLIENT,
        build_transport,
        parse_channel,
    )
    DEVICE_AVAILABLE = True
except ImportError:                             # 只装了报告那套脚本时走这里
    CHARGING_STEPTYPES = {"cc", "cv", "cccv", "pcccv", "cp", "cr", "pulse"}
    DISCHARGING_STEPTYPES = {"dc", "dv", "cccd", "dp", "dr"}
    DEVTYPE_NAMES, STEPTYPE_NAMES = {}, {}
    Channel = NewareClient = NewareError = PIPE_CLIENT = None
    build_transport = parse_channel = None
    DEVICE_AVAILABLE = False

PASS, FAIL, WARN, SKIP = "PASS", "FAIL", "WARN", "SKIP"



# ★ 效率方向口径（**换体系时改这一个开关**）------------------------------------
# 本项目是**负极半电池（Na‖HC）**：每圈**先放电**（钠嵌入）后充电（钠脱出）。
# 协会《提示词体系》L1 的"防错关键"写明：效率沿用设备导出的"充放电效率"定义
# ＝**充电容量 ÷ 放电容量**，故首效 89.95% ＜ 100%。
# 原来全项目算的是"放电 ÷ 充电"（正极/全电池口径）→ 首效 111.79%、不可逆容量为负，
# 方向整个反了（2026-10-02 对照协会报告才发现）。**只此一处，别在别处再写一遍公式。**
CE_CHARGE_OVER_DISCHARGE = True


def ce_pct(chg, dis):
    """库仑效率（%）—— 方向由 `CE_CHARGE_OVER_DISCHARGE` 决定。

    任一侧容量为 0 就返回 None：比值**没有定义**。这一条很要紧 —— 进行中数据的
    末圈常常只有放电工步没有充电工步，"充电=0"若算成 0%，会把稳态平均效率从
    ~99% 拖到 65%（2026-10-02 实测踩到）。
    """
    if chg is None or dis is None or chg <= 0 or dis <= 0:
        return None
    if CE_CHARGE_OVER_DISCHARGE:
        return chg / dis * 100.0
    return dis / chg * 100.0


def _display_width(text: str) -> int:
    """终端显示宽度：CJK 全角字符占 2 列。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


class Report:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.data: dict[str, Any] = {}
        self.started = datetime.now()

    def add(self, index: int, total: int, name: str, verdict: str,
            detail: str = "", evidence: Any = None) -> None:
        self.steps.append({
            "step": name, "verdict": verdict,
            "detail": detail, "evidence": evidence,
        })
        print(f"[{index}/{total}] {_pad(name, 22)} {verdict}  {detail}")

    def summary(self) -> str:
        bad = [s for s in self.steps if s["verdict"] == FAIL]
        warn = [s for s in self.steps if s["verdict"] == WARN]
        ok = [s for s in self.steps if s["verdict"] == PASS]
        parts = [f"通过 {len(ok)} 项"]
        if warn:
            parts.append(f"警告 {len(warn)} 项")
        if bad:
            parts.append(f"失败 {len(bad)} 项")
        return "，".join(parts)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float | None = None) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# 单位与结构校验
# --------------------------------------------------------------------------

def _parse_atime(value: Any) -> datetime | None:
    """解析 atime。协议文档里出现过点和冒号两种分隔，都兜住。"""
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H.%M.%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def check_time_unit(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """判定 testtime 的单位（毫秒还是秒）。

    ★ 这里很容易搞错：testtime 是"**当前工步**已运行时间"，**每个工步都会归零**。
    所以不能拿整段数据的第一条和最后一条比 —— 跨了几十个工步之后，
    那样算出来的比值没有任何意义（实测在跨 55 圈的数据上会给出 66 这种废数字）。

    正确做法：按 (cycleid, stepid) 分组，在**同一个工步内部**算比值，再取中位数。
    如果每工步只有一条记录（样本太稀），退回全样本比较并明确标注是退路。
    """
    groups: dict[tuple, list[tuple[datetime, float]]] = {}
    for row in rows:
        stamp = _parse_atime(row.get("atime"))
        tt = _as_float(row.get("testtime"))
        if stamp is None or tt is None:
            continue
        groups.setdefault((row.get("cycleid"), row.get("stepid")), []).append((stamp, tt))

    ratios: list[float] = []
    for samples in groups.values():
        if len(samples) < 2:
            continue
        samples.sort(key=lambda x: x[0])
        span = (samples[-1][0] - samples[0][0]).total_seconds()
        if span > 0:
            ratios.append((samples[-1][1] - samples[0][1]) / span)

    scope = "同工步内"
    if not ratios:
        scope = "全样本（退路：每工步样本不足）"
        flat = sorted((s for grp in groups.values() for s in grp), key=lambda x: x[0])
        if len(flat) < 2:
            return {"ratio": None, "unit": "unknown", "scope": scope,
                    "note": "有效时间样本不足，无法判定"}
        span = (flat[-1][0] - flat[0][0]).total_seconds()
        if span <= 0:
            return {"ratio": None, "unit": "unknown", "scope": scope,
                    "note": "绝对时间跨度为零，无法判定"}
        ratios = [(flat[-1][1] - flat[0][1]) / span]

    ratios.sort()
    ratio = ratios[len(ratios) // 2]
    result: dict[str, Any] = {"ratio": round(ratio, 3), "scope": scope,
                              "samples": len(ratios)}
    if 300 <= ratio <= 3000:
        result["unit"] = "ms"
        result["note"] = (f"{scope}比值中位数 ≈ {ratio:.0f}（{len(ratios)} 个样本）"
                          f" → 单位为毫秒，与协议一致")
    elif 0.3 <= ratio <= 3:
        result["unit"] = "s"
        result["note"] = (f"{scope}比值中位数 ≈ {ratio:.2f}"
                          f" → testtime 疑似以秒为单位，与协议描述不符，需核对")
    else:
        result["unit"] = "unknown"
        result["note"] = (f"{scope}比值中位数 ≈ {ratio:.2f}，无法判定，需人工核对")
    return result


def check_monotonic(rows: list[dict[str, Any]], key: str) -> bool | None:
    values = [_as_int(r.get(key), -1) for r in rows if r.get(key) is not None]
    values = [v for v in values if v >= 0]
    if len(values) < 2:
        return None
    return all(b >= a for a, b in zip(values, values[1:]))


def check_stepid_within_cycle(rows: list[dict[str, Any]]) -> bool | None:
    """stepid 是**循环内**的工步号，每个循环都会归零。

    所以全局看它一定不是单调递增的 —— 那是正常现象，不是数据错误。
    只能在同一个循环内部检查它是否递增。
    """
    by_cycle: dict[int, list[int]] = {}
    for row in rows:
        cycle = _as_int(row.get("cycleid"), -1)
        step = _as_int(row.get("stepid"), -1)
        if cycle < 0 or step < 0:
            continue
        by_cycle.setdefault(cycle, []).append(step)
    if not by_cycle:
        return None
    for values in by_cycle.values():
        if any(b < a for a, b in zip(values, values[1:])):
            return False
    return True


def aux_columns(rows: list[dict[str, Any]]) -> list[str]:
    """找出辅助通道列名（V1/T1/Thk1/N14 之类），随硬件配置变化。"""
    known = {"seqid", "stepid", "cycleid", "steptype", "testtime", "atime",
             "volt", "curr", "cap", "eng", "dbc", "startseqid", "endseqid",
             "stepindex", "steptime", "endatime", "startvolt", "endvolt",
             "startcurr", "endcurr", "dcir", "log_code"}
    names: set[str] = set()
    for row in rows[:50]:
        for key in row:
            if key not in known:
                names.add(key)
    return sorted(names)


# --------------------------------------------------------------------------
# SOH 预览（完全基于工步层数据）
# --------------------------------------------------------------------------

# 逐圈曲线在 manifest 里保留多少圈。
# 定 300 是因为：容量跳水点经常出现在第 100 圈之后，只留 20 圈看不出趋势；
# 而 300 圈 × 每条几十字节，也不会把 manifest 撑到读不动。
CURVE_CAP = 300


def _sig(v: float, digits: int = 6) -> float:
    """按**有效数字**取整，而不是按小数位数。

    为什么不能用 `round(v, 6)`：容量可能是 1e-7 这种量级，
    `round` 到小数点后 6 位会把 4.89e-07 变成 **0**、把 5.05e-07 变成 **1e-06**
    —— 既丢数据又歪曲数值（最多差一倍），而且**从数字上看不出来**
    （实测在一份真实数据上，逐圈放电容量整列都被抹成 0）。

    按有效数字取整则与量级无关，不会出这种问题。
    """
    try:
        x = float(v)
    except (TypeError, ValueError):
        return v
    if x == 0 or not math.isfinite(x):
        return x
    return round(x, digits - 1 - math.floor(math.log10(abs(x))))


CAP_TO_MAH = 1000.0

# ★★ 容量保持率的基准圈：**第 4 圈**（化成 0.1C×3 圈之后的首个 1C 循环）。
#   用户 2026-10-16 拍板；与协会《第二版》报告、`report_pack.BASELINE_CYCLE` 同一口径。
#   为什么必须同一口径：同一颗电芯在页面上说 83%、在报告里是另一个数，用户只会问"哪个对"。
#   数据没跑到第 4 圈 → 保持率记 **None**（明说"暂不计算"，**不许**拿第 1 圈凑）。
#   ⚠ 改这个数要三处一起想：这里、`report_pack.BASELINE_CYCLE`、以及各处的文案
#     （selftest_report 里有一条断言钉着两个常量必须相等）。
RETENTION_BASELINE_CYCLE = 4
"""容量/能量/电流的换算系数：**原始值是 Ah / Wh / A，×1000 得到 mAh / mWh / mA**。

协议文档 v1.19 写的就是 A / Ah / Wh —— **文档是对的**。
厂商的 BTSDA 显示的是 mA / mAh / mWh，两者差 1000 倍。

2026-09-27 用 BTSDA 官方导出逐项复核确认（这是权威证据）：

| 项 | 我们的原始值 | ×1000 | BTSDA / 测试方案声明 |
|---|---|---|---|
| 化成段充电电流 | 1.41806704e-05 | 0.01418 mA | 0.0142 mA ✓ |
| 老化段充电电流 | 1.42028700793e-04 | 0.14203 mA | 0.1421 mA ✓ |
| 化成首圈充电容量 | 2.123342711e-05 | 0.021233 mAh | 0.0212 mAh ✓ |

（独立交叉验证：活性物质 1.184 mg × 比容量 120 mAh/g = 0.142 mAh，
恰好等于测试方案里"老化段 1C"声明的 0.1421 mA —— 两头对得上。）

所以下面统一 ×CAP_TO_MAH 输出，让 `_mah` / `_mwh` 这类字段名名副其实。
**注意：落盘的 steps.csv / detail.csv 仍是原始值（Ah / Wh / A），不要改原始数据。**
"""


def _steptype(row: dict[str, Any]) -> str:
    return (measurement_value(row, "kind") or "").strip().lower()


def _first_direction(rows: list[dict[str, Any]]) -> str:
    """第一个非搁置工步的方向 —— 决定「一圈从哪一步开始」。

    ★ 这里**不能假定先充后放**，两边都真实存在：

    * 正极 / 全电池：先充后放（cc→dc），一圈起于**充电**；
    * 本项目的负极半电池 **Na‖HC：先放后充（dc→cc）**，一圈起于**放电**。

    套错方向的后果不是报错，而是**静默失效**：领头方向取反后，切出来的每一块
    都"有放无充"（或反之），校验判定不合格 → 调用方退回按 `cycleid` 分组
    → 全部修正白白丢掉，而**从结果上看不出来**（只是数字还是旧的）。
    （2026-10-04 踩到：`group_cycles` 原本写死"见过放电再来充电就换圈"，
    那是充电优先口径，对我们这颗先放后充的半电池永远返回 None。）
    """
    for row in rows:
        st = _steptype(row)
        if st in CHARGING_STEPTYPES:
            return "chg"
        if st in DISCHARGING_STEPTYPES:
            return "dchg"
    return "chg"                      # 全是搁置（或空）→ 无从判断，按传统口径


def assign_cycle_index(rows: list[dict[str, Any]],
                       lead: str | None = None) -> list[int]:
    """逐行给出「人话圈号」（从 1 起、顺序号）—— 与 `group_cycles` 同一套规则。

    规则（与 NewareNDA 的 `cycle_mode` 同源）：**新的一圈起于"领头方向"的工步，
    且此后已经出现过反方向的工步**。领头方向见 `_first_direction`。

    搁置（rest）等既非充也非放的工步对切圈**透明** —— 既不换圈也不置位。
    （NewareNDA 靠 `status.split('_')` 抛异常兜住的 SIM / REST 是同一回事。）

    与 `group_cycles` 的分工：本函数**只编号、不校验**，供明细层这种
    "需要逐行落圈号"的场合用（明细动辄几万行，返回块列表再反查很别扭）。
    需要"切不出来就明说"的场合用 `cycle_index_of`。
    """
    if lead is None:
        lead = _first_direction(rows)
    if lead == "dchg":
        lead_types, other_types = DISCHARGING_STEPTYPES, CHARGING_STEPTYPES
    else:
        lead_types, other_types = CHARGING_STEPTYPES, DISCHARGING_STEPTYPES

    out: list[int] = []
    cyc = 1
    seen_other = False
    for row in rows:
        st = _steptype(row)
        if seen_other and st in lead_types:
            cyc += 1
            seen_other = False
        out.append(cyc)
        if st in other_types:
            seen_other = True
    return out


def group_cycles(rows: list[dict[str, Any]],
                 lead: str | None = None) -> list[list[dict[str, Any]]] | None:
    """把工步层切成「一圈一块」—— 一圈 = 一个放电阶段 + 一个充电阶段。

    **为什么不直接用 `cycleid`**：实测发现测试方案里有**多段「循环」工步**时
    （例如"化成 3 圈 + 老化 5000 圈"），设备的 `cycleid` 只在**程序回到「循环」工步**
    时才 +1；而"化成用完、往下落到老化"那一步不回到任何循环工步，于是**不 +1**
    —— 结果相邻两圈共用一个 `cycleid`。

    实测：602 个物理循环被数成 601 个，575 个被数成 575→576 少 1
    （已用 BTSDA 官方导出对照确认：BTSDA 报 602，并按工步序列正确分组）。

    **切圈规则**见 `assign_cycle_index`（领头方向自动识别，先充/先放都吃得下）。

    返回 None 表示切出来的块不合格，调用方应退回按 `cycleid` 分组
    —— **宁可少切，也不能切错**。唯一的例外是**末圈**：见下。

    末圈可以只有一半（进行中的测试常常停在"放完了、还没充"）。那不是切错，
    是真实的不完整圈 —— `ce_pct` 已按容量为 0 返回 None 兜住。若连它也判定
    不合格，进行中的数据会整份退回 `cycleid` 口径，修正等于没做。

    但**只有切出过边界（≥2 块）时**才认这个末圈。整份数据只有一块、且缺一半
    （典型：全是放电行）说明规则根本没生效，那种退化输入仍要退回 `cycleid`
    —— 按 `cycleid` 分组至少还能给出逐圈序列。
    """
    if not rows:
        return []
    idx = assign_cycle_index(rows, lead)
    blocks: list[list[dict[str, Any]]] = [[] for _ in range(idx[-1])]
    for row, i in zip(rows, idx):
        blocks[i - 1].append(row)

    for n, b in enumerate(blocks):
        types = {_steptype(r) for r in b}
        has_chg = bool(types & CHARGING_STEPTYPES)
        has_dis = bool(types & DISCHARGING_STEPTYPES)
        if has_chg and has_dis:
            continue
        if n == len(blocks) - 1 and len(blocks) >= 2 and (has_chg or has_dis):
            continue                  # 末圈缺一半：进行中，放行
        return None
    return blocks


def cycle_index_of(rows: list[dict[str, Any]],
                   lead: str | None = None) -> list[int] | None:
    """逐行圈号；切不出合格块时返回 None（调用方退回 `cycleid` 口径）。

    校验点在 `group_cycles` 里 —— 只有一处，不会两边规则漂移。
    """
    blocks = group_cycles(rows, lead)
    if blocks is None:
        return None
    out: list[int] = []
    for n, b in enumerate(blocks, 1):
        out.extend([n] * len(b))
    return out


def _group_by_cycleid(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """退回方案：按 `cycleid` 分组（单段循环的方案下它是正确的）。"""
    groups: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        c = _as_int(measurement_value(row, "source_cycle"), -1)
        if c >= 0:
            groups.setdefault(c, []).append(row)
    return [groups[c] for c in sorted(groups)]


def bucket_finished(ddir: Path | None) -> bool | None:
    """这个桶跑完了吗？读桶里 `progress.json` 的 `finished`；读不到/没有 → None（不知道）。

    ★ 为什么算指标之前必须问这一句：**进行中的最后一圈必然是被截断的**（数据还在往里写）。
      不剔除就会算出"最新容量骤降"的假象 —— 实测 10-1/testid=282：末圈 0.233 mAh，
      而它前面五圈都是 0.501 ⇒ 保持率从 ~94% 掉成 43.95%（同一颗电芯、同一份数据）。
      报告早就在剔除（`report_pack`：`done[:-1] if kind == "live"`），页面/工具以前没剔 ——
      于是同一个指标两个数。现在两边问的是**同一句话**：这个桶 finished 了吗。
    """
    if ddir is None:
        return None
    try:
        d = json.loads((Path(ddir) / "progress.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(d, dict) and isinstance(d.get("finished"), bool):
        return d["finished"]
    return None                      # 老数据集没有这个标记 → 不知道（那就一圈都不剔，不猜）


def _aggregate_cycles(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把工步层聚成"一圈一个字典"（容量 / 能量 / DCIR）—— 口径的唯一出处。

    ★ `soh_preview` 与 `cycle_series` 都调用它，避免两套分圈/求和逻辑漂移：
      口径说明见 `soh_preview` docstring 第 1~4 条。
    """
    blocks = group_cycles(steps)
    if blocks is None:
        blocks = _group_by_cycleid(steps)

    cycles: list[dict[str, Any]] = []
    for rows in blocks:
        chg_cap = dis_cap = chg_eng = dis_eng = 0.0
        dcir: float | None = None
        for row in rows:
            st = _steptype(row)
            cap = _as_float(measurement_value(row, "capacity_ah"), 0.0) or 0.0
            eng = _as_float(measurement_value(row, "energy_wh"))
            if st in CHARGING_STEPTYPES:
                chg_cap += cap
                chg_eng = chg_eng + eng if chg_eng is not None and eng is not None else None
            elif st in DISCHARGING_STEPTYPES:
                dis_cap += cap
                dis_eng = dis_eng + eng if dis_eng is not None and eng is not None else None
                d = _as_float(measurement_value(row, "dcir_mohm"))
                if d is not None and d > 0:
                    dcir = d
        cycles.append({"charge_cap": chg_cap, "dis_cap": dis_cap,
                       "charge_eng": chg_eng, "dis_eng": dis_eng, "dcir": dcir})
    return cycles


def _usable_cycles(steps: list[dict[str, Any]],
                   finished: bool | None = None
                   ) -> tuple[list[tuple[int, dict[str, Any]]], int | None]:
    """可用圈列表（圈号, 聚合字典）与被剔除的末圈号。

    ★ 这是 `soh_preview` 原来内联的那两段逻辑，**逐字抽出来**：
      1. 只保留"真的放出了电"的圈（`dis_cap > 0`，判据用原始量级 Ah）；
      2. 进行中（`finished=False`）且至少两圈 → 剔除末圈（它还在写、容量必然偏小）；
         `finished=None` = 不知道（老数据集没标记）→ 一圈都不剔，**不猜**。
    """
    cycles = _aggregate_cycles(steps)

    # 只保留"真的放出了电"的圈。判据用**原始量级**（Ah）—— 阈值也按原始量级给，
    # 乘了换算系数会让"零放电"的圈被算成有效。
    usable = [(i + 1, c) for i, c in enumerate(cycles) if c["dis_cap"] > 0]

    # ★ 进行中（finished=False）→ **剔除末圈**：它还在写，容量必然偏小。
    #   与报告同一口径（`report_pack`：`done[:-1] if kind == "live"`）。
    #   不剔就会出现"最新容量骤降"的假象（实测 10-1/282：43.95% vs 真实 ~94%）。
    #   ★ 只剔**确实位于最后**的那一圈：先充后放的全电池进行到「新一圈正在充电、
    #     尚未放电」时，末圈本来就没有放电（不在 usable 里）；若照旧剔 usable[-1]，
    #     会把上一圈完整数据误删，算出虚假的 100% 保持率（2026-12-11 回归用例）。
    dropped = None
    if (finished is False and len(usable) >= 2
            and usable[-1][0] == len(cycles)):
        dropped = usable[-1][0]
        usable = usable[:-1]
    return usable, dropped


def cycle_series(steps: list[dict[str, Any]],
                 finished: bool | None = None) -> dict[str, Any]:
    """逐圈指标系列（`lab_cycle_metrics` 的机器可读部分）。

    ★ 与 `soh_preview.retention_curve` **逐位一致**：
      · 圈号 = 顺序号（`_usable_cycles`）；
      · `dis_cap_mah` = 放电容量 ×1000 后按 `_sig` 取有效数字；
      · 保持率基准 = 第 `RETENTION_BASELINE_CYCLE` 圈；基准前的圈 >100%，
        数据没到基准圈 → 全部 `None`（**不许拿第 1 圈凑**）。
    ★ CE = 充电 ÷ 放电 ×100（沿用 `ce_pct`，与 `soh_preview` 首末圈同源）；
      DCIR 取该圈放电工步的 `dcir`（没有就是 `None`）。
    ★ **不读 detail.csv**，也不给 `retention_curve` 增字段。
    """
    usable, dropped = _usable_cycles(steps, finished)
    if not usable:
        return {"available": False,
                "cycles": [],
                "total": 0,
                "dropped_last_cycle": dropped,
                "baseline_cycle": RETENTION_BASELINE_CYCLE,
                "reason": "工步层数据中找不到有效的放电容量（cap），可能工步类型定义与预期不同"}

    base = next((c for no, c in usable if no == RETENTION_BASELINE_CYCLE), None)
    cycles: list[dict[str, Any]] = []
    for no, c in usable:
        ce = ce_pct(c["charge_cap"], c["dis_cap"])
        cycles.append({
            "cycle": no,
            "dis_cap_mah": _sig(c["dis_cap"] * CAP_TO_MAH),
            "retention_pct": (round(c["dis_cap"] / base["dis_cap"] * 100, 3)
                              if base is not None else None),
            "ce_pct": round(ce, 2) if ce is not None else None,
            "dcir_mohm": c["dcir"],
        })

    return {"available": True,
            "cycles": cycles,
            "total": len(usable),
            "dropped_last_cycle": dropped,
            "baseline_cycle": RETENTION_BASELINE_CYCLE}


def soh_preview(steps: list[dict[str, Any]], finished: bool | None = None) -> dict[str, Any]:
    """用工步层数据算 SOH 关键指标。

    口径说明：

    1. 工步层的 `cap` / `eng` 是"**该工步内的累计值**"，所以同一圈内
       各充电工步的 cap 求和 = 该圈总充电容量，放电同理。
    2. **分圈不按 `cycleid`**（多段循环时它会重复），按"充电阶段"切 —— 见 `group_cycles`。
    3. **圈号是顺序号**（1..N），和 BTSDA / 客户端显示的一致。
    4. `cap` / `eng` 原始值是 **Ah / Wh**，这里 ×1000 输出成 **mAh / mWh**
       （字段名 `_mah` / `_mwh` 才是名副其实的）。
    5. ★ **进行中的数据集要剔除末圈**（`finished=False`）：那一圈还在写、容量必然偏小。
       与报告同一口径；`finished=None` = 不知道（老数据集没标记）→ 一圈都不剔，**不猜**。

    ★ 2026-12-08（Agent v3 批 4）：可用圈与末圈剔除抽到 `_usable_cycles`，
      本函数的输出**一个字段都没变**（golden 断言见 `tests/selftest_ui_ai.py`）。
    """
    usable, dropped = _usable_cycles(steps, finished)
    if not usable:
        return {"available": False,
                "reason": "工步层数据中找不到有效的放电容量（cap），可能工步类型定义与预期不同"}

    first_no, first = usable[0]
    last_no, last = usable[-1]
    first_cap = first["dis_cap"] * CAP_TO_MAH
    last_cap = last["dis_cap"] * CAP_TO_MAH
    # ★★ 容量保持率的**分母**取哪一圈 —— 用户 2026-10-16 拍板：**第 4 圈**。
    #    它 = 化成（0.1C×3 圈）之后的首个 1C 循环，与协会《第二版》报告、以及
    #    `report_pack.BASELINE_CYCLE` 同一口径。
    #    为什么要一致：页面/工具说 83%、报告里是另一个数，用户只会问"哪个对"（实测踩过）。
    #    数据没跑到第 4 圈 → **保持率记 None**（不许拿第 1 圈凑数）。
    base = next((c for no, c in usable if no == RETENTION_BASELINE_CYCLE), None)
    base_cap = (base["dis_cap"] * CAP_TO_MAH) if base is not None else None

    def _ce(c: dict[str, Any]) -> float | None:
        # 口径见模块顶部的 CE_CHARGE_OVER_DISCHARGE（负极半电池：充电 ÷ 放电）
        v = ce_pct(c["charge_cap"], c["dis_cap"])
        return round(v, 2) if v is not None else None

    def _ee(c: dict[str, Any]) -> float | None:
        return round(c["dis_eng"] / c["charge_eng"] * 100, 2) if c["charge_eng"] and c["dis_eng"] is not None else None

    # ★ 曲线里的 `dis_cap` **始终是原始容量**（不做归一）——「第 1 圈是不是化成」的判据
    #   （`first_cycle_outlier_ratio`）吃的就是它，归一化会把那条判据弄瞎。
    #   `retention_pct` 才是"相对基准圈"的比值：基准圈自己 = 100%，它之前的圈会 >100%。
    retention_curve = [
        {"cycle": no, "dis_cap": _sig(c["dis_cap"] * CAP_TO_MAH),
         "retention_pct": (round(c["dis_cap"] / base["dis_cap"] * 100, 3)
                           if base is not None else None)}
        for no, c in usable
    ]

    return {
        "available": True,
        "cycle_count": len(usable),
        "cycle_range": [first_no, last_no],
        # 剔掉了哪一圈（进行中的末圈）—— 页面上要说出来，否则读者对不上"圈数"
        "dropped_last_cycle": dropped,
        "first_discharge_cap_mah": _sig(first_cap),
        "last_discharge_cap_mah": _sig(last_cap),
        # 基准是第几圈 / 够不够算 —— **页面上要写明**，否则读者不知道分母是谁
        "retention_baseline_cycle": RETENTION_BASELINE_CYCLE,
        "retention_note": (None if base is not None else
                           f"还没跑到第 {RETENTION_BASELINE_CYCLE} 圈（基准圈），暂不计算容量保持率"),
        "capacity_retention_pct": round(last_cap / base_cap * 100, 2) if base_cap else None,
        "coulomb_efficiency_first_pct": _ce(first),
        "coulomb_efficiency_last_pct": _ce(last),
        "energy_efficiency_first_pct": _ee(first),
        "energy_efficiency_last_pct": _ee(last),
        "dcir_first_mohm": first["dcir"],
        "dcir_last_mohm": last["dcir"],
        "dcir_growth_pct": (
            round(last["dcir"] / first["dcir"] * 100, 2)
            if first["dcir"] and last["dcir"] else None
        ),
        # 曲线截断到 CURVE_CAP 圈。note 里必须说清"截断到多少"，
        # 否则读的人会以为下面就是完整曲线（旧版就是这样误导的）。
        "retention_curve": retention_curve[:CURVE_CAP] + (
            [{"note": f"…曲线仅列前 {CURVE_CAP} 圈，实际共 {len(retention_curve)} 圈"}]
            if len(retention_curve) > CURVE_CAP else []
        ),
    }


def print_soh(soh: dict[str, Any]) -> None:
    print("\n--- SOH 数据可行性预览（来自 downloadStepLayer）---")
    if not soh.get("available"):
        print(f"  不可用：{soh.get('reason')}")
        return
    print(f"  循环数              {soh['cycle_count']}（{soh['cycle_range'][0]} → {soh['cycle_range'][1]}）")
    print(f"  首圈放电容量        {soh['first_discharge_cap_mah']} mAh")
    print(f"  末圈放电容量        {soh['last_discharge_cap_mah']} mAh")
    if soh.get("capacity_retention_pct") is None:
        print(f"  容量保持率          暂不计算（{soh.get('retention_note') or '数据不足'}）")
    else:
        print(f"  容量保持率          {soh['capacity_retention_pct']} %"
              f"（基准：第 {soh.get('retention_baseline_cycle')} 圈）")
    print(f"  库仑效率 首/末      {soh['coulomb_efficiency_first_pct']} % / {soh['coulomb_efficiency_last_pct']} %")
    print(f"  能量效率 首/末      {soh['energy_efficiency_first_pct']} % / {soh['energy_efficiency_last_pct']} %")
    print(f"  DCIR 首/末 (mΩ)     {soh['dcir_first_mohm']} / {soh['dcir_last_mohm']}"
          + (f"  增长 {soh['dcir_growth_pct']} %" if soh.get("dcir_growth_pct") else ""))
    print("  结论：SOH 报告所需指标均可从协议字段算出。")


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def run(args: argparse.Namespace) -> int:
    total = 8
    report = Report()
    transport_desc = (f"pipe {args.pipe or PIPE_CLIENT}" if args.transport == "pipe"
                      else f"tcp {args.host}:{args.port}")
    print(f"=== Neware 通讯体检 ===  传输：{transport_desc}  "
          f"开始于 {report.started:%Y-%m-%d %H:%M:%S}\n")

    client: NewareClient | None = None
    try:
        # ---- 1 连接 -----------------------------------------------------
        try:
            transport = build_transport(args)
            transport.connect()
        except NewareError as exc:
            report.add(1, total, "连接", FAIL, str(exc))
            print(f"\n体检中断：通讯层不通，后续步骤无法执行。\n{exc}")
            _write_report(report, args, transport_desc)
            return 1
        client = NewareClient(transport, args.timeout)
        report.add(1, total, "连接", PASS, f"{transport_desc} 已建立")

        # ---- 2 getdevinfo ----------------------------------------------
        channels: list[Channel] = []
        try:
            info = NewareClient.parse_devinfo(client.getdevinfo())
            channels = [Channel(c["devtype"], c["devid"], c["subdevid"], c["chlid"], c["ip"])
                        for c in info["channels"]]
            report.data["devinfo"] = info
            detail = f"服务器 {len(info['servers'])} 台，通道 {len(channels)} 个"
            verdict = PASS if channels else WARN
            report.add(2, total, "getdevinfo", verdict, detail,
                       {"servers": info["servers"], "channel_count": len(channels)})
            if not channels:
                print("  getdevinfo 未返回通道，请用 --channel 显式指定通道后重跑")
                _write_report(report, args, transport_desc)
                return 1
        except NewareError as exc:
            report.add(2, total, "getdevinfo", FAIL, str(exc))
            _write_report(report, args, transport_desc)
            return 1

        target = parse_channel(args.channel) if args.channel else channels[0]
        devname = DEVTYPE_NAMES.get(target.devtype, f"devtype{target.devtype}")
        print(f"  目标通道：{target.key}@{target.ip}（{devname}）")

        # ---- 3 getchlstatus --------------------------------------------
        try:
            statuses = NewareClient.parse_status(client.getchlstatus([target]))
            if statuses:
                s = statuses[0]
                report.add(3, total, "getchlstatus", PASS,
                           f"{s['status']} / {s['status_cn']}",
                           statuses)
            else:
                report.add(3, total, "getchlstatus", WARN, "回应中没有该通道的状态")
        except NewareError as exc:
            report.add(3, total, "getchlstatus", FAIL, str(exc))

        # ---- 4 inquire --------------------------------------------------
        try:
            rt = NewareClient.parse_inquire(client.inquire([target]))
            if rt:
                r = rt[0]
                report.add(4, total, "inquire", PASS,
                           f"{r.get('voltage')}V / {r.get('current')}A / "
                           f"workstatus={r.get('workstatus')} / barcode={r.get('barcode') or '空'}",
                           rt)
            else:
                report.add(4, total, "inquire", WARN, "未返回实时数据（通道可能空闲）")
        except NewareError as exc:
            report.add(4, total, "inquire", FAIL, str(exc))

        # ---- 5 download（DF 明细）--------------------------------------
        df_rows: list[dict[str, Any]] = []
        try:
            df_rows = client.download_all(target, testid=args.testid,
                                         max_rows=args.limit or None,
                                         progress=False)
            if df_rows:
                evidence = {
                    "row_count": len(df_rows),
                    "first": df_rows[0],
                    "last": df_rows[-1],
                }
                report.add(5, total, "download", PASS,
                           f"拉取 {len(df_rows)} 条 DF 明细", evidence)
                report.data["df_sample"] = evidence
            else:
                report.add(5, total, "download", WARN,
                           "返回 0 条：该通道/测试号可能没有数据，试试 --testid 指定历史测试")
        except NewareError as exc:
            report.add(5, total, "download", FAIL, str(exc))

        # ---- 6 downloadStepLayer（工步层 + SOH 预览）---------------------
        steps: list[dict[str, Any]] = []
        try:
            steps = NewareClient.parse_data(
                client.download_steplayer(target, testid=args.testid, dcir=1))
            if steps:
                steptypes = sorted({(r.get("steptype") or "").strip()
                                    for r in steps if r.get("steptype")})
                steptype_cn = [f"{s}({STEPTYPE_NAMES.get(s, '未定义')})" for s in steptypes]
                has_dcir = any(_as_float(r.get("dcir"), 0) for r in steps)
                detail = (f"{len(steps)} 个工步，工步类型 {len(steptypes)} 种，"
                          f"DCIR {'有值' if has_dcir else '为空'}")
                report.add(6, total, "downloadStepLayer", PASS, detail,
                           {"step_count": len(steps), "steptypes": steptype_cn,
                            "first": steps[0]})
                report.data["steptypes_seen"] = steptype_cn
                unknown = [s for s in steptypes if s and s not in STEPTYPE_NAMES]
                if unknown:
                    print(f"  注意：出现协议未定义的工步类型 {unknown}，需现场核对")
            else:
                report.add(6, total, "downloadStepLayer", WARN, "返回 0 个工步")
        except NewareError as exc:
            report.add(6, total, "downloadStepLayer", FAIL, str(exc))

        # ---- 7 inquiredf（上传完整度）-----------------------------------
        try:
            checks = NewareClient.parse_inquiredf(client.inquiredf([target], args.testid))
            if checks:
                c = checks[0]
                verdict = PASS if c["complete"] else WARN
                report.data["upload_complete"] = bool(c["complete"])
                report.add(7, total, "inquiredf", verdict,
                           f"testid={c['testid']} 已上传 {c['uploaded']} 条，"
                           f"完整={'是' if c['complete'] else '否'}",
                           checks)
            else:
                report.add(7, total, "inquiredf", WARN, "未返回结果")
        except NewareError as exc:
            report.add(7, total, "inquiredf", FAIL, str(exc))

        # ---- 8 downloadlog ---------------------------------------------
        try:
            logs = NewareClient.parse_data(client.downloadlog(target, args.testid, 0))
            report.add(8, total, "downloadlog",
                       PASS if logs else WARN,
                       f"{len(logs)} 条日志"
                       + ("" if logs else "（无日志或等级过滤掉了）")
                       + "；解读需 LogCode.csv，该文件未随协议提供",
                       logs[:20])
        except NewareError as exc:
            report.add(8, total, "downloadlog", FAIL, str(exc))

        # ---- 单位与结构校验 ---------------------------------------------
        print("\n--- 单位与结构校验 ---")
        if df_rows:
            unit = check_time_unit(df_rows)
            report.data["time_unit"] = unit
            print(f"  testtime 单位判定：{unit['unit']}  {unit['note']}")
            # seqid 是全局数据序号，cycleid 是循环号，两者都应单调不减
            for key, label in (("seqid", "seqid 单调递增"),
                               ("cycleid", "cycleid 单调不减")):
                mono = check_monotonic(df_rows, key)
                if mono is not None:
                    print(f"  {label}：{'是' if mono else '否（需核对）'}")
                    report.data.setdefault("monotonic", {})[key] = mono
            # stepid 是循环内的工步号，每个循环会归零 —— 全局看必然不单调，
            # 那是正常现象。只在循环内部检查。
            within = check_stepid_within_cycle(df_rows)
            if within is not None:
                verdict = "是" if within else "否（需核对）"
                print(f"  stepid 在循环内递增：{verdict}")
                print("    （stepid 每个循环归零，所以整体看它不是单调的，这是正常的）")
                report.data.setdefault("monotonic", {})["stepid_within_cycle"] = within
            cols = aux_columns(df_rows)
            report.data["aux_columns"] = cols
            print(f"  辅助通道列名：{cols or '无'}")
            print("  （辅助通道列名随硬件配置变化，解析时需自适应，不可硬编码）")
            cycles_seen = sorted({_as_int(r.get("cycleid")) for r in df_rows})
            print(f"  cycleid 取值范围：{cycles_seen[0]} → {cycles_seen[-1]}"
                  f"（样本内 {len(cycles_seen)} 个循环号）")
        else:
            print("  无 DF 明细样本，跳过单位校验")

        # ---- SOH 预览 ---------------------------------------------------
        soh = soh_preview(steps) if steps else {"available": False,
                                                "reason": "没有工步层数据"}
        report.data["soh_preview"] = soh
        print_soh(soh)

        # ---- 数据完整性提示 ---------------------------------------------
        # 如果测试还在跑，中位机还没把数据传完，上面所有分析都是基于部分数据。
        # 这个提示必须显眼，否则容易把"数据没传完"误判成"算法有问题"。
        upload = report.data.get("upload_complete")
        if upload is False:
            print("\n" + "!" * 62)
            print("⚠️  数据尚未上传完整（inquiredf 返回 完整=否）")
            print("    说明：这个测试**可能还在进行中**，中位机的数据还没传完。")
            print("    影响：上面所有分析都基于**部分数据**，SOH 数字仅供参考。")
            print("         循环数、容量、效率都可能因为缺尾部数据而失真。")
            print("    建议：做 SOH 口径验证时，请挑一个**已经跑完**的测试；")
            print("         要拿运行中的测试做进度监控，那是另一回事。")
            print("!" * 62)

        print(f"\n=== 体检结束：{report.summary()} ===")
        path = _write_report(report, args, transport_desc)
        print(f"完整报告：{path}")
        return 0

    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130
    except Exception:
        print("\n未预期的异常：", file=sys.stderr)
        traceback.print_exc()
        _write_report(report, args, transport_desc)
        return 2
    finally:
        if client is not None:
            client.transport.close()


def _write_report(report: Report, args: argparse.Namespace, desc: str) -> str:
    path = args.report or "probe_report.json"
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "transport": desc,
        "channel": args.channel,
        "testid": args.testid,
        "summary": report.summary(),
        "steps": report.steps,
        "data": report.data,
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)
    return path


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Neware 通讯一键体检 + SOH 数据可行性预览")
    p.add_argument("--transport", choices=["pipe", "tcp"], default="tcp",
                   help="pipe=本机命名管道（需管理员）；tcp=跨机 502 端口")
    p.add_argument("--host", help="运行 BTS Client 的电脑 IP（tcp 方式必填）")
    p.add_argument("--port", type=int, default=502)
    p.add_argument("--pipe", help=f"管道名，默认 {PIPE_CLIENT}")
    p.add_argument("--timeout", type=float, default=30.0)
    p.add_argument("--channel", help="通道 devtype-devid-subdevid-chlid；缺省用第一个发现的通道")
    p.add_argument("--testid", type=int, default=0, help="测试号，0=当前测试")
    p.add_argument("--limit", type=int, default=5000,
                   help="DF 明细最多拉多少条（0=全量）。默认 5000，避免体检时拉爆大文件")
    p.add_argument("--report", default="probe_report.json", help="报告输出路径")
    return p


if __name__ == "__main__":
    raise SystemExit(run(build_parser().parse_args()))
