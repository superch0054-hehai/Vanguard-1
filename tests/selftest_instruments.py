#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""instruments.py 的离线测试：注册表解析、缺文件默认、通道核对、分组、collect。"""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from _bootstrap import CONFIG_DIR  # noqa: E402

import instruments


def make_214_devinfo():
    return {
        "channels": [
            {"devtype": 27, "devid": 214, "subdevid": sub, "chlid": chl}
            for sub in range(1, 11)
            for chl in range(1, 9)
        ]
    }


class InstrumentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def specs(self):
        return instruments.load_registry(CONFIG_DIR / "devices.json")

    def spec_by_id(self, instrument_id):
        for spec in self.specs():
            if spec.instrument_id == instrument_id:
                return spec
        self.fail(f"注册表里没有 {instrument_id}")

    # -- 缺文件 ------------------------------------------------------------

    def test_missing_file_returns_legacy_only(self):
        specs = instruments.load_registry(self.root / "no-such-devices.json")
        self.assertEqual([s.instrument_id for s in specs],
                         ["neware_bts_188"])
        legacy = specs[0]
        self.assertTrue(legacy.legacy)
        self.assertEqual(legacy.collect, "all")
        self.assertEqual(len(legacy.channels), 8)
        self.assertEqual(legacy.channels[0], "27-188-10-1")
        self.assertEqual(legacy.channels[-1], "27-188-10-8")

    def test_missing_file_legacy_spec_helper(self):
        legacy = instruments.legacy_spec(["27-188-10-1"])
        self.assertEqual(legacy.instrument_id, instruments.LEGACY_INSTRUMENT_ID)
        self.assertTrue(legacy.legacy)
        self.assertEqual(legacy.channels, ("27-188-10-1",))

    # -- 真实配置 ----------------------------------------------------------

    def test_real_config_has_188_and_214(self):
        specs = self.specs()
        self.assertEqual([s.instrument_id for s in specs],
                         ["neware_bts_188", "neware_bts_214"])
        old = self.spec_by_id("neware_bts_188")
        self.assertTrue(old.legacy)
        self.assertEqual(old.collect, "all")
        self.assertEqual(len(old.channels), 8)

    def test_214_derived_channels(self):
        spec = self.spec_by_id("neware_bts_214")
        self.assertFalse(spec.legacy)
        self.assertEqual(spec.collect, "none")
        self.assertFalse(spec.control)
        self.assertEqual(spec.testid_probe_per_tick, 4)
        self.assertEqual(spec.testid_burst_per_tick, 16)
        self.assertEqual((spec.devid, spec.devtype), (214, 27))
        self.assertEqual((spec.subdevices, spec.channels_per_subdevice), (10, 8))
        self.assertEqual(len(spec.channels), 80)
        self.assertEqual(spec.channels[0], "27-214-1-1")
        self.assertEqual(spec.channels[-1], "27-214-10-8")

    # -- 通道核对 ----------------------------------------------------------

    def test_verify_channels_accepts_full_devinfo(self):
        spec = self.spec_by_id("neware_bts_214")
        instruments.verify_channels(spec, make_214_devinfo())

    def test_verify_channels_missing_one_names_it(self):
        spec = self.spec_by_id("neware_bts_214")
        devinfo = make_214_devinfo()
        devinfo["channels"] = [
            row for row in devinfo["channels"]
            if not (row["subdevid"] == 3 and row["chlid"] == 2)
        ]
        with self.assertRaises(instruments.RegistryError) as ctx:
            instruments.verify_channels(spec, devinfo)
        message = str(ctx.exception)
        self.assertIn("27-214-3-2", message)
        self.assertIn("缺失", message)

    # -- 端点去重（同一 host 只允许一条连接）--------------------------------

    def _write_registry(self, devices):
        path = self.root / "devices.json"
        path.write_text(json.dumps({"schema_version": 1, "devices": devices},
                                   ensure_ascii=False), encoding="utf-8")
        return path

    def _device(self, instrument_id, host, port=502, devid=214, **kw):
        base = {"instrument_id": instrument_id, "host": host, "port": port,
                "devid": devid, "devtype": 27, "subdevices": 10,
                "channels_per_subdevice": 8, "collect": "none"}
        base.update(kw)
        return base

    def test_two_devices_on_same_endpoint_are_rejected(self):
        """抄一份配置、只改 instrument_id —— 必须拒绝，否则会对同一台 BTS 开第二条连接。"""
        path = self._write_registry([
            self._device("neware_bts_214", "10.201.38.28"),
            self._device("neware_bts_215", "10.201.38.28"),
        ])
        with self.assertRaises(instruments.RegistryError) as ctx:
            instruments.load_registry(path)
        message = str(ctx.exception)
        self.assertIn("neware_bts_214", message)
        self.assertIn("neware_bts_215", message)
        self.assertIn("10.201.38.28", message)

    def test_new_device_sharing_legacy_host_is_rejected(self):
        """最危险的一种：把新设备的 host 抄成老设备的 .47.169（连带 devid 也抄成 188 就能骗过通道核对）。"""
        path = self._write_registry([
            {"instrument_id": "neware_bts_188", "host": "10.201.47.169",
             "port": 502, "legacy": True, "devid": 188, "devtype": 27,
             "channels": ["27-188-10-1"], "collect": "all"},
            self._device("neware_bts_214", "10.201.47.169", devid=188,
                         channels=["27-188-10-1"]),
        ])
        with self.assertRaises(instruments.RegistryError) as ctx:
            instruments.load_registry(path)
        self.assertIn("端点重复", str(ctx.exception))

    def test_same_host_different_port_is_fine(self):
        path = self._write_registry([
            self._device("neware_bts_214", "10.201.38.28", port=502),
            self._device("neware_bts_215", "10.201.38.28", port=503),
        ])
        self.assertEqual(len(instruments.load_registry(path)), 2)

    def test_empty_host_not_deduped(self):
        path = self._write_registry([
            self._device("neware_bts_214", ""),
            self._device("neware_bts_215", ""),
        ])
        self.assertEqual(len(instruments.load_registry(path)), 2)

    def test_real_config_has_no_duplicate_endpoints(self):
        hosts = [(s.host, s.port) for s in self.specs() if s.host]
        self.assertEqual(len(hosts), len(set(hosts)), f"仓库注册表端点重复：{hosts}")

    # -- 走错门要说清（devid 不符）-----------------------------------------

    def test_verify_channels_reports_wrong_devid(self):
        """host 连到了另一台 BTS：devid 不符要单独说，不能混成“通道不一致”。"""
        spec = self._spec_214_with_host("10.201.47.169")
        devinfo = {"channels": [
            {"devtype": 27, "devid": 188, "subdevid": 10, "chlid": i}
            for i in range(1, 9)
        ]}
        with self.assertRaises(instruments.RegistryError) as ctx:
            instruments.verify_channels(spec, devinfo)
        message = str(ctx.exception)
        self.assertIn("走错门", message)
        self.assertIn("188", message)
        self.assertIn("214", message)
        self.assertIn("10.201.47.169", message)

    def _spec_214_with_host(self, host):
        return replace(self.spec_by_id("neware_bts_214"), host=host)

    # -- 分组 --------------------------------------------------------------

    def test_groups_are_ten_units_of_eight(self):
        spec = self.spec_by_id("neware_bts_214")
        grouped = instruments.groups(spec)
        self.assertEqual(len(grouped), 10)
        self.assertEqual([name for name, _ in grouped],
                         [f"单元 {i}" for i in range(1, 11)])
        for index, (_, channels) in enumerate(grouped, start=1):
            self.assertEqual(len(channels), 8)
            self.assertEqual(channels[0], f"27-214-{index}-1")
            self.assertEqual(channels[-1], f"27-214-{index}-8")

    # -- 展示分组（温度分区）-----------------------------------------------

    def test_display_groups_by_temperature_zone(self):
        """214 现场三个温区：45 ℃ = 单元 1–4，60 ℃ = 单元 5–8，低温 = 9–10。"""
        spec = self.spec_by_id("neware_bts_214")
        grouped = instruments.display_groups(spec)
        self.assertEqual([name for name, _ in grouped],
                         ["45 ℃（单元 1–4）", "60 ℃（单元 5–8）",
                          "低温（单元 9–10）"])
        self.assertEqual([len(chs) for _, chs in grouped], [32, 32, 16])
        self.assertEqual(grouped[0][1][0], "27-214-1-1")
        self.assertEqual(grouped[0][1][-1], "27-214-4-8")
        self.assertEqual(grouped[1][1][0], "27-214-5-1")
        self.assertEqual(grouped[1][1][-1], "27-214-8-8")
        self.assertEqual(grouped[2][1][0], "27-214-9-1")
        self.assertEqual(grouped[2][1][-1], "27-214-10-8")
        flat = [ch for _, chs in grouped for ch in chs]
        self.assertEqual(len(flat), 80)
        self.assertEqual(sorted(flat), sorted(spec.channels), "分区不许漏/重通道")

    def test_display_groups_without_zones_is_units(self):
        spec = replace(self.spec_by_id("neware_bts_214"), zones=())
        self.assertEqual(instruments.display_groups(spec),
                         instruments.groups(spec))

    def test_display_groups_reject_duplicate_or_unknown_units(self):
        spec = self.spec_by_id("neware_bts_214")
        with self.assertRaises(instruments.RegistryError):
            instruments.display_groups(
                replace(spec, zones=(("45 ℃", (1, 2)), ("60 ℃", (1,)))))
        with self.assertRaises(instruments.RegistryError):
            instruments.display_groups(replace(spec, zones=(("45 ℃", (1, 99)),)))

    def test_display_groups_keep_uncovered_units(self):
        """分区没写全不能丢通道：剩下的单元单独成组排在最后。"""
        spec = self.spec_by_id("neware_bts_214")
        grouped = instruments.display_groups(
            replace(spec, zones=(("45 ℃", (1, 2, 3, 4)),)))
        self.assertEqual([name for name, _ in grouped],
                         ["45 ℃（单元 1–4）"] + [f"单元 {i}" for i in range(5, 11)])

    # -- collect -----------------------------------------------------------

    def test_collect_none_yields_no_channels(self):
        spec = self.spec_by_id("neware_bts_214")
        self.assertEqual(instruments.collect_channels_for(spec), [])

    def test_collect_all_yields_every_channel(self):
        legacy = instruments.load_registry(self.root / "absent.json")[0]
        self.assertEqual(instruments.collect_channels_for(legacy),
                         list(legacy.channels))


if __name__ == "__main__":
    unittest.main()
