# -*- coding: utf-8 -*-
"""按参考图风格绘制 CV / Randles-Sevcik / EIS / LSV 图。"""
import os
import sys
import json
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import AutoMinorLocator

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dh_extract as X
import dh_cv
import analyze as A

ROOT = X.ROOT
FIG = os.path.join(ROOT, "assets")
PRE = None
ROLE_REL = {}


def configure(fig_dir=None):
    global FIG
    if fig_dir:
        FIG = os.path.abspath(fig_dir)
    os.makedirs(FIG, exist_ok=True)
    return FIG

C_STD = "#1F7FD4"      # 蓝
C_PBSF = "#D64545"     # 红
GREY = "#4A4A4A"

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 9.5,
    "axes.linewidth": 1.15,
    "axes.edgecolor": "black",
    "xtick.direction": "out",
    "ytick.direction": "out",
    "xtick.major.width": 1.0,
    "ytick.major.width": 1.0,
    "xtick.minor.width": 0.7,
    "ytick.minor.width": 0.7,
    "legend.frameon": False,
    "savefig.bbox": "tight",
})


def _noop(_event):
    pass


def snap(fig, key, step, label, emit):
    """保存一张真实的中间帧，供运行台逐帧播放。"""
    emit = emit or _noop
    d = os.path.join(FIG, "frames")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{key}_{step}.png")
    fig.savefig(path, dpi=80)
    emit({"type": "figure_frame", "fig": key, "step": step, "label": label,
          "url": f"assets/frames/{key}_{step}.png"})


def style(ax, xlabel, ylabel, minor=True):
    ax.set_xlabel(xlabel, fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
    ax.tick_params(which="both", top=False, right=False)
    if minor:
        ax.xaxis.set_minor_locator(AutoMinorLocator())
        ax.yaxis.set_minor_locator(AutoMinorLocator())


def sciform(ax, exp=-3):
    ax.ticklabel_format(axis="y", style="sci", scilimits=(exp, exp), useMathText=True)
    ax.yaxis.get_offset_text().set_fontsize(9)


def set_precomputed(data=None, role_rel=None):
    """命中盒子预计算时，图直接读预计算曲线；否则回退原始 .dat。"""
    global PRE, ROLE_REL
    PRE = data
    ROLE_REL = role_rel or {}


def _pre_parsed(role_key):
    if not PRE:
        return None
    rel = ROLE_REL.get(role_key)
    if not rel:
        return None
    d = PRE.get(rel) or {}
    return d.get("parsed") or {}


def _cv_cycles(name):
    if PRE:
        elec = "1%PBSF" if name == "PBSF" else "STD"
        parsed = _pre_parsed("cv:" + elec)
        if parsed:
            out = {}
            for c in parsed.get("cycles") or []:
                out[float(c["rate"])] = [{
                    "up": np.asarray(c.get("up") or [], dtype=float),
                    "down": np.asarray(c.get("down") or [], dtype=float),
                }]
            if out:
                return out
    return dh_cv.group_cycles(dh_cv.cv_cycles(A.CV_FILES[name]))


def _eis_spectrum(elec, rate, cyc, rep):
    if PRE:
        parsed = _pre_parsed(f"eis:{elec}:{rate}:{cyc}:{rep}")
        if parsed:
            return (np.asarray(parsed.get("freq") or [], dtype=float),
                    np.asarray(parsed.get("zre") or [], dtype=float),
                    np.asarray(parsed.get("zim") or [], dtype=float))
    p = A._eis_path(elec, rate, cyc, rep)
    return X.dat_eis(p) if p else None


# ------------------------------------------------------------------ CV
def fig_cv(emit=None):
    emit = emit or _noop
    files = A.CV_FILES
    rates = [0.1, 0.2, 0.4, 0.6, 0.8, 1.0]
    cmap = plt.get_cmap("viridis")
    colors = [cmap(v) for v in np.linspace(0.05, 0.92, len(rates))]

    fig = plt.figure(figsize=(6.6, 4.55))
    gs = fig.add_gridspec(2, 2, width_ratios=[1, 1.12], height_ratios=[1, 1],
                          wspace=0.42, hspace=0.42)

    ax_a = fig.add_subplot(gs[0, 0])
    ax_b = fig.add_subplot(gs[1, 0])
    ax_c = fig.add_subplot(gs[:, 1])
    snap(fig, "cv", 1, "画布与坐标轴", emit)

    for ax, name in [(ax_a, "STD"), (ax_b, "PBSF")]:
        g = _cv_cycles(name)
        for rate, col in zip(rates, colors):
            c = g[rate][-1]
            # 阳极支 + 阴极支（反向），拼成闭合回线；电流单位 mA
            # 正确闭合顺序：阴极支 2→0.01 V，再接阳极支 0.01→2 V
            E = np.concatenate([c["down"][:, 1], c["up"][:, 1]]) / 1000.0
            I = np.concatenate([c["down"][:, 2], c["up"][:, 2]])
            ax.plot(E, I, color=col, lw=0.9, label=f"{rate:g}")
        ax.set_xlim(-0.03, 2.1)
        ax.set_ylim(-8.2, 8.2)
        ax.set_xticks([0, 0.5, 1.0, 1.5, 2.0])
        ax.set_yticks([-8, -4, 0, 4, 8])
        style(ax, "Voltage (V vs. Na$^+$/Na)", "Current density (mA cm$^{-2}$)")
        ax.text(0.04, 0.95, "STD" if name == "STD" else "1% PBSF",
                transform=ax.transAxes, va="top", fontsize=8.8,
                fontweight="normal" if name == "STD" else "bold")
        ax.legend(title="mV s$^{-1}$", loc="upper right", fontsize=6.4,
                  title_fontsize=6.6, labelspacing=0.18, handlelength=1.2,
                  borderaxespad=0.25, ncol=2, columnspacing=0.7)

    snap(fig, "cv", 2, "绘制 CV 回线", emit)

    # Randles-Sevcik
    import metrics_data as MD
    d = MD.load()
    v = np.array(rates) * 1e-3
    x = np.sqrt(v) * 1000  # 10^-3 (V/s)^0.5
    for name, col in [("STD", C_STD), ("PBSF", C_PBSF)]:
        rows = d["cv"][name]
        ipa = np.array([r["ipa"] for r in rows])
        ipc = np.array([r["ipc"] for r in rows])
        fa = d["cv_fit"][name]["anodic"]
        fc = d["cv_fit"][name]["cathodic"]
        ax_c.plot(x, ipa, "o", ms=3.4, color=col, mec="white", mew=0.5, zorder=3)
        ax_c.plot(x, ipc, "o", ms=3.4, color=col, mec="white", mew=0.5, zorder=3)
        xs = np.linspace(8.5, 33, 50)
        ax_c.plot(xs, fa["K"] * xs / 1000 + fa["b"], color=col, lw=1.0)
        ax_c.plot(xs, fc["K"] * xs / 1000 + fc["b"], color=col, lw=1.0)

    snap(fig, "cv", 3, "叠加 Randles–Sevcik 拟合", emit)
    ax_c.set_xlim(8, 34)
    ax_c.set_ylim(-9, 9)
    ax_c.set_xticks([10, 15, 20, 25, 30, 35])
    ax_c.set_yticks([-8, -4, 0, 4, 8])
    style(ax_c, "Square root scan rate ($10^{-3}$ (V s$^{-1}$)$^{1/2}$)",
          "Peak current (mA)")
    ax_c.xaxis.label.set_size(8.6)
    h1 = plt.Line2D([], [], color=C_STD, marker="o", ms=3.2, lw=0.9, label="STD")
    h2 = plt.Line2D([], [], color=C_PBSF, marker="o", ms=3.2, lw=0.9, label="1% PBSF")
    ax_c.legend(handles=[h1, h2], loc="upper left", fontsize=7.2,
                handlelength=1.5, borderaxespad=0.35)
    ax_c.text(0.97, 0.03, "Lines: linear fit", transform=ax_c.transAxes,
              ha="right", va="bottom", fontsize=6.4, color=GREY)

    snap(fig, "cv", 4, "标注与图例", emit)
    fig.savefig(os.path.join(FIG, "fig_cv.png"), dpi=320)
    plt.close(fig)


# ------------------------------------------------------------------ EIS
def fig_eis(emit=None):
    emit = emit or _noop
    import metrics_data as MD
    d = MD.load()
    panels = [("0.1C", "1圈", "0.1C, 1st cycle"),
              ("0.1C", "3圈", "0.1C, 3rd cycle"),
              ("1C", "1圈", "1C, 1st cycle"),
              ("1C", "50圈", "1C, 50th cycle")]
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 4.0))
    snap(fig, "eis", 1, "画布与四面板", emit)
    for ax, (rate, cyc, title) in zip(axes.ravel(), panels):
        allz = []
        for elec, col in [("STD", C_STD), ("1%PBSF", C_PBSF)]:
            curves = []
            for rep in [1, 2]:
                if PRE:
                    curves.append(_eis_spectrum(elec, rate, cyc, rep))
                else:
                    p = A._eis_path(elec, rate, cyc, rep)
                    if p:
                        curves.append(_eis_spectrum(elec, rate, cyc, rep))
            if not curves:
                continue
            f = curves[0][0]
            zr = np.mean([c[1] for c in curves], axis=0)
            zi = np.mean([c[2] for c in curves], axis=0)
            allz.append((zr, -zi))
            ax.plot(zr, -zi, "-o", ms=2.0, lw=0.85, color=col,
                    mec="white", mew=0.3, label="1% PBSF" if elec != "STD" else "STD")
        xmax = max(np.max(z[0]) for z in allz) * 1.06
        ymax = max(np.max(z[1]) for z in allz) * 1.10
        ax.set_xlim(0, xmax)
        ax.set_ylim(0, ymax)
        style(ax, "Z′ (Ω)", "−Z″ (Ω)")
        ax.text(0.04, 0.95, title, transform=ax.transAxes, va="top", fontsize=8.0,
                bbox=dict(facecolor="white", alpha=0.85, edgecolor="none", pad=0.8))
        ax.legend(loc="upper left", bbox_to_anchor=(0.03, 0.84), fontsize=7.2,
                  handlelength=1.6, labelspacing=0.25)
        # 拟合值放在右下角空白区，白底避免压线
        txt = []
        for elec, col in [("STD", C_STD), ("1%PBSF", C_PBSF)]:
            k = f"{elec}|{rate}|{cyc}"
            if k not in d["eis"]:
                continue
            v = d["eis"][k]
            Rs = np.mean([x["Rs"] for x in v])
            Rf = np.mean([x["Rf"] for x in v])
            Rct = np.mean([x["Rct"] for x in v])
            R3 = np.mean([x["R3"] for x in v]) if all(x.get("R3") is not None for x in v) else None
            lab = "STD" if elec == "STD" else "1%PBSF"
            txt.append((col, f"{lab}  R$_s$={Rs:.2f}  R$_f$={Rf:.2f}  "
                             f"R$_{{ct}}$={Rct:.0f}" + (f"  R$_3$={R3:.0f}" if R3 is not None else "")))
        for i, (col, s) in enumerate(txt):
            ax.text(0.97, 0.18 - i * 0.075, s, transform=ax.transAxes, ha="right",
                    va="top", color=col, fontsize=5.8,
                    bbox=dict(facecolor="white", alpha=0.85, edgecolor="none", pad=0.5))
    snap(fig, "eis", 2, "绘制 Nyquist 曲线与拟合标注", emit)
    fig.tight_layout(w_pad=1.4, h_pad=1.3)
    snap(fig, "eis", 3, "四面板布局", emit)
    fig.savefig(os.path.join(FIG, "fig_eis.png"), dpi=320)
    plt.close(fig)


# ------------------------------------------------------------------ LSV
def _lsv_curves(elec, kind, medfilt=0):
    from scipy.signal import medfilt as _mf
    out = []
    for rep in [1, 2, 3]:
        if PRE:
            parsed = _pre_parsed(f"lsv:{elec}:{kind}:{rep}")
            if parsed:
                E = np.asarray(parsed.get("E") or [], dtype=float)
                I = np.asarray(parsed.get("I") or [], dtype=float)
            else:
                E = I = None
        else:
            p = A._lsv_path(elec, kind, rep)
            E, I = A.lsv_curve(p) if p else (None, None)
        if E is not None and len(E):
            if medfilt:
                I = _mf(I, medfilt)
            out.append((E, I))
    return out


def _median_curve(curves, grid=None):
    if grid is None:
        grid = np.linspace(max(c[0].min() for c in curves),
                           min(c[0].max() for c in curves), 1400)
    vals = []
    for E, I in curves:
        vals.append(np.interp(grid, E, I))
    V = np.array(vals)
    return grid, np.median(V, axis=0), V


def fig_lsv_reduction(emit=None):
    emit = emit or _noop
    fig, ax = plt.subplots(figsize=(4.3, 3.5))
    snap(fig, "lsv_red", 1, "画布与坐标轴", emit)
    for elec, col, lab in [("STD", C_STD, "STD"), ("1%PBSF", C_PBSF, "1% PBSF")]:
        curves = _lsv_curves(elec, "还原")
        curves = [(E[E > 0.005], I[E > 0.005]) for E, I in curves]
        grid, med, V = _median_curve(curves)
        for E, I in curves:
            ax.plot(E, I, color=col, lw=0.45, alpha=0.30)
        ax.plot(grid, med, color=col, lw=1.5, label=lab)
    snap(fig, "lsv_red", 2, "绘制还原曲线", emit)
    ax.set_xlim(0, 2.2)
    ax.set_ylim(-0.027, 0.003)
    style(ax, "Voltage (V)", "Current density (mA cm$^{-2}$)")
    ax.legend(loc="lower right", fontsize=8.5)
    ax.text(0.06, 0.06, "Reduction scanning\nn = 3, OCV → 0.01 V",
            transform=ax.transAxes, va="bottom", fontsize=7.8)
    ax.annotate("", xy=(1.15, -0.0085), xytext=(1.75, -0.0085),
                arrowprops=dict(arrowstyle="->", lw=0.9, color="black"))
    fig.tight_layout()
    snap(fig, "lsv_red", 3, "标注与图例", emit)
    fig.savefig(os.path.join(FIG, "fig_lsv_red.png"), dpi=320)
    plt.close(fig)


def fig_lsv_oxidation(emit=None):
    emit = emit or _noop
    fig, ax = plt.subplots(figsize=(4.3, 3.5))
    snap(fig, "lsv_ox", 1, "画布与坐标轴", emit)
    for elec, col, lab in [("STD", C_STD, "STD"), ("1%PBSF", C_PBSF, "1% PBSF")]:
        curves = _lsv_curves(elec, "氧化", medfilt=9)
        grid, med, V = _median_curve(curves)
        # 只画中位曲线：单条曲线在 4.6 V 以上有多次量程切换尖峰，
        # 全部叠加会遮蔽趋势；尖峰幅度在正文中单独给出。
        ax.plot(grid, med / 1000.0, color=col, lw=1.6, label=lab)
    snap(fig, "lsv_ox", 2, "绘制氧化曲线", emit)
    ax.set_xlim(0, 5.6)
    ax.set_ylim(-0.002, 0.030)
    style(ax, "Voltage (V)", "Current density (A cm$^{-2}$)")
    ax.legend(loc="upper left", fontsize=8.5)
    ax.text(0.28, 0.30, "Oxidation scanning\nmedian of n = 3, OCV → 5.5 V",
            transform=ax.transAxes, va="bottom", fontsize=7.6)
    ax.annotate("", xy=(4.55, 0.0055), xytext=(2.55, 0.0055),
                arrowprops=dict(arrowstyle="->", lw=0.9, color="black"))
    fig.tight_layout()
    snap(fig, "lsv_ox", 3, "标注与图例", emit)
    fig.savefig(os.path.join(FIG, "fig_lsv_ox.png"), dpi=320)
    plt.close(fig)


def generate_all(emit=None):
    emit = emit or _noop
    specs = [
        ("cv", "CV 回线 + Randles–Sevcik", fig_cv),
        ("eis", "EIS Nyquist 四状态", fig_eis),
        ("lsv_red", "LSV 还原", fig_lsv_reduction),
        ("lsv_ox", "LSV 氧化", fig_lsv_oxidation),
    ]
    for i, (key, name, fn) in enumerate(specs, 1):
        emit({"type": "figure", "fig": key, "name": name,
              "status": "start", "index": i, "total": 4})
        emit({"type": "log", "text": f"绘图：{name}"})
        fn(emit)
        path = os.path.join(FIG, f"fig_{key}.png")
        emit({"type": "figure", "fig": key, "name": name,
              "status": "done", "index": i, "total": 4,
              "url": f"assets/fig_{key}.png",
              "bytes": os.path.getsize(path)})
        emit({"type": "subprogress", "stage": "figures", "done": i, "total": 4})
    return sorted(f for f in os.listdir(FIG) if f.endswith(".png"))


if __name__ == "__main__":
    configure()
    print("figures:", generate_all())

