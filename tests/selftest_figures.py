#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""figures.py 的**数据/语义**自检。

★ 2026-11-04：旧的手写 SVG 渲染引擎已删除，原先绑在 SVG 内部结构上的断言
（`<text x=... y=49xx>`、图例 rect、越界坐标等）不再适用。本套只保留
**数据与图表语义**：分圈、单位、CE 方向、比容量、异常点、dQ/dV 取圈、
配色、坐标范围、退化输入。渲染层的断言在 `selftest_figures_mpl.py`。

    python3 selftest_figures.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

import figures
import probe
from figures import (CE_CHARGE_OVER_DISCHARGE, CMP_COLORS, CTL_RAMP, EXP_RAMP,
                     MASS_G, PALETTE_DQDV, SP_IMPLAUSIBLE_MAH_G, ChartSpec,
                     ce_never_healthy, ce_pct, chart_avgv, chart_dqdv,
                     chart_dqdv_sample, chart_long_cycle, chart_rate, chart_vq,
                     cycle_rates, cycles_of, cycles_of_detail, dqdv_curve,
                     dqdv_per_cycle,
                     fmt_num, nice_ceil, nice_ticks, pick_dqdv_cycles,
                     rates_from_cs, sp_implausible, vq_curves)

BAR = "=" * 66


class Checker:
    def __init__(self) -> None:
        self.passed, self.failed = 0, []

    def ok(self, cond, label, extra=""):
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  失败：" + f)
        return 1 if self.failed else 0


def step(st: str, cap: float, eng: float, curr: float, dcir: float = 0.0) -> dict:
    return dict(steptype=st, cap=cap, eng=eng, startcurr=curr, dcir=dcir)



def test_cycles_of_detail(c: Checker) -> None:
    """★ 最硬的交叉验证：同一颗合成电芯，从工步层算（cycles_of）和从
    明细层算（cycles_of_detail）的逐圈指标必须完全一致。

    明细层的 cap 是"工步内累计值"，所以合成时每个工步拆成几条 ramp 行，
    末条恰好等于工步层的 cap —— 这就是真实明细层的形状（实测 0.5824 mAh 那条）。
    """
    # 工步层：两圈两种倍率。圈1 0.2C（2mA），圈2 1C（10mA）—— 标称 10 mAh
    steps = [step("cc", 0.012, 0.024, 1e-5),
             step("dc", 0.009, 0.018, -2e-3),
             step("cc", 0.012, 0.024, 1e-5),
             step("dc", 0.0085, 0.017, -1e-2)]
    cs_steps = cycles_of(steps)

    # 明细层：把每个工步拆成 5 条 ramp（cap/eng 从 0 线性长到工步层的值）
    detail = []
    seq = 0
    for si, st_row in enumerate(steps, start=1):
        n_seg = 5
        for k in range(1, n_seg + 1):
            seq += 1
            f = k / n_seg
            detail.append(dict(
                seqid=str(seq),
                stepid=str(si),
                cycleid=str((si - 1) // 2),          # 两工步一圈 → detail 圈号 = 工步圈 - 1
                steptype=st_row["steptype"],
                testtime=str(k * 1000),
                atime="2026-10-01 02:00:00",
                volt=str(2.0 + 0.5 * f),
                curr=st_row["startcurr"],
                cap=str(float(st_row["cap"]) * f),
                eng=str(float(st_row["eng"]) * f),
                CPU="34.9", dbc="[]"))

    cs_detail = cycles_of_detail(detail)

    c.ok(len(cs_detail) == len(cs_steps) == 2,
         "圈数一致（2 圈）", f"detail {len(cs_detail)} vs steps {len(cs_steps)}")
    for a, b in zip(cs_detail, cs_steps):
        tag = f"第 {a['cycle']} 圈"
        for key in ("chg", "dis", "ce", "ee", "retention", "chg_eng", "dis_eng"):
            va, vb = a.get(key), b.get(key)
            same = (va is None and vb is None) or                    (va is not None and vb is not None and abs(va - vb) <= abs(vb) * 1e-9)
            c.ok(same, f"★ {tag} 的 {key} 两条路径一致",
                 f"detail {va} vs steps {vb}")
    # 平均放电电流：圈 1 的 dc 记录 curr=-2e-3 A → 2 mA；圈 2 → 10 mA
    c.ok(abs(cs_detail[0]["ma"] - 2.0) < 1e-6, "圈 1 平均放电电流 = 2 mA",
         str(cs_detail[0]["ma"]))
    c.ok(abs(cs_detail[1]["ma"] - 10.0) < 1e-6, "圈 2 平均放电电流 = 10 mA",
         str(cs_detail[1]["ma"]))
    # 倍率标签：两条路径给出同样的标签
    r_detail = rates_from_cs(cs_detail, nominal_mah=10.0)
    r_steps = cycle_rates(steps, nominal_mah=10.0)
    c.ok([r["label"] for r in r_detail] == [r["label"] for r in r_steps],
         "★ 两条路径的倍率标签一致",
         f"{[r['label'] for r in r_detail]} vs {[r['label'] for r in r_steps]}")
    # 比容量：给质量时两条路径一致
    d1 = cycles_of_detail(detail, mass_g=MASS_G)
    s1 = cycles_of(steps, mass_g=MASS_G)
    c.ok(abs(d1[0]["dis_sp"] - s1[0]["dis_sp"]) <= s1[0]["dis_sp"] * 1e-9,
         "比容量两条路径也一致")
    # 退化输入
    c.ok(cycles_of_detail([]) == [], "空明细 → 空输出")
    c.ok(cycles_of_detail([{"cycleid": "x", "steptype": "cc"}]) == [],
         "脏行（圈号非数字）→ 跳过不崩")
    # 明细层无内阻 → dcir 恒为 None（不能假装有值）
    c.ok(all(r["dcir_mohm"] is None for r in cs_detail),
         "明细层口径的 dcir 恒为 None（诚实标注，不假装有内阻）")


def test_detail_resharding(c: Checker) -> None:
    """★ 一个 cycleid 里塞了两对充放（实测 10-1 的 cycleid=2：stepid 2/4 与 7/9）。

    按 cycleid 累加会把**两圈的容量加到一起** —— 某圈容量凭空翻倍（旧代码：
    0.009+0.0085 = 17.5 mAh 全落在同一圈上），衰减拟合就给出 +12523 这种
    荒唐速率；report_pack 里那条"有跳变就不给速率"的规避就是为它写的。
    圈号必须按**工步序列**重算（probe.group_cycles / cycle_index_of）。
    """
    # 两对充放，共用一个 cycleid="2"；每个工步拆 5 条 ramp（末条 = 工步容量）
    spec = [("2", "2", "dc", 0.0090, -2e-3),
            ("2", "4", "cc", 0.0120, 1e-5),
            ("2", "7", "dc", 0.0085, -1e-2),
            ("2", "9", "cc", 0.0120, 1e-5)]
    detail, seq = [], 0
    for cid, sid, st, cap, curr in spec:
        for k in range(1, 6):
            seq += 1
            f = k / 5
            detail.append(dict(seqid=str(seq), stepid=sid, cycleid=cid, steptype=st,
                               testtime=str(k * 1000), atime="2026-10-01 02:00:00",
                               volt=str(2.0 + 0.5 * f), curr=str(curr),
                               cap=str(cap * f), eng=str(cap * 0.7 * f),
                               CPU="34.9", dbc="[]"))

    cs = cycles_of_detail(detail)
    c.ok(len(cs) == 2,
         "★ 一个 cycleid 里两对充放 → 重算出 2 圈（按 cycleid 只有 1 圈）", f"{len(cs)} 圈")
    c.ok([r["cycle"] for r in cs] == [1, 2], "圈号是顺序号 1、2",
         str([r["cycle"] for r in cs]))
    c.ok(abs(cs[0]["dis"] - 9.0) < 1e-9,
         "第 1 圈放电容量 = 9.0 mAh（本圈的，不是两圈之和）", str(cs[0]["dis"]))
    c.ok(abs(cs[1]["dis"] - 8.5) < 1e-9, "第 2 圈放电容量 = 8.5 mAh", str(cs[1]["dis"]))
    c.ok(abs(sum(r["dis"] for r in cs) - 17.5) < 1e-9,
         "两圈之和 = 17.5 mAh（确实拆成了两圈）")
    c.ok(all(abs(r["dis"] - 17.5) > 1e-9 for r in cs),
         "★ 没有任何一圈拿到 17.5 —— 容量没翻倍")

    # 取圈要取到正确的行：第 1 圈只有 stepid 2/4，第 2 圈只有 7/9
    one = figures._detail_cycle_rows(detail, 1)
    c.ok(sorted({r["stepid"] for r in one}) == ["2", "4"],
         "★ 第 1 圈只取到 stepid 2/4（不把下一圈的 7/9 也算进来）",
         str(sorted({r["stepid"] for r in one})))
    two_sids = sorted({r["stepid"] for r in figures._detail_cycle_rows(detail, 2)})
    c.ok(two_sids == ["7", "9"], "第 2 圈取到 stepid 7/9", str(two_sids))

    # V-Q 曲线同理：两条曲线各含本圈的放电段
    v1 = vq_curves(detail, cycle=1, exact=True)
    v2 = vq_curves(detail, cycle=2, exact=True)
    c.ok(v1 and abs(max(q for q, _ in v1["discharge"]) - 9.0) < 1e-9,
         "★ 第 1 圈 V-Q 曲线只含本圈放电（9.0 mAh）")
    c.ok(v2 and abs(max(q for q, _ in v2["discharge"]) - 8.5) < 1e-9,
         "第 2 圈 V-Q 曲线只含本圈放电（8.5 mAh）")

    # 交叉验证：同样四个工步喂给工步层口径（根本没有 cycleid），结果必须一致
    steps = [dict(steptype=st, cap=cap, eng=cap * 0.7, startcurr=curr, dcir=0.0)
             for (_cid, _sid, st, cap, curr) in spec]
    key = lambda rs: [(r["cycle"], round(r["dis"], 6), round(r["chg"], 6)) for r in rs]
    c.ok(key(cs) == key(cycles_of(steps)),
         "★ 明细层与工步层两条路径在「一个 cycleid 两对充放」上一致",
         f"{key(cs)} vs {key(cycles_of(steps))}")

    print()
    print(f"  （合成明细 {len(detail)} 行 ↔ 合成工步 {len(steps)} 行，交叉验证）")


def test_helpers(c: Checker) -> None:
    print(BAR)
    print("① 坐标刻度 / 数字格式")
    print(BAR)
    for lo, hi in ((0, 59.9), (0.0, 2.0), (100, 320)):
        t = nice_ticks(lo, hi)
        c.ok(len(t) >= 2 and all(t[i] < t[i + 1] for i in range(len(t) - 1)),
             f"nice_ticks({lo}, {hi}) 至少两个、严格递增", str(t))
        c.ok(all(lo - 1e-12 <= x <= hi + 1e-12 for x in t),
             f"nice_ticks({lo}, {hi}) 不越界", str(t))
    c.ok(nice_ceil(59.9, 0, 6) >= 59.9, "nice_ceil 不低于数据顶")
    c.ok(isinstance(nice_ticks(float("nan"), 1.0), list),
         "nice_ticks 退化输入不抛异常")
    c.ok(fmt_num(2.4e6) == "2400000", "10⁶ 量级不用科学计数法", fmt_num(2.4e6))
    c.ok("e" in fmt_num(1e-7).lower(), "极小值仍用科学计数法", fmt_num(1e-7))
    c.ok(fmt_num(float("nan")) == "nan" and fmt_num(float("inf")) == "inf",
         "nan/inf 不崩")

    print()
    print(BAR)
    print("② cycles_of：分圈 + 单位换算 ×1000 + 比容量")
    print(BAR)
    one = [step("cc", 0.001, 0.002, 1e-5), step("dc", 0.0009, 0.0018, -2e-4)]
    cs = cycles_of(one, MASS_G)
    c.ok(len(cs) == 1, "一对充放切出 1 圈", f"得到 {len(cs)}")
    c.ok(abs(cs[0]["chg"] - 1.0) < 1e-9, "充电容量 ×1000 → 1.0 mAh", str(cs[0]["chg"]))
    c.ok(abs(cs[0]["dis"] - 0.9) < 1e-9, "放电容量 ×1000 → 0.9 mAh", str(cs[0]["dis"]))
    c.ok(cs[0]["ce"] is not None and abs(cs[0]["ce"] - 111.1111) < 1e-3,
         "CE 仍是 充电÷放电（本合成数据 111.11）", str(cs[0]["ce"]))
    c.ok(abs(cs[0]["dis_sp"] - 0.9 / MASS_G) < 1e-3,
         "比容量 = 放电容量 ÷ 质量", str(cs[0]["dis_sp"]))
    c.ok(cycles_of([], mass_g=MASS_G) == [], "空输入 → 空输出")
    c.ok(all("dis_sp" not in r for r in cycles_of(one)), "不给质量时不算比容量")

    print()
    print(BAR)
    print("③ 异常/健康判定")
    print(BAR)
    c.ok(sp_implausible([]) is None, "空曲线 → 不报")
    c.ok(sp_implausible([{"dis_sp": 200, "chg_sp": 210}]) is None, "正常量级 → 不报")
    c.ok(sp_implausible([{"dis_sp": SP_IMPLAUSIBLE_MAH_G + 0.1}]) is not None,
         "超出量级 → 报")
    c.ok(ce_never_healthy([]) is None, "空曲线 → 不报")
    c.ok(ce_never_healthy([{"chg": 100, "dis": 2}, {"chg": 100, "dis": 12},
                           {"chg": 100, "dis": 13}]) is not None,
         "整段 CE 上不去 → 报")
    c.ok(ce_never_healthy([{"chg": 100, "dis": 100}]) is None, "健康电芯 → 不报")


def test_chart_spec(c: Checker) -> None:
    """六张图"画什么"的数据断言（不渲染）。"""
    print()
    print(BAR)
    print("④ 六张图的数据/标注（ChartSpec，不渲染）")
    print(BAR)
    A = [step("cc", 0.001, 0.002, 1e-5), step("dc", 0.0008, 0.0016, -2e-4),
         step("cc", 0.001, 0.002, 1e-5), step("dc", 0.0004, 0.0008, -2e-4)]
    B = [step("cc", 0.0012, 0.0024, 1e-5), step("dc", 0.0009, 0.0018, -1e-3),
         step("cc", 0.0012, 0.0024, 1e-5), step("dc", 0.00045, 0.0009, -1e-3)]
    csA, csB = cycles_of(A), cycles_of(B)
    cells = [{"label": "A", "cs": csA}, {"label": "B", "cs": csB}]

    fig = chart_long_cycle("t", cells)
    c.ok(len(fig.left_series) == 4, "长循环：两样品 × 充放 = 4 条左轴曲线",
         str(len(fig.left_series)))
    c.ok(len(fig.right_series) == 2, "长循环：两样品各一条 CE（右轴）",
         str(len(fig.right_series)))
    cols = [x["color"] for x in fig.left_series]
    c.ok(cols[0] == cols[1] == CMP_COLORS[0], "样品 A 充放同色（第一色=蓝）", str(cols))
    c.ok(cols[2] == cols[3] == CMP_COLORS[1], "样品 B 充放同色（第二色=红）", str(cols))
    c.ok([s["label"] for s in fig.left_series] ==
         ["A 放电", "A 充电", "B 放电", "B 充电"],
         "图例按「样品+充放」命名", str([s["label"] for s in fig.left_series]))
    cs_sp = cycles_of(A, MASS_G)
    want = 0.8 / MASS_G
    c.ok(any(abs(c.get("dis_sp") - want) < 0.5
             for c in cs_sp if c.get("dis_sp")),
         "★ 比容量 = 容量÷质量（0.8 mAh ÷ 1.184 mg ≈ 675.7）",
         f"期望 {want:.1f}")

    fig = chart_rate("t", [{"label": "A", "cs": csA,
                            "rates": [{"cycle": 1, "label": "0.2"},
                                      {"cycle": 2, "label": "0.2"}]},
                           {"label": "B", "cs": csB,
                            "rates": [{"cycle": 1, "label": "0.2"},
                                      {"cycle": 2, "label": "0.2"}]}])
    c.ok(len(fig.left_series) == 2, "倍率：两样品两条阶梯", str(len(fig.left_series)))
    c.ok(any(t["text"] == "0.2" for t in fig.texts), "倍率标签画上了")
    c.ok(len(fig.texts) == 1, "★ 倍率标签只标第一份（两份 schedule 相同会重叠）",
         str(len(fig.texts)))

    def detail_of(chg_cap, dis_cap):
        rows_ = []
        n_ = 0
        for i in range(4):
            n_ += 1
            rows_.append(dict(seqid=str(n_), cycleid="0", steptype="cc",
                              cap=str(chg_cap * i / 3), volt=str(2.5 + 0.8 * i / 3),
                              curr="1e-5", eng="0"))
        for i in range(4):
            n_ += 1
            rows_.append(dict(seqid=str(n_), cycleid="0", steptype="dc",
                              cap=str(dis_cap * i / 3), volt=str(3.3 - 0.8 * i / 3),
                              curr="-1e-5", eng="0"))
        return rows_

    curA = vq_curves(detail_of(0.001, 0.0008), cycle=1)
    curB = vq_curves(detail_of(0.0012, 0.0009), cycle=1)
    fig = chart_vq("t", [{"label": "A", "curves": curA},
                         {"label": "B", "curves": curB}])
    c.ok(len(fig.left_series) == 4, "V-Q：两样品 × 充放 = 4 条曲线",
         str(len(fig.left_series)))
    labels = [s["label"] for s in fig.left_series]
    c.ok("A 充电（ICE 125.00%）" in labels, "★ 图例各标 ICE（A=125%，充电÷放电）",
         str(labels))
    c.ok("B 充电（ICE 133.33%）" in labels, "B=133.33%，同口径", str(labels))

    fig = chart_avgv("t", cells)
    c.ok(len(fig.left_series) == 4, "平均电压：两样品 × 充放 = 4 条",
         str(len(fig.left_series)))
    vals = [y for x in fig.left_series for y in x["ys"] if y is not None]
    c.ok(all(abs(v - 2.0) < 1e-9 for v in vals),
         "平均电压 = 能量÷容量（合成数据全为 2.0 V）", str(vals))

    def dq_of(scale):
        pts = []
        q, v = 0.0, 3.0
        while v <= 3.5:
            dq = (100 + 400 * math.exp(-((v - 3.25) ** 2) / (2 * 0.01 ** 2))) * scale
            q += dq * 0.001
            pts.append((q, v))
            v += 0.001
        return pts

    dqA = dqdv_curve(dq_of(1.0), bin_v=0.005, smooth=3)
    fig = chart_dqdv("t", [{"label": "A", "curves": {1: dqA}}])
    c.ok(len(fig.left_series) == 1, "dQ/dV 单圈：一条曲线", str(len(fig.left_series)))
    c.ok(fig.left_series[0]["label"] == "A 第1圈", "图例带样品名+圈号",
         fig.left_series[0]["label"])
    vmax, _ = max(dqA, key=lambda t: t[1])
    c.ok(3.22 <= vmax <= 3.28, "缩放样品的峰位仍在 V=3.25 附近", f"{vmax:.3f}")

    for label, spec in (
        ("空样品集", chart_long_cycle("空", [])),
        ("V-Q 空曲线", chart_vq("空", [{"label": "A", "curves": {}}])),
        ("dQ/dV 空曲线", chart_dqdv("空", [{"label": "A", "curves": {}}])),
    ):
        (x0, x1), (ly0, ly1), _ = spec._ranges()
        c.ok(x1 > x0 and ly1 > ly0, f"{label} → 坐标范围仍有效（不除零）",
             f"{x0},{x1},{ly0},{ly1}")


def test_dqdv_data(c: Checker) -> None:
    """dQ/dV 逐圈图的数据部分：取圈 exact、配色、符号。"""
    print()
    print(BAR)
    print("⑤ dQ/dV 逐圈：取圈 exact / 配色 / 符号口径")
    print(BAR)
    drawn, missing = pick_dqdv_cycles([1, 10, 50, 100, 200, 300], [1, 2, 3])
    c.ok(drawn == [1, 2, 3], "★ 请求的圈只到手第 1 圈 → 退回到已有的 1/2/3 圈", str(drawn))
    c.ok(missing == [10, 50, 100, 200, 300], "★ 缺的圈照实报出来", str(missing))
    drawn, missing = pick_dqdv_cycles([1, 10, 50], [1, 2, 10, 50])
    c.ok(drawn == [1, 10, 50] and missing == [], "到手 ≥2 个 → 按请求画", f"{drawn}/{missing}")
    drawn, missing = pick_dqdv_cycles([1, 10], [])
    c.ok(drawn == [] and missing == [1, 10], "一条数据都没有 → 不画，全报缺")
    drawn, _ = pick_dqdv_cycles([1, 10, 50, 100, 200, 300], list(range(1, 10)))
    c.ok(drawn == list(range(1, 7)), "★ 退回到已有圈时封顶 6 个（配色 6 档）", str(drawn))

    def detail_cycle(cid, chg_cap, dis_cap):
        rows_ = []
        for i in range(4):
            rows_.append(dict(seqid=str(cid * 10 + i), cycleid=str(cid), steptype="cc",
                              cap=str(chg_cap * i / 3), volt=str(2.5 + 0.8 * i / 3),
                              curr="1e-5", eng="0"))
        for i in range(4):
            rows_.append(dict(seqid=str(cid * 10 + 4 + i), cycleid=str(cid), steptype="dc",
                              cap=str(dis_cap * i / 3), volt=str(3.3 - 0.8 * i / 3),
                              curr="-1e-5", eng="0"))
        return rows_

    rows = detail_cycle(0, 0.001, 0.0008) + detail_cycle(1, 0.001, 0.0006)
    dm = dqdv_per_cycle(rows, [1, 2, 99])
    c.ok(sorted(dm) == [1, 2], "★ 只算真实存在的圈：第 99 圈不画（不回退第 1 圈）",
         str(sorted(dm)))
    c.ok(all(dm[cy]["chg"] and dm[cy]["dis"] for cy in dm), "每圈都给充、放两个分支")
    c.ok(dqdv_per_cycle(rows, [99]) == {}, "只请求不存在的圈 → 空（宁缺勿假）")
    c.ok(vq_curves(rows, cycle=99, exact=True) is None,
         "★ exact 取圈：没有就返回 None")
    c.ok(vq_curves(rows, cycle=99) is not None,
         "非 exact 时仍保留「回退到第 1 圈」的老行为")

    fig = chart_dqdv_sample("A", {"label": "A", "dqdv_multi": dm})
    c.ok(len(fig.left_series) == 4, "★ 2 圈 × 充放 = 4 条曲线画在同一张图里",
         str(len(fig.left_series)))
    c.ok(sum(1 for s in fig.left_series if s["label"]) == 2,
         "★ 图例只挂一份/圈（不是充放各一份）",
         str([s["label"] for s in fig.left_series]))
    cols = [s["color"] for s in fig.left_series]
    c.ok(cols[0] == cols[1] and cols[2] == cols[3] and cols[0] != cols[2],
         "同一圈充放同色、不同圈颜色不同", str(cols))
    c.ok(all(x in EXP_RAMP for x in cols),
         "★ 判不出角色时按座次兜底：第 1 颗样品用红阶", str(cols))
    fc = chart_dqdv_sample("B", {"label": "对比样", "dqdv_multi": dm}, idx=1)
    c.ok(all(s["color"] in CTL_RAMP for s in fc.left_series),
         "★ 对比样那张用蓝阶", str([s["color"] for s in fc.left_series]))
    chg_ys = fig.left_series[0]["ys"]
    dis_ys = fig.left_series[1]["ys"]
    c.ok(max(chg_ys) <= 0 and min(dis_ys) >= 0,
         "★ 符号口径：还原（放电）为正峰、氧化（充电）为负峰",
         f"max={max(chg_ys):.3f}, min={min(dis_ys):.3f}")
    fig_raw = chart_dqdv_sample("A", {"label": "A", "dqdv_multi": dm},
                                reduction_positive=False)
    c.ok(max(fig_raw.left_series[1]["ys"]) <= 0
         and min(fig_raw.left_series[0]["ys"]) >= 0,
         "reduction_positive=False 时符号翻回去")

    def rgb(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

    def dist(a, b):
        return max(abs(x - y) for x, y in zip(rgb(a), rgb(b)))

    worst = min(dist(a, b) for i, a in enumerate(PALETTE_DQDV)
                for b in PALETTE_DQDV[i + 1:])
    c.ok(worst >= 40, "★ 逐圈配色任意两色至少差 40（肉眼分得开）",
         f"最接近的一对只差 {worst}")
    c.ok(len(set(PALETTE_DQDV)) == len(PALETTE_DQDV), "配色没有重复值")

    f_neg = ChartSpec("t", "L", "R")
    f_neg.add_left([1, 2, 3], [-8.0, -1.0, 0.0], "a")
    (x0_, x1_), (ly0_, ly1_), _ = f_neg._ranges()
    c.ok(ly0_ < -8.0, "★ 数据最小 -8 → 轴底下探到 -8 以下（峰尖不贴边框）",
         f"轴底 {ly0_}")
    c.ok(ly1_ >= 0.0 > ly0_, "有负值时轴仍跨过 0")

    cs5 = [dict(cycle=i, chg=1.0, dis=0.9, ce=90.0, ee=90.0, chg_eng=2.0,
                dis_eng=1.8, retention=100.0, dcir_mohm=None) for i in range(1, 6)]
    f_in = chart_long_cycle("t", [{"label": "A", "cs": cs5}])
    f_in.set_xticks([1, 10, 50, 100, 200, 300])
    c.ok(f_in.xticks_fixed == [1, 10, 50, 100, 200, 300] and not f_in.xticks_span,
         "默认不撑轴：固定刻度记录在 spec 里", str(f_in.xticks_fixed))
    f_sp = chart_long_cycle("t", [{"label": "A", "cs": cs5}])
    f_sp.set_xticks([1, 10, 50, 100, 200, 300], span=True)
    (x0_, x1_), _, _ = f_sp._ranges()
    c.ok(x0_ <= 1 and x1_ >= 300, "span=True 时轴撑到 300 圈", f"{x0_},{x1_}")




def test_ce_convention(c: Checker) -> None:
    """效率方向口径必须钉死：**充电 ÷ 放电**（负极半电池 Na‖HC，每圈先放电后充电）。

    为什么单独钉：2026-10-02 对照协会《…第二版》报告才发现，我们全项目算的是
    "放电 ÷ 充电"（正极口径），于是首圈效率 111.79%、不可逆容量为负 —— 数值看着
    合理，方向整个反了。参考报告同体系给的是 89.95 / 90.83%（<100%），
    这里就用它的量级做锚点，防止再被改回去。
    """
    c.ok(ce_pct(0.5744, 0.6422) is not None and abs(ce_pct(0.5744, 0.6422) - 89.44) < 0.05,
         "★ 首效 = 充电÷放电 = 89.44%（实测数据；参考报告同体系 89.95）",
         str(ce_pct(0.5744, 0.6422)))
    c.ok(abs(ce_pct(0.6422, 0.5744) - 111.79) < 0.05,
         "反过来算就是 111.79%（**原来那个错值**）—— 方向不能反", str(ce_pct(0.6422, 0.5744)))
    c.ok(ce_pct(None, 1.0) is None and ce_pct(1.0, None) is None, "缺一个输入 → None")
    c.ok(ce_pct(1.0, 0.0) is None, "放电为 0 → None（不除零、不编）")
    c.ok(ce_pct(0.0, 1.0) is None,
         "★ 充电为 0 → None（截断末圈只有放电工步；算成 0% 会把稳态均值拖到 65%）")
    c.ok(CE_CHARGE_OVER_DISCHARGE is True,
         "开关本身是 True（换正极/全电池体系时改这里，且只改这里）")
    c.ok(figures.ce_pct is probe.ce_pct,
         "★ 全项目只有一份口径实现（probe.ce_pct），figures 是 import 进来的")


def main() -> int:
    c = Checker()
    test_cycles_of_detail(c)
    test_detail_resharding(c)
    test_helpers(c)
    test_chart_spec(c)
    test_dqdv_data(c)
    test_ce_convention(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
