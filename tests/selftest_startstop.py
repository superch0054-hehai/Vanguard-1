#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动/停止高风险队列 + collector 执行闸的离线测试。不连接设备。"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from _bootstrap import APP_DIR, TMP  # noqa: E402

import collector as C
import startstop_queue as Q
from neware_client import Response, parse_bts

STEP = r"D:\Program Files\NEWARE\BTSClient80\StepManager\Template\HK-cycle.xml"
BACKUP = r"D:\测试数据\黄埔\放电\20261116"
GOOD_START = {
    "channel": "27-188-10-7", "action": "start", "confirm": True,
    "confirmChannel": "27-188-10-7", "stepFile": STEP,
    "barcode": "HH-2026-0301", "backupDir": BACKUP, "fileType": "NDA",
    "batch": "NCM811-2026-11", "creator": "张三", "note": "验收用",
    "mass": "2.03", "capacity": "300", "rateMode": True,
}
GOOD_STOP = {
    "channel": "27-188-10-7", "action": "stop", "confirm": True,
    "confirmChannel": "27-188-10-7", "expectedTestId": "282",
}
GOOD_CONTINUE = {
    "channel": "27-188-10-7", "action": "continue", "confirm": True,
    "confirmChannel": "27-188-10-7", "expectedTestId": "282",
}
GOOD_PAUSE = {
    "channel": "27-188-10-7", "action": "pause", "confirm": True,
    "confirmChannel": "27-188-10-7", "expectedTestId": "282",
}


class FakeClient:
    status = "finish"
    testid = "282"
    ack_ok = True
    reservepause = ""
    pause_count = 1
    calls: list = []

    def getchlstatus(self, channels):
        return list(channels)

    @staticmethod
    def parse_status(channels):
        return [dict(devtype=27, devid=188, subdevid=10, chlid=c.chlid,
                     status=FakeClient.status,
                     reservepause=FakeClient.reservepause) for c in channels]

    def inquiredf(self, channels):
        return list(channels)

    @staticmethod
    def parse_inquiredf(channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, testid=FakeClient.testid) for c in channels]

    @staticmethod
    def _resp(tag, ok):
        raw = ('<?xml version="1.0" encoding="UTF-8" ?>\n'
               '<bts version="1.0"><cmd>%s_resp</cmd><list count="1">'
               '<%s ip="127.0.0.1" devtype="27" devid="188" subdevid="10" '
               'chlid="7">%s</%s></list></bts>'
               % (tag, tag, "ok" if ok else "false", tag)).encode("utf-8")
        return Response(f"{tag}_resp", raw.decode("utf-8"), parse_bts(raw))

    def start(self, items, dbc_can=None, backup=None, force=False):
        FakeClient.calls.append(("start", list(items), backup))
        return self._resp("start", FakeClient.ack_ok)

    def stop(self, channels):
        FakeClient.calls.append(("stop", list(channels)))
        return self._resp("stop", FakeClient.ack_ok)

    def continue_run(self, channels):
        FakeClient.calls.append(("continue", list(channels)))
        return self._resp("continue", FakeClient.ack_ok)

    def setpause(self, channels, cycleid=-1, stepid=-1, timeout=""):
        FakeClient.calls.append(("setpause", list(channels), cycleid, stepid))
        if FakeClient.ack_ok:
            FakeClient.reservepause = "1"
        return self._resp("setpause", FakeClient.ack_ok)

    def getpause(self, channels):
        FakeClient.calls.append(("getpause", list(channels)))
        items = ""
        for c in channels:
            data = ('<data cycleid="5" stepid="1" timeout="" />'
                    if FakeClient.pause_count else "")
            items += (f'<getpause ip="127.0.0.1" devtype="{c.devtype}" '
                      f'devid="{c.devid}" subdevid="{c.subdevid}" '
                      f'chlid="{c.chlid}" count="{FakeClient.pause_count}">'
                      f'{data}</getpause>')
        raw = ('<?xml version="1.0" encoding="UTF-8" ?>\n'
               '<bts version="1.0"><cmd>getpause_resp</cmd>'
               f'<list count="1">{items}</list></bts>').encode("utf-8")
        return Response("getpause_resp", raw.decode("utf-8"), parse_bts(raw))


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.audit = self.root / "startstop.log"
        self.enable = self.root / ".startstop_enabled"
        self.enable.touch()
        self._enable = Q.ENABLE_FILE
        self._audit = Q.AUDIT_LOG
        Q.ENABLE_FILE = self.enable
        Q.AUDIT_LOG = self.audit
        self.addCleanup(self._restore)

    def _restore(self):
        Q.ENABLE_FILE = self._enable
        Q.AUDIT_LOG = self._audit

    def submit(self, payload):
        return Q.submit(self.root, payload)

    def collector(self, client):
        col = C.Collector.__new__(C.Collector)
        col.root = self.root
        col.client = client
        col.cfg = C.Config(dry_run=False)
        return col

    def result(self, rid):
        return Q.read_result(self.root, rid)


class QueueTests(Base):
    def test_accepts_start_and_stop(self):
        start = self.submit(GOOD_START)
        self.assertEqual(start["state"], "queued")
        self.assertEqual(start["fileType"], 0)
        self.assertEqual(start["batch"], "NCM811-2026-11")
        self.assertEqual(start["creator"], "张三")
        self.assertTrue(start["rateMode"])
        stop = self.submit(GOOD_STOP)
        self.assertEqual(stop["expectedTestId"], "282")
        cont = self.submit(GOOD_CONTINUE)
        self.assertEqual((cont["action"], cont["expectedTestId"]),
                         ("continue", "282"))
        pause = self.submit(GOOD_PAUSE)
        self.assertEqual((pause["action"], pause["expectedTestId"]),
                         ("pause", "282"))
        self.assertEqual(len(Q.pending_requests(self.root)), 4)
        events = [json.loads(x)["event"] for x in
                  self.audit.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events, ["submitted", "submitted", "submitted", "submitted"])

    def test_rejects_bad_channel_action_and_confirmation(self):
        bad = [
            dict(GOOD_START, channel="27-188-10-9", confirmChannel="27-188-10-9"),
            dict(GOOD_START, action="reboot"),
            dict(GOOD_START, confirm=False),
            dict(GOOD_START, confirmChannel="27-188-10-8"),
        ]
        for payload in bad:
            with self.assertRaises(Q.StartStopError):
                self.submit(payload)
        self.assertEqual(Q.pending_requests(self.root), [])

    def test_rejects_bad_start_params(self):
        bad = [
            dict(GOOD_START, stepFile=r"D:\x\a.dhsln"),
            dict(GOOD_START, stepFile=r"relative\a.xml"),
            dict(GOOD_START, barcode=""),
            dict(GOOD_START, backupDir="relative"),
            dict(GOOD_START, fileType="csv"),
        ]
        for payload in bad:
            with self.assertRaises(Q.StartStopError):
                self.submit(payload)
        with self.assertRaises(Q.StartStopError):
            self.submit(dict(GOOD_STOP, expectedTestId=""))

    def test_disabled_by_default(self):
        self.enable.unlink()
        with self.assertRaises(Q.StartStopError):
            self.submit(GOOD_START)
        self.assertFalse((self.root / Q.REQUEST_DIR).exists())
        row = json.loads(self.audit.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(row["event"], "refused")

    def test_expiry(self):
        req = self.submit(GOOD_STOP)
        self.assertFalse(Q.is_expired(req))
        self.assertTrue(Q.is_expired(req, datetime.now().astimezone()
                                      + timedelta(seconds=Q.EXPIRES_AFTER_S + 1)))
        self.assertEqual(Q.status(self.root, req["id"])["state"], "queued")


class CollectorTests(Base):
    def setUp(self):
        super().setUp()
        FakeClient.status = "finish"
        FakeClient.testid = "282"
        FakeClient.ack_ok = True
        FakeClient.reservepause = ""
        FakeClient.pause_count = 1
        FakeClient.calls = []

    def test_start_success_with_backup(self):
        req = self.submit(GOOD_START)
        handled = self.collector(FakeClient()).startstop_pass()
        self.assertEqual(handled, 1)
        result = self.result(req["id"])
        self.assertEqual((result["state"], result["ok"]), ("done", True))
        self.assertEqual(FakeClient.calls[0][0], "start")
        self.assertEqual(FakeClient.calls[0][2],
                         {"backupdir": BACKUP, "filetype": 0})
        self.assertFalse(list((self.root / Q.REQUEST_DIR).glob("*.json")))
        rec = Q.read_start(self.root, GOOD_START["channel"])
        self.assertEqual(rec["stepFile"], STEP)
        self.assertEqual(rec["barcode"], "HH-2026-0301")
        self.assertEqual(rec["batch"], "NCM811-2026-11")
        self.assertEqual(rec["backupDir"], BACKUP)
        self.assertTrue(rec["rateMode"])

    def test_start_refused_does_not_record_params(self):
        FakeClient.status = "working"
        self.submit(GOOD_START)
        self.collector(FakeClient()).startstop_pass()
        self.assertIsNone(Q.read_start(self.root, GOOD_START["channel"]))

    def test_read_start_falls_back_to_audit(self):
        self.submit(GOOD_START)
        self.collector(FakeClient()).startstop_pass()
        (self.root / Q.PARAMS_REL).unlink()
        rec = Q.read_start(self.root, GOOD_START["channel"])
        self.assertTrue(rec["from_audit"])
        self.assertEqual(rec["stepFile"], STEP)
        self.assertEqual(rec["barcode"], "HH-2026-0301")

    def test_start_refused_when_running(self):
        FakeClient.status = "working"
        req = self.submit(GOOD_START)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("finish/stop/protect", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_stop_success(self):
        FakeClient.status = "working"
        req = self.submit(GOOD_STOP)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual((result["state"], result["ok"]), ("done", True))
        self.assertEqual(FakeClient.calls[0][0], "stop")

    def test_stop_refused_when_test_id_changed(self):
        FakeClient.status = "working"
        FakeClient.testid = "999"
        req = self.submit(GOOD_STOP)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("测试号", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_stop_refused_when_not_running(self):
        FakeClient.status = "finish"
        req = self.submit(GOOD_STOP)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("working/pause", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_ack_false_is_done_not_ok(self):
        FakeClient.ack_ok = False
        req = self.submit(GOOD_STOP)
        FakeClient.status = "working"
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual((result["state"], result["ok"]), ("done", False))
        self.assertIn("回包", result["error"])

    def test_continue_success(self):
        FakeClient.status = "pause"
        req = self.submit(GOOD_CONTINUE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual((result["state"], result["ok"]), ("done", True))
        self.assertEqual(FakeClient.calls[0][0], "continue")

    def test_continue_refused_when_not_paused(self):
        FakeClient.status = "working"
        req = self.submit(GOOD_CONTINUE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("pause", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_continue_refused_when_test_id_changed(self):
        FakeClient.status = "pause"
        FakeClient.testid = "999"
        req = self.submit(GOOD_CONTINUE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("测试号", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_pause_success_reads_back_reservepause(self):
        FakeClient.status = "working"
        req = self.submit(GOOD_PAUSE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual((result["state"], result["ok"]), ("done", True))
        self.assertEqual(FakeClient.calls[0][0], "setpause")
        self.assertEqual(FakeClient.calls[0][2:], (-1, -1))
        # 回读也必须体现在回执里（result 的 ack 里有一条 readback）
        tags = [row.get("tag") for row in result.get("ack") or []]
        self.assertIn("readback", tags)

    def test_pause_refused_when_not_working(self):
        FakeClient.status = "finish"
        req = self.submit(GOOD_PAUSE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("working", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_pause_refused_when_test_id_changed(self):
        FakeClient.status = "working"
        FakeClient.testid = "999"
        req = self.submit(GOOD_PAUSE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("测试号", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_pause_refused_when_readback_missing(self):
        FakeClient.status = "working"
        FakeClient.pause_count = 0         # setpause 回执 ok，但 getpause 没有记录
        req = self.submit(GOOD_PAUSE)
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("getpause", result["error"])

    def test_executor_refuses_when_disabled(self):
        req = self.submit(GOOD_START)
        self.enable.unlink()
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("未使能", result["error"])
        self.assertEqual(FakeClient.calls, [])

    def test_expired_request_not_executed(self):
        req = self.submit(GOOD_START)
        path = self.root / Q.REQUEST_DIR / f"{req['id']}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["created_at"] = (datetime.now().astimezone()
                              - timedelta(seconds=Q.EXPIRES_AFTER_S + 5)
                              ).isoformat(timespec="seconds")
        path.write_text(json.dumps(data), encoding="utf-8")
        self.collector(FakeClient()).startstop_pass()
        result = self.result(req["id"])
        self.assertEqual(result["state"], "expired")
        self.assertEqual(FakeClient.calls, [])

    def test_audit_has_requested_and_executed(self):
        self.submit(GOOD_STOP)
        FakeClient.status = "working"
        self.collector(FakeClient()).startstop_pass()
        events = [json.loads(x)["event"] for x in
                  self.audit.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events, ["submitted", "requested", "executed"])


if __name__ == "__main__":
    unittest.main()
