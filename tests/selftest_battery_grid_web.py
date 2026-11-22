#!/usr/bin/env python3
"""离线测试：不连接设备，不发送真实控制命令。"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402
from unittest.mock import patch

import battery_grid_web as web
import grid_live
import ui_ai
import ui_start


class _ShellStub:
    """ui_ai.shell 只需要这三个 console 接口；路由集成由 selftest_ui_ai 覆盖。"""

    @staticmethod
    def seal_uri():
        return ""

    @staticmethod
    def load_status(root):
        return {"updated_at": None}

    @staticmethod
    def latest_status_age(status):
        return ("—", "warn")


ui_ai.bind(_ShellStub())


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
        import startstop_queue

        expected = ("27-188-10-1", "27-188-10-2", "27-188-10-3",
                    "27-188-10-4", "27-188-10-5", "27-188-10-6",
                    "27-188-10-7", "27-188-10-8")
        self.assertEqual(tuple(collector.WATCH_CHANNELS.split(",")), expected)
        self.assertEqual(tuple(grid_live.LIVE_CHANNELS), expected)
        self.assertEqual(tuple(control_queue.CONTROL_CHANNELS), expected)
        self.assertEqual(tuple(startstop_queue.CHANNELS), expected)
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

    def test_start_links_to_config_page_stop_deferred(self):
        # 启动走 S2 配置页；停止/接续/预约暂停走独立设备命令队列
        self.assertIn("/neware/grid/start?channel=", self.src)
        self.assertIn("/neware/grid/api/startstop", self.src)
        self.assertIn("预约暂停", self.src)
        self.assertNotIn("无接口", self.src)
        self.assertNotIn("ctlAsk(ch, 'start'", self.src)
        self.assertNotIn("ctlAsk(ch, 'stop'", self.src)

    def test_stop_uses_high_risk_queue(self):
        for token in ("askStop", "startstopAsk", "startstopEnabled",
                      "expectedTestId", "startstopPoll", "askContinue",
                      "askPause", "预约暂停", "接续"):
            self.assertIn(token, self.src)
        for token in ("启动参数…", "/neware/grid/api/startparams",
                      "showStartParams", "openInfoModal"):
            self.assertIn(token, self.src)

    def test_one_second_refresh_and_busy_state(self):
        # 2026-11-22 延迟治理：可见 1 秒刷新、后台停表、采集器忙不冒充离线。
        for token in ("REFRESH_MS = 1000", "refreshMs", "visibilitychange",
                      "document.hidden", "采集器忙", "snap-age", "tickAges",
                      "已提交，等待设备确认", "valuesAt",
                      "ch-alert", "alerts"):
            self.assertIn(token, self.src)
        self.assertNotIn("每 10 秒读取采集器快照", self.src)

    def test_menu_survives_refresh_by_reanchoring(self):
        # 2026-11-23 修复：菜单曾因 1 秒轮询重建卡片而被迫关闭。
        # 刷新不再关菜单，而是重建后把菜单重新锚到新卡片上。
        self.assertNotIn("closeControlMenu", self.src)
        render = self.src.split("function render()")[1] \
                        .split("async function refresh()")[0]
        self.assertIn("reanchorControlMenu()", render)
        self.assertGreater(render.index("reanchorControlMenu()"),
                           render.index("replaceChildren()"))
        reanchor = self.src.split("reanchorControlMenu = function ()")[1] \
                          .split('menu.addEventListener("click"')[0]
        for token in ("currentKey", "ctlCard(currentKey)", "menuSig",
                      "builtSig", 'aria-expanded", "true'):
            self.assertIn(token, reanchor)
        # 只有状态/测试号/使能变化才重建菜单；纯数值刷新不碰 innerHTML。
        self.assertIn("if (menuSig(card) === builtSig) return;", reanchor)

    def test_inline_script_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("本机没有 node")
        src = re.search(r"<script>(.*?)</script>", self.src, re.S).group(1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "grid.js"
            path.write_text(src, encoding="utf-8")
            result = subprocess.run([node, "--check", str(path)],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-600:])


class StartPageTests(unittest.TestCase):
    """S2 外壳：路由页只配置、不下发；工步 XML 解析未接不造假数据。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write_snapshot(self, states):
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        rows = []
        for key in grid_live.LIVE_CHANNELS:
            raw = states.get(key)
            row = grid_live.empty_snapshot(key)
            if raw:
                row.update(deviceStatus=raw, status=grid_live.status_view(raw),
                           testId="282", updateAt=now)
            rows.append(row)
        grid_live.write_snapshot(self.root, rows)

    def render(self, channel):
        return ui_start.render_start(self.root, channel).decode("utf-8")

    def test_resolve_channel_names(self):
        self.assertEqual(ui_start.resolve_channel("10-5"), "27-188-10-5")
        self.assertEqual(ui_start.resolve_channel("27-188-10-7"), "27-188-10-7")
        self.assertIsNone(ui_start.resolve_channel("10-9"))
        self.assertIsNone(ui_start.resolve_channel(""))
        self.assertIsNone(ui_start.resolve_channel("5"))

    def test_start_gate_only_stop_finish_protect(self):
        cases = {
            "working": (False, "运行中"),
            "pause": (False, "已暂停"),
            "stop": (True, "已停止"),
            "finish": (True, "已结束"),
            "protect": (True, "保护"),
            "waitstart": (False, "状态未知"),
        }
        for raw, (startable, text) in cases.items():
            row = dict(grid_live.empty_snapshot("27-188-10-1"),
                       deviceStatus=raw, status=grid_live.status_view(raw))
            st = ui_start.channel_state(row)
            self.assertEqual((st["startable"], st["text"]), (startable, text), raw)
        stale = dict(grid_live.empty_snapshot("27-188-10-1"),
                     deviceStatus="stop", status="offline", stale=True)
        self.assertFalse(ui_start.channel_state(stale)["startable"])

    def test_running_channel_blocked_page(self):
        self.write_snapshot({"27-188-10-5": "working"})
        body = self.render("10-5")
        self.assertIn("启动实验", body)
        self.assertIn("运行中", body)
        self.assertIn("不能再次启动", body)
        self.assertIn('data-blocked="1"', body)
        self.assertIn('id="startBtn"', body)
        self.assertIn("确认启动", body)
        self.assertIn("未使能", body)
        self.assertEqual(body.count('class="step-panel"'), 4)
        for token in ("工步号", "工步名称", "截止倍率(C)", "电池条码", "备份目录", "确认启动"):
            self.assertIn(token, body)

    def test_stopped_channel_startable_but_no_submit(self):
        self.write_snapshot({"27-188-10-7": "stop"})
        body = self.render("10-7")
        self.assertIn("已停止", body)
        self.assertIn('data-blocked="0"', body)
        self.assertNotIn("不能再次启动", body)
        # 未使能时按钮仍禁用（S3 的队列默认关闭）
        start_tag = body.split('id="startBtn"', 1)[1].split(">", 1)[0]
        self.assertIn("disabled", start_tag)
        self.assertIn("确认启动（未使能）", body)
        # hidden 属性必须真的隐藏按钮（.btn 的 display 会盖掉浏览器默认样式）
        self.assertIn(".btn[hidden]{display:none}", body)

    def test_invalid_channel_raises(self):
        with self.assertRaises(ValueError):
            self.render("10-9")
        with self.assertRaises(ValueError):
            self.render("")

    def test_no_side_bar_and_back_link(self):
        self.write_snapshot({"27-188-10-7": "stop"})
        body = self.render("10-7")
        self.assertNotIn("<div class='famwrap'>", body)
        self.assertIn('class="ui-topbar"', body)          # v2 外壳统一
        self.assertIn('<aside class="ui-rail"', body)
        self.assertIn('href="/neware/devices/bts"', body)  # 面包屑/取消回设备页

    def test_queue_submit_not_direct_device_call(self):
        self.write_snapshot({"27-188-10-7": "stop"})
        body = self.render("10-7")
        for token in ("XMLHttpRequest", "/api/channels/", "client.start",
                      "ctlAsk", "window.confirm("):
            self.assertNotIn(token, body)
        # 真实解析在浏览器里做；启动只提交队列，不直连设备
        self.assertIn("DOMParser", body)
        self.assertIn("parseStepXml", body)
        self.assertIn("await file.text()", body)
        self.assertIn("不上传", body)
        self.assertIn("/neware/grid/api/startstop", body)
        self.assertIn("恒流充电", body)
        self.assertIn("电流(mA)", body)
        self.assertIn("容量(mAh)", body)

    def test_start_page_has_high_risk_queue_ui(self):
        body = self.render("10-7")
        for token in ('id="bRoot"', 'id="startCtl"', "startstopInit",
                      "startAsk", "startmodal", "缺少 .startstop_enabled",
                      "batch: state.batch", "rateMode:"):
            self.assertIn(token, body)
        # 起始工步来自 XML，不再让页面伪造一个可编辑值
        self.assertIn('id="metaStart"', body)
        self.assertNotIn('id="startStep"', body)

    def test_table_units_match_real_schema(self):
        body = self.render("10-7")
        for token in ("工步号", "工步名称", "工步时间", "电流(mA)",
                      "截止电压(V)", "倍率(C)", "其他", "工步数"):
            self.assertIn(token, body)
        self.assertNotIn("电流(A)", body)
        self.assertNotIn("容量(Ah)", body)
        self.assertNotIn("解析待接入", body)

    def test_inline_script_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("本机没有 node")
        body = self.render("10-7")
        src = re.search(r"<script>(.*?)</script>", body, re.S).group(1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "start.js"
            path.write_text(src, encoding="utf-8")
            result = subprocess.run([node, "--check", str(path)],
                                    capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-600:])


    def test_js_unit_helpers(self):
        """Node 里直接跑页面的纯函数：null 不能被 Number(null) 当成 0。"""
        node = shutil.which("node")
        if not node:
            self.skipTest("本机没有 node")
        body = self.render("10-7")
        script = re.search(r"<script>(.*?)</script>", body, re.S).group(1)
        helpers = script[script.index("function num("):script.index("function parseStepXml(")]
        check = """
if (num(null) !== null) throw new Error("num(null) must be null");
if (num("") !== null) throw new Error("num('') must be null");
if (hms(null) !== "—") throw new Error("hms(null)=" + hms(null));
if (hms(43200000) !== "12:00:00") throw new Error("hms(12h)=" + hms(43200000));
if (hms(600000) !== "10:00") throw new Error("hms(10m)=" + hms(600000));
if (volts(null) !== "—") throw new Error("volts(null)=" + volts(null));
if (volts(20000) !== "2.0000") throw new Error("volts(2V)=" + volts(20000));
if (volts(100) !== "0.0100") throw new Error("volts(10mV)=" + volts(100));
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "helpers.js"
            path.write_text(helpers + check, encoding="utf-8")
            result = subprocess.run([node, str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-600:])


def _hms(ms):
    if ms is None:
        return "—"
    total = round(int(ms) / 1000)
    h, m, s = total // 3600, (total % 3600) // 60, total % 60
    return (f"{h}:{m:02d}" if h else str(m)) + f":{s:02d}"


def _volts(raw):
    return "—" if raw is None else f"{float(raw) / 10000:.4f}"


def _fixture(name):
    """按页面同一口径解析真实 XML：Limit/Main，不碰 Record/Protect/Main。"""
    path = Path(TEST_DIR) / "fixtures" / name
    root = ET.parse(path).getroot()
    cfg = root.find("config")
    info = cfg.find("Step_Info")
    head = cfg.find("Head_Info")

    def value(el, tag):
        node = el.find(tag)
        return None if node is None else node.get("Value")

    steps = []
    for el in info:
        if not el.tag.startswith("Step"):
            continue
        cnd = el.find("Limit/Other/Cnd1")
        steps.append(dict(
            id=el.get("Step_ID"),
            type=int(el.get("Step_Type")),
            name={1: "恒流充电", 2: "恒流放电", 4: "搁置",
                  5: "循环", 6: "结束"}[int(el.get("Step_Type"))],
            time=_hms(value(el, "Limit/Main/Time")),
            curr=value(el, "Limit/Main/Curr"),
            stop_volt=_volts(value(el, "Limit/Main/Stop_Volt")),
            rate=value(el, "Limit/Main/Rate"),
            start_step=value(el, "Limit/Other/Start_Step"),
            cycle_count=value(el, "Limit/Other/Cycle_Count"),
            jump=cnd.get("Jump_Line") if cnd is not None else None,
        ))
    meta = dict(num=info.get("Num"), creator=value(head, "Creator"),
                pn=value(head, "PN"), start=value(head, "Start_Step"),
                cap=value(head, "SpecificCap"))
    return meta, steps


class StepXmlFixtureTests(unittest.TestCase):
    """真实工步 XML 的字段/单位契约（页面 JS 按同一口径解析）。"""

    def test_cycle_fixture(self):
        meta, steps = _fixture("step-sample-cycle.xml")
        self.assertEqual(meta["num"], "12")
        self.assertEqual(len(steps), 12)
        self.assertEqual((meta["creator"], meta["pn"], meta["start"], meta["cap"]),
                         ("HK", "2026.5.29", "1", "300"))
        self.assertEqual(steps[1], dict(
            id="2", type=2, name="恒流放电", time="—", curr="0.06102",
            stop_volt="0.0100", rate="0.1", start_step=None,
            cycle_count=None, jump=None))
        self.assertEqual(steps[3]["type"], 1)
        self.assertEqual(steps[3]["stop_volt"], "2.0000")
        self.assertEqual((steps[5]["type"], steps[5]["start_step"],
                          steps[5]["cycle_count"]), (5, "2", "3"))
        self.assertEqual((steps[11]["type"], steps[11]["name"]), (6, "结束"))

    def test_gitt_fixture_uses_limit_main_not_record(self):
        meta, steps = _fixture("step-sample-gitt.xml")
        self.assertEqual((meta["num"], len(steps)), ("14", 14))
        # 第 7 步 Record/Main=1000ms，Limit/Main=3600000ms；必须取后者
        self.assertEqual((steps[6]["type"], steps[6]["time"]), (4, "1:00:00"))
        self.assertEqual((steps[7]["type"], steps[7]["time"],
                          steps[7]["jump"]), (2, "10:00", "11"))
        self.assertEqual((steps[8]["type"], steps[8]["time"],
                          steps[8]["jump"]), (4, "1:00:00", "8"))
        self.assertEqual((steps[9]["type"], steps[9]["start_step"],
                          steps[9]["cycle_count"]), (5, "8", "1000"))
        self.assertEqual((steps[10]["type"], steps[10]["stop_volt"],
                          steps[10]["jump"]), (1, "2.0000", "14"))
        self.assertEqual((steps[12]["type"], steps[12]["start_step"],
                          steps[12]["cycle_count"]), (5, "11", "1000"))
        self.assertEqual(steps[13]["type"], 6)


if __name__ == "__main__":
    unittest.main()
