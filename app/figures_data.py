from __future__ import annotations

import csv
import math
from pathlib import Path

from analysis_data import load_measurements, value as measurement_value
from probe import (CAP_TO_MAH, CHARGING_STEPTYPES, DISCHARGING_STEPTYPES,
                   _steptype, ce_pct, cycle_index_of, group_cycles)

def _optional_float(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return float(value)


def cycles_of(steps: list[dict], mass_g: float | None = None) -> list[dict]:
    """按「一圈 = 一对充放电」切分并算指标。mass_g 给了就同时算比容量。"""
    blocks = group_cycles(steps) or []
    out: list[dict] = []
    first_dis = None
    for i, blk in enumerate(blocks, 1):
        c = d = eng_c = eng_d = 0.0
        dcir = None
        for r in blk:
            st = _steptype(r)
            cap = float(measurement_value(r, "capacity_ah") or 0) * CAP_TO_MAH
            raw_energy = _optional_float(measurement_value(r, "energy_wh"))
            eng = raw_energy * CAP_TO_MAH if raw_energy is not None else None
            if st in CHARGING_STEPTYPES:
                c += cap
                eng_c = eng_c + eng if eng_c is not None and eng is not None else None
            elif st in DISCHARGING_STEPTYPES:
                d += cap
                eng_d = eng_d + eng if eng_d is not None and eng is not None else None
                v = float(measurement_value(r, "dcir_mohm") or 0)
                if v > 0:
                    dcir = v
        if first_dis is None:
            first_dis = d
        rec = dict(cycle=i, chg=c, dis=d,
                   ce=ce_pct(c, d),
                   ee=(eng_d / eng_c * 100) if eng_c and eng_d is not None else None,
                   retention=(d / first_dis * 100) if first_dis else None,
                   dcir_mohm=dcir,
                   # 平均电压图的原料（mWh ÷ mAh = V）；加了新键，旧消费方不受影响
                   chg_eng=eng_c, dis_eng=eng_d)
        if mass_g:
            rec["dis_sp"] = d / mass_g
            rec["chg_sp"] = c / mass_g
        out.append(rec)
    return out



def load_steps(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_detail(path: Path) -> list[dict]:
    """明细层加载。**行数大（几万）**——只给绘图/计算用，别整份塞给 AI 或打印。"""
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_analysis_steps(path: Path, **kwargs) -> list[dict]:
    """供页面、指标与报告使用的标准工步表。"""
    return load_measurements(path, "steps", **kwargs)


def load_analysis_detail(path: Path, **kwargs) -> list[dict]:
    """供图表与报告使用的标准逐点表。"""
    return load_measurements(path, "points", **kwargs)

def cycle_rates(steps: list[dict],
                nominal_mah: float | None = None) -> list[dict]:
    """每圈的倍率：该圈**放电工步**平均电流的绝对值。

    nominal_mah 给了 → 换算成 C 倍率（mA ÷ 标称容量数值），label 形如 "0.5"；
    不给 → label 直接用电流，形如 "1.2 mA"。
    ★ label 按 2 位小数取整后再分组：每圈电流有微小波动（实测 1.00008 /
    0.999936 / 1.000004 这种），按精确值分组会把一个倍率段打碎成十几个标签。
    返回与 cycles_of 的圈号一一对应：[{cycle, ma, rate, label}, …]。
    """
    out: list[dict] = []
    for i, blk in enumerate(group_cycles(steps) or [], 1):
        currs = []
        for r in blk:
            st = _steptype(r)
            raw = measurement_value(r, "start_current_a")
            if st in DISCHARGING_STEPTYPES and raw not in (None, ""):
                try:
                    currs.append(abs(float(raw)))
                except ValueError:
                    pass
        ma = (sum(currs) / len(currs) * 1000.0) if currs else 0.0
        if nominal_mah:
            rate = round(ma / nominal_mah, 2)
            out.append({"cycle": i, "ma": ma, "rate": rate, "label": f"{rate:g}"})
        else:
            out.append({"cycle": i, "ma": ma, "rate": ma, "label": f"{round(ma, 2):g} mA"})
    return out

def _detail_cycle_rows(detail_rows: list[dict], cycle: int,
                       exact: bool = False) -> list[dict]:
    """取「第 cycle 圈」的明细行。cycle 用**人话口径**（第 1 圈起）。

    圈号**按工步序列重算**（`probe.cycle_index_of`），不直接用明细的 `cycleid`：
    实测一个 `cycleid` 里可能塞了两对充放（stepid 2/4 与 7/9），照 `cycleid` 取
    会把两圈并成一条曲线（`report_pack` 里"某圈容量突然翻倍"就是这个）。

    重算不可用时退回"明细 `cycleid` = cycle - 1"（单段循环的方案下两者一致，
    明细层 cycleid 比工步层小 1）。
    若该圈没有任何行，回退到明细里出现的最小圈号（保证首圈永远画得出来）。

    exact=True 时**不回退**：多圈叠加的图必须"没有就是没有"，
    否则请求的第 50 圈会拿第 1 圈的数据顶上 —— 图上多出一条看不出错的假曲线。
    """
    idx = cycle_index_of(detail_rows)
    if idx is not None:
        available = sorted(set(idx))
        if not available:
            return []
        target = cycle
        if target not in available:
            if exact:
                return []
            target = available[0]
        return [r for r, i in zip(detail_rows, idx) if i == target]

    # ---- 退路：重算切不出合格块（某块切错了）→ 老老实实按 cycleid 分组 ----
    def cid_of(r):
        try:
            return int(measurement_value(r, "source_cycle"))
        except (TypeError, ValueError):
            return None
    ids = sorted({cid_of(r) for r in detail_rows if cid_of(r) is not None})
    target = cycle - 1
    if target not in ids:
        if exact or not ids:
            return []
        target = ids[0]
    return [r for r in detail_rows if cid_of(r) == target]


def vq_curves(detail_rows: list[dict],
              cycle: int = 1, exact: bool = False) -> dict[str, list[tuple[float, float]]] | None:
    """指定圈的充/放电 **电压-容量** 曲线（参考图三的数据）。

    明细层的 cap 是**工步内累计值**（每工步从 0 起），所以 V-Q 直接可用：
    充电工步的 (cap, volt) 就是充电曲线，放电工步的就是放电曲线。
    返回 {"charge": [(q_mah, v)…], "discharge": […], "ice": 首效%|None}，
    q 单位 mAh；找不到该圈返回 None。
    """
    rows = _detail_cycle_rows(detail_rows, cycle, exact=exact)
    if not rows:
        return None

    def rows_of(sts: set[str]) -> list[tuple[float, float]]:
        pts = []
        for r in rows:
            if _steptype(r) in sts:
                try:
                    q = float(measurement_value(r, "capacity_ah") or 0) * CAP_TO_MAH
                    v = float(measurement_value(r, "voltage_v") or 0)
                except ValueError:
                    continue
                pts.append((q, v))
        pts.sort(key=lambda p: p[0])
        return pts

    charge = rows_of(CHARGING_STEPTYPES)
    discharge = rows_of(DISCHARGING_STEPTYPES)
    q_chg = max((q for q, _ in charge), default=0.0)
    q_dis = max((q for q, _ in discharge), default=0.0)
    ice = ce_pct(q_chg, q_dis)     # 首圈效率同口径（负极半电池：充/放）
    return {"charge": charge, "discharge": discharge, "ice": ice}

def dqdv_curve(points: list[tuple[float, float]],
               bin_v: float = 0.005, smooth: int = 3) -> list[tuple[float, float]]:
    """从时间有序的 (Q_mAh, V) 序列算 **dQ/dV – V** 曲线（参考图五的数据）。

    方法：按电压分箱（默认 5 mV 一箱），箱内累计 ΣdQ 和 ΣdV，
    dQ/dV = ΣdQ ÷ ΣdV —— **ΣdV 带符号**：充电时电压往上走、dQ/dV 为正；
    放电时电压往下走（Q 还在增），dQ/dV 为负 —— 参考图里充放峰一正一负就是这么来的。
    最后对相邻箱做滑动平均（smooth 个箱）。为什么这么算：直接差分全是毛刺，
    先平滑再差分又会把峰抹平 —— 分箱对噪声最不敏感，峰位也保得住。

    （第一版这里除的是正的箱宽，放电分支算出正斜率 —— 是测试抓出来的。）
    """
    if len(points) < 2:
        return []
    bins: dict[int, list] = {}
    last_q = points[0][0]
    last_v = points[0][1]
    for q, v in points[1:]:
        dv = v - last_v
        if abs(dv) < 1e-9:
            last_q, last_v = q, v
            continue
        b = int(math.floor(min(last_v, v) / bin_v))
        acc = bins.setdefault(b, [0.0, 0.0])
        acc[0] += (q - last_q)
        acc[1] += dv
        last_q, last_v = q, v
    if not bins:
        return []
    ks = sorted(bins)
    raw = []
    for k in ks:
        dq, dv = bins[k]
        mid = k * bin_v + bin_v / 2
        raw.append((mid, dq / dv if abs(dv) > 1e-12 else 0.0))
    if smooth <= 1:
        return raw
    out: list[tuple[float, float]] = []
    half = smooth // 2
    for i in range(len(raw)):
        lo, hi = max(0, i - half), min(len(raw), i + half + 1)
        out.append((raw[i][0], sum(v for _, v in raw[lo:hi]) / (hi - lo)))
    return out

def dqdv_per_cycle(detail_rows: list[dict],
                   cycles: list[int]) -> dict[int, dict[str, list[tuple[float, float]]]]:
    """多圈的 dQ/dV：{圈号: {"chg": [(V, dQ/dV)…], "dis": [...]}}。

    **exact 取圈**（不让缺的圈回退到第 1 圈）+ 只留充放都算得出来的圈 ——
    图上少一条曲线看得见，多一条假曲线看不见（后者才要命）。
    """
    out: dict[int, dict[str, list[tuple[float, float]]]] = {}
    for cyc in cycles:
        cur = vq_curves(detail_rows, cycle=cyc, exact=True)
        if not cur:
            continue
        chg = dqdv_curve(cur["charge"]) if cur["charge"] else []
        dis = dqdv_curve(cur["discharge"]) if cur["discharge"] else []
        if chg or dis:
            out[cyc] = {"chg": chg, "dis": dis}
    return out


def pick_dqdv_cycles(requested: list[int], available: list[int],
                     max_n: int = 6) -> tuple[list[int], list[int]]:
    """要画哪些圈 → (画出来的圈, 缺的圈)。

    规则：先取"请求 ∩ 已有"。若不足 2 圈（测试刚开始，请求的第 10/50/100…
    都还没到），就**退回到已有的圈**（≤ 请求里的最大圈号，最多 max_n 个），
    并把缺的圈原样报给调用方去写进图注 —— 少了要看得出来，不能补不能编。
    """
    have = [c for c in requested if c in set(available)]
    if len(have) >= 2:
        return have, [c for c in requested if c not in set(have)]
    cap = max(requested) if requested else (max(available) if available else 0)
    drawn = [c for c in available if c <= cap][:max_n]
    return drawn, [c for c in requested if c not in set(drawn)]


def curve_peaks(pts: list[tuple[float, float]], want: int,
                 rel: float = 0.25, max_n: int = 2) -> list[tuple[float, float]]:
    """在一支曲线上找**显著峰**：want=+1 找正峰、-1 找负峰 → [(V, q), …]（按 V 升序）。

    规则：局部极值 + 幅度 ≥ rel × 该支最大幅值（滤掉噪声小鼓包），最多取前 max_n 个。
    为什么要它：用户 2026-10-13 要求"把各个峰的电压标在图上" —— 峰位是 dQ/dV 图的
    核心读数，标出来读者才不用自己估。
    """
    cand: list[tuple[float, float]] = []
    for i in range(1, len(pts) - 1):
        v, q = pts[i]
        q0, q1 = pts[i - 1][1], pts[i + 1][1]
        if want > 0 and q > q0 and q >= q1 and q > 0:
            cand.append((v, q))
        elif want < 0 and q < q0 and q <= q1 and q < 0:
            cand.append((v, q))
    if not cand:
        return []
    pk = max(abs(q) for _, q in cand)
    cand = [c for c in cand if abs(c[1]) >= rel * pk]
    cand.sort(key=lambda c: -abs(c[1]))
    return sorted(cand[:max_n])

def cycles_of_detail(detail_rows: list[dict],
                     mass_g: float | None = None) -> list[dict]:
    """从**明细层**算逐圈指标 —— 输出键位与 cycles_of 完全一致。

    为什么需要：live 区只有明细层，而**跑着的测试工步层容量不回填（实测全 0）**，
    所以进行中数据的逐圈指标只能从明细层算。

    与 cycles_of 的算法差异只有一处，但很关键：明细层的 cap 是**工步内累计值**，
    工步容量 = 该工步**末条** cap（时间序最后一条）—— 对明细行求和会把同一份
    容量重复计几十遍。energy 同理。

    ★ 圈号**按工步序列重算**（`probe.cycle_index_of`），**不按明细 cycleid 累加**：
    实测一个 cycleid 里可能塞了两对充放（stepid 2/4 与 7/9），按 cycleid 累加
    会把两圈的容量并成一份 —— 某圈容量凭空翻倍（实测在衰减拟合上给出 +12523
    这种荒唐速率；`report_pack` 里那条"有跳变就不给速率"的规避就是为它写的）。
    重算不可用时退回"人话圈号 = 明细 cycleid + 1"（单段循环方案下两者一致）。

    明细层没有内阻列 → dcir 恒为 None；另带每圈平均放电电流 "ma"（**mA**）。
    """
    idx = cycle_index_of(detail_rows)

    step_end: dict[tuple, dict] = {}
    curr_by_cycle: dict[int, list[float]] = {}
    for n, r in enumerate(detail_rows):
        st = _steptype(r)
        if idx is not None:
            cyc = idx[n]
        else:
            try:
                cyc = int(measurement_value(r, "source_cycle")) + 1     # 退路：人话圈号 = cycleid + 1
            except (TypeError, ValueError):
                continue
        try:
            cap = float(measurement_value(r, "capacity_ah") or 0)
            energy = _optional_float(measurement_value(r, "energy_wh"))
            eng = energy
        except (ValueError, TypeError) as exc:
            raise ValueError("非法容量或能量，不能作为零参与分析") from exc
        # 文件本就按时间序排列，直接覆盖 = 留下末条。
        # 键用**重算后的圈号**而不是 cycleid：两个物理圈共用一个 cycleid 时，
        # 按 cycleid 做键会让后一圈的末条盖掉前一圈的（那一圈容量就少算了）。
        step_end[(cyc, measurement_value(r, "step"))] = {"cyc": cyc, "st": st,
                                            "cap": cap, "eng": eng}
        if st in DISCHARGING_STEPTYPES:
            try:
                curr_by_cycle.setdefault(cyc, []).append(abs(float(measurement_value(r, "current_a") or 0)))
            except ValueError:
                pass

    per_cycle: dict[int, dict] = {}
    for e in step_end.values():
        cyc = e["cyc"]
        chg = e["st"] in CHARGING_STEPTYPES
        dis = e["st"] in DISCHARGING_STEPTYPES
        if not chg and not dis:
            continue                    # rest 等工步不参与容量累计
        pc = per_cycle.setdefault(cyc, {"chg": 0.0, "dis": 0.0,
                                        "chg_eng": 0.0, "dis_eng": 0.0})
        if chg:
            pc["chg"] += e["cap"]
            pc["chg_eng"] = pc["chg_eng"] + e["eng"] if pc["chg_eng"] is not None and e["eng"] is not None else None
        if dis:
            pc["dis"] += e["cap"]
            pc["dis_eng"] = pc["dis_eng"] + e["eng"] if pc["dis_eng"] is not None and e["eng"] is not None else None

    out: list[dict] = []
    first_dis = None
    for cyc in sorted(per_cycle):
        pc = per_cycle[cyc]
        c = pc["chg"] * CAP_TO_MAH
        d = pc["dis"] * CAP_TO_MAH
        if first_dis is None:
            first_dis = d
        ma = (sum(curr_by_cycle.get(cyc, [])) / len(curr_by_cycle[cyc]) * 1000.0
              if curr_by_cycle.get(cyc) else 0.0)
        rec = dict(cycle=cyc, chg=c, dis=d,
                   ce=ce_pct(c, d),
                   ee=(pc["dis_eng"] / pc["chg_eng"] * 100) if pc["chg_eng"] and pc["dis_eng"] is not None else None,
                   retention=(d / first_dis * 100) if first_dis else None,
                   dcir_mohm=None,
                   chg_eng=pc["chg_eng"] * CAP_TO_MAH if pc["chg_eng"] is not None else None,
                   dis_eng=pc["dis_eng"] * CAP_TO_MAH if pc["dis_eng"] is not None else None,
                   ma=ma)
        if mass_g:
            rec["dis_sp"] = d / mass_g
            rec["chg_sp"] = c / mass_g
        out.append(rec)
    return out



def rates_from_cs(cs: list[dict],
                  nominal_mah: float | None = None) -> list[dict]:
    """从含 "ma"（每圈平均放电电流，mA）的逐圈数据构造倍率标签（chart_rate 用）。

    分组口径与 cycle_rates 相同：label 按 2 位小数取整，防止电流微波动把段打碎。
    """
    out: list[dict] = []
    for c in cs:
        ma = c.get("ma") or 0.0
        if nominal_mah:
            rate = round(ma / nominal_mah, 2)
            out.append({"cycle": c["cycle"], "ma": ma, "rate": rate,
                        "label": f"{rate:g}"})
        else:
            out.append({"cycle": c["cycle"], "ma": ma,
                        "label": f"{round(ma, 2):g} mA"})
    return out
