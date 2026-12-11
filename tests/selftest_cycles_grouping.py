#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`probe.group_cycles` / `probe.soh_preview` 的离线回归测试。

只钉两件"不显然、错了也不报错"的事：

  ① 圈号：按**工步方向序列**重算，不按 `cycleid`（多段循环工步会让 cycleid 重复）；
     先放后充（本项目 Na‖HC）和先充后放（正极/全电池）都要识别；
     rest / 未知工步对切圈透明；切不出合格块时必须返回 None（退回 cycleid）。

  ② 保持率：**末圈 ÷ 第 4 圈**（不是第 1 圈）；进行中（`finished=False`）先剔末圈；
     `finished=None` 不猜；基准圈是**物理第 4 圈**，即使前面有圈因零放电被过滤。

全部用合成行，不读任何桶 / CSV。运行：

    python tests/selftest_cycles_grouping.py
"""
from _bootstrap import TMP  # noqa: E402,F401  （设置 sys.path 与临时目录）

import probe                     # noqa: E402
from selftest_console import Checker  # noqa: E402

BAR = "=" * 66


def _row(steptype, cap=0.0, eng=0.0, cycleid="1", stepid="1", dcir=None):
    """造一行最小工步。cap/eng 用原始量级（Ah / Wh），与 steps.csv 一致。"""
    row = {"cycleid": str(cycleid), "stepid": str(stepid),
           "steptype": steptype, "cap": str(cap), "eng": str(eng)}
    if dcir is not None:
        row["dcir"] = str(dcir)
    return row


def _cycles(dis_caps, chg_caps, order="dchg"):
    """每圈一放一充；order="chg" 时改成先充后放（全电池形态）。"""
    rows = []
    for i, (dis, chg) in enumerate(zip(dis_caps, chg_caps), 1):
        pair = [_row("dc", dis, dis, cycleid=i, stepid="2"),
                _row("cc", chg, chg, cycleid=i, stepid="3")]
        if order == "chg":
            pair.reverse()
        rows.extend(pair)
    return rows


# 5 圈、逐圈衰减：放电 95/90/85/80/75 mAh，充电略低（负极半电池首效 <100%）。
CAPS = [0.095, 0.090, 0.085, 0.080, 0.075]
CHGS = [0.094, 0.088, 0.082, 0.076, 0.070]


def test_group_cycles(c: Checker) -> None:
    print(BAR); print("① group_cycles：圈号按工步方向序列重算，不按 cycleid"); print(BAR)

    # rest、大小写、首尾空格对切圈都透明；连续同向工步不换圈。
    mixed = [
        _row("rest"), _row(" DC "), _row("Cc"), _row("rest"),
        _row("dc"), _row("dc"), _row("cc"), _row("rest"), _row("dc"),
    ]
    idx = probe.assign_cycle_index(mixed)
    c.ok(idx == [1, 1, 1, 1, 2, 2, 2, 2, 3],
         "★ rest / 大小写 / 空格：逐行圈号按方向序列编号", str(idx))
    blocks = probe.group_cycles(mixed)
    c.ok(blocks is not None and [len(b) for b in blocks] == [4, 4, 1],
         "★ 连续同向工步不换圈；进行中末圈只有放电也保留",
         str(None if blocks is None else [len(b) for b in blocks]))
    c.ok(blocks is not None and sum(blocks, []) == mixed,
         "切块不丢行、不改顺序")

    # 真实故障形态：多段「循环」工步时设备不递增 cycleid，两圈挤进同一个 cycleid。
    pairs = [_row("cc", 0.1, cycleid=7, stepid="2"),
             _row("dc", 0.1, cycleid=7, stepid="4"),
             _row("cc", 0.1, cycleid=7, stepid="7"),
             _row("dc", 0.1, cycleid=7, stepid="9")]
    c.ok(len(probe.group_cycles(pairs) or []) == 2,
         "★ 同一个 cycleid 里两对充放 → 必须看出 2 圈（按 cycleid 只有 1 圈）")
    c.ok(probe.cycle_index_of(pairs) == [1, 1, 2, 2],
         "cycle_index_of 与 group_cycles 同一套规则", str(probe.cycle_index_of(pairs)))

    # 领头方向自动识别：先放后充 / 先充后放都必须是 2 圈。
    dchg = [_row("dc"), _row("cc"), _row("dc"), _row("cc")]
    chg = [_row("cc"), _row("dc"), _row("cc"), _row("dc")]
    for label, rows in (("先放后充（Na‖HC）", dchg), ("先充后放（全电池）", chg)):
        bs = probe.group_cycles(rows)
        c.ok(bs is not None and len(bs) == 2,
             f"★ {label}：切成 2 圈", str(None if bs is None else len(bs)))
    c.ok(probe.group_cycles(dchg, lead="dchg") is not None,
         "显式给对领头方向：正常切出 2 圈")
    c.ok(probe.group_cycles(dchg, lead="chg") is None,
         "★ 领头方向套错 → None，不静默切成错圈")

    # 未知工步（如 sim）与 rest 一样透明：既不换圈也不置位。
    transparent = [_row("dc"), _row("sim"), _row("dc"), _row("cc")]
    c.ok(len(probe.group_cycles(transparent) or []) == 1,
         "★ 未知工步与 rest 一样对切圈透明（若当成反方向会误切成两块）")

    # 安全阀：只有一种方向 / 全 rest → 规则没生效，返回 None 让调用方退回 cycleid。
    c.ok(probe.group_cycles([_row("dc"), _row("dc")]) is None,
         "只有放电、且只有一块 → None（退回 cycleid 分组）")
    c.ok(probe.group_cycles([_row("rest"), _row("rest")]) is None,
         "全是搁置 → None（无从判断方向）")
    c.ok(probe.group_cycles([]) == [], "空输入 → []")
    c.ok(len(probe.group_cycles([_row("dc"), _row("cc")]) or []) == 1,
         "单圈完整 → 1 块，不因只有一块就放弃")

    tail_half = dchg + [_row("dc")]
    c.ok(len(probe.group_cycles(tail_half) or []) == 3,
         "★ 进行中末圈缺一半，但已切出 ≥2 块 → 保留（不整份退回 cycleid）")


def test_soh_retention(c: Checker) -> None:
    print(); print(BAR); print("② soh_preview：保持率基准圈 / 进行中末圈 / 单位"); print(BAR)

    steps = _cycles(CAPS, CHGS)
    soh = probe.soh_preview(steps)
    c.ok(probe.RETENTION_BASELINE_CYCLE == 4,
         "基准圈常量 = 4（与 report_pack.BASELINE_CYCLE 同口径）",
         str(probe.RETENTION_BASELINE_CYCLE))
    c.ok(soh.get("available") and soh.get("cycle_count") == 5,
         "5 圈完整数据可算", str(soh.get("cycle_count")))
    c.ok(soh.get("cycle_range") == [1, 5] and soh.get("dropped_last_cycle") is None,
         "圈号范围 1..5，没有剔圈")
    c.ok(soh.get("capacity_retention_pct") == 93.75,
         "★ 保持率 = 末圈 75 ÷ 第 4 圈 80 = 93.75%（不是首圈 95）",
         str(soh.get("capacity_retention_pct")))
    c.ok(soh.get("retention_baseline_cycle") == 4 and soh.get("retention_note") is None,
         "输出里写明基准 = 第 4 圈，且不需要提示")
    c.ok(soh.get("first_discharge_cap_mah") == 95.0
         and soh.get("last_discharge_cap_mah") == 75.0,
         "Ah → mAh（×1000）",
         str((soh.get("first_discharge_cap_mah"), soh.get("last_discharge_cap_mah"))))

    curve = soh.get("retention_curve") or []
    c.ok([p.get("cycle") for p in curve] == [1, 2, 3, 4, 5],
         "曲线逐圈圈号", str([p.get("cycle") for p in curve]))
    c.ok([p.get("retention_pct") for p in curve]
         == [118.75, 112.5, 106.25, 100.0, 93.75],
         "★ 基准圈自己 = 100%，基准前的圈 >100%（相对第 4 圈，不是相对首圈）",
         str([p.get("retention_pct") for p in curve]))
    c.ok([p.get("dis_cap") for p in curve] == [95.0, 90.0, 85.0, 80.0, 75.0],
         "曲线里的 dis_cap 保留原始容量（不归一化）",
         str([p.get("dis_cap") for p in curve]))
    c.ok(soh.get("coulomb_efficiency_first_pct") == 98.95
         and soh.get("coulomb_efficiency_last_pct") == 93.33,
         "CE = 充电 ÷ 放电（负极半电池口径）",
         str((soh.get("coulomb_efficiency_first_pct"),
              soh.get("coulomb_efficiency_last_pct"))))
    c.ok(soh.get("energy_efficiency_first_pct") == 101.06
         and soh.get("energy_efficiency_last_pct") == 107.14,
         "EE = 放电能量 ÷ 充电能量",
         str((soh.get("energy_efficiency_first_pct"),
              soh.get("energy_efficiency_last_pct"))))

    # 没到第 4 圈：保持率必须是 None，不许拿第 1 圈凑。
    few = probe.soh_preview(_cycles(CAPS[:3], CHGS[:3]), finished=True)
    c.ok(few.get("cycle_count") == 3 and few.get("capacity_retention_pct") is None,
         "★ 只有 3 圈 → 保持率 None（不拿第 1 圈凑）",
         str(few.get("capacity_retention_pct")))
    c.ok("第 4 圈" in (few.get("retention_note") or ""),
         "note 明说还没跑到第 4 圈", str(few.get("retention_note")))
    c.ok(all(p.get("retention_pct") is None for p in few.get("retention_curve") or []),
         "曲线里的保持率也全是 None")

    # finished=False：先剔末圈，再按第 4 圈算 — 末圈不能当衰减。
    live = probe.soh_preview(steps, finished=False)
    c.ok(live.get("dropped_last_cycle") == 5 and live.get("cycle_count") == 4,
         "★ finished=False：末圈（第 5 圈）被剔除",
         str((live.get("dropped_last_cycle"), live.get("cycle_count"))))
    c.ok(live.get("cycle_range") == [1, 4]
         and live.get("last_discharge_cap_mah") == 80.0,
         "剔末圈后末圈容量取第 4 圈（80 mAh），不是被截断的第 5 圈",
         str((live.get("cycle_range"), live.get("last_discharge_cap_mah"))))
    c.ok(live.get("capacity_retention_pct") == 100.0,
         "保持率按剔除后的末圈（第 4 圈）算 = 100%，不是 93.75%",
         str(live.get("capacity_retention_pct")))
    live_curve = live.get("retention_curve") or []
    c.ok(live_curve and live_curve[-1].get("cycle") == 4
         and live_curve[-1].get("retention_pct") == 100.0,
         "曲线最后一点是第 4 圈", str(live_curve[-1] if live_curve else None))

    # finished=None：不知道就不剔，也不猜。
    unknown = probe.soh_preview(steps, finished=None)
    c.ok(unknown.get("dropped_last_cycle") is None
         and unknown.get("cycle_count") == 5
         and unknown.get("capacity_retention_pct") == 93.75,
         "★ finished=None（老数据集没标记）→ 一圈都不剔，保持率 93.75%",
         str((unknown.get("dropped_last_cycle"), unknown.get("capacity_retention_pct"))))

    # 刚好 4 圈且进行中：剔掉第 4 圈后不足基准圈 → None，不许退而用第 3 圈。
    four_live = probe.soh_preview(_cycles(CAPS[:4], CHGS[:4]), finished=False)
    c.ok(four_live.get("dropped_last_cycle") == 4
         and four_live.get("cycle_count") == 3
         and four_live.get("capacity_retention_pct") is None,
         "★ 4 圈且进行中：剔末圈后只剩 3 圈 → 保持率 None（不拿第 3 圈当基准）",
         str((four_live.get("dropped_last_cycle"),
              four_live.get("cycle_count"),
              four_live.get("capacity_retention_pct"))))

    # 同圈多个充/放工步：cap/eng 是工步内累计，必须整圈求和。
    multi = [
        _row("dc", 0.06, 0.30, cycleid=1, stepid="2", dcir=100),
        _row("dc", 0.04, 0.20, cycleid=1, stepid="4", dcir=120),
        _row("cc", 0.05, 0.25, cycleid=1, stepid="7"),
        _row("cv", 0.045, 0.24, cycleid=1, stepid="9"),
    ]
    for i in range(2, 5):
        multi += [_row("dc", 0.09, 0.30, cycleid=i, stepid="2"),
                  _row("cc", 0.085, 0.28, cycleid=i, stepid="3")]
    m = probe.soh_preview(multi, finished=True)
    c.ok(m.get("available") and m.get("cycle_count") == 4,
         "多工步圈也能聚成 4 圈", str(m.get("cycle_count")))
    c.ok(m.get("first_discharge_cap_mah") == 100.0,
         "★ 同圈两个放电工步 cap 求和：0.06+0.04 Ah → 100 mAh",
         str(m.get("first_discharge_cap_mah")))
    c.ok(m.get("coulomb_efficiency_first_pct") == 95.0,
         "CE 用整圈充电和（0.05+0.045）÷ 放电和（0.10）= 95%",
         str(m.get("coulomb_efficiency_first_pct")))
    c.ok(m.get("energy_efficiency_first_pct") == 102.04,
         "EE 用整圈能量和（0.30+0.20）÷（0.25+0.24）",
         str(m.get("energy_efficiency_first_pct")))
    c.ok(m.get("dcir_first_mohm") == 120.0,
         "DCIR 取该圈最后一个有效放电工步（120 mΩ）",
         str(m.get("dcir_first_mohm")))
    c.ok((m.get("retention_curve") or [{}])[0].get("dis_cap") == 100.0,
         "曲线首点也是求和后的容量",
         str((m.get("retention_curve") or [{}])[0]))

    # 零放电圈被过滤，但圈号不重编 —— 基准仍是物理第 4 圈。
    filtered = list(CAPS)
    filtered[1] = 0.0                       # 第 2 圈放电 cap=0
    z = probe.soh_preview(_cycles(filtered, CHGS), finished=True)
    c.ok(z.get("cycle_count") == 4,
         "★ 零放电圈被过滤（5 圈里只剩 4 个有效圈）", str(z.get("cycle_count")))
    c.ok([p.get("cycle") for p in z.get("retention_curve") or []]
         == [1, 3, 4, 5],
         "过滤后不重编号：剩下的是 1,3,4,5",
         str([p.get("cycle") for p in z.get("retention_curve") or []]))
    c.ok(z.get("capacity_retention_pct") == 93.75,
         "★ 基准仍是物理第 4 圈（不是'第 4 个有效圈'；那样会错成 100%）",
         str(z.get("capacity_retention_pct")))

    # 小容量按有效数字保留：round(x, 6) 会把 4.89e-07 抹成 0。
    tiny_caps = [4.89e-10, 4.80e-10, 4.70e-10, 4.60e-10, 4.50e-10]
    tiny = probe.soh_preview(_cycles(tiny_caps, [x * 0.95 for x in tiny_caps]),
                             finished=True)
    c.ok(tiny.get("first_discharge_cap_mah") == 4.89e-07,
         "★ 4.89e-07 mAh 按有效数字保留（不被 round 抹成 0）",
         str(tiny.get("first_discharge_cap_mah")))
    c.ok(all(p.get("dis_cap") not in (None, 0)
             for p in tiny.get("retention_curve") or []),
         "曲线逐点的小容量也都不为 0")
    c.ok(tiny.get("capacity_retention_pct") == 97.83,
         "小容量保持率 4.5/4.6 = 97.83%",
         str(tiny.get("capacity_retention_pct")))

    # 切不出圈时退回 cycleid，至少还能给逐圈序列（安全阀）。
    fallback = [_row("dc", 0.1, 0.1, cycleid=1), _row("dc", 0.09, 0.09, cycleid=2)]
    fb = probe.soh_preview(fallback, finished=True)
    c.ok(fb.get("available") and fb.get("cycle_count") == 2
         and fb.get("cycle_range") == [1, 2],
         "★ group_cycles 返回 None → 退回 cycleid 分组，仍给出 2 圈",
         str((fb.get("available"), fb.get("cycle_count"))))
    c.ok(fb.get("capacity_retention_pct") is None,
         "退回后只有 2 圈 → 保持率 None")

    # ★ 先充后放（全电池）进行到"新一圈正在充电、尚未放电"：
    #   这个半圈本来就没进 usable，不能再剔上一圈完整数据（旧实现会误剔，算出虚假 100%）。
    chg_first = _cycles(CAPS, CHGS, order="chg") + [
        _row("cc", 0.06, 0.06, cycleid=6)]
    done = probe.soh_preview(chg_first, finished=True)
    c.ok(done.get("cycle_count") == 5 and done.get("capacity_retention_pct") == 93.75,
         "先充后放：5 个完整圈 + 末圈只在充电（未完成圈不参与）",
         str((done.get("cycle_count"), done.get("capacity_retention_pct"))))
    chg_live = probe.soh_preview(chg_first, finished=False)
    c.ok(chg_live.get("dropped_last_cycle") is None
         and chg_live.get("cycle_count") == 5,
         "★ 末圈还在充电（无放电）时，不能误剔上一圈完整数据",
         str((chg_live.get("dropped_last_cycle"), chg_live.get("cycle_count"))))
    c.ok(chg_live.get("capacity_retention_pct") == 93.75,
         "误剔会得到虚假的 100%；真实保持率仍是 93.75%",
         str(chg_live.get("capacity_retention_pct")))

    # 反向保护：末圈只放了一半（有放电）→ 仍是进行中的末圈，必须剔。
    partial = _cycles(CAPS, CHGS) + [_row("dc", 0.02, 0.02, cycleid=6)]
    p = probe.soh_preview(partial, finished=False)
    c.ok(p.get("dropped_last_cycle") == 6 and p.get("cycle_count") == 5,
         "★ 末圈只放了一半（有放电）→ 仍按进行中剔除",
         str((p.get("dropped_last_cycle"), p.get("cycle_count"))))


def main() -> int:
    c = Checker()
    test_group_cycles(c)
    test_soh_retention(c)
    print()
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
