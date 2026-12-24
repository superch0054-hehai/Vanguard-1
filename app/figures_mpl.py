#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告图表的 matplotlib 渲染层。

设计原则：**只换渲染，不改图表语义**。
`figures.py` 里的六张图（长循环 / 倍率 / 首效 VQ / 平均电压 / dQ-dV）
已经把"画什么、标什么、图注写什么"都算好了，并通过 `ChartSpec` 的
`add_left / add_right / add_text / set_annotation / set_caption` 交过来。
这里实现一个同名同接口的 `MplCycleChart`，用 matplotlib 把同一份指令画出来。

为什么不重写六张图：数据口径、异常点过滤、峰位标注、图注规则都在
`figures.py` 里，重写一遍等于把已经验证过的逻辑再赌一次。这里只负责
"线怎么画、字怎么排"。

用法（报告链路）：
    import figures_mpl
    figures_mpl.install()          # 把 figures.ChartSpec 换成 MplCycleChart
    ... figures.chart_long_cycle(...) 仍然照旧调用 ...

旧的手写 SVG 引擎已于 2026-11-04 删除；本模块是报告图唯一的渲染层。
"""
from __future__ import annotations

import io
import math
import os
import sys
from pathlib import Path
import paths

import figures as _F
import figures_spec as _F_spec

# ---- matplotlib 导入：盒子上它在东华的 .dh_pkgs 里 -------------------------
try:
    import matplotlib
except ModuleNotFoundError:  # pragma: no cover - 只在盒子上走到
    _pkgs = paths.VENDOR_DIR / "dh_pkgs"
    if _pkgs.is_dir():
        sys.path.append(str(_pkgs))
    import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import AutoMinorLocator, MaxNLocator, ScalarFormatter  # noqa: E402

_FONT_STACK = ["Noto Sans SC", "Noto Sans CJK SC", "Microsoft YaHei",
               "SimHei", "DejaVu Sans"]

matplotlib.rcParams.update({
    # 东华报告同款风格：小字号、细轴线、朝外刻度、无边框图例、次刻度。
    # 中文字体仍放在栈首（DejaVu Sans 没有汉字）；拉丁/数学字形由 matplotlib 处理。
    "font.family": "sans-serif",
    "font.sans-serif": _FONT_STACK,
    "axes.unicode_minus": False,
    "font.size": 9.5,
    "axes.labelsize": 10,
    "axes.titlesize": 12,
    "xtick.labelsize": 9.0,
    "ytick.labelsize": 9.0,
    "legend.fontsize": 8.5,
    "axes.linewidth": 1.15,
    "axes.edgecolor": "black",
    "xtick.direction": "out",
    "ytick.direction": "out",
    "xtick.major.width": 1.0,
    "ytick.major.width": 1.0,
    "xtick.minor.width": 0.7,
    "ytick.minor.width": 0.7,
    "legend.frameon": False,
    "figure.dpi": 150,
    "savefig.dpi": 150,
    # 默认保留文字（文件小、可选中）；要"文字转路径、完全不依赖查看端字体"
    # 就设 FIG_SVG_FONT_TYPE=path。
    "svg.fonttype": os.environ.get("FIG_SVG_FONT_TYPE", "none"),
    # 固定 SVG 内部 id 的盐，保证同一份数据两次出图逐字节一致（报告可对账）
    "svg.hashsalt": "batterylab",
})

_MARKERS = {"circle": "o", "square": "s", "triangle": "^",
            "diamond": "D", "cross": "x"}


def _mathtext(s: str) -> str:
    """把 Unicode 上标负号换成 mathtext。

    Noto Sans CJK / 微软雅黑都缺 U+207B（⁻），直接写会出方框；
    mathtext 的 $^{-1}$ 不依赖字体里有没有这个码位。
    """
    return (str(s).replace("⁻¹", "$^{-1}$")
            .replace("⁻²", "$^{-2}$")
            .replace("⁻³", "$^{-3}$"))


def _marker_kw(n: int, marker: str, enabled: bool = True) -> dict:
    if not enabled:
        return dict(marker=None)
    m = _MARKERS.get(str(marker), "o")
    if n <= 60:
        return dict(marker=m, markersize=4.2, markevery=1)
    if n <= 200:
        return dict(marker=m, markersize=2.9, markevery=1)
    if n <= 600:
        # 长循环 200~600 点：均匀抽稀疏标记，线仍完整。
        return dict(marker=m, markersize=2.3, markevery=max(1, n // 30))
    # 点数再多就是 dQ/dV 这种"一条曲线几百上千点"：标记会变成沿零线的一串
    # 小点，纯噪声。旧 SVG 引擎在 >200 点时也是不画标记的。
    return dict(marker=None)


class MplCycleChart(_F.ChartSpec):
    """与 figures.ChartSpec 同接口，`.svg()` 用 matplotlib 出图。"""

    def svg(self) -> str:
        (x0, x1), (ly0, ly1), (ry0, ry1) = self._ranges()
        cap_lines = [str(c) for c in self.caption if str(c).strip()]
        # 只数**有图例标签**的系列：dQ/dV 每个圈有充/放两支，放的那支 label=None，
        # 若按 12 条算 ncol=4，图例会排成"第 1、第 50、第 200"横着读的错位。
        n_lab = sum(1 for s in self.left_series + self.right_series
                    if s.get("label"))
        # ≤6 条一行排完（"第 1/10/50/100/200/300 圈"这种按圈号读最顺）；
        # 更多时 4 列，按行主序重排 —— matplotlib 的 ncol 是**按列填充**的。
        ncol = n_lab if n_lab <= 6 else 4
        nrows = math.ceil(n_lab / ncol) if n_lab else 0

        # 绘图区高度固定 4.6 in；图例与图注向下"长"画布，不挤压曲线。
        plot_in = 4.6
        top_in = 0.45
        legend_in = 0.27 * nrows
        cap_in = 0.18 * len(cap_lines)
        bottom_in = 0.55 + legend_in + cap_in
        h = plot_in + top_in + bottom_in

        fig = plt.figure(figsize=(12, h))
        ax1 = fig.add_axes([0.085, bottom_in / h, 0.83, plot_in / h])
        ax2 = ax1.twinx() if self.right_series else None
        ax1.set_xlim(x0, x1)
        ax1.set_ylim(ly0, ly1)
        if ax2 is not None:
            ax2.set_ylim(ry0, ry1)

        # ---- 曲线：先画右轴（细、虚线），左轴压在上面 ----
        def pairs(s):
            return [(x, y) for x, y in zip(s["xs"], s["ys"]) if y is not None]

        # 横轴是不是"圈号"（整数）：只有圈号图才画标记。dQ/dV（横轴电压）、
        # VQ（横轴比容量）是连续量，几百个点再画标记会沿零线变成一串小点，
        # 纯噪声 —— 旧 SVG 引擎在 >200 点时也是不画标记的。
        _all_x = [x for s in self.left_series + self.right_series for x in s["xs"]]
        _cycle_axis = bool(_all_x) and all(float(v).is_integer() for v in _all_x)

        if ax2 is not None:
            for s in self.right_series:
                p = pairs(s)
                if not p:
                    # 整条被异常点过滤掉时仍要留图例项 —— 否则"某颗样品一个点
                    # 都没画出来"这件事在图上完全消失，只剩标题里还写着它。
                    ax2.plot([], [], color=s["color"], label=s.get("label") or "_nolegend_")
                    continue
                xs, ys = zip(*p)
                ax2.plot(xs, ys, color=s["color"], lw=1.0, ls="--",
                         mfc="none", mec=s["color"], mew=0.9,
                         label=s.get("label") or "_nolegend_",
                         **_marker_kw(len(p), s.get("marker"), _cycle_axis))
        for s in self.left_series:
            p = pairs(s)
            if not p:
                ax1.plot([], [], color=s["color"], label=s.get("label") or "_nolegend_")
                continue
            xs, ys = zip(*p)
            ax1.plot(xs, ys, color=s["color"], lw=1.35,
                     mfc="none", mec=s["color"], mew=1.0,
                     label=s.get("label") or "_nolegend_",
                     **_marker_kw(len(p), s.get("marker"), _cycle_axis))

        # ---- 轴 ----
        ax1.set_xlabel(_mathtext(self.x_label))
        ax1.set_ylabel(_mathtext(self.left_label))
        if ax2 is not None and self.right_label:
            ax2.set_ylabel(_mathtext(self.right_label))
        ax1.set_title(self.title, fontsize=12, fontweight="bold", pad=10)

        all_x = [x for s in self.left_series + self.right_series for x in s["xs"]]
        all_int = bool(all_x) and all(float(v).is_integer() for v in all_x)
        if self.xticks_fixed:
            ticks = [t for t in self.xticks_fixed if x0 <= t <= x1]
            ax1.set_xticks(ticks)
            ax1.xaxis.set_major_formatter(ScalarFormatter())
        elif all_int and (x1 - x0) <= 12:
            ax1.set_xticks(list(range(int(math.floor(x0)),
                                      int(math.ceil(x1)) + 1)))
            ax1.xaxis.set_major_formatter(ScalarFormatter())
        else:
            ax1.xaxis.set_major_locator(MaxNLocator(nbins=8, integer=all_int))
            ax1.xaxis.set_major_formatter(ScalarFormatter())
        ax1.yaxis.set_major_locator(MaxNLocator(nbins=6))
        ax1.yaxis.set_major_formatter(ScalarFormatter())
        if ax2 is not None:
            ax2.yaxis.set_major_locator(MaxNLocator(nbins=6))
            ax2.yaxis.set_major_formatter(ScalarFormatter())

        # 东华风格：白底、无网格、细黑轴线、次刻度；曲线本身说话。
        ax1.grid(False)
        ax1.set_axisbelow(True)
        for side in ("top", "right"):
            ax1.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax1.spines[side].set_color("black")
            ax1.spines[side].set_linewidth(1.15)
        ax1.tick_params(colors="black", direction="out", length=3.2, width=1.0)
        ax1.tick_params(which="minor", direction="out", length=2.0,
                        width=0.7, colors="black")
        ax1.xaxis.set_minor_locator(AutoMinorLocator())
        ax1.yaxis.set_minor_locator(AutoMinorLocator())
        if ax2 is not None:
            ax2.spines["top"].set_visible(False)
            ax2.spines["left"].set_visible(False)
            ax2.spines["right"].set_color("black")
            ax2.spines["right"].set_linewidth(1.15)
            ax2.tick_params(colors="black", direction="out", length=3.2,
                            width=1.0)
            ax2.tick_params(which="minor", direction="out", length=2.0,
                            width=0.7, colors="black")
            ax2.yaxis.set_minor_locator(AutoMinorLocator())

        # ---- 图内说明框（左上）----
        if self.notes:
            warn = any(str(n).startswith("⚠") for n in self.notes)
            ax1.text(0.012, 0.985, "\n".join(str(n) for n in self.notes),
                     transform=ax1.transAxes, va="top", ha="left",
                     fontsize=8.6,
                     color=_F.C_WARN if warn else "#4a5563",
                     bbox=dict(boxstyle="round,pad=0.38", facecolor="white",
                               edgecolor="#d7dde5", alpha=0.93),
                     zorder=10)

        # ---- 图内任意文字（倍率段标签、dQ/dV 峰位）----
        for t in self.texts:
            ha = {"middle": "center", "start": "left",
                  "end": "right"}.get(str(t.get("anchor")), "center")
            # 贴近左右边缘的文字（倍率段标签、dQ/dV 峰位）改成左/右对齐，
            # 否则以中点定位会有一半落在坐标轴外 —— 实测倍率图第一段
            # "0.09C（实测）" 压到了纵轴标签上。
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

        # ---- 箭头注释 ----
        if self.anno:
            ax1.annotate("\n".join(str(x) for x in self.anno["text"]),
                         xy=self.anno["dst"], xytext=self.anno["src"],
                         arrowprops=dict(arrowstyle="->", color="#777",
                                         lw=1.2, shrinkA=2, shrinkB=4),
                         fontsize=9.5, ha="center", va="bottom",
                         color="#333333", zorder=11)

        # ---- 图例：绘图区下方，按列分组 ----
        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = (ax2.get_legend_handles_labels() if ax2 is not None
                  else ([], []))
        handles, labels = _row_major(list(h1) + list(h2), ncol),             _row_major(list(l1) + list(l2), ncol)
        if labels:
            fig.legend(handles, labels, loc="lower center",
                       bbox_to_anchor=(0.5, (cap_in + 0.06) / h),
                       ncol=ncol, frameon=False, handlelength=2.2,
                       columnspacing=1.6, handletextpad=0.6)

        # ---- 图注（画布最下方，绘图区之外）----
        if cap_lines:
            fig.text(0.012, 0.012, "\n".join(cap_lines), fontsize=8.3,
                     color="#5b6572", va="bottom", ha="left")

        buf = io.StringIO()
        fig.savefig(buf, format="svg", metadata={"Date": None,
                                                "Creator": None})
        plt.close(fig)
        s = buf.getvalue()
        i = s.find("<svg")
        return s[i:] if i > 0 else s

def _row_major(items: list, ncol: int) -> list:
    """把"按行读"的顺序排成 matplotlib 按列填充所需的输入顺序。"""
    n = len(items)
    if n <= ncol:
        return list(items)
    rows = math.ceil(n / ncol)
    out = []
    for c in range(ncol):
        for r in range(rows):
            idx = r * ncol + c
            if idx < n:
                out.append(items[idx])
    return out


def install() -> None:
    """把 figures 模块里的 ChartSpec 换成 matplotlib 版。

    六张图的构造逻辑（异常点过滤、峰位、图注）一个字不动；只换"谁来画"。
    """
    _F.ChartSpec = MplCycleChart
    _F_spec.ChartSpec = MplCycleChart


def is_installed() -> bool:
    return _F.ChartSpec is MplCycleChart
