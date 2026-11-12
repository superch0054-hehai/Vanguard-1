#!/usr/bin/env python3
"""离线测试：不连接设备，不发送真实控制命令。"""
import json
import tempfile
import unittest
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402
from unittest.mock import patch

import battery_grid_web as web


class Transport:
    connects = 0

    def __init__(self, host, port, timeout):
        self.host, self.port, self.timeout = host, port, timeout

    def connect(self):
        Transport.connects += 1

    def close(self):
        pass


class Client:
    state = "working"
    ack = True
    commands = []

    def __init__(self, transport, timeout):
        pass

    def getchlstatus(self, channels):
        return list(channels)

    @staticmethod
    def parse_status(channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, status=Client.state) for c in channels]

    def inquire(self, channels):
        return list(channels)

    @staticmethod
    def parse_inquire(channels):
        return [dict(dev=c.key + "-0", voltage="3.42", current="-0.2",
                     capacity="1.5", energy="2.4", cycle_id="7",
                     step_type="dc", barcode="CELL-1") for c in channels]

    def inquiredf(self, channels, testid=0):
        return list(channels)

    @staticmethod
    def parse_inquiredf(channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, testid="282") for c in channels]

    def start(self, items):
        Client.commands.append(("start", items))
        return ("start", items[0][0])

    def stop(self, channels):
        Client.commands.append(("stop", channels))
        return ("stop", channels[0])

    @staticmethod
    def parse_ack(response):
        action, c = response
        return [dict(tag=action, devtype=c.devtype, devid=c.devid,
                     subdevid=c.subdevid, chlid=c.chlid,
                     ok=Client.ack, ack="ok" if Client.ack else "false")]


class GridTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.enable = folder / "enabled"
        self.audit = folder / "audit.jsonl"
        self.service = web.GridService("fake", 502, folder, "a" * 32,
                                       self.enable, self.audit, Transport)
        self.patch = patch.object(web, "NewareClient", Client)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        Client.state = "working"
        Client.ack = True
        Client.commands.clear()
        Transport.connects = 0

    def payload(self, key="27-188-10-1", test="282"):
        return dict(confirm=True, confirmChannel=key, expectedTestId=test)

    def test_eight_real_time_snapshots_and_cache(self):
        data = self.service.snapshots()
        self.assertEqual([x["channel"] for x in data], list(web.CHANNEL_LIST))
        self.assertTrue(all(x["status"] == "running" and x["testId"] == "282" for x in data))
        self.assertEqual(data[0]["volt"], 3.42)
        self.assertIsNone(data[0]["soh"])
        self.service.snapshots()
        self.assertEqual(Transport.connects, 1)

    def test_realtime_failure_keeps_status_not_offline(self):
        with patch.object(Client, "inquire", side_effect=web.NewareError("real-time query failed")):
            data = self.service.snapshots()
        self.assertEqual(len(data), 8)
        self.assertTrue(all(row["status"] == "warn" and
                            row["deviceStatus"] == "working" and
                            row["testId"] == "282" for row in data))
        self.assertIn("实时查询失败", data[0]["message"])

    def test_connection_failure_shows_offline(self):
        with patch.object(Transport, "connect", side_effect=web.NewareError("connect timed out")):
            data = self.service.snapshots()
        self.assertTrue(all(row["status"] == "offline" and
                            "超时" in row["message"] for row in data))

    def test_soh_requires_matching_test_id(self):
        (Path(self.temp.name) / "manifest.jsonl").write_text(
            json.dumps({"channel": web.CHANNEL_LIST[0], "testid": "281",
                        "soh": {"available": True, "capacity_retention_pct": 66}}) + "\n" +
            json.dumps({"channel": web.CHANNEL_LIST[0], "testid": "282",
                        "soh": {"available": True, "capacity_retention_pct": 87}}) + "\n",
            encoding="utf-8")
        self.assertEqual(self.service.snapshots()[0]["soh"], 87.0)

    def test_controls_fail_closed_by_default(self):
        self.assertFalse(self.service.control_enabled)
        with self.assertRaises(web.Rejected):
            self.service.control("stop", web.CHANNEL_LIST[0], self.payload(), "a" * 32)
        self.assertEqual(Client.commands, [])

    def test_stop_requires_matching_test_and_device_state(self):
        self.enable.touch()
        with self.assertRaises(web.Rejected):
            self.service.control("stop", web.CHANNEL_LIST[0], self.payload(test="old"), "a" * 32)
        with self.assertRaises(PermissionError):
            self.service.control("stop", web.CHANNEL_LIST[0], self.payload(), "wrong")
        Client.state = "finish"
        with self.assertRaises(web.Rejected):
            self.service.control("stop", web.CHANNEL_LIST[0], self.payload(), "a" * 32)
        self.assertFalse(Client.commands)
        Client.state = "working"
        self.assertTrue(self.service.control("stop", web.CHANNEL_LIST[0],
                                             self.payload(), "a" * 32)["ok"])
        self.assertEqual([x["outcome"] for x in map(json.loads, self.audit.read_text(
            encoding="utf-8").splitlines())], ["requested", "ack_ok"])

    def test_start_and_ack_validation(self):
        self.enable.touch()
        body = self.payload()
        body.update(stepFile=r"C:\Test\recipe.xml", barcode="CELL-001")
        Client.state = "working"
        with self.assertRaises(web.Rejected):
            self.service.control("start", web.CHANNEL_LIST[0], body, "a" * 32)
        self.assertFalse(Client.commands)
        Client.state = "stop"
        with self.assertRaises(web.NewareError):
            with patch.object(Client, "start", side_effect=web.NewareError("通道忙")):
                self.service.control("start", web.CHANNEL_LIST[0], body, "a" * 32)
        self.assertTrue(self.service.control("start", web.CHANNEL_LIST[0], body, "a" * 32)["ok"])
        Client.ack = False
        with self.assertRaises(web.Rejected):
            self.service.control("start", web.CHANNEL_LIST[0], body, "a" * 32)

    def test_non_whitelisted_channel_never_connects(self):
        self.enable.touch()
        with self.assertRaises(web.Rejected):
            self.service.control("stop", "27-188-10-9",
                                 self.payload("27-188-10-9"), "a" * 32)
        self.assertEqual(Transport.connects, 0)

    def test_service_default_channels_match_eight(self):
        """生产入口 service.sh 会显式传 --channels，漏改它 WATCH_CHANNELS 就白改。"""
        src = (SCRIPTS_DIR / "service.sh").read_text(encoding="utf-8")
        line = next((l.strip() for l in src.splitlines()
                     if l.strip().startswith("CHANNELS=")), "")
        self.assertEqual(
            line,
            'CHANNELS="${CHANNELS:-27-188-10-1,27-188-10-2,27-188-10-3,27-188-10-4,'
            '27-188-10-5,27-188-10-6,27-188-10-7,27-188-10-8}"')

    def test_eight_channels_everywhere(self):
        """后端四份通道清单必须一致：少一路就会“看板有卡、快照没数”。"""
        import collector
        import control_queue
        import grid_live

        expected = ("27-188-10-1", "27-188-10-2", "27-188-10-3",
                    "27-188-10-4", "27-188-10-5", "27-188-10-6",
                    "27-188-10-7", "27-188-10-8")
        self.assertEqual(tuple(collector.WATCH_CHANNELS.split(",")), expected)
        self.assertEqual(tuple(grid_live.LIVE_CHANNELS), expected)
        self.assertEqual(tuple(control_queue.CONTROL_CHANNELS), expected)
        self.assertEqual(tuple(web.CHANNEL_LIST), expected)
        self.assertEqual(len(grid_live.LIVE_CHANNELS), 8)
        self.assertEqual(len(control_queue.CONTROL_CHANNELS), 8)
        self.assertEqual(len(web.CHANNEL_LIST), 8)


class GridPageContractTests(unittest.TestCase):
    """看板 HTML 的静态契约：8 张卡 + 一套右键菜单，没有第二套控制区。"""

    def setUp(self):
        self.src = (ASSETS_DIR / "battery_grid_web.html").read_text(encoding="utf-8")

    def test_eight_cards_one_menu(self):
        for token in ("initControlMenu", "contextmenu", 'role="menuitem"',
                      "ch-more", "ch-ctl", "ctlState", "ch-id", "ch-metrics",
                      "ch-foot", "grid-mobile-note"):
            self.assertIn(token, self.src)
        for i in range(1, 9):
            self.assertIn(f"27-188-10-{i}", self.src)
        self.assertNotIn("ctl-card", self.src)
        self.assertNotIn("控制实验通道", self.src)
        self.assertNotIn("window.confirm(", self.src)

    def test_card_metrics_are_two_by_two(self):
        for label in ('"电压"', '"容量保持率"', '"圈数"'):
            self.assertIn(label, self.src)
        self.assertNotIn("电流 CURR", self.src)
        self.assertNotIn("能量 ENG", self.src)

    def test_start_stop_deferred_not_faked(self):
        self.assertIn("下一期", self.src)
        self.assertNotIn("/neware/grid/start", self.src)
        # S1 只做菜单骨架：不许悄悄调用启停接口
        self.assertNotIn("ctlAsk(ch, 'start'", self.src)
        self.assertNotIn("ctlAsk(ch, 'stop'", self.src)


if __name__ == "__main__":
    unittest.main()
