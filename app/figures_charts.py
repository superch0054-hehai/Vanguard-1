from __future__ import annotations

import math

from figures_data import curve_peaks
import figures_spec as _spec
from figures_spec import C_AXIS, cmp_color, cycle_color

def chart_long_cycle(title: str, cells: list[dict],
                     mass_g: float | None = None) -> _spec.ChartSpec:
    """参考图一（长循环）**对比版**：多个样品的充/放容量（左轴）＋库仑效率（右轴）。

    cells: [{"label": 样品名, "cs": cycles_of / cycles_of_detail 的输出}, …]
    每样品一个颜色（第一蓝、第二红）；充电与放电用不同 marker 区分。

    mass_g 给了 → 左轴用**放电比容量 (mAh g⁻¹)**（参考图就是这个口径，不同载量的
    电池也才能比）；没给 → 退回绝对容量 (mAh)，轴标题如实标注。
    """
    use_sp = mass_g is not None
    kc, kd = ("chg_sp", "dis_sp") if use_sp else ("chg", "dis")
    ylab = "放电比容量 (mAh g⁻¹)" if use_sp else "容量 (mAh)"
    fig = _spec.ChartSpec(title, ylab, "库仑效率 (%)")
    # ★ 画图时只剔除“异常显示点”，原始 CSV/报告数值都不动：
    #   按每颗电芯正常容量的中位数做自适应上限，避免把整根纵轴拉爆；
    #   真机 10-2 的充电容量曾到 28,542 mAh/g、CE 到 10,691%（过充/工步异常）。
    def _median(vals: list[float]) -> float | None:
        vals = sorted(v for v in vals if v is not None and math.isfinite(v))
        return vals[len(vals) // 2] if vals else None
    cap_hard = 450.0 if use_sp else 10.0
    for i, cell in enumerate(cells):
        color = cmp_color(cell.get("label", ""), i, cell.get("role"))
        lab = cell["label"]
        xs = [c["cycle"] for c in cell["cs"]]
        raw_caps = [c.get(kd) for c in cell["cs"]] + [c.get(kc) for c in cell["cs"]]
        base = _median([v for v in raw_caps if v is not None and v > 0])
        cap_hi = min(cap_hard, base * 1.25) if base else cap_hard
        cap_ok = lambda v: v is not None and 0 < v < cap_hi

        raw_ce = [c.get("ce") for c in cell["cs"]]
        ce_base = _median([v for v in raw_ce if v is not None and v > 0])
        ce_hi = min(110.0, ce_base * 1.08) if ce_base else 110.0
        ce_ok = lambda v: v is not None and 0 < v <= ce_hi

        bad_cap = [c["cycle"] for c in cell["cs"]
                   if any(v is not None and not cap_ok(v)
                          for v in (c.get(kd), c.get(kc)))]
        bad_ce = [c["cycle"] for c in cell["cs"]
                  if c.get("ce") is not None and not ce_ok(c.get("ce"))]
        if bad_cap or bad_ce:
            parts = []
            if bad_cap:
                parts.append(f"容量异常 {len(bad_cap)} 圈")
            if bad_ce:
                parts.append(f"效率异常 {len(bad_ce)} 圈")
            fig.plot_notes.append(f"{lab} 异常点未画（数据保留）：" + "、".join(parts))

        fig.add_left(xs, [c.get(kd) if cap_ok(c.get(kd)) else None
                          for c in cell["cs"]], f"{lab} 放电",
                     color=color, marker="circle")
        fig.add_left(xs, [c.get(kc) if cap_ok(c.get(kc)) else None
                          for c in cell["cs"]], f"{lab} 充电",
                     color=color, marker="square")
        fig.add_right(xs, [c.get("ce") if ce_ok(c.get("ce")) else None
                           for c in cell["cs"]], f"{lab} 效率",
                      color=color, marker="circle")
    return fig

def chart_rate(title: str, cells: list[dict],
               mass_g: float | None = None) -> _spec.ChartSpec:
    """参考图二（倍率）**对比版**：各样品的阶梯容量曲线叠加。

    cells: [{"label", "cs", "rates"}] —— rates 是该样品的倍率标签列表
    （工步层用 cycle_rates，明细层用 rates_from_cs）。
    ★ 倍率段标签只画**第一个样品**的：两样品的倍率 schedule 相同，标两遍会重叠。

    mass_g 给了 → 左轴用**放电比容量 (mAh g⁻¹)**；没给 → 绝对容量 (mAh)。
    （倍率标签不受影响：C 倍率是按标称容量算的，与这里画什么无关。）
    """
    kd = "dis_sp" if mass_g is not None else "dis"
    ylab = "放电比容量 (mAh g⁻¹)" if mass_g is not None else "放电容量 (mAh)"
    fig = _spec.ChartSpec(title, ylab, "", x_label="循环号")
    span_ys: list[float] = []
    for i, cell in enumerate(cells):
        color = cmp_color(cell.get("label", ""), i, cell.get("role"))
        ys = [c.get(kd) for c in cell["cs"]]
        span_ys += [v for v in ys if v is not None]
        fig.add_left([c["cycle"] for c in cell["cs"]], ys,
                     cell["label"], color=color)
        if i == 0:
            rate_by = {r["cycle"]: r for r in cell.get("rates", [])}
            segs: list[dict] = []
            for c in cell["cs"]:
                lab = (rate_by.get(c["cycle"]) or {}).get("label")
                if lab is None:
                    continue
                if segs and segs[-1]["label"] == lab:
                    segs[-1]["cycles"].append(c["cycle"])
                    segs[-1]["ys"].append(c.get(kd))
                else:
                    segs.append({"label": lab, "cycles": [c["cycle"]],
                                 "ys": [c.get(kd)]})
            for seg in segs:
                if len(seg["cycles"]) < 2:
                    continue    # 单圈的标签没地方站（太挤），至少两个点才标
                mid = (seg["cycles"][0] + seg["cycles"][-1]) / 2
                top = max(v for v in seg["ys"] if v is not None)
                span = max(span_ys) - (min(span_ys) if span_ys else 0)
                fig.add_text(mid, top + span * 0.05, seg["label"],
                             color=C_AXIS, size=17)
    return fig

def chart_vq(title: str, cells: list[dict],
             mass_g: float | None = None) -> _spec.ChartSpec:
    """参考图三（首效）**对比版**：各样品首圈充/放电 电压-比容量曲线，图例各标 ICE。

    cells: [{"label", "curves"}] —— curves 是 vq_curves() 的返回
    （charge/discharge 的 (Q_mAh, V) 点列 + ice）。

    ★ 2026-10-12 用户指出：横坐标要给**比容量**不是绝对容量（图题写的就是"比容量"）。
    mass_g 给了 → x = Q/mass（mAh·g⁻¹）；没给才退回绝对容量 (mAh)，轴标题如实标注。
    """
    use_sp = mass_g is not None
    k = 1.0 / mass_g if use_sp else 1.0
    fig = _spec.ChartSpec(title, "电压 (V)", "",
                     x_label="比容量 (mAh·g⁻¹)" if use_sp else "容量 (mAh)")
    for i, cell in enumerate(cells):
        color = cmp_color(cell.get("label", ""), i, cell.get("role"))
        cur = cell.get("curves") or {}
        ice = cur.get("ice")
        ice_txt = f"（ICE {ice:.2f}%）" if ice else ""
        fig.add_left([q * k for q, _ in cur.get("charge", [])],
                     [v for _, v in cur.get("charge", [])],
                     f"{cell['label']} 充电{ice_txt}", color=color)
        fig.add_left([q * k for q, _ in cur.get("discharge", [])],
                     [v for _, v in cur.get("discharge", [])],
                     f"{cell['label']} 放电", color=color)
    return fig


def chart_avgv(title: str, cells: list[dict]) -> _spec.ChartSpec:
    """参考图四（平均电压）**对比版**：各样品的充/放电平均电压 vs 圈号。

    平均电压 = 该圈能量 ÷ 该圈容量（mWh ÷ mAh = V）。
    cs 来自 cycles_of / cycles_of_detail。
    """
    fig = _spec.ChartSpec(title, "平均电压 (V)", "", x_label="循环号")
    for i, cell in enumerate(cells):
        color = cmp_color(cell.get("label", ""), i, cell.get("role"))
        lab = cell["label"]
        fig.add_left([c["cycle"] for c in cell["cs"]],
                     [(c["chg_eng"] / c["chg"]) if c.get("chg") and c.get("chg_eng") is not None else None
                      for c in cell["cs"]],
                     f"{lab} 充电", color=color)
        fig.add_left([c["cycle"] for c in cell["cs"]],
                     [(c["dis_eng"] / c["dis"]) if c.get("dis") and c.get("dis_eng") is not None else None
                      for c in cell["cs"]],
                     f"{lab} 放电", color=color)
    return fig


def chart_dqdv(title: str, cells: list[dict],
               y_label: str = "dQ/dV (mAh V⁻¹)") -> _spec.ChartSpec:
    """参考图五（dQ/dV）**对比版**：每样品一条代表圈的 dQ/dV 曲线，按样品配色。

    cells: [{"label", "curves": {圈号: dqdv_curve() 的返回}}] ——
    每样品取**圈号最小**的那条（调用方把想对比的圈放进 curves 即可）。
    """
    fig = _spec.ChartSpec(title, y_label, "", x_label="电压 (V)")
    for i, cell in enumerate(cells):
        color = cmp_color(cell.get("label", ""), i, cell.get("role"))
        cycs = sorted(cell.get("curves", {}))
        if not cycs:
            continue
        pts = cell["curves"][cycs[0]]
        # pts 是 (电压, dQ/dV) —— X=电压、Y=dQ/dV。（更早的版本画反了，
        # 图上"电压"跑到 Y 轴去 —— 是人眼比对参考图时抓出来的。）
        fig.add_left([v for v, _ in pts], [q for _, q in pts],
                     f"{cell['label']} 第{cycs[0]}圈", color=color)
    return fig


def chart_dqdv_branch(title: str, cells: list[dict], branch: str = "dis") -> _spec.ChartSpec:
    """dQ/dV **单分支**对比图 —— 报告的图 4（放电分支）与图 5（充电分支）分开出。

    cells: [{"label", "dqdv": {"chg": dqdv_curve(充电点), "dis": dqdv_curve(放电点)}}]
    branch="dis" 画放电分支（离子嵌入，参考图里为负峰方向），"chg" 画充电分支。

    为什么要拆：渲染模板的 FIGURE:4 与 FIGURE:5 是两个独立图位，
    报告正文（S34A）也要求"分放电分支与充电分支分别写主峰位置"。
    """
    br_name = "放电分支" if branch == "dis" else "充电分支"
    fig = _spec.ChartSpec(title, "dQ/dV (mAh V⁻¹)", "", x_label="电压 (V)")
    for i, cell in enumerate(cells):
        color = cmp_color(cell.get("label", ""), i, cell.get("role"))
        dq = cell.get("dqdv", {}).get(branch, [])
        if not dq:
            continue
        cycs = sorted(cell.get("curves", {}))
        cyc_txt = f" 第{cycs[0]}圈" if cycs else ""
        fig.add_left([v for v, _ in dq], [q for _, q in dq],
                     f"{cell['label']}{cyc_txt}", color=color)
    return fig

def chart_dqdv_sample(title: str, cell: dict,
                      y_label: str = "dQ/dV (mAh V⁻¹)",
                      reduction_positive: bool = True, idx: int = 0) -> _spec.ChartSpec:
    """**一个样品一张**的 dQ/dV 图：同圈的氧化(充电)与还原(放电)画在同一幅里，
    不同圈用一族色（`PALETTE_DQDV` 由浅到深）区分 —— 就是参考图五的样子。

    cell: {"label", "dqdv_multi": dqdv_per_cycle() 的返回}

    reduction_positive=True 把**还原（嵌入/放电）画成正峰**。为什么默认翻符号：
    提示词体系 S34A 明确写"正峰为还原即离子嵌入、负峰为氧化即离子脱出"，
    而 dqdv_curve 按 ΣdV 符号算出来充电为正 —— 不翻的话正文和图会互相打脸。
    """
    fig = _spec.ChartSpec(title, y_label, "", x_label="电压 (V)")
    dm = cell.get("dqdv_multi") or {}
    # 两个分支乘同一个符号：原本"充电为正、放电为负"，乘 -1 就变成
    # "放电(还原/嵌入)为正、充电(氧化/脱出)为负"。
    sign = -1.0 if reduction_positive else 1.0
    _cycs = sorted(dm)
    for i, cyc in enumerate(_cycs):
        # ★ 2026-10-12：按**角色**取渐变色阶（实验样红系 / 对比样蓝系），圈号越大越深
        color = cycle_color(cell.get("label", ""), i, len(_cycs), idx, cell.get("role"))
        brs = dm[cyc]
        # 图例只挂一份/圈（同一圈的两个分支同色，一上一下分居轴两侧）
        for key, lab in (("chg", f"第 {cyc} 圈"), ("dis", None)):
            pts = brs.get(key) or []
            if not pts:
                continue
            _xs = [v for v, _ in pts]
            _ys = [sign * q for _, q in pts]
            fig.add_left(_xs, _ys, lab, color=color)
            # ★ 2026-10-13：把该圈两支上的主峰电压标在图上（圈次越大抬得越多，免得叠字）
            # ★ 2026-10-13 用户要求"把各峰的电压标出来"。**只在第 1 圈上标**：
            #   实测各圈峰位几乎重合（0.10~0.14 V），每圈都标会糊成一团（第一版就是这样）。
            #   其余各圈的峰电压由 report_build 写进**图注** —— 一个不落，且不叠字。
            #   口径与表 8 的"dQ/dV 主峰位置（第 1 圈）"一致。
            if i == 0:
                _off = 0.14
                for _v, _q in (curve_peaks(list(zip(_xs, _ys)), +1)
                               + curve_peaks(list(zip(_xs, _ys)), -1)):
                    fig.add_text(_v, _q + (_off * abs(_q) if _q > 0 else -_off * abs(_q)),
                                 f"{_v:.2f} V", color=color, size=15)
    return fig
