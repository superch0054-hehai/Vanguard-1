#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""neware_stream.py 的离线回放测试（S1-8）。

用 `tests/fixtures/neware214/` 里录制的四份真实报文回放，不连设备。
硬性断言：

* `rows()` 80 行、首 `slot=="1-1"`、末通道 `27-214-10-8`、21 个 v1 键齐全；
* 启动首 tick 的 `inquiredf <= testid_burst_per_tick` 且受 3 秒预算压制；
  未知队列排空后一个 tick `inquiredf <= testid_probe_per_tick`；
* 某通道 stop → working 后，下一 tick 第一个 `inquiredf` 请求体含该通道；
* `getchlstatus` 只回外部通道 → `connected=False`，连续 2 轮后关连接，
  退避序列恰为 [5, 10, 30, 60]；
* 注入非 `ReadOnlyClient` 的 client → 构造时断言失败；
* 214 的 inquire 没有 barcode 属性 → 行里 `barcode is None`；
* `rows()` 返回副本，改返回值不影响内部状态。
"""

import json
import re
import tempfile
import unittest
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402,F401

import channel_test_ledger
import grid_live
import instruments
from adapters.neware_stream import NewareStreamAdapter
from adapters.readonly import ReadOnlyClient
from neware_client import NewareClient, NewareError, Transport

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "neware214"
INSTRUMENT_ID = "neware_bts_214"
CHANNELS = list(instruments.derive_channels(27, 214, 10, 8))

# v1 页面吃的 21 个字段（snapshotAt / stale 是 v2/读取方概念，不计在内）。
V1_KEYS = (
    "channel", "testId", "status", "deviceStatus", "volt", "curr", "cap", "eng",
    "soh", "stepType", "stepTimeS", "cycleId", "updateAt", "barcode", "message",
    "statusAt", "valuesAt", "reservepause", "alerts", "retention", "stepId",
)

_CHANNEL_ATTRS = re.compile(
    r'devtype="(\d+)"\s+devid="(\d+)"\s+subdevid="(\d+)"\s+chlid="(\d+)"')
_DEV_FIELD = re.compile(r'dev="(\d+)-(\d+)-(\d+)-(\d+)-(\d+)"')


class ReplayTransport(Transport):
    """按请求里的通道集合过滤夹具行；可改单路状态、可模拟只回外部通道。"""

    name = "replay"

    def __init__(self, *, external_only: bool = False,
                 fail_inquire: bool = False,
                 skip_devinfo_subdevid: int | None = None) -> None:
        self.external_only = external_only
        self.fail_inquire = fail_inquire
        self.skip_devinfo_subdevid = skip_devinfo_subdevid
        self.connected = False
        self.closed = False
        self.calls: list[str] = []
        self.bodies: list[tuple[str, str]] = []
        self.status_overrides: dict[str, str] = {}
        self._fixtures = {
            name: (FIXTURES / f"{name}.xml").read_text(encoding="utf-8")
            for name in ("getdevinfo", "getchlstatus", "inquire", "inquiredf")
        }

    # -- Transport --------------------------------------------------------

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.closed = True

    def send_recv(self, payload: bytes, timeout=None) -> bytes:
        text = payload.decode("utf-8")
        match = re.search(r"<cmd>([^<]+)</cmd>", text)
        cmd = match.group(1) if match else ""
        self.calls.append(cmd)
        self.bodies.append((cmd, text))
        if cmd == "getdevinfo":
            return self._devinfo_text().encode("utf-8")
        if cmd == "getchlstatus":
            return self._status_response(text)
        if cmd == "inquire":
            if self.fail_inquire:
                raise NewareError("模拟 inquire 持续故障")
            return self._inquire_response(text)
        if cmd == "inquiredf":
            return self._inquiredf_response(text)
        raise AssertionError(f"回放器未准备该命令：{cmd}")

    # -- 回包 --------------------------------------------------------------

    def set_status(self, channel: str, status: str) -> None:
        self.status_overrides[str(channel)] = str(status)

    def _devinfo_text(self) -> str:
        """可选：删掉某个小位机的全部 channel 行，模拟“夹具少一路”。"""
        text = self._fixtures["getdevinfo"]
        if self.skip_devinfo_subdevid is None:
            return text
        marker = f'subdevid="{self.skip_devinfo_subdevid}"'
        kept = [line for line in text.splitlines()
                if not (line.strip().startswith("<channel") and marker in line)]
        return "\n".join(kept)

    def _requested_keys(self, text: str) -> set[str]:
        return {"-".join(match.groups()) for match in _CHANNEL_ATTRS.finditer(text)}

    def _status_response(self, request: str) -> bytes:
        if self.external_only:
            rows = ['<status ip="127.0.0.1" devtype="27" devid="214" '
                    'subdevid="99" chlid="1" reservepause="0">working</status>']
            return self._wrap("getchlstatus", rows)

        requested = self._requested_keys(request)
        rows = []
        for line in self._fixtures["getchlstatus"].splitlines():
            line = line.strip()
            if not line.startswith("<status"):
                continue
            match = _CHANNEL_ATTRS.search(line)
            if match is None:
                continue
            key = "-".join(match.groups())
            if key not in requested:
                continue
            override = self.status_overrides.get(key)
            if override is not None:
                line = re.sub(r">[^<]*</status>", f">{override}</status>", line)
            rows.append(line)
        return self._wrap("getchlstatus", rows)

    def _inquire_response(self, request: str) -> bytes:
        requested = self._requested_keys(request)
        rows = []
        for line in self._fixtures["inquire"].splitlines():
            line = line.strip()
            if not line.startswith("<inquire"):
                continue
            match = _DEV_FIELD.search(line)
            if match is None:
                continue
            key = "-".join(match.groups()[:4])
            if key in requested:
                rows.append(line)
        return self._wrap("inquire", rows)

    def _inquiredf_response(self, request: str) -> bytes:
        requested = self._requested_keys(request)
        rows = []
        for line in self._fixtures["inquiredf"].splitlines():
            line = line.strip()
            if not line.startswith("<chl"):
                continue
            match = _CHANNEL_ATTRS.search(line)
            if match is None:
                continue
            key = "-".join(match.groups())
            if key in requested:
                rows.append(line)
        return self._wrap("inquiredf", rows)

    @staticmethod
    def _wrap(cmd: str, rows: list[str]) -> bytes:
        body = "".join(f"\n    {row}" for row in rows)
        text = ('<?xml version="1.0" encoding="UTF-8"?><bts version="1.0">'
                f'<cmd>{cmd}_resp</cmd><list count="{len(rows)}">{body}'
                "\n  </list></bts>")
        return text.encode("utf-8")


class StepClock:
    """每次调用前进 fixed step；用来证明 3 秒预算会压住 burst。"""

    def __init__(self, step: float = 0.25) -> None:
        self.step = step
        self.now = 0.0

    def __call__(self) -> float:
        self.now += self.step
        return self.now


class FakeSink:
    def __init__(self) -> None:
        self.publishes: list[tuple[str, list[dict]]] = []

    def publish(self, instrument_id: str, rows: list[dict]) -> None:
        self.publishes.append((instrument_id, [dict(row) for row in rows]))


def make_spec() -> instruments.InstrumentSpec:
    return instruments.InstrumentSpec(
        instrument_id=INSTRUMENT_ID,
        label="新威 214 80 通道",
        kind="neware_bts",
        host="10.201.38.28",
        port=502,
        legacy=False,
        collect="none",
        channels=tuple(CHANNELS),
        devid=214,
        devtype=27,
        subdevices=10,
        channels_per_subdevice=8,
        live_interval=5.0,
        control=False,
        testid_probe_per_tick=4,
        testid_burst_per_tick=16,
    )


class NewareStreamAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)
        self.sink = FakeSink()
        self.ledger = channel_test_ledger.ChannelTestLedger(
            self.data_dir / "channel_tests.jsonl", INSTRUMENT_ID)
        self.transports: list[ReplayTransport] = []
        self.sleeps: list[float] = []

    def build(self, *, external_only: bool = False, fail_inquire: bool = False,
              clock=None, skip_devinfo_subdevid: int | None = None):
        def factory() -> ReadOnlyClient:
            transport = ReplayTransport(
                external_only=external_only,
                fail_inquire=fail_inquire,
                skip_devinfo_subdevid=skip_devinfo_subdevid)
            self.transports.append(transport)
            return ReadOnlyClient(NewareClient(transport, 30.0))

        kwargs = {"client_factory": factory, "sleep": self.sleeps.append}
        if clock is not None:
            kwargs["clock"] = clock
        return NewareStreamAdapter(make_spec(), self.sink, self.ledger,
                                   self.data_dir, **kwargs)

    # -- 80 行与 v1 字段 ---------------------------------------------------

    def test_rows_match_v1_shape(self):
        adapter = self.build(clock=lambda: 0.0)
        result = adapter.tick()

        self.assertEqual(result["status_n"], 80)
        self.assertEqual(result["published"], 80)
        self.assertEqual(len(self.sink.publishes), 1)
        self.assertEqual(self.sink.publishes[0][0], INSTRUMENT_ID)

        rows = adapter.rows()
        self.assertEqual(len(rows), 80)
        self.assertEqual(rows[0]["channel"], "27-214-1-1")
        self.assertEqual(rows[0]["slot"], "1-1")
        self.assertEqual(rows[-1]["channel"], "27-214-10-8")
        self.assertEqual(rows[-1]["slot"], "10-8")
        for row in rows:
            for key in V1_KEYS:
                self.assertIn(key, row)
            self.assertEqual(row["instrument_id"], INSTRUMENT_ID)
            self.assertTrue(row["snapshotAt"])
            self.assertTrue(row["statusAt"])

    # -- testid 补查的预算与两种上限 ---------------------------------------

    def test_first_tick_is_burst_capped_and_budget_limited(self):
        adapter = self.build(clock=StepClock(0.25))
        first = adapter.tick()
        # burst 上限 16；3 秒预算会先把它压下来（实测 inquiredf ≈ 265 ms/路）。
        self.assertGreaterEqual(first["inquiredf"], 1)
        self.assertLess(first["inquiredf"], 16)

    def test_steady_tick_falls_back_to_probe_rate(self):
        adapter = self.build(clock=lambda: 0.0)
        # 排空未知队列：每 tick 一次批量询问，批量大小由预算反推，
        # 所以**不能写死几次 tick**（写死 5 次的老假设在批量化后只到 76 路）。
        for _ in range(40):
            if adapter.health()["cached_testids"] == len(CHANNELS):
                break
            adapter.tick()
        self.assertEqual(adapter.health()["cached_testids"], len(CHANNELS))
        steady = adapter.tick()
        self.assertLessEqual(steady["inquiredf"], 4)
        self.assertGreaterEqual(steady["inquiredf"], 1)
        self.assertEqual(len(self.ledger.load()), 80)

    def test_tick_cadence_counts_work_time(self):
        """周期按"起点到起点"算：干完活再睡满一个周期会让 5 秒变 8 秒（T4a 实测）。"""
        self.assertEqual(NewareStreamAdapter._next_wait(0.0, 5.0), 5.0)
        self.assertEqual(NewareStreamAdapter._next_wait(3.0, 5.0), 2.0)
        self.assertEqual(NewareStreamAdapter._next_wait(5.0, 5.0), 0.0)
        self.assertEqual(NewareStreamAdapter._next_wait(7.5, 5.0), 0.0)

    def test_channel_working_jump_is_queried_first(self):
        adapter = self.build(clock=lambda: 0.0)
        transport = self.transports[0]
        transport.set_status("27-214-3-2", "stop")
        for _ in range(5):
            adapter.tick()

        start = len(transport.bodies)
        transport.set_status("27-214-3-2", "working")
        adapter.tick()

        bodies = [body for cmd, body in transport.bodies[start:]
                  if cmd == "inquiredf"]
        self.assertTrue(bodies)
        self.assertIn('subdevid="3"', bodies[0])
        self.assertIn('chlid="2"', bodies[0])
        self.assertIn('devid="214"', bodies[0])

    # -- start()：先核对通道，通过才起线程 --------------------------------

    def test_start_verifies_channels_then_runs_thread(self):
        adapter = self.build(clock=lambda: 0.0)
        adapter.start()
        try:
            self.assertTrue(adapter.health()["thread_alive"])
        finally:
            adapter.stop(1.0)
        self.assertFalse(adapter.health()["thread_alive"])

    def test_start_rejects_missing_channels(self):
        adapter = self.build(clock=lambda: 0.0, skip_devinfo_subdevid=10)
        with self.assertRaises(instruments.RegistryError) as ctx:
            adapter.start()
        self.assertIn("27-214-10-1", str(ctx.exception))
        self.assertFalse(adapter.health()["thread_alive"])
        self.assertTrue(self.transports[0].closed)

    # -- 只读闸 ------------------------------------------------------------

    def test_non_readonly_client_is_rejected_at_construction(self):
        def factory():
            return NewareClient(ReplayTransport(), 30.0)   # 裸客户端，没过只读闸

        with self.assertRaises(AssertionError):
            NewareStreamAdapter(make_spec(), self.sink, self.ledger,
                                self.data_dir, client_factory=factory)

    # -- 半死连接：外部通道 / 重连退避 -------------------------------------

    def test_external_only_status_marks_disconnected_and_backs_off(self):
        adapter = self.build(external_only=True, clock=lambda: 0.0)
        self.assertIs(adapter.health()["connected"], False)

        for _ in range(8):          # 2 轮异常 → 一次退避，共 4 次
            adapter.tick()

        self.assertIs(adapter.health()["connected"], False)
        self.assertTrue(self.transports[0].closed)
        self.assertEqual(self.sleeps, [5.0, 10.0, 30.0, 60.0])

    def test_status_ok_with_persistent_inquire_failure_keeps_backing_off(self):
        adapter = self.build(fail_inquire=True, clock=lambda: 0.0)
        for _ in range(2):
            result = adapter.tick()
            self.assertEqual(result["status_n"], 80)
            self.assertEqual(result["published"], 80)
        self.assertEqual(self.sleeps, [5.0])
        self.assertEqual(len(self.transports), 2)
        self.assertTrue(self.transports[0].closed)
        self.assertFalse(self.transports[1].closed)

        for _ in range(2):
            result = adapter.tick()
            self.assertEqual(result["status_n"], 80)
            self.assertEqual(result["published"], 80)
        self.assertEqual(self.sleeps, [5.0, 10.0])
        self.assertEqual(len(self.transports), 3)
        self.assertTrue(self.transports[0].closed)
        self.assertTrue(self.transports[1].closed)
        self.assertFalse(self.transports[2].closed)

    def test_single_inquire_failure_then_healthy_tick_clears_streak(self):
        adapter = self.build(clock=lambda: 0.0)
        transport = self.transports[0]
        transport.fail_inquire = True
        result = adapter.tick()
        self.assertEqual(result["status_n"], 80)
        self.assertEqual(result["published"], 80)
        self.assertEqual(adapter.health()["anomaly_streak"], 1)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(len(self.transports), 1)

        transport.fail_inquire = False
        result = adapter.tick()
        self.assertEqual(result["status_n"], 80)
        self.assertEqual(result["published"], 80)
        health = adapter.health()
        self.assertEqual(health["anomaly_streak"], 0)
        self.assertEqual(health["backoff_index"], 0)
        self.assertTrue(health["connected"])
        self.assertEqual(self.sleeps, [])
        self.assertEqual(len(self.transports), 1)

    def test_reconnect_then_healthy_tick_clears_backoff_and_streak(self):
        adapter = self.build(clock=lambda: 0.0)
        self.transports[0].fail_inquire = True
        adapter.tick()
        adapter.tick()
        self.assertEqual(self.sleeps, [5.0])
        self.assertEqual(len(self.transports), 2)
        self.assertTrue(self.transports[0].closed)
        self.assertEqual(adapter.health()["backoff_index"], 1)

        result = adapter.tick()
        self.assertEqual(result["status_n"], 80)
        self.assertEqual(result["published"], 80)
        health = adapter.health()
        self.assertTrue(health["connected"])
        self.assertEqual(health["anomaly_streak"], 0)
        self.assertEqual(health["backoff_index"], 0)
        self.assertEqual(self.sleeps, [5.0])
        self.assertEqual(len(self.transports), 2)
        self.assertFalse(self.transports[1].closed)

    # -- barcode 缺失 → None ------------------------------------------------

    def test_missing_barcode_attribute_becomes_none(self):
        self.assertNotIn("barcode", (FIXTURES / "inquire.xml").read_text(
            encoding="utf-8"))
        adapter = self.build(clock=lambda: 0.0)
        adapter.tick()
        rows = adapter.rows()
        self.assertEqual(len(rows), 80)
        self.assertTrue(all(row["barcode"] is None for row in rows))

    # -- hasDataset：214 本期 collect=none，一个桶都没有 --------------------

    def test_collect_none_rows_have_no_dataset(self):
        adapter = self.build(clock=lambda: 0.0)
        adapter.tick()
        rows = adapter.rows()
        self.assertEqual(len(rows), 80)
        self.assertTrue(all(row["hasDataset"] is False for row in rows),
                        "没有 manifest 桶 → 80 行 hasDataset 全 False")
        self.assertTrue(all(isinstance(row["hasDataset"], bool) for row in rows))

    def test_has_dataset_reuses_grid_live_manifest_index(self):
        # 夹具里 27-214-1-1 的 testid 是 332（与生产复现的 key 一致）。
        (self.data_dir / "manifest.jsonl").write_text(
            json.dumps({"channel": "27-214-1-1", "testid": "332",
                        "soh": {"available": True,
                                "capacity_retention_pct": 88}}) + "\n",
            encoding="utf-8")
        adapter = self.build(clock=lambda: 0.0)
        adapter.tick()          # 第一 tick 补查 testid，行里还没有缓存
        adapter.tick()          # 第二 tick 才用上缓存的 1-1→332
        rows = adapter.rows()
        self.assertEqual(rows[0]["channel"], "27-214-1-1")
        self.assertIs(rows[0]["hasDataset"], True,
                      "manifest 有 (27-214-1-1, 332) → True")
        self.assertEqual(rows[0]["soh"], 88.0)
        self.assertTrue(all(row["hasDataset"] is False for row in rows[1:]),
                        "其它通道没有桶 → False")

    # -- rows() 是副本 ------------------------------------------------------

    def test_rows_returns_a_copy(self):
        adapter = self.build(clock=lambda: 0.0)
        adapter.tick()
        rows = adapter.rows()
        original_volt = rows[0]["volt"]
        rows[0]["volt"] = 999.0
        rows[0]["channel"] = "tampered"
        self.assertEqual(adapter.rows()[0]["volt"], original_volt)
        self.assertEqual(adapter.rows()[0]["channel"], "27-214-1-1")
        self.assertEqual(len(adapter.rows()), 80)


if __name__ == "__main__":
    unittest.main()
