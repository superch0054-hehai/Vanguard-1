#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""grid_live 读取 v2（S1-6）：先钉住 v1 冻结基线，再验证 v2 的按设备取行/按行判过期。

基线是 `tests/make_grid_live_baseline.py` 在 **改 grid_live.py 之前** 冻结的
四组输入 + 各自输出（`fixtures/grid_live_v1_baseline.json`）。这里逐字符比对
`json.dumps(..., sort_keys=True, ensure_ascii=False)`，任一字段、文案、顺序变化立刻红。

签名约定：`read_snapshots` 的前两个参数**必须**是 `data_dir` / `now`
（老调用方按位置传），第三个参数是 S1-6 新增的 `instrument_id`。
"""

import inspect
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from _bootstrap import TEST_DIR

import grid_live

BASELINE = json.loads(
    (TEST_DIR / "fixtures" / "grid_live_v1_baseline.json").read_text(encoding="utf-8"))
NOW = BASELINE["frozen_at_now"]
LEGACY_INSTRUMENT_ID = "neware_bts_188"
INSTRUMENT_214 = "neware_bts_214"

SLOTS_214 = [f"{subdevid}-{chlid}"
             for subdevid in range(1, 11) for chlid in range(1, 9)]
CHANNELS_214 = [f"27-214-{slot}" for slot in SLOTS_214]


def dumps(rows) -> str:
    return json.dumps(rows, sort_keys=True, ensure_ascii=False)


def iso(offset_s: float) -> str:
    return datetime.fromtimestamp(NOW - offset_s).astimezone().isoformat(timespec="seconds")


def row(channel, instrument_id, *, slot=None, snapshot_at=None, **fields):
    result = grid_live.empty_snapshot(channel)
    result.update(instrument_id=instrument_id, slot=slot, snapshotAt=snapshot_at)
    result.update(fields)
    return result


def v2_payload(*, legacy_age: float = 3.0, age_214: float = 3.0,
               legacy_channels=None) -> dict:
    """8 条老设备行 + 80 条 214 行，模拟聚合器发布的 v2 文件。"""
    channels = [
        row(ch, LEGACY_INSTRUMENT_ID, snapshot_at=iso(legacy_age),
            deviceStatus="working", status="running", testId="282")
        for ch in (grid_live.LIVE_CHANNELS if legacy_channels is None
                   else legacy_channels)
    ]
    channels += [
        row(ch, INSTRUMENT_214, slot=slot, snapshot_at=iso(age_214),
            deviceStatus="working", status="running", testId=str(200 + index))
        for index, (ch, slot) in enumerate(zip(CHANNELS_214, SLOTS_214))
    ]
    return {
        "schema_version": 2,
        "source": "collector",
        "updated_at": iso(3),
        "stale_after_s": 30,
        "instruments": [
            {"instrument_id": LEGACY_INSTRUMENT_ID, "label": "新威 BTS 8 通道",
             "host": "10.201.47.169", "rows": 8, "published_at": iso(legacy_age),
             "connected": True},
            {"instrument_id": INSTRUMENT_214, "label": "新威 214 80 通道",
             "host": "10.201.38.28", "rows": 80, "published_at": iso(age_214),
             "connected": True},
        ],
        "channels": channels,
    }


class V1BaselineTests(unittest.TestCase):
    """改动 grid_live.py 前后都必须通过的部分：v1 行为一字不变。"""

    def test_frozen_cases_match_byte_for_byte(self):
        self.assertEqual(sorted(BASELINE["cases"]),
                         ["fresh", "missing_file", "single_no_version", "stale"])
        with tempfile.TemporaryDirectory() as tmp:
            for name, case in sorted(BASELINE["cases"].items()):
                with self.subTest(case=name):
                    data_dir = Path(tmp) / name
                    data_dir.mkdir()
                    if case["input"] is not None:
                        (data_dir / "grid_live.json").write_text(
                            json.dumps(case["input"], ensure_ascii=False),
                            encoding="utf-8")
                    rows = grid_live.read_snapshots(data_dir, now=NOW)
                    self.assertEqual(dumps(rows), dumps(case["output"]))

    def test_signature_first_two_params_and_instrument_id_third(self):
        # 前两参是老的定位参数（放错位置会顶掉已调用方）；第三参才是 instrument_id。
        names = list(inspect.signature(grid_live.read_snapshots).parameters)
        self.assertEqual(names[:2], ["data_dir", "now"])
        self.assertEqual(names[2:], ["instrument_id"])


class V2ReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)

    def write(self, payload):
        (self.data_dir / "grid_live.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_default_returns_eight_legacy_rows(self):
        self.write(v2_payload())
        rows = grid_live.read_snapshots(self.data_dir, now=NOW)
        self.assertEqual(len(rows), 8)
        self.assertEqual([r["channel"] for r in rows], list(grid_live.LIVE_CHANNELS))
        self.assertEqual({r["instrument_id"] for r in rows}, {LEGACY_INSTRUMENT_ID})
        self.assertTrue(all(r["stale"] is False for r in rows))

    def test_214_returns_eighty_rows_in_file_order(self):
        self.write(v2_payload())
        rows = grid_live.read_snapshots(self.data_dir, now=NOW,
                                        instrument_id=INSTRUMENT_214)
        self.assertEqual(len(rows), 80)
        self.assertEqual(rows[0]["channel"], "27-214-1-1")
        self.assertEqual(rows[0]["slot"], "1-1")
        self.assertEqual(rows[-1]["channel"], "27-214-10-8")
        self.assertEqual(rows[-1]["slot"], "10-8")
        self.assertEqual({r["instrument_id"] for r in rows}, {INSTRUMENT_214})

    def test_unknown_instrument_returns_empty(self):
        self.write(v2_payload())
        self.assertEqual(grid_live.read_snapshots(
            self.data_dir, now=NOW, instrument_id="neware_bts_999"), [])

    def test_staleness_is_per_row_within_same_file(self):
        # 同一份文件：214 的行 120 秒前，老 8 行 3 秒前 —— 各判各的。
        self.write(v2_payload(legacy_age=3.0, age_214=120.0))
        legacy = grid_live.read_snapshots(self.data_dir, now=NOW)
        new = grid_live.read_snapshots(self.data_dir, now=NOW,
                                       instrument_id=INSTRUMENT_214)
        self.assertTrue(all(r["stale"] is False for r in legacy))
        self.assertTrue(all(r["status"] == "running" for r in legacy))
        self.assertTrue(all(r["stale"] is True for r in new))
        self.assertTrue(all(r["status"] == "offline" for r in new))
        expected = ("采集器忙（可能正在搬运大测试数据）："
                    "快照已过期，最近一次读取在 120 秒前")
        self.assertTrue(all(r["message"] == expected for r in new))

    def test_v2_legacy_pads_missing_channels(self):
        payload = v2_payload()
        payload["channels"] = [item for item in payload["channels"]
                               if item["channel"] != "27-188-10-4"]
        self.write(payload)
        rows = grid_live.read_snapshots(self.data_dir, now=NOW)
        self.assertEqual(len(rows), 8)
        self.assertEqual([r["channel"] for r in rows], list(grid_live.LIVE_CHANNELS))
        self.assertEqual(rows[3]["channel"], "27-188-10-4")
        self.assertEqual(rows[3]["deviceStatus"], "unknown")

    def test_v1_file_with_instrument_id(self):
        case = BASELINE["cases"]["fresh"]
        self.write(case["input"])
        self.assertEqual(grid_live.read_snapshots(
            self.data_dir, now=NOW, instrument_id=INSTRUMENT_214), [])
        legacy = grid_live.read_snapshots(
            self.data_dir, now=NOW, instrument_id=LEGACY_INSTRUMENT_ID)
        self.assertEqual(dumps(legacy), dumps(case["output"]))

    def test_missing_file_with_instrument_id(self):
        self.assertEqual(grid_live.read_snapshots(
            self.data_dir, now=NOW, instrument_id=INSTRUMENT_214), [])
        legacy = grid_live.read_snapshots(
            self.data_dir, now=NOW, instrument_id=LEGACY_INSTRUMENT_ID)
        self.assertEqual(len(legacy), 8)
        self.assertTrue(all(r["stale"] is True for r in legacy))


if __name__ == "__main__":
    unittest.main()
