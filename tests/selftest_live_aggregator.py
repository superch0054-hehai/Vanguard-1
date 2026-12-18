#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_aggregator.py 的离线测试（S1-5）：合并、补空行、原子写、热启动、并发。

硬性断言（计划 S1-5）：只发布 188 → 8 行、`instruments==["neware_bts_188"]`；
activate+publish 214 → 88 行、`channels[8]["slot"]=="1-1"`、全部有 `snapshotAt`；
同内容重复发布 → `st_mtime_ns` 不变；2 线程各 100 次发布 + 主线程每 1ms
`json.loads` → 零 `JSONDecodeError`、恒 88 行。
"""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _bootstrap import ROOT  # noqa: E402,F401

import collector
import grid_live
import instruments
import live_aggregator
from live_aggregator import LiveAggregator, get_aggregator, publish_rows
from selftest_collector import FakeTransport

LEGACY = grid_live.LEGACY_INSTRUMENT_ID
INSTRUMENT_214 = "neware_bts_214"
CHANNELS_214 = list(instruments.derive_channels(27, 214, 10, 8))
SLOTS_214 = [ch.split("-", 2)[2] for ch in CHANNELS_214]
COLLISION_IDS = (244, 263, 264, 265, 266, 345)

SPECS = [
    instruments.legacy_spec(grid_live.LIVE_CHANNELS),
    instruments.InstrumentSpec(
        instrument_id=INSTRUMENT_214,
        label="新威 214 80 通道",
        kind="neware_bts",
        host="10.201.38.28",
        port=502,
        legacy=False,
        collect="none",
        channels=tuple(CHANNELS_214),
        devid=214,
        devtype=27,
        subdevices=10,
        channels_per_subdevice=8,
        live_interval=5.0,
    ),
]


def legacy_rows(testids=None) -> list[dict]:
    rows = []
    for index, channel in enumerate(grid_live.LIVE_CHANNELS):
        row = grid_live.empty_snapshot(channel)
        row.update(deviceStatus="working", status="running", volt=3.7,
                   curr=0.001, testId=(str(testids[index]) if testids else str(282 + index)))
        rows.append(row)
    return rows


def rows_214(testids=None) -> list[dict]:
    rows = []
    for index, (channel, slot) in enumerate(zip(CHANNELS_214, SLOTS_214)):
        row = grid_live.empty_snapshot(channel)
        row.update(deviceStatus="working", status="running", volt=3.7,
                   slot=slot, testId=(str(testids[index]) if testids else str(200 + index)))
        rows.append(row)
    return rows


def load(data_dir) -> dict:
    return json.loads((Path(data_dir) / "grid_live.json").read_text(encoding="utf-8"))


class LiveAggregatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)

    # -- 只发布老 8 路 ------------------------------------------------------

    def test_only_legacy_publishes_eight_rows(self):
        publish_rows(self.data_dir, legacy_rows()[:1])   # 只给 1 行，也应补足 8 行
        payload = load(self.data_dir)
        self.assertEqual(payload["schema_version"], 2)
        self.assertEqual(payload["source"], "collector")
        self.assertEqual(payload["stale_after_s"], 30)
        self.assertTrue(payload["updated_at"])
        self.assertEqual(len(payload["channels"]), 8)
        self.assertEqual([row["channel"] for row in payload["channels"]],
                         list(grid_live.LIVE_CHANNELS))
        self.assertEqual([block["instrument_id"] for block in payload["instruments"]],
                         [LEGACY])
        self.assertTrue(all(block["connected"] for block in payload["instruments"]))
        self.assertEqual(payload["instruments"][0]["rows"], 8)

    # -- activate 过的设备才补空行 ------------------------------------------

    def test_activate_214_then_publish_merges_88_rows(self):
        aggregator = get_aggregator(self.data_dir)
        aggregator.activate(INSTRUMENT_214, CHANNELS_214)
        publish_rows(self.data_dir, legacy_rows())
        aggregator.publish(INSTRUMENT_214, rows_214())

        payload = load(self.data_dir)
        channels = payload["channels"]
        self.assertEqual(len(channels), 88)
        self.assertEqual([row["channel"] for row in channels[:8]],
                         list(grid_live.LIVE_CHANNELS))
        self.assertEqual(channels[8]["slot"], "1-1")
        self.assertEqual(channels[8]["channel"], "27-214-1-1")
        self.assertEqual({row["instrument_id"] for row in channels[:8]}, {LEGACY})
        self.assertEqual({row["instrument_id"] for row in channels[8:]}, {INSTRUMENT_214})
        self.assertTrue(all(row.get("snapshotAt") for row in channels))
        self.assertEqual({block["instrument_id"] for block in payload["instruments"]},
                         {LEGACY, INSTRUMENT_214})

    def test_mark_disconnected_keeps_rows_and_sets_flag(self):
        aggregator = LiveAggregator(self.data_dir, SPECS)
        aggregator.activate(INSTRUMENT_214, CHANNELS_214)
        aggregator.publish(INSTRUMENT_214, rows_214())
        aggregator.mark_disconnected(INSTRUMENT_214,
                                     "NewareError: No route to host")
        payload = load(self.data_dir)
        block = next(b for b in payload["instruments"]
                     if b["instrument_id"] == INSTRUMENT_214)
        self.assertFalse(block["connected"])
        self.assertIn("No route to host", block["error"])
        # 行不删：页面要能看到最后一份是多少
        self.assertEqual(
            len([r for r in payload["channels"]
                 if r["instrument_id"] == INSTRUMENT_214]), 80)
        # 重新 publish → connected 回 true、error 清掉
        aggregator.publish(INSTRUMENT_214, rows_214())
        payload = load(self.data_dir)
        block = next(b for b in payload["instruments"]
                     if b["instrument_id"] == INSTRUMENT_214)
        self.assertTrue(block["connected"])
        self.assertEqual(block["error"], "")

    def test_activated_214_with_partial_rows_is_padded(self):
        aggregator = LiveAggregator(self.data_dir, SPECS)
        aggregator.activate(INSTRUMENT_214, CHANNELS_214)
        aggregator.publish(INSTRUMENT_214, rows_214()[:75])
        channels = load(self.data_dir)["channels"]
        self.assertEqual(len(channels), 80)
        self.assertEqual([row["channel"] for row in channels], CHANNELS_214)
        self.assertEqual(channels[-1]["deviceStatus"], "unknown")

    # -- 内容没变就不重写 ---------------------------------------------------

    def test_identical_publish_does_not_touch_file(self):
        aggregator = LiveAggregator(self.data_dir, SPECS)
        rows = legacy_rows()
        aggregator.publish(LEGACY, rows)
        # 固定时间源，保证两次发布的字节完全一致（snapshotAt/updated_at 同值）。
        origin = live_aggregator._iso_now
        live_aggregator._iso_now = lambda: "2026-11-25T13:20:05+08:00"
        try:
            aggregator.publish(LEGACY, rows)
            path = self.data_dir / "grid_live.json"
            stamp = path.stat().st_mtime_ns
            aggregator.publish(LEGACY, rows)
            self.assertEqual(path.stat().st_mtime_ns, stamp)
        finally:
            live_aggregator._iso_now = origin

    # -- 并发：读者永远看到完整 JSON、恒 88 行 ------------------------------

    def test_two_writers_never_expose_partial_json(self):
        aggregator = LiveAggregator(self.data_dir, SPECS)
        aggregator.activate(LEGACY, list(grid_live.LIVE_CHANNELS))
        aggregator.activate(INSTRUMENT_214, CHANNELS_214)
        aggregator.publish(LEGACY, legacy_rows())
        aggregator.publish(INSTRUMENT_214, rows_214())
        path = self.data_dir / "grid_live.json"

        errors: list[str] = []

        def publisher(instrument_id, rows):
            try:
                for _ in range(100):
                    aggregator.publish(instrument_id, rows)
            except Exception as exc:      # noqa: BLE001 —— 线程里的异常要带回主线程
                errors.append(f"{instrument_id}: {type(exc).__name__}: {exc}")

        threads = [
            threading.Thread(target=publisher, args=(LEGACY, legacy_rows())),
            threading.Thread(target=publisher, args=(INSTRUMENT_214, rows_214())),
        ]
        for thread in threads:
            thread.start()

        reads = 0
        while any(thread.is_alive() for thread in threads):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                errors.append(f"JSONDecodeError: {exc}")
                break
            if len(payload["channels"]) != 88:
                errors.append(f"行数 {len(payload['channels'])} != 88")
                break
            reads += 1
            time.sleep(0.001)
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertGreater(reads, 0)
        self.assertEqual(len(load(self.data_dir)["channels"]), 88)

    # -- 6 个碰撞号：两台设备同号，行身份不串 -------------------------------

    def test_collision_ids_keep_instrument_identity(self):
        aggregator = LiveAggregator(self.data_dir, SPECS)
        aggregator.publish(LEGACY, legacy_rows(testids=COLLISION_IDS + (282, 283)))
        new_rows = rows_214()
        for index, row in enumerate(new_rows):
            row["testId"] = str(500 + index)      # 避开碰撞号段，再显式制造同号
        for index, testid in enumerate(COLLISION_IDS):
            new_rows[index]["testId"] = str(testid)
        aggregator.publish(INSTRUMENT_214, new_rows)

        channels = load(self.data_dir)["channels"]
        self.assertEqual(len(channels), 88)
        for row in channels:
            expected = (LEGACY if str(row["channel"]).startswith("27-188-")
                        else INSTRUMENT_214)
            self.assertEqual(row["instrument_id"], expected, row["channel"])
        for testid in COLLISION_IDS:
            for instrument_id in (LEGACY, INSTRUMENT_214):
                hits = [row for row in channels
                        if row["instrument_id"] == instrument_id
                        and row.get("testId") == str(testid)]
                self.assertEqual(len(hits), 1, (testid, instrument_id))

    # -- 热启动：重启后另一台设备的行还在 -----------------------------------

    def test_hot_start_keeps_other_instrument_rows(self):
        first = LiveAggregator(self.data_dir, SPECS)
        first.publish(INSTRUMENT_214, rows_214())

        # 手工塞一行“注册表外”的设备：重启时不应被加载。
        payload = load(self.data_dir)
        payload["channels"].append({
            "channel": "27-999-1-1",
            "instrument_id": "neware_bts_999",
            "snapshotAt": payload["updated_at"],
        })
        path = self.data_dir / "grid_live.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")

        second = LiveAggregator(self.data_dir, SPECS)   # 新对象 = 模拟进程重启
        second.publish(LEGACY, legacy_rows())

        merged = load(self.data_dir)
        channels = merged["channels"]
        self.assertEqual(len(channels), 88)
        self.assertNotIn("neware_bts_999",
                         {row.get("instrument_id") for row in channels})
        self.assertEqual(sum(1 for row in channels
                             if row["instrument_id"] == INSTRUMENT_214), 80)
        self.assertEqual([row["channel"] for row in channels[:8]],
                         list(grid_live.LIVE_CHANNELS))
        self.assertEqual({block["instrument_id"] for block in merged["instruments"]},
                         {LEGACY, INSTRUMENT_214})
        by_channel = {row["channel"]: row for row in channels}
        self.assertEqual(by_channel["27-214-1-1"]["slot"], "1-1")
        self.assertEqual(by_channel["27-214-10-8"]["slot"], "10-8")


class CollectorPublishDelegationTests(unittest.TestCase):
    """S1-7：collector 的两个写点走聚合器，失败回退单设备 v1。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)

    def make_collector(self, fake=None):
        from neware_client import NewareClient

        fake = fake or FakeTransport()
        cfg = collector.Config(
            host="1.2.3.4",
            channels=["27-188-10-2"],
            data_dir=self.data_dir,
            poll_interval=0,
            settle_seconds=0.0,
            max_wait_upload=5,
        )
        col = collector.Collector(cfg)
        col.transport = fake
        col.client = NewareClient(fake, 5.0)
        col.channels = [collector.parse_channel("27-188-10-2")]
        col.collected = set()
        return col

    def load(self) -> dict:
        path = self.data_dir / "grid_live.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_live_pass_publishes_v2_via_aggregator(self):
        col = self.make_collector()
        self.assertIs(col.live_pass(), True)

        payload = self.load()
        self.assertEqual(payload["schema_version"], 2)
        self.assertEqual(payload["source"], "collector")
        channels = payload["channels"]
        self.assertEqual(len(channels), 8)
        self.assertEqual([row["channel"] for row in channels],
                         list(grid_live.LIVE_CHANNELS))

    def test_live_pass_falls_back_to_v1_when_aggregator_fails(self):
        col = self.make_collector()
        with patch.object(live_aggregator, "publish_rows",
                          side_effect=RuntimeError("boom")):
            self.assertIs(col.live_pass(), True)

        payload = self.load()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["source"], "collector")
        self.assertEqual(len(payload["channels"]), 8)
        self.assertEqual([row["channel"] for row in payload["channels"]],
                         list(grid_live.LIVE_CHANNELS))

    def test_empty_inquire_keeps_status_only_snapshot(self):
        fake = FakeTransport()
        fake.empty_inquire = True
        col = self.make_collector(fake)
        # 全空实时值不算有效快照（不冒充），但状态段已经先落盘。
        self.assertIs(col.live_pass(), False)

        channels = self.load()["channels"]
        self.assertEqual(len(channels), 8)
        self.assertTrue(all(row.get("statusAt") for row in channels))
        self.assertTrue(all(row.get("valuesAt") is None for row in channels))


if __name__ == "__main__":
    unittest.main()
