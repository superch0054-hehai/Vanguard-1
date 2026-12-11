#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据回执（answer_receipt）：工具返回 → 依据/口径/范围/说明。

为什么单独一套：
  ① 回执是"数字的第二来源"，不能靠模型自觉；解析错一个字段就是把证据写错。
  ② 不能编：工具没给 / 调用失败 / 文本看不懂 → 必须返回空串，宁可不附。
  ③ 不能把文件路径、整段工具原文贴回来。

用法：python selftest_answer_receipt.py      （rc=0 全过）
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import answer_receipt as R  # noqa: E402

COUNT = 0
FAILS: list[str] = []


def ok(cond: bool, label: str, extra: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print("  PASS  " + label)
    else:
        FAILS.append(label)
        print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))


def cell(ch: str, testid: str, cycles: int, ret: str, caveat: str = "") -> str:
    tail = f"；★ {caveat}" if caveat else ""
    return (f"通道 {ch}（测试编号 {testid}）：共 {cycles} 圈；"
            f"首圈放电容量 0.1 mAh，末圈 0.1 mAh；"
            f"容量保持率 {ret}%（基线：第 4 圈{tail}）；"
            f"首次库伦效率 99.0%；内阻 DCIR 首→末 1 → 2 mΩ。")


def main() -> int:
    print("=" * 66)
    print("① 单颗电芯：依据 / 口径 / 范围 / 说明")
    print("=" * 66)
    out = R.build_receipt([{"tool": "lab_cell_summary", "args": {"channel": "10-1"},
                            "output": cell("10-1", "385", 109, "89.41"), "ok": True}])
    ok(out.startswith("—— 数据回执 ——"), "有回执标题")
    ok("10-1 / 385" in out and "109 圈" in out and "89.41%" in out, "依据含通道/测试号/圈数/保持率")
    ok("第 4 圈" in out, "口径写明基准第 4 圈")
    ok("仅 10-1" in out, "范围写明只覆盖 10-1")
    ok("说明 · 无" in out, "没有 caveat 时写“无”")

    print("\n" + "=" * 66)
    print("② 退档 / 未到基准圈：说明必须带上")
    print("=" * 66)
    caveat = ("这是**上一份**测试（编号 386）的数；最新那份（编号 387）只跑了 3 圈、"
              "还没到第 4 圈（基准圈）")
    out = R.build_receipt([{"tool": "lab_cell_summary", "args": {"channel": "10-3"},
                            "output": cell("10-3", "386", 85, "91.25", caveat), "ok": True}])
    ok("上一份" in out, "说明保留“上一份”退档")
    ok("说明 · 无" not in out, "有 caveat 时不再写“无”")

    print("\n" + "=" * 66)
    print("③ 两颗电芯：两行依据、范围列全")
    print("=" * 66)
    out = R.build_receipt([
        {"tool": "lab_cell_summary", "args": {"channel": "10-1"},
         "output": cell("10-1", "385", 109, "89.41"), "ok": True},
        {"tool": "lab_cell_summary", "args": {"channel": "10-2"},
         "output": cell("10-2", "386", 46, "86.67"), "ok": True},
    ])
    ok(out.count("依据 · ") == 2, "两颗电芯两行依据")
    ok("仅 10-1、10-2" in out, "范围列出两颗通道")

    print("\n" + "=" * 66)
    print("④ 逐圈：版本 / 抽样 / 剔除")
    print("=" * 66)
    cyc = ("dataset_id=neware_bts_188:27-188-10-1:385 ｜ "
           "数据集版本（临时：采集时间）=2026-12-11 14:27 ｜ 共 1049 圈（基准第4圈）\n"
           "（按上限等距抽样显示 300/1049 圈；已保留首圈、基准第4圈、末圈）\n"
           "（进行中的末圈（第 1050 圈）已剔除（数据还在写））\n"
           "第1圈：放电 0.1 mAh，保持率—（未到基准圈），CE —，DCIR — mΩ")
    out = R.build_receipt([{"tool": "lab_cycle_metrics", "args": {}, "output": cyc, "ok": True}])
    ok("neware_bts_188:27-188-10-1:385" in out, "依据含 dataset_id")
    ok("2026-12-11 14:27" in out, "依据含数据集版本（采集时间）")
    ok("300/1049" in out, "范围含抽样")
    ok("第 1050 圈" in out and "已剔除" in out, "说明含末圈剔除")
    ok("第 4 圈" in out, "口径含基准圈")

    print("\n" + "=" * 66)
    print("⑤ 查询：筛选条件 + 命中数")
    print("=" * 66)
    q = "命中 3 份（显示 3/3）：\n- 10-1 ｜ 385 ｜ 109 ｜ 89.41% ｜ dataset_id=ds1"
    out = R.build_receipt([{"tool": "lab_query_datasets",
                            "args": {"instrument": "neware_bts_188", "channel": "10-1"},
                            "output": q, "ok": True}])
    ok("instrument=neware_bts_188" in out and "channel=10-1" in out, "依据含筛选条件")
    ok("命中 3 份" in out and "显示 3/3" in out, "依据/范围含命中与显示数")

    print("\n" + "=" * 66)
    print("⑥ 报告登记：只说登记，不说已开始")
    print("=" * 66)
    req = ("已把请求交给平台：10-1 vs 10-2（长循环）＋ 10-3 vs 10-4（倍率），共四颗。"
           "**这还没有开始跑** —— 请让使用者在页面上点「开始生成」来确认。")
    out = R.build_receipt([{"tool": "lab_request_report",
                            "args": {"ch_a": "10-1", "ch_b": "10-2",
                                     "ch_c": "10-3", "ch_d": "10-4"},
                            "output": req, "ok": True}])
    ok("10-1 / 10-2 / 10-3 / 10-4" in out, "依据列四颗通道")
    ok("不是已开始生成" in out and "开始生成" in out, "范围/说明点明只是登记")
    ok("已开始" not in out.replace("不是已开始生成", ""), "没有“已开始”别的说法")
    # 先查了几颗电芯、再登记报告：回执要给“登记”这件动作，而不是前面的查数。
    out2 = R.build_receipt([
        {"tool": "lab_cell_summary", "args": {"channel": "10-1"},
         "output": cell("10-1", "385", 109, "89.41"), "ok": True},
        {"tool": "lab_request_report",
         "args": {"ch_a": "10-1", "ch_b": "10-2", "ch_c": "10-3", "ch_d": "10-4"},
         "output": req, "ok": True},
    ])
    ok("请求已登记" in out2 and "依据 · 10-1 / 385" not in out2,
       "登记动作优先于前面的查数")

    print("\n" + "=" * 66)
    print("⑦ 不编：失败 / 空 / 看不懂 → 空串")
    print("=" * 66)
    ok(R.build_receipt([]) == "", "没有工具调用 → 空串")
    ok(R.build_receipt([{"tool": "lab_cell_summary", "args": {}, "output": "", "ok": True}]) == "",
       "空返回 → 空串")
    ok(R.build_receipt([{"tool": "lab_cell_summary", "args": {"channel": "10-1"},
                         "output": cell("10-1", "385", 109, "89.41"), "ok": False}]) == "",
       "ok=False → 空串")
    ok(R.build_receipt([{"tool": "lab_cell_summary", "args": {},
                         "output": "服务开小差了", "ok": True}]) == "",
       "看不懂的返回 → 空串（不猜）")
    ok(R.build_receipt([{"tool": "lab_facts_lookup", "args": {}, "output": "共 2 条事实", "ok": True}]) == "",
       "事实查询不生成数据回执")

    print("\n" + "=" * 66)
    print("⑧ 安全：不带路径、不重复同一颗电芯")
    print("=" * 66)
    out = R.build_receipt([
        {"tool": "lab_cell_summary", "args": {"channel": "10-1"},
         "output": cell("10-1", "385", 109, "89.41"), "ok": True},
        {"tool": "lab_cell_summary", "args": {"channel": "10-1"},
         "output": cell("10-1", "385", 109, "89.41"), "ok": True},
    ])
    ok(out.count("依据 · ") == 1, "同一颗电芯重复调用只写一行")
    ok("/home/" not in out and ".csv" not in out and "runtime" not in out, "回执不含文件路径")

    print("-" * 66)
    print(f"通过 {COUNT - len(FAILS)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  -", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
