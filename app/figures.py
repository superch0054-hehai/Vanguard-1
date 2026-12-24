#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告图的数据与图表语义层：ChartSpec 与六张图的构造逻辑。

渲染由 `figures_mpl.MplCycleChart` 完成（`report_build.py` 启动时 install）；
盒子上 matplotlib / numpy / scipy 位于 `~/batterylab/vendor/dh_pkgs`。

用法：
    from figures import cycle_chart
    svg = cycle_chart(cycles, title="...", notes=["..."])

命令行：
    python3 figures.py --data-dir ./data --out ./figs
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import paths
from analysis_data import load_measurements, value as measurement_value
from probe import (CAP_TO_MAH, CE_CHARGE_OVER_DISCHARGE, CHARGING_STEPTYPES,
                   DISCHARGING_STEPTYPES, _steptype, ce_pct, cycle_index_of,
                   group_cycles)
from figures_spec import (
    CE_FLOOR_PCT, CMP_COLORS, CTL_COLOR, CTL_RAMP, C_AXIS, C_GRID, C_LEFT,
    C_NOTE_BG, C_NOTE_ED, C_RIGHT, C_WARN, EXP_COLOR, EXP_RAMP, FONT,
    FS_ANNO, FS_LABEL, FS_LEGEND, FS_NOTE, FS_TICK, FS_TITLE, LW_MAIN,
    LW_THIN, MASS_G, PALETTE, PALETTE_DQDV, R_MARK, SP_IMPLAUSIBLE_MAH_G,
    SQ, VERSION, ChartSpec, ce_never_healthy, cmp_color, cycle_color, esc,
    fmt_num, nice_ceil, nice_ticks, padded_limits, sp_implausible,
)
from figures_data import (
    _detail_cycle_rows, cycle_rates, cycles_of, cycles_of_detail, dqdv_curve,
    dqdv_per_cycle, load_analysis_detail, load_analysis_steps, load_detail,
    load_steps, pick_dqdv_cycles, rates_from_cs, vq_curves, curve_peaks,
)
from figures_charts import (
    chart_avgv, chart_dqdv, chart_dqdv_branch, chart_dqdv_sample,
    chart_long_cycle, chart_rate, chart_vq,
)

def resolve_dataset(data: Path, entry: str,
                    source: str) -> tuple[Path | None, str]:
    """找某个通道的数据目录。entry = channel= 文件夹名（如 27-188-10-1）。

    source=auto：live/ 有就用 live（进行中的新实验），否则正式数据集。
    同一通道多个 testid 时取**数字最大**的（最新的测试）。
    返回 (目录, 来源标记 live/official)；找不到返回 (None, "")。
    """
    cands: list[tuple[Path, str]] = []
    for root, kind in ((data / "live", "live"), (data, "official")):
        d = root / f"channel={entry}"
        if not d.is_dir():
            continue
        tids = sorted(int(x.parts[-1].split("=")[1]) for x in d.glob("testid=*")
                      if x.parts[-1].split("=")[1].isdigit())
        if tids:
            cands.append((d / f"testid={tids[-1]}", kind))
    if not cands:
        return None, ""
    if source == "auto":
        for dd, kind in cands:          # live（进行中的新实验）优先
            if kind == "live":
                return dd, kind
        return cands[0]
    if source == "steps":               # 工步层只在正式数据集里
        for dd, kind in cands:
            if (dd / "steps.csv").exists():
                return dd, kind
        return None, ""
    for dd, kind in cands:              # detail：两边都可能有
        if (dd / "detail.csv").exists():
            return dd, kind
    return None, ""


def main() -> int:
    p = argparse.ArgumentParser(description="零依赖 SVG 出图 —— 报告对比图（多通道一图）")
    p.add_argument("--data-dir", default=str(paths.DATA_DIR))
    p.add_argument("--out", default="./figs")
    p.add_argument("--chart", choices=["long", "rate", "vq", "avgv", "dqdv"],
                   required=True,
                   help="报告参考图：长循环/倍率/首效VQ/平均电压/dQdV")
    p.add_argument("--compare", required=True,
                   help="要对比的通道，逗号分隔（至少 2 个），"
                        "如 27-188-10-1,27-188-10-2")
    p.add_argument("--labels", default=None,
                   help="图例样品名，逗号分隔（默认用通道号），如 改性,基线")
    p.add_argument("--source", choices=["auto", "steps", "detail"], default="auto",
                   help="auto=优先 live（进行中的新数据），否则正式数据集；"
                        "steps=只用正式数据集的工步层；detail=只用明细层")
    p.add_argument("--cycle", type=int, default=1,
                   help="vq / dqdv 用：第几圈（人话口径，第 1 圈起）")
    p.add_argument("--dqdv-cycles", default=None,
                   help="dQ/dV 要画哪些圈（逗号分隔，如 1,10,50,100,200,300）。"
                        "给了就按「每样品一张、多圈叠加、充放同图」出（报告用的形态）；"
                        "不给则用 --cycle 出单圈对比图")
    p.add_argument("--dqdv-sign", choices=["dis", "chg"], default="dis",
                   help="dQ/dV 谁画成正峰：dis=还原/嵌入(放电)为正（默认，"
                        "与提示词体系 S34A 的口径一致），chg=氧化/脱出(充电)为正")
    p.add_argument("--dqdv-branch", choices=["both", "dis", "chg"], default="both",
                   help="dQ/dV 画哪个分支：both=合在一张，dis=放电分支，chg=充电分支"
                        "（报告模板的 FIGURE:4/5 是分开的两张）")
    p.add_argument("--mass-mg", default=None,
                   help="活性物质质量（mg）—— 长循环/倍率图的左轴用它换算比容量；"
                        "两个值（逗号分隔）可分别对应两个通道，如 1.184,1.20。"
                        "**不给就报错而不是悄悄用错数**：比容量的分母错了，"
                        "整张图的数就是假的")
    p.add_argument("--nominal-mah", type=float, default=None,
                   help="标称容量（mAh）—— 倍率图把电流换算成 C 倍率用；不给则标 mA")
    p.add_argument("--max-cycles", type=int, default=0, help="只画前 N 圈，0=全部")
    args = p.parse_args()

    # 命令行独立出图也走同一套 matplotlib 渲染层（旧 SVG 引擎已删除）。
    import figures_mpl
    figures_mpl.install()

    data = Path(args.data_dir)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    entries = [e.strip() for e in args.compare.split(",") if e.strip()]
    if len(entries) < 2:
        print("对比图至少要 2 个通道：--compare 27-188-10-1,27-188-10-2",
              file=sys.stderr)
        return 2
    labels = ([l.strip() for l in args.labels.split(",") if l.strip()]
              if args.labels else entries)
    if len(labels) != len(entries):
        print("--labels 的个数要和 --compare 一致", file=sys.stderr)
        return 2

    # 活性物质质量：长循环/倍率图的左轴是**比容量**，分母错了整张图就是假的 ——
    # 所以这两张图没有质量就直接拒绝，而不是拿默认值悄悄算。
    masses: list[float | None] = [None] * len(entries)
    need_mass = args.chart in ("long", "rate")
    if args.mass_mg:
        parts = [x.strip() for x in str(args.mass_mg).split(",") if x.strip()]
        try:
            vals = [float(x) for x in parts]
        except ValueError:
            print("--mass-mg 只能是数字（可用逗号分隔给每个通道一个）", file=sys.stderr)
            return 2
        if len(vals) == 1:
            masses = [vals[0]] * len(entries)
        elif len(vals) == len(entries):
            masses = vals
        else:
            print("--mass-mg 要么 1 个值（所有通道共用），要么和 --compare 个数一致",
                  file=sys.stderr)
            return 2
    elif need_mass:
        print(f"❌ --chart {args.chart} 的左轴是比容量，必须给活性物质质量：")
        print("     --mass-mg 1.184              （两颗电池同载量）")
        print("     --mass-mg 1.184,1.20         （分别对应两个通道）")
        print("   质量来自测试记录，采集数据里没有这个字段；")
        print("   拿不到就先别出这两张图（数量级会整整差几倍）。")
        return 2

    # ---- 逐通道取数 ----
    cells: list[dict] = []
    any_live = False
    for entry, label, mass_mg in zip(entries, labels, masses):
        mass_g = (mass_mg / 1000.0) if mass_mg else None
        dd, kind = resolve_dataset(data, entry, args.source)
        if dd is None:
            print(f"  ⚠️  {entry}（{label}）：找不到数据目录，跳过")
            continue
        sp, dp = dd / "steps.csv", dd / "detail.csv"
        src = args.source
        if src == "auto":
            src = "steps" if sp.exists() else ("detail" if dp.exists() else None)
        if src is None:
            print(f"  ⚠️  {entry}：没有 steps.csv 也没有 detail.csv，跳过")
            continue
        if kind == "live":
            any_live = True
        print(f"  {label} ← {dd}  [数据源: "
              f"{'明细层' if src == 'detail' else '工步层'}｜{kind}]")

        cell: dict = {"label": label}
        need_cs = args.chart in ("long", "rate", "avgv")
        # ---- 取数：按数据源决定逐圈指标的算法（工步层 / 明细层）----
        # ★ 之前这里把"需要逐圈数据"和"需要工步层"混为一谈：live 只有明细层，
        #   却在 need_cs 时去要 steps.csv，把 live 数据整个跳过了。
        steps: list[dict] | None = None
        detail: list[dict] | None = None
        if src == "steps":
            steps = load_analysis_steps(sp)
            cs = cycles_of(steps, mass_g)
        else:
            detail = load_analysis_detail(dp)
            cs = cycles_of_detail(detail, mass_g)
        if args.max_cycles:
            cs = cs[:args.max_cycles]
        if need_cs:
            if not cs:
                print(f"  ⚠️  跳过 {entry}："
                      f"{'工步层' if src == 'steps' else '明细层'}里没有完整的充放电对")
                continue
            cell["cs"] = cs
        # vq / dqdv 无论哪个源都要明细层
        if args.chart in ("vq", "dqdv") and detail is None:
            if not dp.exists():
                print(f"  ⚠️  {entry}：需要明细层但没有 detail.csv，跳过")
                continue
            detail = load_analysis_detail(dp)
        if args.chart == "rate":
            cell["rates"] = (cycle_rates(steps, args.nominal_mah)
                             if src == "steps"
                             else rates_from_cs(cell["cs"], args.nominal_mah))
        if args.chart == "vq":
            cur = vq_curves(detail, cycle=args.cycle)
            if not cur or not (cur["charge"] or cur["discharge"]):
                print(f"  ⚠️  {entry}：第 {args.cycle} 圈没有明细数据，跳过")
                continue
            cell["curves"] = cur
        if args.chart == "dqdv":
            if args.dqdv_cycles:
                # 每样品一张、多圈叠加：圈列表 = 请求 ∩ 已完成；不足 2 圈退回到已有圈
                want = [int(x) for x in str(args.dqdv_cycles).split(",") if x.strip()]
                done = [c["cycle"] for c in cs if (c.get("dis") or 0) > 0] or \
                       sorted(set(cycle_index_of(detail) or []))
                drawn, missing = pick_dqdv_cycles(want, done)
                cell["dqdv_multi"] = dqdv_per_cycle(detail, drawn)
                cell["dqdv_cycles_drawn"] = sorted(cell["dqdv_multi"])
                cell["dqdv_cycles_missing"] = missing
                if not cell["dqdv_multi"]:
                    print(f"  ⚠️  {entry}：没有任何一圈算得出 dQ/dV，跳过")
                    continue
            else:
                cur = vq_curves(detail, cycle=args.cycle)
                if not cur:
                    print(f"  ⚠️  {entry}：第 {args.cycle} 圈没有明细数据，跳过")
                    continue
                # 合图（both）与分分支（dis/chg）两种结构都备好，按 --dqdv-branch 取用
                cell["curves"] = {args.cycle: dqdv_curve(cur["charge"])
                                  + dqdv_curve(cur["discharge"])}
                cell["dqdv"] = {"chg": dqdv_curve(cur["charge"]),
                                "dis": dqdv_curve(cur["discharge"])}
        cells.append(cell)

    if len(cells) < 1:
        print("没有任何可画的数据", file=sys.stderr)
        return 1

    # ---- 画对比图 ----
    suffix = {"long": "长循环", "rate": "倍率", "vq": "首效VQ",
              "avgv": "平均电压", "dqdv": "dQdV"}[args.chart]
    if args.chart == "dqdv" and args.dqdv_branch != "both":
        # 分支图是两个独立文件（报告模板的 FIGURE:4/5），名字必须区分开，
        # 否则放电/充电两次运行互相覆盖（实测就是这样丢了一张）。
        suffix += "放电分支" if args.dqdv_branch == "dis" else "充电分支"
    title = f"{' vs '.join(labels)}　（{suffix}）"

    if args.chart == "dqdv" and args.dqdv_cycles:
        # 每样品一张（报告用）：一个文件一张图，文件名按样品名区分
        for cell in cells:
            drawn = cell.get("dqdv_cycles_drawn") or []
            missing = cell.get("dqdv_cycles_missing") or []
            fig = chart_dqdv_sample(
                f"{cell['label']}　（dQ/dV）", cell,
                reduction_positive=(args.dqdv_sign == "dis"))
            lines = [f"已画圈：{'、'.join('第 %d 圈' % c for c in drawn)}"]
            if missing:
                lines.append("⚠ 尚未到达的圈：" + "、".join("第 %d 圈" % c for c in missing))
            if args.dqdv_sign == "dis":
                lines.append("符号口径：还原（嵌入/放电）为正峰")
            # 放图注而不是图内说明框 —— 说明框固定左上角，会压住 dQ/dV 的峰
            fig.set_caption(lines)
            dst = out / ("dQdV_" + str(cell["label"]) + ".svg")
            dst.write_text(fig.svg(), encoding="utf-8")
            print(f"  ✅ {dst}")
        return 0

    if args.chart == "long":
        fig = chart_long_cycle(title, cells, masses[0] / 1000.0 if args.mass_mg else None)
    elif args.chart == "rate":
        fig = chart_rate(title, cells, masses[0] / 1000.0 if args.mass_mg else None)
    elif args.chart == "vq":
        fig = chart_vq(title, cells)
    elif args.chart == "avgv":
        fig = chart_avgv(title, cells)
    elif args.dqdv_branch == "dis":
        fig = chart_dqdv_branch(title, cells, branch="dis")
    elif args.dqdv_branch == "chg":
        fig = chart_dqdv_branch(title, cells, branch="chg")
    else:
        fig = chart_dqdv(title, cells)
    caps: list[str] = []
    if args.mass_mg:
        used = "、".join(f"{l} {m:g} mg" for l, m in zip(labels, masses) if m)
        caps.append(f"活性物质质量：{used}（来自测试记录）")
    if any_live:
        caps.append("含进行中测试的数据（每日增量）—— "
                    "趋势观察用，结论以测试结束后的正式数据集为准")
    if caps:
        fig.set_caption(caps)
    dst = out / ("对比_" + suffix + "_" + "_vs_".join(labels) + ".svg")
    dst.write_text(fig.svg(), encoding="utf-8")
    print(f"  ✅ {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
