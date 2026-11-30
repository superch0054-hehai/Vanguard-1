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


# ---------------------------------------------------------------------------
# S1-11：同一份 battery_grid_web.html 跑两种配置
#   legacy  = 不注入 window.__GRID_CONFIG__（老 8 路，flat：8 卡直挂 #cards）
#   grouped = 注入 214 的 10 组 × 8 卡（组头 + 增量更新 + 无控制入口）
# 用 node 的桩 DOM 真跑页面脚本；不连设备、不启服务。
# ---------------------------------------------------------------------------
_GRID_JS_HARNESS = r"""
'use strict';
const fs = require('fs');
const vm = require('vm');

const SCRIPT = fs.readFileSync(process.argv[2], 'utf8');
const MODE = process.argv[3];
const ROWS_PATH = process.argv[4];
const ROWS2_PATH = process.argv[5] || '';
const CFG_PATH = process.argv[6] || '';
const NOW = Date.parse('2026-11-25T12:00:00+08:00');

function textOf(el) {
  if (!el) return '';
  if (el.nodeType === 3) return el._text || '';
  return (el._text || '') + el.children.map(textOf).join('');
}

function matchSimple(el, part) {
  if (!el || el.nodeType !== 1) return false;
  const tag = part.match(/^[a-zA-Z][\w-]*/);
  if (tag && String(el.tagName).toLowerCase() !== tag[0].toLowerCase()) return false;
  for (const c of [...part.matchAll(/\.([\w-]+)/g)].map(x => x[1])) {
    if (!el.classList.contains(c)) return false;
  }
  for (const id of [...part.matchAll(/#([\w-]+)/g)].map(x => x[1])) {
    if (el.id !== id) return false;
  }
  const attrRe = /\[([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]"']*)))?\]/g;
  let m;
  while ((m = attrRe.exec(part))) {
    const name = m[1];
    const want = m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : m[4]);
    let got;
    if (name.indexOf('data-') === 0) {
      got = el.dataset[name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase())];
    } else {
      got = el.getAttribute(name);
    }
    if (want === undefined) {
      if (got === undefined || got === null) return false;
    } else if (String(got) !== want) return false;
  }
  const notRe = /:not\(([^)]*)\)/g;
  while ((m = notRe.exec(part))) {
    if (matchSimple(el, m[1])) return false;
  }
  return true;
}

function matchSelector(el, sel) {
  const parts = sel.trim().split(/\s+/);
  if (!matchSimple(el, parts[parts.length - 1])) return false;
  let i = parts.length - 2;
  let p = el.parentNode;
  while (i >= 0) {
    if (!p || p.nodeType !== 1) return false;
    if (matchSimple(p, parts[i])) i -= 1;
    p = p.parentNode;
  }
  return true;
}

function makeEl(tag, id) {
  const el = {
    nodeType: 1,
    tagName: String(tag || 'div').toUpperCase(),
    id: id || '',
    children: [],
    parentNode: null,
    _text: '',
    _classes: new Set(),
    dataset: {},
    style: {},
    hidden: false,
    tabIndex: 0,
    type: '',
    value: '',
    href: '',
    _attrs: {},
    _handlers: {},
    appendChild(c) {
      if (c.parentNode && typeof c.parentNode.removeChild === 'function') {
        c.parentNode.removeChild(c);
      }
      c.parentNode = el;
      el.children.push(c);
      return c;
    },
    removeChild(c) {
      const i = el.children.indexOf(c);
      if (i >= 0) { el.children.splice(i, 1); c.parentNode = null; }
      return c;
    },
    replaceChild(n, old) {
      const i = el.children.indexOf(old);
      if (i >= 0) { el.children[i] = n; n.parentNode = el; old.parentNode = null; }
      return old;
    },
    replaceChildren() {
      el.children.forEach(c => { c.parentNode = null; });
      el.children = [];
      el._text = '';
    },
    replaceWith(n) {
      if (el.parentNode && typeof el.parentNode.replaceChild === 'function') {
        el.parentNode.replaceChild(n, el);
      }
    },
    setAttribute(k, v) {
      el._attrs[k] = String(v);
      if (k === 'id') el.id = String(v);
      if (k === 'class') el.className = String(v);
    },
    getAttribute(k) { return k in el._attrs ? el._attrs[k] : null; },
    removeAttribute(k) { delete el._attrs[k]; },
    addEventListener(t, fn) { (el._handlers[t] = el._handlers[t] || []).push(fn); },
    dispatch(t, ev) { (el._handlers[t] || []).forEach(fn => fn(ev || {target: el})); },
    querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const out = [];
      (function walk(node) {
        node.children.forEach(c => {
          if (matchSelector(c, sel)) out.push(c);
          if (c.children && c.children.length) walk(c);
        });
      })(el);
      return out;
    },
    closest(sel) {
      let p = el;
      while (p && p.nodeType === 1) {
        if (matchSelector(p, sel)) return p;
        p = p.parentNode;
      }
      return null;
    },
    contains(n) {
      let p = n;
      while (p) { if (p === el) return true; p = p.parentNode; }
      return false;
    },
    getBoundingClientRect() {
      return {left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0};
    },
    focus() { doc.activeElement = el; },
    get textContent() { return textOf(el); },
    set textContent(v) {
      el.children.forEach(c => { c.parentNode = null; });
      el.children = [];
      el._text = String(v === null || v === undefined ? '' : v);
    },
    get className() { return [...el._classes].join(' '); },
    set className(v) {
      el._classes = new Set(String(v || '').split(/\s+/).filter(Boolean));
    },
  };
  el.classList = {
    add: (...cs) => cs.forEach(c => el._classes.add(c)),
    remove: (...cs) => cs.forEach(c => el._classes.delete(c)),
    contains: (c) => el._classes.has(c),
    toggle: (c, force) => {
      const on = force === undefined ? !el._classes.has(c) : !!force;
      if (on) el._classes.add(c); else el._classes.delete(c);
      return on;
    },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return el._html || ''; },
    set(v) {
      el._html = String(v);
      // 桩不解析完整 HTML：把带 id/class 的开始标签建成子元素，再把纯文本留下。
      const re = /<(\w+)([^>]*)>([^<]*)/g;
      let m;
      while ((m = re.exec(el._html))) {
        const attrs = m[2];
        const idm = attrs.match(/\bid="([^"]+)"/);
        const clm = attrs.match(/\bclass="([^"]+)"/);
        if (!idm && !clm) continue;
        const child = makeEl(m[1], idm ? idm[1] : '');
        if (clm) child.className = clm[1];
        child._text = (m[3] || '').trim();
        el.appendChild(child);
      }
      const plain = el._html.replace(/<[^>]*>/g, '').trim();
      if (plain) el.appendChild({nodeType: 3, _text: plain, children: [], parentNode: null});
    },
  });
  return el;
}

const body = makeEl('body');
body.className = 'gridpage';

const intervalCalls = [];
const urls = [];
let rows = JSON.parse(fs.readFileSync(ROWS_PATH, 'utf8'));
const cfg = MODE === 'legacy' ? undefined : JSON.parse(fs.readFileSync(CFG_PATH, 'utf8'));

const els = {};
function reg(tag, id, cls, parent) {
  const e = makeEl(tag, id);
  if (cls) e.className = cls;
  els[id] = e;
  if (parent) parent.appendChild(e);
  return e;
}
const shell = makeEl('main');
body.appendChild(shell);
const header = makeEl('header');
shell.appendChild(header);
const sub = reg('p', 'sub', 'sub', header);
sub.textContent = '八个通道，八个格子。采集器每 10 秒读取设备；右键任意通道卡打开控制菜单。';
const right = makeEl('div');
header.appendChild(right);
reg('span', 'connection', 'pill', right);
reg('button', 'refresh', 'refresh', right);
reg('div', 'notice', 'banner-bad', shell);
const stats = makeEl('section');
shell.appendChild(stats);
reg('strong', 'total', '', stats);
reg('strong', 'running', '', stats);
reg('strong', 'warning', '', stats);
reg('strong', 'error', '', stats);
const head2 = makeEl('div');
shell.appendChild(head2);
reg('span', 'last-updated', 'hint', head2);
reg('section', 'cards', 'channels', shell);
reg('div', 'foot', 'foot', shell);

const doc = {
  nodeType: 9,
  body: body,
  documentElement: body,
  activeElement: null,
  hidden: false,
  _handlers: {},
  getElementById(id) { return els[id] || null; },
  createElement(tag) { return makeEl(tag); },
  createTextNode(t) {
    return {nodeType: 3, _text: String(t), children: [], parentNode: null};
  },
  querySelector(sel) { return doc.querySelectorAll(sel)[0] || null; },
  querySelectorAll(sel) {
    const out = [];
    if (matchSelector(body, sel)) out.push(body);
    (function walk(node) {
      node.children.forEach(c => {
        if (matchSelector(c, sel)) out.push(c);
        if (c.children && c.children.length) walk(c);
      });
    })(body);
    return out;
  },
  addEventListener(t, fn) { (doc._handlers[t] = doc._handlers[t] || []).push(fn); },
};

const store = {};
const win = {
  __GRID_CONFIG__: cfg,
  innerWidth: 1600,
  innerHeight: 900,
  localStorage: {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  addEventListener: () => {},
};

class FixedDate extends Date {
  constructor(...args) { if (args.length === 0) super(NOW); else super(...args); }
  static now() { return NOW; }
}

const fetchStub = function (url) {
  const u = String(url);
  urls.push(u);
  let payload;
  if (u.indexOf('/neware/grid/api/battery-list') === 0) {
    payload = rows;
  } else if (u.indexOf('/neware/grid/api/config') === 0) {
    payload = {refreshMs: 1000, channels: [], controlEnabled: false};
  } else if (u.indexOf('/control/config') >= 0) {
    payload = {enabled: false};
  } else if (u.indexOf('/startstop/config') >= 0) {
    payload = {enabled: false};
  } else {
    payload = {};
  }
  return Promise.resolve({ok: true, status: 200, json: () => Promise.resolve(payload)});
};

const sandbox = {
  window: win,
  document: doc,
  fetch: fetchStub,
  console: console,
  Date: FixedDate,
  location: {href: ''},
  setInterval: (fn, ms) => { intervalCalls.push(ms); return intervalCalls.length; },
  clearInterval: () => {},
  setTimeout: () => 0,
  clearTimeout: () => {},
  __urls: () => urls,
  __intervals: () => intervalCalls,
  __store: () => store,
  __setRows: (next) => { rows = next; },
};
const ctx = vm.createContext(sandbox);

function inCtx(expr) { return vm.runInContext(expr, ctx); }

async function waitReady(expected) {
  for (let i = 0; i < 2000; i++) {
    let busy = true, size = -1, cards = -1;
    try {
      busy = inCtx('state.busy');
      size = inCtx('state.entries.size');
      cards = inCtx('document.querySelectorAll(".channel").length');
    } catch (e) { /* 脚本还没跑起来 */ }
    if (!busy && size === expected && cards === expected) return true;
    await new Promise(r => setImmediate(r));
  }
  return false;
}

const COLLECT_GROUPED = `JSON.stringify((function () {
  const nodes = Array.from(document.querySelectorAll('.channel'));
  window.__firstNodes = nodes;
  const groups = Array.from(document.querySelectorAll('.group'));
  return {
    total: nodes.length,
    chs: nodes.map(function (n) { return n.dataset.ch; }),
    groupCount: groups.length,
    cardsChildren: document.getElementById('cards').children.length,
    titles: groups.map(function (g) { return g.querySelector('.group-title').textContent; }),
    perGroup: groups.map(function (g) { return g.querySelectorAll('.channel').length; }),
    sums: groups.map(function (g) { return g.querySelector('.group-sum').textContent; }),
    collapsed: groups.map(function (g) { return g.dataset.collapsed; }),
    store: __store(),
    more: document.querySelectorAll('.ch-more').length,
    menus: document.querySelectorAll('.gridmenu').length,
    modals: document.querySelectorAll('.gridmodal').length,
    hint: document.getElementById('last-updated').textContent,
    sub: document.getElementById('sub').textContent,
    foot: document.getElementById('foot').textContent,
    totalStat: document.getElementById('total').textContent,
    runningStat: document.getElementById('running').textContent,
    warningStat: document.getElementById('warning').textContent,
    errorStat: document.getElementById('error').textContent,
    intervals: __intervals(),
    urls: __urls(),
    text0: nodes[0].textContent
  };
})())`;

const COLLECT_SECOND = `JSON.stringify((function () {
  const now = Array.from(document.querySelectorAll('.channel'));
  const changed = [];
  window.__firstNodes.forEach(function (oldNode, i) {
    const newNode = now[i];
    if (oldNode !== newNode) {
      changed.push({index: i, ch: newNode.dataset.ch, text: newNode.textContent,
                    sameCh: oldNode.dataset.ch === newNode.dataset.ch});
    }
  });
  return {
    total: now.length,
    changed: changed,
    totalStat: document.getElementById('total').textContent,
    sums: Array.from(document.querySelectorAll('.group')).map(function (g) {
      return g.querySelector('.group-sum').textContent;
    }),
    hint: document.getElementById('last-updated').textContent
  };
})())`;

const COLLECT_LEGACY = `JSON.stringify((function () {
  const nodes = Array.from(document.querySelectorAll('.channel'));
  return {
    total: nodes.length,
    chs: nodes.map(function (n) { return n.dataset.ch; }),
    text0: nodes[0].textContent,
    texts: nodes.map(function (n) { return n.textContent; }),
    classes: nodes.map(function (n) { return n.className; }),
    states: nodes.map(function (n) { return n.dataset.state; }),
    titles: nodes.map(function (n) { return n.getAttribute('title') || ''; }),
    pills: nodes.map(function (n) {
      const p = n.querySelector('.pill');
      return p ? {text: p.textContent, cls: p.className} : null;
    }),
    metrics: nodes.map(function (n) {
      return Array.from(n.querySelectorAll('.metric')).map(function (m) {
        const kids = m.children;
        return [kids[0] ? kids[0].textContent : '',
                kids[1] ? kids[1].textContent : ''];
      });
    }),
    cardLinks: nodes.map(function (n) {
      return Array.from(n.querySelectorAll('a')).filter(function (a) {
        return String(a.href || '').indexOf('/neware/analysis') >= 0;
      }).length;
    }),
    noDsTitle: (function () {
      const n = nodes[0].querySelector('.muted');
      return n ? (n.getAttribute('title') || '') : '';
    })(),
    more: document.querySelectorAll('.ch-more').length,
    menus: document.querySelectorAll('.gridmenu').length,
    modals: document.querySelectorAll('.gridmodal').length,
    groups: document.querySelectorAll('.group').length,
    directChildren: Array.from(document.getElementById('cards').children)
      .map(function (n) { return n.className; }),
    hint: document.getElementById('last-updated').textContent,
    totalStat: document.getElementById('total').textContent,
    runningStat: document.getElementById('running').textContent,
    warningStat: document.getElementById('warning').textContent,
    errorStat: document.getElementById('error').textContent,
    intervals: __intervals(),
    urls: __urls()
  };
})())`;

(async function main() {
  vm.runInContext(SCRIPT, ctx, {filename: 'grid.js'});
  const expected = MODE === 'legacy' ? 8 : 80;
  const ready = await waitReady(expected);
  if (!ready) {
    console.log('RESULT ' + JSON.stringify({error: 'not ready', mode: MODE,
      busy: inCtx('state.busy'), size: inCtx('state.entries.size'),
      cards: inCtx('document.querySelectorAll(".channel").length'),
      urls: urls}));
    process.exit(1);
  }
  if (MODE === 'legacy') {
    console.log('RESULT ' + inCtx(COLLECT_LEGACY));
    return;
  }
  const first = JSON.parse(inCtx(COLLECT_GROUPED));
  const rows2 = JSON.parse(fs.readFileSync(ROWS2_PATH, 'utf8'));
  sandbox.__nextRows = rows2;
  inCtx('__setRows(__nextRows)');
  await inCtx('refresh()');
  const second = JSON.parse(inCtx(COLLECT_SECOND));
  console.log('RESULT ' + JSON.stringify({first: first, second: second}));
})().catch(e => {
  console.log('ERROR ' + (e && e.stack ? e.stack : e));
  process.exit(2);
});
"""


class GridConfigRenderTests(unittest.TestCase):
    """S1-11：同一份 HTML，老 8 路（flat）与 214 十组（grouped）都要对。"""

    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        if not cls.node:
            raise unittest.SkipTest("本机没有 node")
        cls.src = (ASSETS_DIR / "battery_grid_web.html").read_text(encoding="utf-8")
        cls.script = re.search(r"<script>(.*?)</script>", cls.src, re.S).group(1)
        cls.temp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.temp.name)
        (cls.dir / "grid.js").write_text(cls.script, encoding="utf-8")
        (cls.dir / "harness.js").write_text(_GRID_JS_HARNESS, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @staticmethod
    def _row(channel, volt=3.42):
        # 固定时刻 + valuesAt 早 3 秒：卡片上的“更新于 N 秒前”才是确定的。
        return {"channel": channel, "status": "running", "deviceStatus": "working",
                "testId": "282", "stepType": "dc", "stepTimeS": 3661,
                "volt": volt, "cap": 1.5, "soh": None, "cycleId": 7,
                "valuesAt": "2026-11-25T03:59:57.000Z",
                "snapshotAt": "2026-11-25T03:59:57.000Z", "alerts": []}

    @staticmethod
    def _cfg214():
        import instruments
        import paths
        specs = instruments.load_registry(Path(paths.CONFIG_DIR) / "devices.json")
        spec = next(s for s in specs if s.instrument_id == "neware_bts_214")
        return {"instrument": "neware_bts_214", "refreshMs": 2000, "control": False,
                "groups": [{"name": name, "channels": list(chs)}
                           for name, chs in instruments.groups(spec)]}

    def _run(self, mode, rows, rows2=None, cfg=None):
        rows_path = self.dir / f"rows_{mode}.json"
        rows_path.write_text(json.dumps(rows), encoding="utf-8")
        args = [self.node, str(self.dir / "harness.js"),
                str(self.dir / "grid.js"), mode, str(rows_path)]
        if rows2 is not None:
            rows2_path = self.dir / f"rows2_{mode}.json"
            rows2_path.write_text(json.dumps(rows2), encoding="utf-8")
            args.append(str(rows2_path))
        else:
            args.append("")
        if cfg is not None:
            cfg_path = self.dir / f"cfg_{mode}.json"
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            args.append(str(cfg_path))
        else:
            args.append("")
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0,
                         (result.stdout[-800:], result.stderr[-800:]))
        self.assertIn("RESULT ", result.stdout)
        return json.loads(result.stdout.split("RESULT ", 1)[1])

    def test_214_grouped_layout(self):
        cfg = self._cfg214()
        rows = [self._row(ch) for group in cfg["groups"] for ch in group["channels"]]
        first = self._run("grouped", rows, rows2=rows, cfg=cfg)["first"]
        self.assertEqual(first["total"], 80, "分组容器里的卡片合计必须是 80")
        self.assertEqual(first["cardsChildren"], 10, "#cards 下是 10 个组")
        self.assertEqual(first["groupCount"], 10)
        self.assertEqual(first["titles"], [f"单元 {i}" for i in range(1, 11)])
        self.assertEqual(first["perGroup"], [8] * 10)
        self.assertEqual(sum(first["perGroup"]), 80, "分组容器里的卡片合计")
        self.assertEqual(first["chs"][:8],
                         [f"27-214-1-{i}" for i in range(1, 9)])
        self.assertEqual(first["chs"][-1], "27-214-10-8")
        self.assertEqual(first["sums"], ["在跑 8 · 停 0 · 完成 0 · 保护 0"] * 10)
        self.assertEqual(first["totalStat"], "80")
        self.assertIn("80 路", first["hint"])
        # 折叠状态默认展开，键名带 instrument。
        self.assertEqual(first["collapsed"], ["0"] * 10)
        self.assertTrue(any("neware_bts_214" in key for key in first["store"]),
                        first["store"])

    def test_214_incremental_update_only_rewrites_changed_card(self):
        cfg = self._cfg214()
        rows = [self._row(ch) for group in cfg["groups"] for ch in group["channels"]]
        rows2 = [dict(row) for row in rows]
        rows2[35]["volt"] = 3.99          # 27-214-5-4
        got = self._run("grouped", rows, rows2=rows2, cfg=cfg)
        self.assertEqual(got["second"]["total"], 80)
        changed = got["second"]["changed"]
        self.assertEqual(len(changed), 1, changed)
        self.assertEqual(changed[0]["ch"], "27-214-5-4")
        self.assertTrue(changed[0]["sameCh"])
        self.assertIn("3.99", changed[0]["text"])
        self.assertNotIn("3.42", changed[0]["text"])
        self.assertEqual(got["second"]["totalStat"], "80")

    def test_214_has_no_control_entries(self):
        cfg = self._cfg214()
        rows = [self._row(ch) for group in cfg["groups"] for ch in group["channels"]]
        first = self._run("grouped", rows, rows2=rows, cfg=cfg)["first"]
        self.assertEqual((first["more"], first["menus"], first["modals"]), (0, 0, 0))
        self.assertEqual(first["intervals"][0], 2000, "214 页按 CFG.refreshMs 轮询")
        battery = [url for url in first["urls"] if "battery-list" in url]
        self.assertTrue(battery)
        self.assertTrue(all("?instrument=neware_bts_214" in url for url in battery),
                        battery)
        self.assertFalse([url for url in first["urls"] if "/control" in url])
        self.assertNotIn("右键", first["foot"])

    def test_legacy_flat_path_unchanged(self):
        legacy = [f"27-188-10-{i}" for i in range(1, 9)]
        got = self._run("legacy", [self._row(ch) for ch in legacy])
        self.assertEqual(got["total"], 8)
        self.assertEqual(got["chs"], legacy)
        self.assertEqual(got["groups"], 0, "老路径没有组头")
        self.assertEqual(got["directChildren"], ["channel sev-ok"] * 8)
        self.assertEqual(
            got["text0"],
            "10-1运行中⋯282 · 恒流放电 · 已 1:01:01电压3.42容量1500 mAh"
            "容量保持率—圈数7更新于 3 秒前分析 →")
        self.assertEqual(got["totalStat"], "8")
        self.assertEqual(got["hint"], "8 路 · 每 1 秒读取采集器快照 · 快照 3 秒前")
        self.assertEqual(got["more"], 8)
        self.assertEqual((got["menus"], got["modals"]), (1, 1))
        self.assertEqual(got["intervals"], [1000, 1000])
        self.assertEqual([url for url in got["urls"] if "battery-list" in url],
                         ["/neware/grid/api/battery-list"])

    def _legacy(self):
        return [self._row(f"27-188-10-{i}") for i in range(1, 9)]

    def test_device_status_protect_is_red_and_counted_as_error(self):
        """保护不能被画成灰色“已停止”：红标记 + 设备原话 + 进 #error 桶。"""
        rows = self._legacy()
        rows[0].update(status="error", deviceStatus="protect")
        got = self._run("legacy", rows)
        self.assertEqual(got["pills"][0]["text"], "保护")
        self.assertIn("bad", got["pills"][0]["cls"].split())
        self.assertIn("sev-bad", got["classes"][0].split())
        self.assertIn("设备触发了保护", got["titles"][0])
        self.assertIn("设备触发了保护", got["texts"][0])
        self.assertEqual(got["runningStat"], "7")
        self.assertEqual(got["warningStat"], "0")
        self.assertEqual(got["errorStat"], "1")

    def test_device_status_finish_is_not_stop(self):
        """完成必须说“已完成”，不能和停止共用一张灰色“已停止”。"""
        rows = self._legacy()
        rows[0].update(status="warn", deviceStatus="finish")
        got = self._run("legacy", rows)
        self.assertEqual(got["pills"][0]["text"], "已完成")
        self.assertIn("已完成", got["texts"][0])
        self.assertNotIn("已停止", got["texts"][0])
        self.assertEqual(got["warningStat"], "1")
        self.assertEqual(got["errorStat"], "0")

    def test_device_status_stop_shows_stopped(self):
        rows = self._legacy()
        rows[0].update(status="warn", deviceStatus="stop")
        got = self._run("legacy", rows)
        self.assertEqual(got["pills"][0]["text"], "已停止")
        self.assertEqual(got["warningStat"], "1")
        self.assertEqual(got["errorStat"], "0")

    def test_protect_finish_stop_have_distinct_text(self):
        rows = self._legacy()
        rows[0].update(status="error", deviceStatus="protect")
        rows[1].update(status="warn", deviceStatus="finish")
        rows[2].update(status="warn", deviceStatus="stop")
        got = self._run("legacy", rows)
        texts = [got["pills"][i]["text"] for i in range(3)]
        self.assertEqual(texts, ["保护", "已完成", "已停止"])
        self.assertEqual(len(set(texts)), 3, texts)
        # 5 在跑 / 2 警告（停止+完成）/ 1 异常（保护）
        self.assertEqual((got["runningStat"], got["warningStat"], got["errorStat"]),
                         ("5", "2", "1"))

    def test_capacity_tiny_shows_mah_not_zero(self):
        """BTS 0.0044 mAh：以前按 Ah 保留 4 位被抹成 0。"""
        rows = self._legacy()
        rows[0]["cap"] = 0.0000044
        got = self._run("legacy", rows)
        self.assertEqual(got["metrics"][0][1], ["容量", "0.0044 mAh"])
        self.assertIn("0.0044", got["texts"][0])
        self.assertIn("mAh", got["texts"][0])
        self.assertNotEqual(got["metrics"][0][1][1], "0")

    def test_capacity_rounds_to_three_significant_digits(self):
        """BTS 0.1489 mAh：按 3 位有效数字显示 0.149。"""
        rows = self._legacy()
        rows[0]["cap"] = 0.0001489
        got = self._run("legacy", rows)
        self.assertEqual(got["metrics"][0][1], ["容量", "0.149 mAh"])

    def test_214_group_summary_four_buckets(self):
        """组头按 deviceStatus 汇总：在跑 / 停 / 完成 / 保护 各算各的。"""
        cfg = self._cfg214()
        rows = [self._row(ch) for group in cfg["groups"] for ch in group["channels"]]
        by_ch = {row["channel"]: row for row in rows}
        mixed = ([("working", "running")] * 4
                 + [("stop", "warn")] * 2
                 + [("finish", "warn")]
                 + [("protect", "error")])
        for ch, (raw, view) in zip(cfg["groups"][0]["channels"], mixed):
            by_ch[ch].update(deviceStatus=raw, status=view)
        first = self._run("grouped", rows, rows2=rows, cfg=cfg)["first"]
        self.assertEqual(first["sums"][0], "在跑 4 · 停 2 · 完成 1 · 保护 1")
        self.assertEqual(first["sums"][1], "在跑 8 · 停 0 · 完成 0 · 保护 0")
        self.assertEqual((first["runningStat"], first["warningStat"], first["errorStat"]),
                         ("76", "3", "1"))

    def test_card_without_dataset_has_no_analysis_link(self):
        """hasDataset=false → 卡片不生成“分析 →”，改显示灰色“无数据集”。"""
        legacy = [f"27-188-10-{i}" for i in range(1, 9)]
        rows = [self._row(ch) for ch in legacy]
        rows[0]["hasDataset"] = False
        got = self._run("legacy", rows)
        self.assertEqual(got["cardLinks"][0], 0,
                         "无数据集的卡上不允许有分析链接")
        self.assertEqual(got["cardLinks"][1:], [1] * 7,
                         "有数据集的其它卡仍各有一个分析链接")
        self.assertIn("无数据集", got["text0"])
        self.assertNotIn("分析 →", got["text0"])
        self.assertEqual(got["noDsTitle"], "该通道本期只实时看，未建数据集")

    def test_missing_has_dataset_keeps_analysis_link(self):
        """老快照没有 hasDataset 字段 → 按 true 处理，行为与今天一致。"""
        legacy = [f"27-188-10-{i}" for i in range(1, 9)]
        rows = [self._row(ch) for ch in legacy]
        self.assertTrue(all("hasDataset" not in row for row in rows))
        got = self._run("legacy", rows)
        self.assertEqual(got["cardLinks"], [1] * 8)
        self.assertIn("分析 →", got["text0"])

    def test_214_page_injects_config_from_registry(self):
        import instruments
        import paths
        from ui.pages import device_bts214

        specs = instruments.load_registry(Path(paths.CONFIG_DIR) / "devices.json")
        spec = next(s for s in specs if s.instrument_id == "neware_bts_214")
        expected = instruments.groups(spec)
        page = device_bts214.render(self.dir).decode("utf-8")
        self.assertIn("window.__GRID_CONFIG__", page)
        self.assertIn('"instrument": "neware_bts_214"', page)
        self.assertIn('"refreshMs": 2000', page)
        self.assertIn('"control": false', page)
        # 配置脚本必须在看板脚本之前，否则页面读不到 __GRID_CONFIG__。
        self.assertLess(page.index("window.__GRID_CONFIG__"),
                        page.index("const LEGACY_CHANNELS"))
        self.assertIn("新威 214 · 运行台", page)
        self.assertIn('href="/neware/devices/bts214"', page)
        self.assertEqual(len(expected), 10)
        self.assertTrue(all(len(chs) == 8 for _, chs in expected))
        for name, channels in expected:
            self.assertIn(f'"name": "{name}"', page)
            self.assertIn(f'"{channels[0]}"', page)
        self.assertIn('"27-214-10-8"', page)


if __name__ == "__main__":
    unittest.main()
