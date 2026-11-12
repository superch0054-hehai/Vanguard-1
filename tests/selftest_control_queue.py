#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""control_queue.py 的离线测试：不连接设备，只测请求/结果/安全闸。"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import control_queue as cq

GOOD = {
    "channel": "27-188-10-6",
    "action": "light_on",
    "confirm": True,
    "confirmChannel": "27-188-10-6",
}


class ControlQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enable = self.root / ".control_enabled"
        self.audit = self.root / "control.log"
        self._enable = cq.ENABLE_FILE
        self._audit = cq.AUDIT_LOG
        cq.ENABLE_FILE = self.enable
        cq.AUDIT_LOG = self.audit
        self.enable.touch()

    def tearDown(self):
        cq.ENABLE_FILE = self._enable
        cq.AUDIT_LOG = self._audit

    def submit(self, payload=None, client="127.0.0.1"):
        return cq.submit(self.root, payload or GOOD, client=client)

    def read_request(self, rid):
        return json.loads(
            (self.root / "control_queue" / f"{rid}.json").read_text(encoding="utf-8"))

    def test_whitelist_and_actions(self):
        self.assertEqual(
            cq.CONTROL_CHANNELS,
            ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
             "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8"))
        self.assertEqual(
            set(cq.CONTROL_ACTIONS),
            {"light_on", "light_off", "clearflag", "resetalarm"})

    def test_all_eight_channels_accepted_ninth_rejected(self):
        """10-5 以前根本不在白名单里；10-9 必须仍然拒绝。"""
        for i in range(1, 9):
            channel = f"27-188-10-{i}"
            req = cq.submit(self.root, dict(GOOD, channel=channel,
                                            confirmChannel=channel))
            self.assertEqual(req["channel"], channel)
        with self.assertRaises(cq.ControlRequestError):
            cq.submit(self.root, dict(GOOD, channel="27-188-10-9",
                                      confirmChannel="27-188-10-9"))

    def test_submit_writes_atomic_request_and_audit(self):
        req = self.submit(client="192.168.1.23")
        self.assertTrue(cq.ID_RE.fullmatch(req["id"]))
        self.assertEqual(req["channel"], GOOD["channel"])
        self.assertEqual(req["action"], GOOD["action"])
        self.assertEqual(req["state"], "queued")
        self.assertEqual(req["source"], "web")
        self.assertEqual(req["client"], "192.168.1.23")
        on_disk = self.read_request(req["id"])
        self.assertEqual(on_disk["id"], req["id"])
        rows = [json.loads(x) for x in self.audit.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["event"], "submitted")
        self.assertEqual(rows[-1]["channel"], GOOD["channel"])
        self.assertEqual(rows[-1]["client"], "192.168.1.23")

    def test_disabled_refuses_and_does_not_write_queue(self):
        self.enable.unlink()
        with self.assertRaises(cq.ControlRequestError) as ctx:
            self.submit()
        self.assertIn("控制功能未使能", str(ctx.exception))
        self.assertFalse((self.root / "control_queue").exists())
        rows = [json.loads(x) for x in self.audit.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["event"], "refused")

    def test_rejects_wrong_channel_action_or_confirmation(self):
        bad_channel = dict(GOOD, channel="27-188-10-9",
                           confirmChannel="27-188-10-9")
        with self.assertRaises(cq.ControlRequestError):
            self.submit(bad_channel)
        with self.assertRaises(cq.ControlRequestError):
            self.submit(dict(GOOD, action="stop"))
        with self.assertRaises(cq.ControlRequestError):
            self.submit(dict(GOOD, confirm=False))
        with self.assertRaises(cq.ControlRequestError):
            self.submit(dict(GOOD, confirmChannel="27-188-10-7"))
        self.assertEqual(len(cq.pending_requests(self.root)), 0)

    def test_queue_limit(self):
        for _ in range(cq.MAX_QUEUE):
            self.submit()
        with self.assertRaises(cq.ControlBusy):
            self.submit()
        self.assertEqual(len(cq.pending_requests(self.root)), cq.MAX_QUEUE)

    def test_expired_detection(self):
        req = self.submit()
        self.assertFalse(cq.is_expired(req, now=datetime.now()))
        old = dict(req, created_at=(datetime.now().astimezone()
                                    - timedelta(seconds=61)).isoformat(timespec="seconds"))
        self.assertTrue(cq.is_expired(old, now=datetime.now()))

    def test_finish_writes_result_and_removes_request(self):
        req = self.submit()
        result = dict(req, state="done", ok=True, ack=[{"tag": "light", "ok": True}],
                      executed_at="2026-10-24 15:00:00", error=None)
        cq.finish_request(self.root, req, result)
        self.assertFalse((self.root / "control_queue" / f"{req['id']}.json").exists())
        saved = cq.read_result(self.root, req["id"])
        self.assertEqual(saved["state"], "done")
        self.assertTrue(saved["ok"])

    def test_finish_removes_request_even_if_result_write_fails(self):
        req = self.submit()
        old = cq.write_result
        cq.write_result = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        try:
            with self.assertRaises(OSError):
                cq.finish_request(self.root, req, dict(req, state="done", ok=True))
        finally:
            cq.write_result = old
        self.assertFalse((self.root / "control_queue" / f"{req['id']}.json").exists())

    def test_status_queued_done_and_missing(self):
        req = self.submit()
        self.assertEqual(cq.status(self.root, req["id"])["state"], "queued")
        cq.finish_request(self.root, req, dict(req, state="done", ok=True))
        self.assertEqual(cq.status(self.root, req["id"])["state"], "done")
        self.assertIsNone(cq.status(self.root, "20990101-000000-aaaaaa"))

    def test_malformed_request_is_visible_to_collector(self):
        req = self.submit()
        p = self.root / "control_queue" / f"{req['id']}.json"
        p.write_text("{bad json", encoding="utf-8")
        rows = cq.pending_requests(self.root)
        self.assertEqual(len(rows), 1)
        self.assertIn("_invalid", rows[0])

    def test_prune_keeps_latest_100_results(self):
        for _ in range(105):
            rid = cq.make_id()
            cq.write_result(self.root, {
                "id": rid, "channel": GOOD["channel"], "action": "light_on",
                "state": "done", "ok": True, "ack": [], "executed_at": "x",
                "created_at": "x", "expires_after_s": 60, "source": "web",
                "client": "test", "error": None,
            })
        cq.prune_results(self.root)
        self.assertEqual(len(list((self.root / "control_results").glob("*.json"))), 100)


if __name__ == "__main__":
    unittest.main()
