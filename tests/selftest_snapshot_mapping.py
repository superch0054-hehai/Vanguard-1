"""标准文件读取与捕获快照共用适配器的回归测试；只使用临时桶。"""
from __future__ import annotations

import copy
import csv
import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _bootstrap import ROOT

import dataset_access as da
from adapters.mapping import Mapping
from adapters.registry import AdapterRegistry
from normalized import open_dataset
import probe


class SnapshotMappingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bucket = self.root / "channel=27-188-10-2" / "testid=244"
        self.bucket.mkdir(parents=True)
        self.raw = (ROOT / "tests/fixtures/real_244_steps.csv").read_bytes()
        (self.bucket / "steps.csv").write_bytes(self.raw)
        (self.bucket / "progress.json").write_text('{"finished":true}')
        self.run = da.resolve_run(self.root, "neware_bts_188:27-188-10-2:244")
        self.mapping = AdapterRegistry().load_mapping("neware_bts")

    def test_real_file_and_snapshot_are_equal(self):
        for fixture in (ROOT / "tests/fixtures/real_244_steps.csv",
                        ROOT / "tests/fixtures/dev_data/channel=27-188-10-4/testid=266/steps.csv"):
            with self.subTest(fixture=fixture.name + str(fixture.parent)):
                shutil.copyfile(fixture, self.bucket / "steps.csv")
                snap = da.open_snapshot(self.run)
                standard = list(open_dataset(self.bucket, table="steps").iter_table("steps"))
                self.assertEqual(snap.canonical_steps, standard)
                self.assertEqual(da.snapshot_metrics(snap)["soh"],
                                 probe.soh_preview(snap.steps, finished=True))
                self.assertEqual(da.snapshot_metrics(snap)["series"],
                                 probe.cycle_series(snap.steps, finished=True))

    def test_capture_never_reopens_source_or_mapping(self):
        snap = da.open_snapshot(self.run, mapping=self.mapping)
        # Captured bytes, rather than the mutable legacy preview, are authoritative.
        snap.steps[1]["cap"] = "9999"
        (self.bucket / "steps.csv").write_bytes(b"changed")
        (self.bucket / "progress.json").write_text('{"finished":false}')
        self.mapping.definition["tables"]["steps"]["columns"]["capacity_ah"]["unit"] = "mAh"
        with patch.object(Path, "open", side_effect=AssertionError("source reopened")):
            metrics = da.snapshot_metrics(snap)
            self.assertEqual(metrics["soh"]["capacity_retention_pct"], 77.5)
            self.assertEqual(metrics["soh"]["cycle_count"], 576)
            self.assertTrue(metrics["finished"])
            self.assertNotEqual(snap.canonical_steps[1]["capacity_ah"], 9999)

    def test_other_csv_mapping_units_sign_and_unknown_columns(self):
        definition = copy.deepcopy(self.mapping.definition)
        definition.update(id="synthetic_vendor", vendor="synthetic", adapter="csv",
                          current_sign="charge_negative", encoding="utf-16", delimiter=";")
        spec = definition["tables"]["steps"]
        spec["file"] = "vendor_steps.txt"
        definition["tables"] = {"steps": spec}
        rows = list(csv.DictReader(io.StringIO(self.raw.decode("utf-8-sig"))))
        for field, rule in spec["columns"].items():
            old = rule["source"]
            new = "vendor_" + old
            rule["source"] = new
            multiplier = 1
            if field in ("capacity_ah", "energy_wh", "start_current_a", "end_current_a"):
                rule["unit"] = {"Ah": "mAh", "Wh": "mWh", "A": "mA"}[rule["unit"]]
                multiplier = -1000 if field.endswith("current_a") else 1000
            for row in rows:
                value = row.pop(old)
                row[new] = str(float(value) * multiplier) if multiplier != 1 else value
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=list(rows[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
        raw = buf.getvalue().encode("utf-16")
        (self.bucket / spec["file"]).write_bytes(raw)
        (self.bucket / "steps.csv").unlink()
        mapping = Mapping.from_dict(definition)
        snap = da.open_snapshot(self.run, mapping=mapping)
        standard = list(open_dataset(self.bucket, mapping=mapping, table="steps", dataset_id=self.run.dataset_id).iter_table("steps"))
        self.assertEqual(snap.canonical_steps, standard)
        self.assertEqual(snap.steps_bytes, raw)
        self.assertIn("synthetic.dbc", standard[0]["aux"])
        metrics = da.snapshot_metrics(snap)
        self.assertEqual(metrics["soh"]["capacity_retention_pct"], 77.5)
        self.assertAlmostEqual(standard[1]["end_current_a"], 1.41992713906802e-5)
        self.assertFalse((self.bucket / "collector.lock").exists())

    def test_missing_capacity_is_not_zero(self):
        rows = list(csv.DictReader(io.StringIO(self.raw.decode("utf-8-sig"))))
        for row in rows:
            row.pop("cap")
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        (self.bucket / "steps.csv").write_text(buf.getvalue())
        snap = da.open_snapshot(self.run)
        self.assertIsNone(snap.canonical_steps[1]["capacity_ah"])
        with self.assertRaises(da.DatasetAccessError) as err:
            da.snapshot_metrics(snap)
        self.assertEqual(err.exception.status, "data_corrupt")
        self.assertNotIn(str(self.root), str(err.exception))

    def test_duplicate_headers_and_bad_numeric_values_rejected(self):
        (self.bucket / "steps.csv").write_text("stepid,steptype,cap,cap\n1,cc,1,2\n")
        with self.assertRaises(da.DatasetAccessError):
            da.open_snapshot(self.run)
        (self.bucket / "steps.csv").write_text("stepid,steptype,cap\n1,cc,nan\n")
        with self.assertRaises(da.DatasetAccessError):
            da.snapshot_metrics(da.open_snapshot(self.run))

    def test_mapping_must_support_capture(self):
        definition = copy.deepcopy(self.mapping.definition)
        definition["adapter"] = "unregistered_binary"
        snap = da.open_snapshot(self.run, mapping=Mapping.from_dict(definition))
        with self.assertRaises(da.DatasetAccessError):
            da.snapshot_metrics(snap)


if __name__ == "__main__":
    unittest.main(verbosity=2)
