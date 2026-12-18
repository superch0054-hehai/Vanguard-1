#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runtime（S1-9）：注册表里每台非 legacy 设备 → 一个适配器，失败只跳过它自己。

全部离线：适配器与客户端都用桩，不建任何连接。
"""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from _bootstrap import APP_DIR  # noqa: E402  （把 app/ 放进 sys.path）

import instruments as I  # noqa: E402
import live_aggregator as LA  # noqa: E402


def _spec(instrument_id: str = "neware_bts_214", **kw) -> I.InstrumentSpec:
    base = dict(instrument_id=instrument_id, label="测试设备",
                host="10.201.38.28", port=502, devid=214, devtype=27,
                subdevices=10, channels_per_subdevice=8,
                channels=I.derive_channels(27, 214, 10, 8), collect="none")
    base.update(kw)
    return I.InstrumentSpec(**base)


class StubAdapter:
    """记录起停；`boom=True` 时 start() 抛异常，用来验“只跳过它自己”。"""

    def __init__(self, boom: bool = False) -> None:
        self.boom = boom
        self.started = False
        self.stopped = False

    def start(self) -> None:
        if self.boom:
            raise RuntimeError("故意失败")
        self.started = True

    def stop(self, timeout: float = 10.0) -> None:
        self.stopped = True

    def health(self) -> dict:
        return {"connected": self.started, "rows": 80}


class RuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "data"
        self.root.mkdir()
        self.logs = Path(self._tmp.name) / "logs"
        LA._AGGREGATORS.clear() if hasattr(LA, "_AGGREGATORS") else None

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _runtime(self, specs, adapters) -> I.Runtime:
        pool = list(adapters)
        return I.Runtime(data_dir=self.root, specs=specs, logs_dir=self.logs,
                         adapter_factory=lambda: pool.pop(0))

    def test_starts_one_adapter_per_device(self) -> None:
        a1, a2 = StubAdapter(), StubAdapter()
        rt = self._runtime([_spec("dev_a"), _spec("dev_b")], [a1, a2])
        rt.start()
        self.assertEqual(sorted(rt.adapters), ["dev_a", "dev_b"])
        self.assertTrue(a1.started and a2.started)
        self.assertEqual(sorted(rt.health()), ["dev_a", "dev_b"])
        self.assertTrue(rt.health()["dev_a"]["connected"])

    def test_legacy_specs_are_not_started(self) -> None:
        legacy = I.legacy_spec(I.LEGACY_CHANNELS)
        rt = self._runtime([legacy], [])
        rt.start()
        self.assertEqual(rt.adapters, {})

    def test_disabled_device_is_not_started(self) -> None:
        """enabled=false 是回滚开关：部署新代码不该自动去连现场设备。"""
        rt = self._runtime([_spec(enabled=False)], [])
        rt.start()
        self.assertEqual(rt.adapters, {})

    def test_one_failing_device_does_not_block_others(self) -> None:
        bad, good = StubAdapter(boom=True), StubAdapter()
        rt = self._runtime([_spec("bad"), _spec("good")], [bad, good])
        rt.start()                      # 不许抛
        self.assertEqual(sorted(rt.adapters), ["good"])
        self.assertTrue(good.started)

    def test_failed_device_retries_and_recovers(self) -> None:
        """启动失败不再永久跳过：后台重试，BTS 恢复后自己接上。"""
        calls: list[int] = []
        good = StubAdapter()

        def factory():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("第一次连不上")
            return good

        rt = I.Runtime(data_dir=self.root, specs=[_spec("dev_retry")],
                       logs_dir=self.logs, adapter_factory=factory)
        rt.retry_interval = 0.05
        try:
            rt.start()
            self.assertNotIn("dev_retry", rt.adapters)
            deadline = time.monotonic() + 2.0
            while "dev_retry" not in rt.adapters and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIn("dev_retry", rt.adapters)
            self.assertTrue(good.started)
            self.assertGreaterEqual(len(calls), 2)
        finally:
            rt.stop()
        self.assertTrue(good.stopped)

    def test_stop_clears_and_stops_every_adapter(self) -> None:
        a1 = StubAdapter()
        rt = self._runtime([_spec()], [a1])
        rt.start()
        rt.stop()
        self.assertTrue(a1.stopped)
        self.assertEqual(rt.adapters, {})
        self.assertEqual(rt.health(), {})

    def test_bucket_channels_empty_for_collect_none(self) -> None:
        rt = self._runtime([_spec(collect="none")], [])
        rt.start()
        self.assertEqual(rt.bucket_channels(), [])

    def test_bucket_channels_lists_whitelist(self) -> None:
        chans = I.derive_channels(27, 214, 10, 8)
        rt = self._runtime([_spec(collect="whitelist",
                                  collect_channels=(chans[0], chans[-1]))], [])
        rt.start()
        self.assertEqual(rt.bucket_channels(), [chans[0], chans[-1]])

    def test_default_client_factory_builds_readonly_client(self) -> None:
        """生产工厂必须真的能构造出只读客户端 —— 注入 factory 的用例覆盖不到这里。

        2026-11-25 实测踩到：这里曾把参数写成 `audit_log=`，而 `ReadOnlyClient`
        的参数名是 `audit_path`，于是真实 Runtime 一构造就 TypeError，被
        “启动失败，跳过”吞掉，214 永远起不来；而所有注入了 factory 的测试仍是绿的。
        """
        from adapters.readonly import ReadOnlyClient
        from neware_client import NewareError

        self.logs.mkdir(parents=True, exist_ok=True)
        audit = self.logs / "audit.log"
        factory = I._default_client_factory(_spec(), audit)
        client = factory()                       # 不 connect，不产生网络流量
        self.assertIsInstance(client, ReadOnlyClient)
        with self.assertRaises(NewareError):
            client.request("<cmd>stop</cmd>")    # 非只读命令必须被拒
        self.assertTrue(audit.exists(), "拒绝必须留下审计记录")

    def test_start_runtime_respects_switches(self) -> None:
        class Cfg:
            data_dir = self.root
            logs_dir = self.logs
            devices_config = self.root / "nope.json"
            dry_run = False
            instruments_enabled = True

        rt = I.start_runtime(Cfg())
        try:
            self.assertEqual(rt.adapters, {})       # 注册表缺失 → 只有 legacy
            self.assertEqual([s.instrument_id for s in rt.specs],
                             [I.LEGACY_INSTRUMENT_ID])
        finally:
            rt.stop()

        Cfg.dry_run = True
        rt = I.start_runtime(Cfg())
        self.assertEqual(rt.specs, [])

        Cfg.dry_run = False
        Cfg.instruments_enabled = False
        rt = I.start_runtime(Cfg())
        self.assertEqual(rt.specs, [])

    def test_registry_from_repo_config(self) -> None:
        """仓库里的 config/devices.json 必须能读出 214 的 80 路（不漏配）。"""
        path = Path(APP_DIR).parent / "config" / "devices.json"
        specs = {s.instrument_id: s for s in I.load_registry(path)}
        self.assertIn("neware_bts_214", specs)
        spec = specs["neware_bts_214"]
        self.assertEqual(len(spec.channels), 80)
        self.assertEqual(spec.channels[0], "27-214-1-1")
        self.assertEqual(spec.channels[-1], "27-214-10-8")
        self.assertEqual(spec.collect, "none")
        self.assertFalse(spec.control)
        self.assertGreater(spec.testid_budget_s, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
