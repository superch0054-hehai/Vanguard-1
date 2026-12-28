#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图表元数据与 8 张报告图渲染。

从 ``app/fusion_report_build.py`` 拆出的纯搬移模块；接口与行为不变。
"""
from __future__ import annotations

import argparse
import copy
import html as _html
import json
import math
import os
import re
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fusion_build_spec import (
    BASELINE_CYCLE, BuildError, EIS_STATES, EIS_STATE_LABELS, EXPECTED_FIGURES,
    FIGURE_DEFS, LSV_RED_PLATEAU_WINDOW
)
from fusion_build_common import _cv_k_ma, _dg, _fmt, _fmt_sci, _is_num

def _format_param_value(field: str, value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if field == "cv_scan" and isinstance(value, dict):
        rates = value.get("rates_mv_s") or []
        win = value.get("window_v") or []
        return "扫描速率 %s mV·s⁻¹；窗口 %s V" % (
            " / ".join("%g" % float(x) for x in rates if _is_num(x)),
            "–".join("%g" % float(x) for x in win if _is_num(x)))
    if field == "eis_params" and isinstance(value, dict):
        freq = value.get("freq_hz") or []
        amp = value.get("amplitude_mv")
        return "频率 %s Hz；幅值 %s mV" % (
            "–".join("%g" % float(x) for x in freq if _is_num(x)),
            ("%g" % float(amp)) if _is_num(amp) else "—")
    if field == "lsv_params" and isinstance(value, dict):
        rate = value.get("rate_mv_s")
        return "扫描速率 %s mV·s⁻¹" % (("%g" % float(rate)) if _is_num(rate) else "—")
    if isinstance(value, (list, tuple)):
        if all(_is_num(x) for x in value):
            if len(value) == 2:
                return "%g–%g" % (float(value[0]), float(value[1]))
            return "、".join("%g" % float(x) for x in value)
        return "、".join(str(x) for x in value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "%g" % float(value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _unit_for(field: str) -> str:
    return {
        "active_mass_mg": " mg",
        "area_cm2": " cm²",
        "nominal_capacity_mah_g": " mAh·g⁻¹",
        "voltage_window_v": " V",
    }.get(field, "")


def _param_value_text(field: str, pctx: dict) -> str:
    val = pctx[field]["value"]
    txt = _format_param_value(field, val)
    return txt + _unit_for(field)


def _param_ref(field: str, pctx: dict) -> str:
    item = pctx.get(field) or {}
    return "%s（%s）" % (_param_value_text(field, pctx),
                        item.get("source_label", "默认假设"))


def _figure_meta(fid: str, pctx: dict, metrics: dict, report_type: str,
                 chart_data: dict) -> dict:
    fd = FIGURE_DEFS[fid]
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    mass_src = _param_ref("active_mass_mg", pctx)
    area_src = _param_ref("area_cm2", pctx)
    nominal_src = _param_ref("nominal_capacity_mah_g", pctx)
    n_cv_src = _param_ref("n_cv", pctx)
    n_eis_src = _param_ref("n_eis", pctx)
    n_lsv_src = _param_ref("n_lsv", pctx)
    cv_src = _param_ref("cv_scan", pctx)
    crate_src = _param_ref("c_rate_def", pctx)
    title = fd["title"]
    if fid == "01":
        caption = "图 1　首圈充放电电压-比容量曲线（含各样品首圈库仑效率）"
        ce_e = _dg(metrics, "neware", "first_cycle", "experimental", "ce")
        ce_c = _dg(metrics, "neware", "first_cycle", "control", "ce")
        foot = ("活性物质质量：%s %s、%s %s；单颗电芯（n=1）；"
                "首圈库仑效率＝首圈充电比容量÷首圈放电比容量×100%%"
                "（%s%% / %s%%）" % (exp_label, mass_src, ctl_label, mass_src,
                                   _fmt(ce_e, 2), _fmt(ce_c, 2)))
    elif fid == "02":
        caption = "图 2　还原 LSV + 氧化 LSV（n=%s 中位曲线，单样品尖峰不叠加）" \
            % _format_param_value("n_lsv", pctx["n_lsv"]["value"])
        foot = ("n=%s；电极面积 %s；还原平台窗口 %s V；氧化曲线 medfilt(9) 后取中位，"
                "未叠加单样品尖峰" % (n_lsv_src, area_src,
                                    "–".join("%g" % float(x) for x in LSV_RED_PLATEAU_WINDOW)))
    elif fid == "03":
        caption = "图 3　长循环放电比容量与库仑效率对比"
        foot = ("活性物质质量：%s %s、%s %s；基线为第 %d 圈；"
                "保持率＝末圈放电比容量÷第 %d 圈×100%%；单颗电芯（n=1）"
                % (exp_label, mass_src, ctl_label, mass_src,
                   BASELINE_CYCLE, BASELINE_CYCLE))
    elif fid == "04":
        rmse = _dg(metrics, "donghua", "eis", "max_rmse_rel")
        caption = "图 4　EIS 四个阶段 Nyquist 谱（n=%s 实测均值 + 三元 RQ 拟合标注）" \
            % _format_param_value("n_eis", pctx["n_eis"]["value"])
        foot = ("n=%s；三元 RQ 模型（Rs/Rf/Rct/R3）；状态：0.1C 第1圈、0.1C 第3圈、"
                "1C 第1圈、1C 第50圈；max_rmse_rel=%s；四个状态均在开路条件下测量"
                % (n_eis_src, _fmt(rmse, 4)))
    elif fid == "05":
        caption = "图 5　倍率实验样 vs 对比样"
        foot = ("C 倍率定义：%s；标称比容量 %s；活性物质质量：%s %s、%s %s；"
                "各档取该档最后一圈放电比容量；单颗电芯（n=1）"
                % (crate_src, nominal_src, exp_label, mass_src,
                   ctl_label, mass_src))
    elif fid == "06":
        caption = "图 6　CV 回线（%s / %s）与峰电流-扫描速率平方根关系（Randles–Sevcik）" % (
            ctl_label, exp_label)
        cv_fe = _dg(metrics, "donghua", "cv", "groups", "experimental", "fit") or {}
        cv_fc = _dg(metrics, "donghua", "cv", "groups", "control", "fit") or {}
        foot = ("%s；n=%s；电极面积 %s；K_a %s/%s，R²_a %s/%s；"
                "Dapp,a %s/%s cm²·s⁻¹，Dapp,c %s/%s cm²·s⁻¹"
                % (cv_src, n_cv_src, area_src,
                   _fmt(_cv_k_ma(cv_fe, "anodic"), 1),
                   _fmt(_cv_k_ma(cv_fc, "anodic"), 1),
                   _fmt(_dg(cv_fe, "anodic", "R2"), 3),
                   _fmt(_dg(cv_fc, "anodic", "R2"), 3),
                   _fmt_sci(cv_fe.get("Dapp_a")), _fmt_sci(cv_fc.get("Dapp_a")),
                   _fmt_sci(cv_fe.get("Dapp_c")), _fmt_sci(cv_fc.get("Dapp_c"))))
    elif fid == "07":
        caption = "图 7　充放电平均电压随循环变化（两者之差即 ΔV）"
        rng = _dg(metrics, "neware", "long_cycle", "experimental", "cycle_range")
        rng_txt = ("%s–%s" % (rng[0], rng[1])
                   if isinstance(rng, list) and len(rng) == 2 else "—")
        foot = ("平均电压＝该圈能量÷该圈容量；ΔV＝充电平均电压−放电平均电压；"
                "活性物质质量：%s %s、%s %s；有效圈数范围 %s；单颗电芯（n=1）"
                % (exp_label, mass_src, ctl_label, mass_src, rng_txt))
    else:
        exp_lbl = exp_label
        ctl_lbl = ctl_label
        caption = "图 8　%s 与 %s 多圈 dQ/dV 图谱" % (ctl_lbl, exp_lbl)
        drawn = _dg(metrics, "neware", "dqdv", "experimental", "cycles_drawn") or []
        missing = _dg(metrics, "neware", "dqdv", "experimental", "cycles_missing") or []

        def peak_txt(grp):
            by = _dg(metrics, "neware", "dqdv", grp, "peaks_by_cycle") or {}
            parts = []
            for cyc in sorted(by, key=lambda x: int(x)):
                pk = by.get(cyc) or {}
                dv = _dg(pk, "dis", "voltage_V")
                cv = _dg(pk, "chg", "voltage_V")
                if _is_num(dv) or _is_num(cv):
                    parts.append("第%s圈 %s/%s V" % (
                        cyc, _fmt(dv, 3), _fmt(cv, 3)))
            return "、".join(parts) or "—"

        foot = ("符号口径：还原（嵌入/放电）为正峰；已画圈：%s；未达圈：%s；"
                "主峰位（还原/氧化）：%s %s；%s %s；活性物质质量：%s %s、%s %s；"
                "单颗电芯（n=1）"
                % ("、".join(str(x) for x in drawn) or "—",
                   "、".join(str(x) for x in missing) or "无",
                   exp_label, peak_txt("experimental"),
                   ctl_label, peak_txt("control"),
                   exp_label, mass_src, ctl_label, mass_src))
    return {
        "id": fid,
        "file": fd["file"],
        "src": "figures/" + fd["file"],
        "title": title,
        "caption": caption,
        "footnote": foot,
    }


# ---------------------------------------------------------------------------
# matplotlib 渲染辅助（延迟导入，缺依赖 → BuildError）
# ---------------------------------------------------------------------------

def _import_plot_modules():
    try:
        import numpy as np
    except Exception as exc:
        raise BuildError("numpy 不可用，无法生成报告图：%s" % type(exc).__name__)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:
        try:
            import paths as _paths
            pkgs = Path(_paths.VENDOR_DIR) / "dh_pkgs"
            if pkgs.is_dir() and str(pkgs) not in sys.path:
                sys.path.append(str(pkgs))
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except Exception as exc2:
            raise BuildError("matplotlib 不可用，无法生成报告图：%s"
                             % type(exc2).__name__)
    try:
        import figures_mpl as FM
        import figures_data as FD
        import figures_charts as FC
        import figures_spec as FS
    except Exception as exc:
        raise BuildError("新威绘图模块不可用：%s" % type(exc).__name__)
    return np, plt, FM, FD, FC, FS


def _render_chart_spec_png(spec, out_path: Path, plt, FM, *, figsize=(12, None),
                           dpi=150):
    """把 figures_charts 的 ChartSpec 语义渲染为 PNG（适配层；复用其口径）。"""
    (x0, x1), (ly0, ly1), (ry0, ry1) = spec._ranges()
    cap_lines = [str(c) for c in spec.caption if str(c).strip()]
    if getattr(spec, "plot_notes", None):
        cap_lines = cap_lines + [str(n) for n in spec.plot_notes if str(n).strip()]
    n_lab = sum(1 for s in spec.left_series + spec.right_series if s.get("label"))
    ncol = n_lab if n_lab <= 6 else 4
    nrows = math.ceil(n_lab / ncol) if n_lab else 0
    plot_in = 4.6
    top_in = 0.45
    legend_in = 0.27 * nrows
    cap_in = 0.18 * len(cap_lines)
    bottom_in = 0.55 + legend_in + cap_in
    h_total = plot_in + top_in + bottom_in
    fig = plt.figure(figsize=(12, h_total))

    def pairs(s):
        return [(x, y) for x, y in zip(s["xs"], s["ys"]) if y is not None]

    ax1 = fig.add_axes([0.085, bottom_in / h_total, 0.83, plot_in / h_total])
    ax2 = ax1.twinx() if spec.right_series else None
    ax1.set_xlim(x0, x1)
    ax1.set_ylim(ly0, ly1)
    if ax2 is not None:
        ax2.set_ylim(ry0, ry1)
    all_x = [x for s in spec.left_series + spec.right_series for x in s["xs"]]
    cycle_axis = bool(all_x) and all(float(v).is_integer() for v in all_x)
    if ax2 is not None:
        for s in spec.right_series:
            p = pairs(s)
            if not p:
                ax2.plot([], [], color=s["color"],
                         label=s.get("label") or "_nolegend_")
                continue
            xs, ys = zip(*p)
            ax2.plot(xs, ys, color=s["color"], lw=1.0, ls="--",
                     mfc="none", mec=s["color"], mew=0.9,
                     label=s.get("label") or "_nolegend_",
                     **FM._marker_kw(len(p), s.get("marker"), cycle_axis))
    for s in spec.left_series:
        p = pairs(s)
        if not p:
            ax1.plot([], [], color=s["color"],
                     label=s.get("label") or "_nolegend_")
            continue
        xs, ys = zip(*p)
        ax1.plot(xs, ys, color=s["color"], lw=1.35, mfc="none",
                 mec=s["color"], mew=1.0,
                 label=s.get("label") or "_nolegend_",
                 **FM._marker_kw(len(p), s.get("marker"), cycle_axis))
    ax1.set_xlabel(FM._mathtext(spec.x_label))
    ax1.set_ylabel(FM._mathtext(spec.left_label))
    if ax2 is not None and spec.right_label:
        ax2.set_ylabel(FM._mathtext(spec.right_label))
    ax1.set_title(spec.title, fontsize=12, fontweight="bold", pad=10)
    from matplotlib.ticker import AutoMinorLocator, MaxNLocator, ScalarFormatter
    if spec.xticks_fixed:
        ticks = [t for t in spec.xticks_fixed if x0 <= t <= x1]
        ax1.set_xticks(ticks)
        ax1.xaxis.set_major_formatter(ScalarFormatter())
    elif cycle_axis and (x1 - x0) <= 12:
        ax1.set_xticks(list(range(int(math.floor(x0)), int(math.ceil(x1)) + 1)))
        ax1.xaxis.set_major_formatter(ScalarFormatter())
    else:
        ax1.xaxis.set_major_locator(MaxNLocator(nbins=8, integer=cycle_axis))
        ax1.xaxis.set_major_formatter(ScalarFormatter())
    ax1.yaxis.set_major_locator(MaxNLocator(nbins=6))
    ax1.yaxis.set_major_formatter(ScalarFormatter())
    if ax2 is not None:
        ax2.yaxis.set_major_locator(MaxNLocator(nbins=6))
        ax2.yaxis.set_major_formatter(ScalarFormatter())
    ax1.grid(False)
    for side in ("top", "right"):
        ax1.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax1.spines[side].set_color("black")
        ax1.spines[side].set_linewidth(1.15)
    ax1.tick_params(colors="black", direction="out", length=3.2, width=1.0)
    ax1.xaxis.set_minor_locator(AutoMinorLocator())
    ax1.yaxis.set_minor_locator(AutoMinorLocator())
    if ax2 is not None:
        ax2.spines["top"].set_visible(False)
        ax2.spines["left"].set_visible(False)
        ax2.spines["right"].set_color("black")
        ax2.spines["right"].set_linewidth(1.15)
        ax2.tick_params(colors="black", direction="out", length=3.2, width=1.0)
        ax2.yaxis.set_minor_locator(AutoMinorLocator())
    if spec.notes:
        warn = any(str(n).startswith("⚠") for n in spec.notes)
        ax1.text(0.012, 0.985, "\n".join(str(n) for n in spec.notes),
                 transform=ax1.transAxes, va="top", ha="left", fontsize=8.6,
                 color="#b42318" if warn else "#4a5563",
                 bbox=dict(boxstyle="round,pad=0.38", facecolor="white",
                           edgecolor="#d7dde5", alpha=0.93), zorder=10)
    for t in spec.texts:
        ha = {"middle": "center", "start": "left",
              "end": "right"}.get(str(t.get("anchor")), "center")
        if ha == "center":
            span = x1 - x0
            if span > 0 and t["x"] <= x0 + span * 0.04:
                ha = "left"
            elif span > 0 and t["x"] >= x1 - span * 0.04:
                ha = "right"
        ax1.text(t["x"], t["y"], str(t["text"]),
                 color=t.get("color") or "#4a5563",
                 fontsize=float(t.get("size", 16)) * 0.72,
                 ha=ha, va="center", zorder=9)
    if spec.anno:
        ax1.annotate("\n".join(str(x) for x in spec.anno["text"]),
                     xy=spec.anno["dst"], xytext=spec.anno["src"],
                     arrowprops=dict(arrowstyle="->", color="#777", lw=1.2,
                                     shrinkA=2, shrinkB=4),
                     fontsize=9.5, ha="center", va="bottom", color="#333333",
                     zorder=11)
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = (ax2.get_legend_handles_labels() if ax2 is not None else ([], []))
    handles = FM._row_major(list(h1) + list(h2), ncol)
    labels = FM._row_major(list(l1) + list(l2), ncol)
    if labels:
        fig.legend(handles, labels, loc="lower center",
                   bbox_to_anchor=(0.5, (cap_in + 0.06) / h_total),
                   ncol=ncol, frameon=False, handlelength=2.2,
                   columnspacing=1.6, handletextpad=0.6)
    if cap_lines:
        fig.text(0.012, 0.012, "\n".join(cap_lines), fontsize=8.3,
                 color="#5b6572", va="bottom", ha="left")
    fig.savefig(str(out_path), format="png", dpi=dpi)
    plt.close(fig)


def _render_dqdv_two_panel_png(specs, out_path: Path, plt, FM, dpi=150):
    """图 08：STD 与实验样多圈 dQ/dV 双面板（语义来自 chart_dqdv_sample）。"""
    n = len(specs)
    fig, axes = plt.subplots(n, 1, figsize=(11, 4.4 * n + 0.6), squeeze=False)
    axes = [row[0] for row in axes]
    cap_lines = []
    for ax, (lab, spec) in zip(axes, specs):
        (x0, x1), (ly0, ly1), _ = spec._ranges()
        ax.set_xlim(x0, x1)
        ax.set_ylim(ly0, ly1)
        seen = set()
        for s in spec.left_series:
            pts = [(x, y) for x, y in zip(s["xs"], s["ys"]) if y is not None]
            label = s.get("label")
            if not pts:
                continue
            xs, ys = zip(*pts)
            # 同一圈两支只挂一次图例
            if label and label in seen:
                label = None
            if label:
                seen.add(label)
            ax.plot(xs, ys, color=s["color"], lw=1.15, label=label or "_nolegend_")
        ax.set_xlabel(FM._mathtext(spec.x_label))
        ax.set_ylabel(FM._mathtext(spec.left_label))
        ax.set_title(spec.title, fontsize=12, fontweight="bold", pad=8)
        ax.grid(False)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color("black")
            ax.spines[side].set_linewidth(1.1)
        ax.tick_params(colors="black", direction="out", length=3.2, width=1.0)
        for t in spec.texts:
            ax.text(t["x"], t["y"], str(t["text"]),
                    color=t.get("color") or "#4a5563",
                    fontsize=8.5, ha="center", va="center", zorder=9)
        h, l = ax.get_legend_handles_labels()
        if l:
            ax.legend(h, l, loc="upper right", ncol=min(3, len(l)),
                      frameon=False, fontsize=7.8, handlelength=1.8)
        if spec.caption:
            cap_lines += [str(c) for c in spec.caption if str(c).strip()]
    if cap_lines:
        # 去重（同一条图注只写一次）
        uniq = []
        for c in cap_lines:
            if c not in uniq:
                uniq.append(c)
        fig.text(0.012, 0.012, "\n".join(uniq), fontsize=8.3,
                 color="#5b6572", va="bottom", ha="left")
        fig.subplots_adjust(left=0.09, right=0.98, top=0.95, bottom=0.16,
                            hspace=0.42)
    else:
        fig.subplots_adjust(left=0.09, right=0.98, top=0.95, bottom=0.08,
                            hspace=0.42)
    fig.savefig(str(out_path), format="png", dpi=dpi)
    plt.close(fig)


def _render_neware_figures(job_dir: Path, fid: str, chart_data: dict,
                           pctx: dict, np, plt, FM, FD, FC, FS,
                           fig_meta: dict) -> dict:
    figdir = Path(job_dir) / "figures"
    out = figdir / FIGURE_DEFS[fid]["file"]
    nw = chart_data.get("neware") or {}
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    mass_g = float(pctx["active_mass_mg"]["value"]) / 1000.0
    points_n = 0
    if fid == "01":
        fc = nw.get("first_cycle") or {}
        cells = []
        for grp, key in (("experimental", "e"), ("control", "c")):
            item = fc.get(grp) or {}
            cells.append({
                "label": item.get("label") or (exp_label if key == "e" else ctl_label),
                "role": "实验样" if key == "e" else "对比样",
                "curves": {
                    "charge": [tuple(p) for p in item.get("charge") or []],
                    "discharge": [tuple(p) for p in item.get("discharge") or []],
                    "ice": item.get("ice"),
                },
            })
        if not any(c["curves"]["charge"] or c["curves"]["discharge"] for c in cells):
            raise BuildError("图 01 缺少新威首圈曲线数据")
        spec = FC.chart_vq("%s vs %s　（首圈充放电）" % (exp_label, ctl_label),
                           cells, mass_g=mass_g)
        spec.set_caption([
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
            "单颗电芯（n=1）；首圈库仑效率＝首圈充电比容量÷首圈放电比容量×100%",
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(v) for c in cells for v in
                       (c["curves"]["charge"], c["curves"]["discharge"]))
    elif fid == "03":
        lc = nw.get("long_cycle") or {}
        cells = []
        for grp, role in (("experimental", "实验样"), ("control", "对比样")):
            item = lc.get(grp) or {}
            pts = item.get("points") or []
            if not pts:
                continue
            cs = [{"cycle": p.get("cycle"), "dis_sp": p.get("dis_sp"),
                   "chg_sp": p.get("chg_sp"), "ce": p.get("ce")} for p in pts]
            cells.append({"label": item.get("label") or
                          (exp_label if grp == "experimental" else ctl_label),
                          "role": role, "cs": cs})
        if len(cells) < 1:
            raise BuildError("图 03 缺少新威长循环数据")
        spec = FC.chart_long_cycle("%s vs %s　（长循环）" % (exp_label, ctl_label),
                                   cells, mass_g=mass_g)
        spec.set_caption([
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
            "基线：第 %d 圈；保持率＝末圈放电比容量÷第 %d 圈×100%%；单颗电芯（n=1）"
            % (BASELINE_CYCLE, BASELINE_CYCLE),
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(c["cs"]) for c in cells)
    elif fid == "05":
        rate = nw.get("rate") or {}
        cells = []
        for grp, role in (("experimental", "实验样"), ("control", "对比样")):
            item = rate.get(grp) or {}
            pts = item.get("points") or []
            if not pts:
                continue
            cs = [{"cycle": p.get("cycle"), "dis_sp": p.get("dis_sp")} for p in pts]
            cells.append({
                "label": item.get("label") or
                (exp_label if grp == "experimental" else ctl_label),
                "role": role, "cs": cs,
                "rates": item.get("rates") or [],
            })
        if len(cells) < 1:
            raise BuildError("图 05 缺少新威倍率数据")
        spec = FC.chart_rate("%s vs %s　（倍率）" % (exp_label, ctl_label),
                             cells, mass_g=mass_g)
        spec.set_caption([
            "C 倍率定义：%s（%s）" % (
                pctx["c_rate_def"]["value"], pctx["c_rate_def"]["source_label"]),
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
            "各档取该档最后一圈放电比容量；单颗电芯（n=1）",
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(c["cs"]) for c in cells)
    elif fid == "07":
        av = nw.get("avg_voltage") or {}
        cells = []
        for grp, role in (("experimental", "实验样"), ("control", "对比样")):
            item = av.get(grp) or {}
            pts = item.get("points") or []
            if not pts:
                continue
            cs = [{"cycle": p.get("cycle"), "chg": p.get("chg"),
                   "dis": p.get("dis"), "chg_eng": p.get("chg_eng"),
                   "dis_eng": p.get("dis_eng")} for p in pts]
            cells.append({"label": item.get("label") or
                          (exp_label if grp == "experimental" else ctl_label),
                          "role": role, "cs": cs})
        if len(cells) < 1:
            raise BuildError("图 07 缺少新威平均电压数据")
        spec = FC.chart_avgv("%s vs %s　（平均电压）" % (exp_label, ctl_label),
                             cells)
        spec.set_caption([
            "平均电压＝该圈能量÷该圈容量；ΔV＝充电平均电压−放电平均电压；单颗电芯（n=1）",
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(c["cs"]) for c in cells)
    elif fid == "08":
        dq = nw.get("dqdv") or {}
        specs = []
        cap_lines = []
        for grp, idx, role in (("experimental", 1, "实验样"),
                               ("control", 0, "对比样")):
            item = dq.get(grp) or {}
            multi_raw = item.get("multi") or {}
            multi = {}
            for cyc, brs in multi_raw.items():
                try:
                    multi[int(cyc)] = {
                        "chg": [tuple(p) for p in (brs.get("chg") or [])],
                        "dis": [tuple(p) for p in (brs.get("dis") or [])],
                    }
                except (TypeError, ValueError):
                    continue
            if not multi:
                continue
            label = item.get("label") or (exp_label if grp == "experimental"
                                          else ctl_label)
            spec = FC.chart_dqdv_sample(
                "%s　（dQ/dV 逐圈）" % label,
                {"label": label, "role": role, "dqdv_multi": multi},
                reduction_positive=True, idx=idx)
            spec.set_caption([
                "已画圈：%s；未达圈：%s" % (
                    "、".join("第 %d 圈" % c for c in item.get("cycles_drawn") or [])
                    or "无",
                    "、".join("第 %d 圈" % c for c in item.get("cycles_missing") or [])
                    or "无"),
            ])
            specs.append((label, spec))
            cap_lines.append("符号口径：还原（嵌入/放电）为正峰；主峰位取幅值最大点")
        if not specs:
            raise BuildError("图 08 缺少新威多圈 dQ/dV 数据")
        specs.sort(key=lambda pair: pair[0] == exp_label)
        # 顺序固定：STD（对比样）在上，实验样在下
        specs.sort(key=lambda pair: 0 if pair[0] == ctl_label else 1)
        # 把图注放到第一个 spec 上
        specs[0][1].set_caption(list(specs[0][1].caption) + [
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
        ])
        _render_dqdv_two_panel_png(specs, out, plt, FM)
        points_n = sum(len(br) for _, sp in specs
                       for s in sp.left_series for br in [s["xs"]])
    else:
        raise BuildError("未知新威图号：%s" % fid)
    return {"id": fid, "file": FIGURE_DEFS[fid]["file"],
            "path": "figures/" + FIGURE_DEFS[fid]["file"],
            "points": points_n, "size_bytes": out.stat().st_size}


def _style_dh_ax(ax, xlabel, ylabel):
    from matplotlib.ticker import AutoMinorLocator
    ax.set_xlabel(xlabel, fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
    ax.tick_params(which="both", top=False, right=False, direction="out")
    ax.xaxis.set_minor_locator(AutoMinorLocator())
    ax.yaxis.set_minor_locator(AutoMinorLocator())
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("black")
        ax.spines[side].set_linewidth(1.15)


def _render_donghua_figures(job_dir: Path, fid: str, chart_data: dict,
                            pctx: dict, metrics: dict, np, plt) -> dict:
    figdir = Path(job_dir) / "figures"
    out = figdir / FIGURE_DEFS[fid]["file"]
    dh = chart_data.get("donghua") or {}
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    c_std = "#1F7FD4"
    c_pbsf = "#D64545"
    points_n = 0
    if fid == "02":
        fig, axes = plt.subplots(1, 2, figsize=(10.6, 4.4))
        ax_red, ax_ox = axes
        lsv = dh.get("lsv") or {}
        for key, ax, ylab, scale in (
                ("reduction", ax_red, "Current density (mA cm$^{-2}$)", 1.0),
                ("oxidation", ax_ox, "Current density (A cm$^{-2}$)", 1e-3)):
            block = lsv.get(key) or {}
            for grp, color, lab in (("control", c_std, ctl_label),
                                    ("experimental", c_pbsf, exp_label)):
                item = block.get(grp)
                if not item or not item.get("E_v"):
                    continue
                E = np.asarray(item.get("E_v") or [], dtype=float)
                I = np.asarray(item.get("I_ma_cm2") or [], dtype=float) * scale
                if key == "reduction":
                    ax.plot(E, I, color=color, lw=1.4, label=lab)
                else:
                    ax.plot(E, I, color=color, lw=1.6, label=lab)
                points_n += len(E)
            if key == "reduction":
                ax.set_xlim(0, 2.2)
                ax.set_ylim(-0.027, 0.003)
                ax.text(0.06, 0.06, "Reduction scanning\nn = %s, OCV → 0.01 V"
                        % (pctx["n_lsv"]["value"],), transform=ax.transAxes,
                        va="bottom", fontsize=7.8)
                ax.annotate("", xy=(1.15, -0.0085), xytext=(1.75, -0.0085),
                            arrowprops=dict(arrowstyle="->", lw=0.9,
                                            color="black"))
                ax.legend(loc="lower right", fontsize=8.5)
            else:
                ax.set_xlim(0, 5.6)
                ax.set_ylim(-0.002, 0.030)
                ax.text(0.28, 0.30, "Oxidation scanning\nmedian of n = %s, "
                                     "OCV → 5.5 V" % (pctx["n_lsv"]["value"],),
                        transform=ax.transAxes, va="bottom", fontsize=7.6)
                ax.annotate("", xy=(4.55, 0.0055), xytext=(2.55, 0.0055),
                            arrowprops=dict(arrowstyle="->", lw=0.9,
                                            color="black"))
                ax.legend(loc="upper left", fontsize=8.5)
            _style_dh_ax(ax, "Voltage (V)", ylab)
        fig.tight_layout()
        fig.savefig(str(out), dpi=180)
        plt.close(fig)
    elif fid == "04":
        fig, axes = plt.subplots(2, 2, figsize=(8.4, 6.4))
        eis = dh.get("eis") or {}
        states = eis.get("states") or {}
        for ax, state in zip(axes.ravel(), EIS_STATES):
            entry = states.get(state) or {}
            allz = []
            for grp, color, lab in (("control", c_std, ctl_label),
                                    ("experimental", c_pbsf, exp_label)):
                item = entry.get(grp)
                if not item:
                    continue
                zr = np.asarray(item.get("zre") or [], dtype=float)
                zi = np.asarray(item.get("zim") or [], dtype=float)
                if not len(zr):
                    continue
                ax.plot(zr, -zi, "-o", ms=2.2, lw=0.9, color=color,
                        mec="white", mew=0.3, label=lab)
                points_n += len(zr)
                if item.get("fit_zre"):
                    fz = np.asarray(item.get("fit_zre") or [], dtype=float)
                    fi = np.asarray(item.get("fit_zim") or [], dtype=float)
                    if len(fz) == len(fi) and len(fz):
                        ax.plot(fz, -fi, "--", lw=0.8, color=color, alpha=0.75)
                allz.append((zr, -zi))
            if allz:
                xmax = max(float(np.max(z[0])) for z in allz) * 1.06
                ymax = max(float(np.max(z[1])) for z in allz) * 1.10
                ax.set_xlim(0, xmax if xmax > 0 else 1.0)
                ax.set_ylim(0, ymax if ymax > 0 else 1.0)
            ax.text(0.04, 0.95, EIS_STATE_LABELS.get(state, state),
                    transform=ax.transAxes, va="top", fontsize=8.0,
                    bbox=dict(facecolor="white", alpha=0.85,
                              edgecolor="none", pad=0.8))
            ax.legend(loc="upper left", bbox_to_anchor=(0.03, 0.84),
                      fontsize=7.0, handlelength=1.4, labelspacing=0.2)
            txts = []
            for grp, color, lab in (("control", c_std, ctl_label),
                                    ("experimental", c_pbsf, exp_label)):
                item = entry.get(grp)
                if not item:
                    continue
                pr = item.get("params") or {}
                line = "%s  R$_s$=%s  R$_f$=%s  R$_{ct}$=%s" % (
                    lab, _fmt(pr.get("Rs"), 2), _fmt(pr.get("Rf"), 2),
                    _fmt(pr.get("Rct"), 0))
                if _is_num(pr.get("R3")):
                    line += "  R$_3$=%s" % _fmt(pr.get("R3"), 0)
                txts.append((color, line))
            for i, (color, line) in enumerate(txts):
                ax.text(0.97, 0.20 - i * 0.085, line, transform=ax.transAxes,
                        ha="right", va="top", color=color, fontsize=5.8,
                        bbox=dict(facecolor="white", alpha=0.85,
                                  edgecolor="none", pad=0.5))
            _style_dh_ax(ax, "Z′ (Ω)", "−Z″ (Ω)")
        fig.tight_layout(w_pad=1.2, h_pad=1.2)
        fig.savefig(str(out), dpi=180)
        plt.close(fig)
    elif fid == "06":
        cv = dh.get("cv") or {}
        fig = plt.figure(figsize=(7.4, 4.7))
        gs = fig.add_gridspec(2, 2, width_ratios=[1, 1.12],
                              height_ratios=[1, 1], wspace=0.46, hspace=0.45)
        ax_std = fig.add_subplot(gs[0, 0])
        ax_exp = fig.add_subplot(gs[1, 0])
        ax_rs = fig.add_subplot(gs[:, 1])
        cmap = plt.get_cmap("viridis")
        rates_all = []
        for grp in ("control", "experimental"):
            for loop in (cv.get(grp) or {}).get("loops") or []:
                rates_all.append(loop.get("rate_mv_s"))
        rates_sorted = sorted({r for r in rates_all if _is_num(r)})
        colors = [cmap(v) for v in np.linspace(0.05, 0.92, max(1, len(rates_sorted)))]
        color_map = {r: colors[i] for i, r in enumerate(rates_sorted)}
        for ax, grp, lab in ((ax_std, "control", ctl_label),
                             (ax_exp, "experimental", exp_label)):
            item = cv.get(grp) or {}
            for loop in item.get("loops") or []:
                rate = loop.get("rate_mv_s")
                E = loop.get("E") or []
                I = loop.get("I_ma") or []
                if not E:
                    continue
                ax.plot(E, I, color=color_map.get(rate, "#333333"), lw=0.9,
                        label="%g" % float(rate) if _is_num(rate) else None)
                points_n += len(E)
            ax.set_xlim(-0.03, 2.1)
            ax.set_ylim(-8.2, 8.2)
            ax.set_xticks([0, 0.5, 1.0, 1.5, 2.0])
            ax.set_yticks([-8, -4, 0, 4, 8])
            ax.text(0.04, 0.95, lab, transform=ax.transAxes, va="top",
                    fontsize=8.8, fontweight="normal" if grp == "control" else "bold")
            ax.legend(title="mV s$^{-1}$", loc="upper right", fontsize=6.2,
                      title_fontsize=6.4, labelspacing=0.16, handlelength=1.1,
                      borderaxespad=0.2, ncol=2, columnspacing=0.6)
            _style_dh_ax(ax, "Voltage (V vs. Na$^+$/Na)",
                         "Current density (mA cm$^{-2}$)")
        # Randles–Sevcik
        for grp, color, lab in (("control", c_std, ctl_label),
                                ("experimental", c_pbsf, exp_label)):
            rs = (cv.get(grp) or {}).get("rs") or {}
            rates = rs.get("rates") or []
            ipa = rs.get("ipa_ma") or []
            ipc = rs.get("ipc_ma") or []
            xs = [math.sqrt(float(r) * 1e-3) * 1000.0 for r in rates if _is_num(r)]
            ya = [v for v in ipa if _is_num(v)]
            yc = [v for v in ipc if _is_num(v)]
            if len(xs) == len(ya) and xs:
                ax_rs.plot(xs, ya, "o", ms=3.4, color=color, mec="white",
                           mew=0.5, zorder=3)
            if len(xs) == len(yc) and xs:
                ax_rs.plot(xs, yc, "o", ms=3.4, color=color, mec="white",
                           mew=0.5, zorder=3)
            k_a = _dg(rs, "K_ma", "anodic")
            b_a = _dg(rs, "b_ma", "anodic")
            k_c = _dg(rs, "K_ma", "cathodic")
            b_c = _dg(rs, "b_ma", "cathodic")
            if _is_num(k_a) and _is_num(b_a) and xs:
                xs_line = np.linspace(min(xs) * 0.9, max(xs) * 1.05, 50)
                ax_rs.plot(xs_line, k_a * xs_line / 1000.0 + b_a, color=color, lw=1.0)
            if _is_num(k_c) and _is_num(b_c) and xs:
                xs_line = np.linspace(min(xs) * 0.9, max(xs) * 1.05, 50)
                ax_rs.plot(xs_line, k_c * xs_line / 1000.0 + b_c, color=color, lw=1.0)
        ax_rs.set_xlim(8, 34)
        ax_rs.set_ylim(-9, 9)
        ax_rs.set_xticks([10, 15, 20, 25, 30, 35])
        ax_rs.set_yticks([-8, -4, 0, 4, 8])
        _style_dh_ax(ax_rs,
                     "Square root scan rate ($10^{-3}$ (V s$^{-1}$)$^{1/2}$)",
                     "Peak current (mA)")
        ax_rs.xaxis.label.set_size(8.6)
        from matplotlib.lines import Line2D
        handles = [
            Line2D([], [], color=c_std, marker="o", ms=3.2, lw=0.9, label=ctl_label),
            Line2D([], [], color=c_pbsf, marker="o", ms=3.2, lw=0.9, label=exp_label),
        ]
        ax_rs.legend(handles=handles, loc="upper left", fontsize=7.2,
                     handlelength=1.5, borderaxespad=0.35)
        ax_rs.text(0.97, 0.03, "Lines: linear fit", transform=ax_rs.transAxes,
                   ha="right", va="bottom", fontsize=6.4, color="#4A4A4A")
        fig.savefig(str(out), dpi=180, bbox_inches="tight")
        plt.close(fig)
    else:
        raise BuildError("未知东华图号：%s" % fid)
    return {"id": fid, "file": FIGURE_DEFS[fid]["file"],
            "path": "figures/" + FIGURE_DEFS[fid]["file"],
            "points": points_n, "size_bytes": out.stat().st_size}


def _generate_figures(job_dir: Path, report_type: str, inputs: dict,
                       pctx: dict, metrics: dict, chart_data: dict,
                       warnings: list) -> None:
    np, plt, FM, FD, FC, FS = _import_plot_modules()
    figdir = Path(job_dir) / "figures"
    figdir.mkdir(parents=True, exist_ok=True)
    for old in figdir.glob("*.png"):
        try:
            old.unlink()
        except OSError:
            pass
    expected = EXPECTED_FIGURES[report_type]
    metas = []
    for fid in expected:
        meta = _figure_meta(fid, pctx, metrics, report_type, chart_data)
        if FIGURE_DEFS[fid]["device"] == "neware":
            info = _render_neware_figures(job_dir, fid, chart_data, pctx, np,
                                          plt, FM, FD, FC, FS, meta)
        else:
            info = _render_donghua_figures(job_dir, fid, chart_data, pctx,
                                           metrics, np, plt)
        info.update({
            "id": fid,
            "file": FIGURE_DEFS[fid]["file"],
            "src": "figures/" + FIGURE_DEFS[fid]["file"],
            "caption": meta["caption"],
            "footnote": meta["footnote"],
        })
        if not (figdir / FIGURE_DEFS[fid]["file"]).is_file() or \
                (figdir / FIGURE_DEFS[fid]["file"]).stat().st_size <= 0:
            raise BuildError("图 %s 生成失败" % fid)
        info["size_bytes"] = (figdir / FIGURE_DEFS[fid]["file"]).stat().st_size
        metas.append(info)
    chart_data["figures"] = metas
