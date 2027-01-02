#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告数据集选择：目录 / 校验 / report_start 传参 / 产物按测试号命名。"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from _bootstrap import APP_DIR  # noqa: E402

import data_contract
import report_datasets
import reports_service
import ui_ai
from selftest_console import Checker

BAR = "=" * 66


def _make(root: Path, specs) -> Path:
    data = root / "data"
    data.mkdir(parents=True, exist_ok=True)
    lines = []
    for channel, testid, finished, cycles in specs:
        ddir = data / f"channel={channel}" / f"testid={testid}"
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / "progress.json").write_text(json.dumps({
            "testid": testid, "rows_collected": 1, "total_on_device": 1,
            "finished": finished, "updated_at": "2026-12-20T10:00:00",
        }), encoding="utf-8")
        lines.append(json.dumps({
            "key": f"{channel}|{testid}", "channel": channel,
            "testid": testid, "barcode": "",
            "collected_at": "2026-12-20T10:00:00",
            "upload_complete": finished, "dir": str(ddir),
            "soh": {"available": True, "cycle_count": cycles},
        }, ensure_ascii=False))
    (data / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return data


def test_catalog_and_tags(c: Checker) -> None:
    root = Path(tempfile.mkdtemp(prefix="rep_ds_cat_"))
    try:
        data = _make(root, [
            ("27-188-10-3", "447", True, 10),
            ("27-214-10-3", "447", True, 12),
        ])
        items = report_datasets.catalog(data)
        ids = {x["dataset_id"] for x in items}
        c.ok("neware_bts_188:27-188-10-3:447" in ids
             and "neware_bts_214:27-214-10-3:447" in ids,
             "★ 跨设备同短通道/同 testid 是两份不同数据集", str(ids))
        c.ok(report_datasets.dataset_tag("neware_bts_188:27-188-10-3:447")
             == "188-10-3t447"
             and report_datasets.dataset_tag("neware_bts_214:27-214-10-3:447")
             == "214-10-3t447",
             "★ 产物名片段带设备号与测试号，不撞名")
        cards = report_datasets.device_cards(data)
        by_id = {x["instrument_id"]: x for x in cards}
        c.ok(by_id["neware_bts_188"]["selectable"] is True,
             "★ 有数据集的设备卡片可选")
        c.ok(by_id["neware_bts_214"]["selectable"] is True,
             "★ 214 设备卡片也可选")
        c.ok(by_id["donghua"]["supported"] is True
             and by_id["donghua"]["selectable"] is False
             and "暂未接入" not in by_id["donghua"]["reason"]
             and "还没有东华数据" in by_id["donghua"]["reason"],
             "★ 东华卡片按真实能力显示（无数据时不可选并说明还没有东华数据）")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_validation(c: Checker) -> None:
    root = Path(tempfile.mkdtemp(prefix="rep_ds_val_"))
    try:
        data = _make(root, [
            ("27-188-10-1", "447", True, 10),
            ("27-188-10-2", "448", True, 10),
            ("27-188-10-3", "449", False, 4),
            ("27-188-10-4", "450", True, 0),
        ])
        a = "neware_bts_188:27-188-10-1:447"
        b = "neware_bts_188:27-188-10-2:448"
        c3 = "neware_bts_188:27-188-10-3:449"
        d0 = "neware_bts_188:27-188-10-4:450"
        ok, msg = reports_service.validate_report_choice(data, a, b)
        c.ok(ok is True, "★ 两份已结束数据集校验通过", msg)
        ok, msg = reports_service.validate_report_choice(data, "10-1", "10-2")
        c.ok(ok is False and "dataset_id" in msg, "★★ 只给通道名被拒", msg)
        ok, msg = reports_service.validate_report_choice(data, a, a)
        c.ok(ok is False and "重复" in msg, "★★ 同一数据集重复被拒", msg)
        ok, msg = reports_service.validate_report_choice(data, a, c3)
        c.ok(ok is False and "未完成" in msg, "★★ 未完成数据集未确认被拒", msg)
        ok, msg = reports_service.validate_report_choice(
            data, a, c3, allow_unfinished=True)
        c.ok(ok is True, "★ 未完成数据集确认后允许", msg)
        ok, msg = reports_service.validate_report_choice(data, a, d0)
        c.ok(ok is False and "0" in msg, "★ 0 圈数据集被拒", msg)
        ok, msg = reports_service.validate_report_choice(
            data, a, "neware_bts_188:27-188-10-2:999")
        c.ok(ok is False and "不存在" in msg, "★ 不存在的数据集被拒", msg)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_start_and_naming(c: Checker) -> None:
    root = Path(tempfile.mkdtemp(prefix="rep_ds_start_"))
    try:
        data = _make(root, [
            ("27-188-10-1", "447", True, 10),
            ("27-188-10-2", "448", True, 10),
            ("27-188-10-3", "449", True, 10),
            ("27-188-10-4", "450", True, 10),
        ])
        share = root / "share"
        (share / "报告任务").mkdir(parents=True)
        (share / "报告任务-正式数据集").mkdir(parents=True)
        captured = root / "args.txt"
        script = share / "换通道出报告.sh"
        script.write_text(
            "#!/bin/sh\nprintf '%s|%s|%s|%s|%s\\n' \"$1\" \"$2\" \"$3\" \"$CH_C\" \"$CH_D\" > '"
            + str(captured).replace("'", "'\\''") + "'\n",
            encoding="utf-8")
        try:
            os.chmod(script, 0o755)
        except OSError:
            pass
        ds = [f"neware_bts_188:27-188-10-{i}:{446 + i}" for i in (1, 2, 3, 4)]
        canon = share / "报告任务-正式数据集" / (
            "SOH分析报告_188-10-1t447_vs_188-10-2t448_vs_188-10-3t449_vs_188-10-4t450.html")
        canon.write_text("<html>old</html>", encoding="utf-8")
        ok, msg = reports_service.report_start(
            data, share, ds[0], ds[1], "auto", ds[2], ds[3])
        c.ok(ok is True, "★ report_start 接受四份 dataset_id", msg)
        for _ in range(50):
            if captured.exists():
                break
            time.sleep(0.1)
        c.ok(captured.exists() and captured.read_text(encoding="utf-8").strip()
             == f"{ds[0]}|{ds[1]}|auto|{ds[2]}|{ds[3]}",
             "★★ 入口脚本收到的是四份 dataset_id（C/D 经环境变量）",
             captured.read_text(encoding="utf-8") if captured.exists() else "未执行")
        st = reports_service.report_state(data)
        c.ok(st.get("ds_a") == ds[0] and st.get("ds_b") == ds[1]
             and st.get("ch_a") == "10-1",
             "★ 状态保存 dataset_id（并保留短通道展示字段）", str(st)[:140])
        arcs = list((share / "报告任务-正式数据集").glob(
            "SOH分析报告_188-10-1t447_vs_*_[0-9]*.html"))
        c.ok(len(arcs) >= 1
             and any("188-10-3t449" in p.name for p in arcs),
             "★ 归档按带测试号的文件名匹配并保留历史", str([p.name for p in arcs]))
        name = ("SOH分析报告_188-10-1t447_vs_188-10-2t448.html")
        (share / "报告任务" / name).write_text("<html>x</html>", encoding="utf-8")
        c.ok(reports_service.find_report(share, "188-10-1t447", "188-10-2t448")
             == share / "报告任务" / name,
             "★ /report/file 的产物名片段可精确定位新命名报告")
        c.ok(ui_ai._report_link(name)
             == "/report/file?a=188-10-1t447&amp;b=188-10-2t448",
             "★ 报告页链接保留测试号片段", ui_ai._report_link(name))
        c.ok(data_contract.is_valid_dataset_id(ds[0]),
             "★ dataset_id 格式合法")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    c = Checker()
    print(BAR); print("① 数据集目录与命名"); print(BAR)
    test_catalog_and_tags(c)
    print(BAR); print("② 报告选择校验"); print(BAR)
    test_validation(c)
    print(BAR); print("③ report_start 传参与产物定位"); print(BAR)
    test_start_and_naming(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
