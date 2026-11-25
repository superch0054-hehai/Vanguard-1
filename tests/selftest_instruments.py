#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""instruments.py 的离线测试：注册表解析、缺文件默认、通道核对、分组、collect。"""

import tempfile
import unittest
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
