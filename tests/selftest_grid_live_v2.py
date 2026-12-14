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
               legacy_channels=None, connected_214: bool = True,
               error_214: str = "") -> dict:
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
             "connected": connected_214, "error": error_214},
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
                    "快照已过期，最后快照在 2 分钟前")
        self.assertTrue(all(r["message"] == expected for r in new))

    def test_disconnected_device_says_not_connected(self):
        """214 连不上时不能说“采集器忙”：那是 BTS 没连上，不是搬运数据。"""
        self.write(v2_payload(age_214=763756.0, connected_214=False,
                              error_214="NewareError: No route to host"))
        rows = grid_live.read_snapshots(self.data_dir, now=NOW,
                                        instrument_id=INSTRUMENT_214)
        self.assertTrue(rows)
        self.assertTrue(all(r["stale"] is True for r in rows))
        self.assertTrue(all(r["status"] == "offline" for r in rows))
        self.assertTrue(all(r["message"].startswith("设备未连接") for r in rows))
        self.assertTrue(all("采集器忙" not in r["message"] for r in rows))
        self.assertIn("No route to host", rows[0]["message"])
        self.assertIn("8 天前", rows[0]["message"])

    def test_disconnected_error_is_one_short_line(self):
        """排查步骤是多行长文，通道卡只许放一句，否则整段塞进卡片撑坏排版。"""
        raw = ("NewareError: 10.201.38.28:502 连接被拒绝（收到 RST）"
               "——包到达了对方电脑，但该端口无人监听。可能原因：\n"
               "  1) BTS Client 没启动\n  2) API 模式没激活")
        self.write(v2_payload(age_214=763756.0, connected_214=False,
                              error_214=raw))
        message = grid_live.read_snapshots(
            self.data_dir, now=NOW, instrument_id=INSTRUMENT_214)[0]["message"]
        self.assertNotIn("\n", message)
        self.assertTrue(message.startswith("设备未连接（10.201.38.28:502"))
        self.assertIn("端口无人监听。", message)
        self.assertNotIn("可能原因", message)
        self.assertLessEqual(len(message), 78 + len("设备未连接（）；最后快照在 天前"))
        self.assertTrue(message.endswith("8 天前"))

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


class FakeClient:
    """`build_snapshot` 的最小客户端：八路 working，testid 由本类给定。"""

    def __init__(self, testid="282"):
        self.testid = testid

    def getchlstatus(self, channels):
        return list(channels)

    @staticmethod
    def parse_status(channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, status="working") for c in channels]

    def inquire(self, channels):
        return list(channels)

    @staticmethod
    def parse_inquire(channels):
        return [dict(dev=c.key + "-0", voltage="3.42", current="-0.2",
                     capacity="1.5", energy="2.4", cycle_id="7",
                     step_type="dc", barcode=None) for c in channels]

    def inquiredf(self, channels, testid=0):
        return list(channels)

    def parse_inquiredf(self, channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, testid=self.testid) for c in channels]


class BuildSnapshotDatasetTests(unittest.TestCase):
    """A2：build_snapshot 每行带 hasDataset；`empty_snapshot` 的字段集不动。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)

    def write_manifest(self, *records):
        lines = [json.dumps(r, ensure_ascii=False) for r in records]
        # 追加一行坏 JSON：manifest 是采集器追加写的，坏行必须跳过而不是整份失败。
        lines.append('{"channel": "27-188-10-1", "testid": ')
        (self.data_dir / "manifest.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def test_has_dataset_true_only_for_existing_bucket(self):
        self.write_manifest(
            {"channel": "27-188-10-1", "testid": "282",
             "soh": {"available": True, "capacity_retention_pct": 87}},
            {"channel": "27-188-10-2", "testid": "283",
             "soh": {"available": True, "capacity_retention_pct": 66}},
        )
        rows = grid_live.build_snapshot(FakeClient(testid="282"), self.data_dir)
        self.assertEqual(len(rows), 8)
        # 客户端说八路都是 t282：只有 10-1/282 真有桶。
        self.assertIs(rows[0]["hasDataset"], True)
        self.assertIs(rows[1]["hasDataset"], False)
        self.assertIs(rows[7]["hasDataset"], False)
        self.assertTrue(all(isinstance(r["hasDataset"], bool) for r in rows),
                        "hasDataset 每行都必须是 bool")
        self.assertEqual(rows[0]["soh"], 87.0, "SOH 仍按同通道同测试号取")
        self.assertIsNone(rows[1]["soh"], "10-2 的桶是 t283，不匹配 t282")

    def test_no_manifest_means_no_dataset(self):
        rows = grid_live.build_snapshot(FakeClient(), self.data_dir)
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(r["hasDataset"] is False for r in rows))

    def test_manifest_index_keys_and_soh_wrapper(self):
        self.write_manifest(
            {"channel": "27-188-10-3", "testid": "284",
             "soh": {"available": True, "capacity_retention_pct": 91}},
        )
        index = grid_live._manifest_index(self.data_dir)
        self.assertIn(("27-188-10-3", "284"), index["keys"])
        self.assertEqual(index["soh"][("27-188-10-3", "284")], 91.0)
        # 薄包装保持兼容：current_soh / 旧调用方还按 soh 映射取。
        self.assertEqual(grid_live._manifest_soh_map(self.data_dir),
                         {("27-188-10-3", "284"): 91.0})
        self.assertEqual(grid_live.current_soh(self.data_dir, "27-188-10-3", "284"),
                         91.0)

    def test_empty_snapshot_fields_do_not_gain_has_dataset(self):
        # v1 冻结基线靠 empty_snapshot 的字段集：不许在这里加字段。
        self.assertNotIn("hasDataset", grid_live.empty_snapshot("27-188-10-1"))


if __name__ == "__main__":
    unittest.main()
