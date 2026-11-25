#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""channel_test_ledger.py 的离线测试：去重、后写覆盖、坏行容忍、碰撞号。"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402,F401

from channel_test_ledger import ChannelTestLedger

TZ = timezone(timedelta(hours=8))
T0 = datetime(2026, 11, 25, 13, 20, 4, tzinfo=TZ)
COLLISION_IDS = (244, 263, 264, 265, 266, 345)


class ChannelTestLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "channel_tests.jsonl"

    def make(self, instrument_id="neware_bts_214"):
        return ChannelTestLedger(self.path, instrument_id)

    def note(self, ledger, channel="27-214-1-1", testid="332", *,
             status="working", uploaded=0, complete=False, barcode=None,
             now=T0):
        return ledger.note(channel, testid, status=status, uploaded=uploaded,
                           complete=complete, barcode=barcode, now=now)

    def line_count(self):
        if not self.path.exists():
            return 0
        return len(self.path.read_text(encoding="utf-8").splitlines())

    # -- 去重 --------------------------------------------------------------

    def test_same_testid_twice_writes_one_row(self):
        ledger = self.make()
        self.assertTrue(self.note(ledger))
        self.assertFalse(self.note(ledger, now=T0 + timedelta(seconds=5)))
        rows = ledger.load()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["testid"], "332")
        self.assertEqual(rows[0]["first_seen_at"], T0.isoformat(timespec="seconds"))
        self.assertEqual(self.line_count(), 1)

    def test_new_testid_appends_second_row(self):
        ledger = self.make()
        self.assertTrue(self.note(ledger, testid="332"))
        self.assertTrue(self.note(ledger, testid="333", now=T0 + timedelta(minutes=5)))
        rows = ledger.load()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["testid"] for row in rows}, {"332", "333"})

    def test_status_change_appends_and_keeps_first_seen(self):
        ledger = self.make()
        self.assertTrue(self.note(ledger, status="working"))
        self.assertFalse(self.note(ledger, status="working",
                                   now=T0 + timedelta(hours=1)))
        self.assertTrue(self.note(ledger, status="finish",
                                  now=T0 + timedelta(hours=2)))
        rows = ledger.load()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "finish")
        self.assertEqual(rows[0]["first_seen_at"],
                         T0.isoformat(timespec="seconds"))
        self.assertEqual(self.line_count(), 2)

    def test_daily_refresh_appends(self):
        ledger = self.make()
        self.assertTrue(self.note(ledger))
        self.assertFalse(self.note(ledger, now=T0 + timedelta(hours=23, minutes=59)))
        self.assertTrue(self.note(ledger, now=T0 + timedelta(hours=25)))
        rows = ledger.load()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["last_seen_at"],
                         (T0 + timedelta(hours=25)).isoformat(timespec="seconds"))
        self.assertEqual(self.line_count(), 2)

    # -- 坏行容忍 ----------------------------------------------------------

    def test_trailing_half_line_is_skipped(self):
        ledger = self.make()
        self.note(ledger)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write('{"instrument_id": "neware_bts_214", "channel": "27-214-')
        rows = ledger.load()  # 不抛
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["testid"], "332")

    def test_missing_file_loads_empty_and_get_none(self):
        ledger = self.make()
        self.assertEqual(ledger.load(), [])
        self.assertIsNone(ledger.get("27-214-1-1"))

    # -- 碰撞号 ------------------------------------------------------------

    def test_six_collision_ids_across_two_devices(self):
        old = self.make("neware_bts_188")
        new = self.make("neware_bts_214")
        for testid in COLLISION_IDS:
            self.assertTrue(self.note(old, channel="27-188-10-1",
                                      testid=str(testid)))
            self.assertTrue(self.note(new, channel="27-214-1-1",
                                      testid=str(testid)))
        rows = old.load()
        self.assertEqual(len(rows), 12)
        keys = {(row["instrument_id"], row["channel"], row["testid"])
                for row in rows}
        self.assertEqual(len(keys), 12)
        for testid in COLLISION_IDS:
            self.assertIn(("neware_bts_188", "27-188-10-1", str(testid)), keys)
            self.assertIn(("neware_bts_214", "27-214-1-1", str(testid)), keys)

    # -- 后写覆盖 ----------------------------------------------------------

    def test_get_returns_latest_row_for_channel(self):
        ledger = self.make()
        self.note(ledger, testid="332", barcode="OLD")
        self.note(ledger, testid="333", barcode="NEW",
                  now=T0 + timedelta(minutes=5))
        latest = ledger.get("27-214-1-1")
        self.assertIsNotNone(latest)
        self.assertEqual(latest["testid"], "333")
        self.assertEqual(latest["barcode"], "NEW")
        self.assertIsNone(ledger.get("27-214-9-9"))

    def test_jsonl_rows_are_valid_after_dedup(self):
        ledger = self.make()
        self.note(ledger, status="working", uploaded=10)
        self.note(ledger, status="finish", uploaded=20, complete=True,
                  barcode="BC-001", now=T0 + timedelta(minutes=10))
        rows = ledger.load()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["uploaded"], 20)
        self.assertTrue(row["complete"])
        self.assertEqual(row["barcode"], "BC-001")
        # 文件里两行都必须是合法 JSON（追加，而不是原地改）。
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            json.loads(line)


if __name__ == "__main__":
    unittest.main()
