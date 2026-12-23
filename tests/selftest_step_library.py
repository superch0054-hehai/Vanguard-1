#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模板工步库：数据完整性、规则匹配、电流计算与候选 XML 导出。"""
from __future__ import annotations

import sys
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402

import step_library as sl  # noqa: E402

FAILS: list[str] = []
COUNT = 0


def check(cond, label: str, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print("  PASS", label)
    else:
        print("  FAIL", label, detail)
        FAILS.append(label)


def expect_error(fn, label: str, contains: str = "") -> None:
    try:
        fn()
    except sl.StepLibraryError as exc:
        check(contains in str(exc), label, str(exc))
    except Exception as exc:
        check(False, label, f"异常类型不对：{type(exc).__name__}: {exc}")
    else:
        check(False, label, "没有抛出 StepLibraryError")


def main() -> int:
    catalog = sl.load_catalog()
    families = catalog["family_list"]
    profiles = catalog["profiles"]
    editable = catalog["open"]
    check(len(families) == 29, "类别 29 个", str(len(families)))
    check(len(profiles) == 74, "配置 74 份", str(len(profiles)))
    check(len(editable) == 40, "可调整 40 份", str(len(editable)))
    check(sum(1 for p in profiles if p.get("has_xml")) == 38, "候选 XML 38 份")
    check(sum(1 for p in editable if p.get("version") == "18" and p.get("has_xml")) == 38,
          "可调整 v18 XML 38 份")
    check(len({p["id"] for p in profiles}) == len(profiles), "配置 ID 不重复")
    check(all(p["family"] in catalog["families"] for p in profiles), "配置类别都存在")
    check(all((ROOT / "config" / "step_library" / "xml" / f"{p['id']}.xml").exists()
              for p in profiles if p.get("has_xml")), "XML 文件齐全")
    check("xml" not in profiles[0] and "has_xml" in profiles[0], "目录不内嵌 XML 字符串")

    r = sl.solve("钴酸锂 3–4.7V，0.2C活化两圈，1C循环2000圈")
    check(r["kind"] == "ready" and r["source"]["id"] == "P042", "默认指令匹配 P042")
    check(r["legs"] == [{"charge": 0.2, "discharge": 0.2, "count": 2},
                        {"charge": 1.0, "discharge": 1.0, "count": 2000}], "默认循环阶段")
    r = sl.solve("NCM811 2.7–4.5V，0.1C活化2圈，1C循环500圈")
    check(r["kind"] == "ready" and r["source"]["id"] == "P009", "NCM811 匹配 P009")
    r = sl.solve("LCO 3.0–4.7V，倍率测试")
    check(r["kind"] == "ready" and r["source"]["id"] == "P008" and len(r["legs"]) == 10,
          "倍率测试匹配 P008")
    r = sl.solve("NCM811 2.8–4.5V，恒流恒压，0.2C活化6圈，0.2C充1C放循环1000圈")
    check(r["kind"] == "choose" and [p["id"] for p in r["options"]] == ["P029", "P028"],
          "多来源差异返回 choose")
    r = sl.solve("HC 0.01–2.0V，先放后充，0.1C活化3圈，0.5C循环5000圈")
    check(r["kind"] == "ready" and r["source"]["id"] == "P025", "先放后充匹配 P025")
    r = sl.solve("LFP-PEO 2.5–3.8V，恒流恒压，0.2C活化2圈，0.2C充0.5C放循环200圈", "P067")
    check(r["kind"] == "ready" and r["source"]["id"] == "P067", "LFP-PEO 匹配 P067")
    r = sl.solve("GITT 测试")
    check(r["kind"] == "read" and r["family"] == "T09", "GITT 识别为文献/参考流程")
    r = sl.solve("LCO")
    check(r["kind"] == "ask" and r["choices"], "缺电压范围时追问")
    expect_error(lambda: sl.solve("LCO 3.0–4.7V，0.2C活化2圈，1C循环200圈，2C循环100圈"),
                 "多组循环条件被拒绝", "请只给出一组")
    expect_error(lambda: sl.solve("LCO 3.0–4.7V，0.2C活化2圈，1C循环0圈"), "圈数 0 被拒绝", "圈数")
    expect_error(lambda: sl.solve("LCO 3.0–4.7V，0.2C活化2圈，11C循环200圈"), "倍率 11C 被拒绝", "倍率")
    expect_error(lambda: sl.solve("磷酸铁锂 2.5–3.8V，0.2C循环200圈"), "磷酸铁锂提示 LFP-PEO", "LFP-PEO")
    expect_error(lambda: sl.solve("LCO 3.0–4.7V，0.2C活化2圈，1C循环200圈，3C循环100圈"),
                 "非法阶段组合被拒绝")

    p = catalog["by_id"]["P042"]
    r = sl.revise(p, p["legs"], "循环改成300圈")
    check(r["legs"][1]["count"] == 300, "revise 修改循环圈数")
    r = sl.revise(p, p["legs"], "活化改成0.5C")
    check(r["legs"][0]["charge"] == 0.5 and r["legs"][0]["discharge"] == 0.5, "revise 修改活化倍率")
    expect_error(lambda: sl.revise(p, p["legs"], "循环倍率改成20C"), "revise 拒绝超范围倍率", "倍率")
    expect_error(lambda: sl.revise(catalog["by_id"]["P008"], catalog["by_id"]["P008"]["legs"], "循环改成200圈"),
                 "倍率表不支持 revise", "倍率表")

    plan = sl.solve("钴酸锂 3–4.7V，0.2C活化两圈，1C循环2000圈")
    batch = sl.compute(plan, "LCO-001,3.069\nLCO-002,3.15,1-02")
    check(batch["status"] == "DRY_RUN_ONLY" and batch["dispatch_allowed"] is False, "批次保持离线边界")
    check(len(batch["samples"]) == 2, "批次样品数")
    s0 = batch["samples"][0]
    check(s0["one_C_mA"] == 0.6138, "1C 电流 0.6138 mA", str(s0["one_C_mA"]))
    check(s0["stages"][0]["rounded_charge_mA"] == 0.123, "活化取整 0.123 mA")
    check(s0["stages"][1]["rounded_charge_mA"] == 0.614, "正式循环取整 0.614 mA")
    check(batch["samples"][1]["channel_note"] == "1-02", "通道备注保留")
    expect_error(lambda: sl.compute(plan, "LCO-001,3.069\nLCO-001,3.1"), "重复样品编号被拒绝", "重复")
    expect_error(lambda: sl.compute(plan, "LCO-001,0"), "质量 0 被拒绝", "0 到 100")
    expect_error(lambda: sl.compute(plan, "LCO-001,3.069,1-01\nLCO-002,3.1,1-1"), "重复通道被拒绝", "通道")

    p29 = catalog["by_id"]["P029"]
    plan29 = sl.solve("NCM811 2.8–4.5V，恒流恒压，0.2C活化6圈，0.2C充1C放循环1000圈", "P029")
    b29 = sl.compute(plan29, "NCM-001,2.979")
    check(b29["samples"][0]["stages"][1]["cutoff_C"] == 0.0204, "恒压截止倍率保留")
    check(b29["samples"][0]["stages"][1]["cutoff_mA"] > 0, "恒压截止电流计算")
    check(any(st["type"] == 7 and "Stop_Curr" in st["limit"] for st in b29["samples"][0]["steps"]),
          "恒流恒压工步写入 Stop_Curr")

    xml = sl.xml_for(p, s0)
    check(xml.startswith('<?xml version="1.0" encoding="utf-8"?>\r\n<!-- OFFLINE REVIEW ONLY.'),
          "XML 带离线审核标记和 CRLF")
    check('<SCQ Value="3069"' in xml and '<SCQ_F Value="3.069000e-5"' in xml, "XML 写入质量和科学计数")
    check('Guid="00000000-0000-4000-8000-000000000000"' not in xml, "XML 重生成 Guid")
    check('date="00000000000000"' not in xml, "XML 重生成 date")
    check('<Curr Value="0.614"' in xml and '<Rate Value="1"' in xml, "XML 写入正式循环电流倍率")
    check('<Cycle_Count Value="2000"' in xml, "XML 写入循环次数")
    p73 = catalog["by_id"]["P073"]
    expect_error(lambda: sl.xml_for(p73, sl.compute({"source": p73, "legs": p73["legs"]}, "NCM-001,2.979")["samples"][0]),
                 "v17 工步不支持 XML", "仅支持预览")

    csv = sl.csv_for(batch)
    check(csv.startswith("\ufeff\"样品编号\""), "CSV 带 BOM 和表头")
    check('"LCO-001","3.069","","LCO","200","3","4.7"' in csv, "CSV 样品行")
    check('"仅供离线核对"' in csv, "CSV 状态列")

    print("-" * 50)
    print(f"通过 {COUNT - len(FAILS)} 项，失败 {len(FAILS)} 项")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
