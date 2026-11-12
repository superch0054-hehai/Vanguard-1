#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""collector.py 连接状态机的离线测试（不连设备、不起线程）。

钉住四件事：

1. **状态怎么走**：`CONNECTING → READY → DEGRADED → RECONNECTING → READY`，
   且只在**变化**时打一行 `[连接状态] OLD -> NEW（原因）`（稳态不刷屏）；
2. **空回包不冒充**：四路 deviceStatus 全 unknown / 实时值全空 → 状态降级，
   但上一份好快照**一个字节都不许被覆盖**（2026-10-23 真机事故的正面证据）；
3. **恢复只有一条路**：连续两轮异常 → 主动断开 → 下一轮 connect 成功 → READY；
4. **串行**：状态轮询 / 快照 / 增量 / 控制只用同一条连接，同一时刻只有一条命令
   在路上（用计数证，不靠读代码 —— 这是"采集器是 BTS 502 唯一客户端"的底线）。

    python selftest_collector_state.py

★ 为什么复用 `selftest_collector.py` 的假客户端：那套 fake 的帧形状是照真机抓的
  （协议回包形状踩过坑），另写一套很容易"看着绿、其实喂进去的东西不像真的"。
"""

import contextlib
import io
import json
import shutil
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import collector as C
import grid_live as G
from neware_client import NewareError, parse_channel

# 复用现有夹具：`Checker` 只做 PASS/FAIL 计数，`FakeTransport` 是可改状态的假设备。
from selftest_collector import Checker, FakeTransport

BAR = "=" * 66
OUT = TMP / "collector_state_out"
CH_KEY = "27-188-10-2"
TESTID = "244"


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def _frame(body: str) -> bytes:
    """和 FakeTransport 完全一致的帧封装（反例：少了 </bts> 会被当坏包）。"""
    return ('<?xml version="1.0" encoding="UTF-8"?><bts version="1.0">'
            + body + '</bts>').encode("utf-8") + b"\n\n#\r\n"


class TrackedTransport(FakeTransport):
    """FakeTransport + 连接计数 / 并发现场 / 可编排的失败。

    ★ `in_flight` 是这组用例里"串行"的唯一证据：进入 send_recv +1、离开 -1，
      只要出现过 >1 就说明有并发或重入。串行性没有"行为报错"可看，
      不把现场记下来就等于没测。
    """

    name = "tracked"

    def __init__(self) -> None:
        super().__init__()
        self.connect_calls = 0
        self.close_calls = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.overlaps = 0
        # ---- 可编排的故障 ----
        self.status_failures = 0        # 接下来几次 getchlstatus 回空包
        self.foreign_channels = False   # getchlstatus 只回别人的通道
        self.inquiredf_failures = 0     # 接下来几次 inquiredf 报通讯错误

    def connect(self) -> None:
        self.connect_calls += 1

    def close(self) -> None:
        self.close_calls += 1

    def send_recv(self, payload: bytes, timeout=None) -> bytes:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        if self.in_flight > 1:
            self.overlaps += 1
        try:
            if b"<cmd>getchlstatus</cmd>" in payload:
                if self.status_failures > 0:
                    self.status_failures -= 1
                    self.calls.append("getchlstatus")
                    return _frame('<cmd>getchlstatus_resp</cmd><list count="0"></list>')
                if self.foreign_channels:
                    self.calls.append("getchlstatus")
                    return _frame(
                        '<cmd>getchlstatus_resp</cmd><list count="1">'
                        '<status ip="127.0.0.1" devtype="27" devid="188" '
                        'subdevid="10" chlid="99" reservepause="0">working</status>'
                        '</list>')
            if b"<cmd>inquiredf</cmd>" in payload and self.inquiredf_failures > 0:
                self.inquiredf_failures -= 1
                self.calls.append("inquiredf")
                raise NewareError("模拟：inquiredf 通讯失败")
            return super().send_recv(payload, timeout)
        finally:
            self.in_flight -= 1


@contextlib.contextmanager
def transport_factory(queue: list[TrackedTransport],
                      created: list[TrackedTransport]):
    """把 `_build_transport` 换成"按剧本发一条假连接"，并记下到底建了几条。

    ★ 每次 connect 都从这里取 —— 所以"偷偷多建一条连接"会直接体现在
      `len(created)` 上，而不是靠读代码相信它不会。
    """
    orig = C.Collector._build_transport

    def build(self):
        tr = queue.pop(0) if queue else TrackedTransport()
        created.append(tr)
        return tr

    C.Collector._build_transport = build
    try:
        yield created
    finally:
        C.Collector._build_transport = orig


@contextlib.contextmanager
def captured():
    """接住 log() 的输出（log 走 stdout）。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def make_collector(data_dir: Path = OUT, **overrides) -> C.Collector:
    """建一个**真的走 connect()** 的采集器（与现有套件的 make_collector 不同：
    这里不手工塞 transport/client，否则 `_build_transport` 与状态机都测不到）。"""
    cfg = C.Config(
        host="1.2.3.4",
        channels=[CH_KEY],
        data_dir=data_dir,
        poll_interval=0,
        live_interval=10,
        settle_seconds=0,
        max_wait_upload=5,
        reconnect_delay=0,
        incremental_enabled=False,
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    col = C.Collector(cfg)
    col.channels = [parse_channel(CH_KEY)]
    col.collected = set()
    return col


def state_lines(text: str) -> list[str]:
    """日志里的状态转换行（用来数"是不是只在变化时打了一行"）。"""
    return [line for line in text.splitlines() if "[连接状态]" in line]


def fresh_dir(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# ① 初始状态与首次连接
# ---------------------------------------------------------------------------

def test_initial_and_connect(c: Checker) -> None:
    tr = TrackedTransport()
    created: list[TrackedTransport] = []
    col = make_collector()
    c.eq(col.conn_state, C.CONN_CONNECTING,
         "★ 刚建好 = CONNECTING（还没有可用连接）")

    with transport_factory([tr], created):
        with captured() as buf:
            col.connect()

    out = buf.getvalue()
    c.eq(col.conn_state, C.CONN_READY, "connect 成功 → READY")
    c.ok("[连接状态] CONNECTING -> READY" in out,
         "★ 首次连接写了一行状态转换", out)
    c.eq(len(created), 1, "只建立了一条连接")
    c.ok(col.transport is tr and col.client is not None,
         "client 用的就是这条连接")
    c.eq((col._poll_anomalies, col._live_anomalies), (0, 0),
         "异常计数从 0 起")

    # 状态没变就不许再打一行（稳态不刷屏）—— 这是 `_set_state` 的核心约束。
    with captured() as buf2:
        changed = col._set_state(C.CONN_READY, "重复设置同一个状态")
    c.ok(changed is False, "重复设置同一状态 → 不算一次转换")
    c.ok(state_lines(buf2.getvalue()) == [], "★ 状态没变 → 一行都不打",
         buf2.getvalue())

    raised = None
    try:
        col._set_state("NOT_A_STATE", "坏状态")
    except ValueError as exc:
        raised = exc
    c.ok(isinstance(raised, ValueError),
         "★ 拼错的状态名当场报错（不静默收下一个没人认识的字符串）",
         repr(raised))

    # 原因必须是一行、有上限：状态日志会被反复读，也不许把整段原始报文塞进去。
    brief = C.Collector._why_brief("第一行\n第二行\t" + "x" * 500)
    c.ok(len(brief) <= 80 and "\n" not in brief and "\t" not in brief,
         f"★ 原因折成一行并截断（长度 {len(brief)}）", brief)


# ---------------------------------------------------------------------------
# ② 正常一轮：保持 READY、异常计数清零、不刷状态日志
# ---------------------------------------------------------------------------

def test_normal_round_keeps_ready(c: Checker) -> None:
    tr = TrackedTransport()
    created: list[TrackedTransport] = []
    col = make_collector()

    with transport_factory([tr], created):
        with captured():
            col.connect()
        with captured() as buf:
            n = col.poll_once()
        with captured() as buf_live:
            ok_live = col.live_pass()

    c.eq(n, 0, "working 状态不采集（业务结果不变）")
    c.ok(ok_live is True, "正常一轮能写出快照")
    c.eq(col.conn_state, C.CONN_READY, "★ 正常一轮之后仍是 READY")
    c.eq((col._poll_anomalies, col._live_anomalies), (0, 0),
         "★ 正常一轮 → 异常计数是 0")
    c.ok(state_lines(buf.getvalue()) == [],
         "★ 状态轮询正常时不打状态日志", buf.getvalue())
    c.ok(state_lines(buf_live.getvalue()) == [],
         "★ 快照正常时也不打状态日志", buf_live.getvalue())
    c.ok(col.running_testid.get(CH_KEY) == TESTID,
         "进行中的测试号照旧被记下（行为等价）", str(col.running_testid))


# ---------------------------------------------------------------------------
# ③ 空状态 / 全 unknown：降级，但不覆盖好快照
# ---------------------------------------------------------------------------

def test_degraded_keeps_good_snapshot(c: Checker) -> None:
    tr = TrackedTransport()
    created: list[TrackedTransport] = []
    col = make_collector()

    with transport_factory([tr], created):
        with captured():
            col.connect()
            c.ok(col.live_pass() is True, "先写一份好快照")
            path = OUT / G.LIVE_REL
            good = path.read_bytes()

            # 设备对四路都回“空状态”：deviceStatus 全 unknown（半死连接的典型形状）
            tr.status = ""
            with captured() as buf:
                ok = col.live_pass()

    out = buf.getvalue()
    c.ok(ok is False, "★ 8 路全 unknown → 不写快照")
    c.eq(col.conn_state, C.CONN_DEGRADED, "★★ 状态变 DEGRADED")
    c.eq(col._live_anomalies, 1, "★ 连续异常轮数 +1")
    c.ok(len(state_lines(out)) == 1, "★ 只打一行状态转换", out)
    c.ok("8 路 deviceStatus 全 unknown" in out,
         "★ 原因写清楚了是哪条命令没回来", out)
    c.eq(path.read_bytes(), good,
         "★★ 上一份好快照一个字节都没被覆盖（空包不冒充）")
    c.ok(col.client is not None, "第一轮只降级，不立刻断开（两轮才动手）")

    # 设备恢复 → 正常一轮就把计数清零、状态回 READY（不是一直挂着 DEGRADED）。
    tr.status = "working"
    with captured() as buf_ok:
        c.ok(col.live_pass() is True, "设备恢复后能再次写出快照")
    c.eq(col._live_anomalies, 0, "★★ 正常一轮 → 快照异常计数清零")
    c.eq(col.conn_state, C.CONN_READY, "★★ DEGRADED + 正常一轮 → READY")
    c.ok("DEGRADED -> READY" in buf_ok.getvalue(),
         "★ 恢复也留一行状态（不是悄悄变回去）", buf_ok.getvalue())

    # 换一种异常形状：状态正常、实时值全空（`updateAt` 全 None）。
    tr2 = TrackedTransport()
    col2 = make_collector()
    with transport_factory([tr2], []):
        with captured():
            col2.connect()
            c.ok(col2.live_pass() is True, "另一条连接也先写一份好快照")
            good2 = path.read_bytes()
            tr2.empty_inquire = True
            with captured() as buf2:
                ok2 = col2.live_pass()

    c.ok(ok2 is False, "★ 实时值全空 → 也不写快照")
    c.eq(col2.conn_state, C.CONN_DEGRADED, "★ 实时值全空同样算异常轮")
    c.ok("8 路 updateAt 全空" in buf2.getvalue(),
         "★ 原因指向实时值查询（与状态查询区分开）", buf2.getvalue())
    c.eq(path.read_bytes(), good2, "★★ 实时值全空也不覆盖好快照")


# ---------------------------------------------------------------------------
# ④ 连续两轮异常 → 主动断开 → 重连成功回 READY
# ---------------------------------------------------------------------------

def test_two_anomalies_reconnect_then_ready(c: Checker) -> None:
    tr1, tr2 = TrackedTransport(), TrackedTransport()
    created: list[TrackedTransport] = []
    col = make_collector()

    with transport_factory([tr1, tr2], created):
        with captured():
            col.connect()
            c.ok(col.live_pass() is True, "先写一份好快照")
            path = OUT / G.LIVE_REL
            good = path.read_bytes()

            # 第 1 轮异常：四路全 unknown
            tr1.status = ""
            with captured() as buf1:
                c.ok(col.live_pass() is False, "第 1 轮异常不写快照")
            c.eq(col.conn_state, C.CONN_DEGRADED, "第 1 轮 → DEGRADED")
            c.ok(col.client is not None, "第 1 轮还不断开")

            # 第 2 轮异常：实时值全空（不同的命令、同一类故障）
            tr1.status = "working"
            tr1.empty_inquire = True
            with captured() as buf2:
                c.ok(col.live_pass() is False, "第 2 轮异常不写快照")

        out2 = buf2.getvalue()
        c.eq(col.conn_state, C.CONN_RECONNECTING,
             "★★ 连续两轮异常 → RECONNECTING")
        c.ok(col.client is None and col.transport is None,
             "★★ 主动断开（client / transport 都置空）")
        c.eq(tr1.close_calls, 1, "★ 传输层被真的关掉（close 调了一次）")
        c.ok("DEGRADED -> RECONNECTING" in out2,
             "★ 日志写明 DEGRADED -> RECONNECTING", out2)
        c.eq(col._live_anomalies, 0, "断开后重新计数（新连接从 0 起）")
        c.eq(path.read_bytes(), good,
             "★★ 两轮异常都没有覆盖上一份好快照")

        # 主循环下一轮会 connect；这里直接演那一步。
        with captured() as buf3:
            col.connect()
        c.eq(col.conn_state, C.CONN_READY, "★★ 重连成功 → READY")
        c.ok("RECONNECTING -> READY" in buf3.getvalue(),
             "★ 日志写明 RECONNECTING -> READY", buf3.getvalue())
        c.eq(tr2.connect_calls, 1, "第二次连接用的是新传输层")
        c.eq(len(created), 2, "★ 全程只建了两条连接（旧的关掉、新的接上）")

        with captured() as buf4:
            ok = col.live_pass()
        c.ok(ok is True, "恢复后能正常写快照")
        c.eq(col.conn_state, C.CONN_READY, "恢复后保持 READY")
        c.ok(state_lines(buf4.getvalue()) == [],
             "★ 恢复后的正常轮不再刷状态日志", buf4.getvalue())


# ---------------------------------------------------------------------------
# ⑤ 状态轮询的两条异常判据
# ---------------------------------------------------------------------------

def test_poll_anomalies(c: Checker) -> None:
    # ---- 空状态：照旧抛通讯异常（业务结果不变），但先记一次异常轮 ----
    tr = TrackedTransport()
    col = make_collector()
    with transport_factory([tr], []):
        with captured():
            col.connect()
            col.poll_once()
        c.eq(col.conn_state, C.CONN_READY, "正常一轮后 READY")

        tr.empty_status = True
        raised = None
        with captured() as buf:
            try:
                col.poll_once()
            except NewareError as exc:
                raised = exc
        c.ok(isinstance(raised, NewareError),
             "★★ 空状态仍然抛 NewareError（交给主循环重连，业务结果不变）",
             repr(raised))
        c.eq(col.conn_state, C.CONN_DEGRADED, "★★ 空状态 → DEGRADED")
        c.eq(col._poll_anomalies, 1, "★ 状态轮询的异常计数 +1")
        c.ok("状态查询返回空" in buf.getvalue(),
             "★ 状态日志写明原因", buf.getvalue())

        # ---- 恢复正常一轮：计数清零、状态回 READY ----
        tr.empty_status = False
        with captured() as buf_ok:
            col.poll_once()
        c.eq(col._poll_anomalies, 0, "★★ 正常一轮 → 异常计数清零")
        c.eq(col.conn_state, C.CONN_READY, "★★ DEGRADED + 正常一轮 → READY")
        c.ok("DEGRADED -> READY" in buf_ok.getvalue(),
             "★ 恢复也留一行状态", buf_ok.getvalue())

        # ---- 连续两轮空状态：达到阈值，主动断开 ----
        tr.empty_status = True
        raised_a = raised_b = None
        with captured():
            try:
                col.poll_once()
            except NewareError as exc:
                raised_a = exc
        with captured() as buf2:
            try:
                col.poll_once()
            except NewareError as exc:
                raised_b = exc

    c.ok(isinstance(raised_a, NewareError) and isinstance(raised_b, NewareError),
         "连续两轮都照旧抛异常（不改业务结果）", f"{raised_a!r} / {raised_b!r}")
    c.eq(col.conn_state, C.CONN_RECONNECTING,
         "★★ 连续两轮空状态 → RECONNECTING")
    c.ok(col.client is None, "★★ 达到阈值就断开")
    c.eq(tr.close_calls, 1, "★ 旧传输层被关掉")
    c.ok("连续 2 轮异常" in buf2.getvalue(),
         "★ 断开原因写明“连续 2 轮异常”", buf2.getvalue())

    # ---- 本项目通道全无：同样算通讯异常 ----
    tr2 = TrackedTransport()
    tr2.foreign_channels = True
    col2 = make_collector()
    with transport_factory([tr2], []):
        with captured():
            col2.connect()
        with captured() as buf3:
            raised3 = None
            try:
                col2.poll_once()
            except NewareError as exc:
                raised3 = exc
    c.ok(isinstance(raised3, NewareError),
         "★★ 只回别人的通道 → 也抛通讯异常", repr(raised3))
    c.eq(col2.conn_state, C.CONN_DEGRADED,
         "★★ 状态查询没覆盖本项目通道 → DEGRADED")
    c.ok("本项目的任何通道" in buf3.getvalue(),
         "★ 原因写明“没有返回本项目的通道”", buf3.getvalue())


# ---------------------------------------------------------------------------
# ⑥ 完整主循环：故障 → 重连 → READY（不是只测单个方法）
# ---------------------------------------------------------------------------

def test_run_reconnects_then_ready(c: Checker) -> None:
    tr1, tr2 = TrackedTransport(), TrackedTransport()
    tr1.status_failures = 1          # 第一次状态查询就碰上“半死”
    created: list[TrackedTransport] = []
    run_dir = fresh_dir(OUT / "run")
    col = make_collector(run_dir, once=True)

    with transport_factory([tr1, tr2], created):
        with captured() as buf:
            rc = col.run()

    out = buf.getvalue()
    c.eq(rc, 0, "run(--once) 正常返回 0")
    c.eq(col.conn_state, C.CONN_READY, "★★ 走完一圈停在 READY（已恢复）")
    c.ok(len(created) == 2,
         "★ 只建了两条连接：失败的那条 + 重连的那条", str(len(created)))
    c.eq(tr1.close_calls, 1, "★ 失败的那条被关掉（没有泄漏第二条连接）")
    c.eq(tr1.connect_calls, 1, "旧连接只连过一次")
    c.eq(tr2.connect_calls, 1, "新连接只连过一次")

    # 状态顺序必须和事实顺序一致：连上 → 出错降级 → 断开重连 → 再连上。
    for token in ("CONNECTING -> READY",
                  "READY -> DEGRADED",
                  "DEGRADED -> RECONNECTING",
                  "RECONNECTING -> READY"):
        c.ok(token in out, f"★ 日志里有「{token}」", out)
    c.ok(len(state_lines(out)) == 4,
         "★★ 一次故障 + 一次恢复正好四个转换点（不多不少）", out)

    # 两条连接都不许出现并发使用。
    c.eq((tr1.max_in_flight, tr1.overlaps), (1, 0),
         "★★ 旧连接：同一时刻只有一条命令在路上")
    c.eq((tr2.max_in_flight, tr2.overlaps), (1, 0),
         "★★ 新连接：同一时刻只有一条命令在路上")


# ---------------------------------------------------------------------------
# ⑦ 串行：四件事共用一条连接
# ---------------------------------------------------------------------------

def test_serial_single_client(c: Checker) -> None:
    tr = TrackedTransport()
    tr.uploaded = 30
    tr.detail_rows = 30
    tr.complete = False
    created: list[TrackedTransport] = []
    data = fresh_dir(OUT / "serial")
    col = make_collector(data)

    with transport_factory([tr], created):
        with captured() as buf:
            col.connect()
            client = col.client
            col.poll_once()
            col.live_pass()
            added = col.incremental_pass(col.channels)
            handled = col.control_pass()

    c.ok(added > 0, f"增量真的拉了数据（{added} 行）", buf.getvalue())
    c.eq(handled, 0, "没有控制请求时 control_pass 返回 0（不碰设备）")
    c.eq(len(created), 1,
         "★★ 状态/快照/增量/控制四件事只建了一条连接")
    c.eq(tr.connect_calls, 1, "★ 中途没有重新 connect")
    c.ok(col.client is client,
         "★ 用的还是同一个 client（没有新开客户端）")
    c.ok(col.transport is tr, "★ 也没有换传输层")
    c.eq(tr.max_in_flight, 1,
         "★★ 同一时刻只有一条命令在路上（串行）")
    c.eq(tr.overlaps, 0, "★★ 没有重入/并发（一次交叠都不许有）")
    c.ok(len(tr.calls) >= 8,
         f"★ 这条连接真的跑了多类命令（{len(tr.calls)} 条），不是空转",
         str(tr.calls[:12]))


# ---------------------------------------------------------------------------
# ⑧ 局部失败只降级、不断开（不改业务结果）
# ---------------------------------------------------------------------------

def test_incremental_failure_degrades_without_disconnect(c: Checker) -> None:
    tr = TrackedTransport()
    tr.uploaded = 10
    tr.detail_rows = 10
    tr.complete = False
    data = fresh_dir(OUT / "soft")
    col = make_collector(data)

    with transport_factory([tr], []):
        with captured():
            col.connect()
            col.poll_once()

        tr.inquiredf_failures = 1       # 让下面这一轮的 inquiredf 报通讯错误
        with captured() as buf:
            added = col.incremental_pass(col.channels)

    out = buf.getvalue()
    c.eq(added, 0, "★★ 增量通讯失败 → 0 行（业务结果与改动前一致）")
    c.eq(col.conn_state, C.CONN_DEGRADED, "★ 状态如实变差")
    c.ok(col.client is not None, "★★ 单通道失败不断开大家共用的连接")
    c.eq((col._poll_anomalies, col._live_anomalies), (0, 0),
         "★ 局部失败不计入“连续两轮”阈值")
    c.ok("增量读取" in out and "通讯失败" in out,
         "★ 日志写明是哪个通道通讯失败", out)

    with captured() as buf2:
        col.poll_once()
    c.eq(col.conn_state, C.CONN_READY, "★★ 下一轮状态查询正常 → 回 READY")
    c.ok("DEGRADED -> READY" in buf2.getvalue(),
         "★ 恢复也留一行（不是悄悄变回去）", buf2.getvalue())


# ---------------------------------------------------------------------------
# ⑨ 心跳与主动收工
# ---------------------------------------------------------------------------

def test_heartbeat_and_clean_stop(c: Checker) -> None:
    tr = TrackedTransport()
    col = make_collector()
    with transport_factory([tr], []):
        with captured():
            col.connect()
            col.poll_once()

    hb = json.loads(col.status_path.read_text(encoding="utf-8"))
    c.eq(hb.get("conn_state"), C.CONN_READY,
         "★ 心跳里带连接状态（运维不必翻日志）")
    c.eq(hb.get("consecutive_anomalies"), {"poll": 0, "live": 0},
         "★ 心跳里带连续异常轮数（分两本账）")

    with captured() as buf:
        col.disconnect("测试收工")
    c.eq(col.conn_state, C.CONN_STOPPED, "★ 主动收工 → STOPPED（不是 RECONNECTING）")
    c.ok("-> STOPPED" in buf.getvalue(),
         "★ 收工也留一行状态", buf.getvalue())

    # 不给原因时只管关连接、不猜状态：重连状态由 `_reconnect()` 设。
    with transport_factory([TrackedTransport()], []):
        with captured():
            col.connect()
        with captured() as buf2:
            col.disconnect()
    c.eq(col.conn_state, C.CONN_READY,
         "★ 不带原因地关闭不猜状态（重连场景由 _reconnect 先设好）")
    c.ok(state_lines(buf2.getvalue()) == [],
         "★ 因此也不打状态日志", buf2.getvalue())


# ---------------------------------------------------------------------------

def main() -> int:
    fresh_dir(OUT)
    c = Checker()

    sections = [
        ("① 初始状态与首次连接", test_initial_and_connect),
        ("② 正常一轮：保持 READY、不刷状态日志", test_normal_round_keeps_ready),
        ("③ 空状态 / 全 unknown：降级但不覆盖好快照", test_degraded_keeps_good_snapshot),
        ("④ 连续两轮异常 → 断开 → 重连回 READY", test_two_anomalies_reconnect_then_ready),
        ("⑤ 状态轮询的两条异常判据", test_poll_anomalies),
        ("⑥ 完整主循环：故障 → 重连 → READY", test_run_reconnects_then_ready),
        ("⑦ 串行：四件事共用一条连接", test_serial_single_client),
        ("⑧ 局部失败只降级、不断开", test_incremental_failure_degrades_without_disconnect),
        ("⑨ 心跳与主动收工", test_heartbeat_and_clean_stop),
    ]
    for title, fn in sections:
        print()
        print(BAR)
        print(title)
        print(BAR)
        fn(c)

    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
