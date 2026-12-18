"""三层标准读取验证：真实夹具、另一种 CSV、错误/歧义、原始证据不变。"""
from __future__ import annotations

import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from _bootstrap import APP_DIR, ROOT
from adapters.base import UnsupportedTable
from adapters.mapping import Mapping, unit_conversion
from adapters.registry import AdapterRegistry
import data_quality as DQ
import figures
from measurement_contract import ContractError
import normalized as N
import probe
import td_export
from selftest_data_quality import make_bucket, _write_csv

MAPPING = ROOT / "config" / "mappings" / "neware_bts.json"
GOLDEN = ROOT / "tests" / "fixtures" / "dev_data" / "channel=27-188-10-4" / "testid=266"


def definition():
    return json.loads(MAPPING.read_text())


def as_legacy(table, rows):
    """只在测试中把标准字段还原给既有算法，证明数值和分析口径保持不变。"""
    columns = definition()["tables"][table]["columns"]
    return [{rule["source"]: r[target] for target, rule in columns.items()} for r in rows]


def alternative(root):
    """有明确说明的合成来源，验证扩展机制，不冒充真实厂商认证。"""
    mapping = definition()
    mapping.update(id="example_csv", vendor="example", adapter="csv", current_sign="charge_negative")
    source = make_bucket(root / "original", cycles=5)
    dest = root / "alternative"
    dest.mkdir()
    for table, spec in mapping["tables"].items():
        original = figures.load_steps(source / spec["file"])
        names = {k: "other_" + k for k in original[0]}
        for target, rule in spec["columns"].items():
            old = rule["source"]
            rule["source"] = names.get(old, "other_" + old)
            if rule.get("unit") in ("A", "V", "Ah", "Wh"):
                rule["unit"] = {"A": "mA", "V": "mV", "Ah": "mAh", "Wh": "mWh"}[rule["unit"]]
                for row in original:
                    if row.get(old) not in (None, ""):
                        sign = -1 if "current" in target else 1
                        row[old] = str(float(row[old]) * 1000 * sign)
            if target == "kind":
                rule["enum"] = {"D": "dc", "C": "cc"}
                for row in original:
                    row[old] = {"dc": "D", "cc": "C"}[row[old]]
        rows = [{names[k]: v for k, v in row.items()} for row in original]
        spec["file"] = "records.csv" if table == "points" else "stages.csv"
        _write_csv(dest / spec["file"], list(rows[0]), rows)
    shutil.copy2(source / "progress.json", dest / "progress.json")
    return source, dest, Mapping.from_dict(mapping)


class GoldenTest(unittest.TestCase):
    def test_real_slice_absolute_cycles_match_existing_export(self):
        raw_steps, raw_points = figures.load_steps(GOLDEN / "steps.csv"), figures.load_detail(GOLDEN / "detail.csv")
        ds = N.open_dataset(GOLDEN)
        points = list(ds.iter_table())
        self.assertEqual(len(points), len(raw_points))
        self.assertEqual([r["cycle"] for r in points], td_export.cycle_no_of_rows(raw_points, raw_steps))
        self.assertEqual(points[0]["cycle"], 64)
        self.assertEqual(points[0]["source_cycle"], 53)
        self.assertEqual(points[-1]["cycle"], 78)
        self.assertEqual(points[0]["aux"]["neware.CPU"]["value"], raw_points[0]["CPU"])
        self.assertEqual(points[0]["t_abs"], "2026-10-04T20:45:24+08:00")

    def test_existing_metrics_and_plot_inputs_equal(self):
        for source_steps in (GOLDEN / "steps.csv", ROOT / "tests" / "fixtures" / "real_244_steps.csv"):
            with self.subTest(source=source_steps), tempfile.TemporaryDirectory() as temp:
                bucket = Path(temp) / "channel=27-188-10-4" / "testid=266"
                bucket.mkdir(parents=True)
                shutil.copy2(source_steps, bucket / "steps.csv")
                steps = as_legacy("steps", list(N.open_dataset(bucket).iter_table("steps")))
                original = figures.load_steps(source_steps)
                for finished in (True, False, None):
                    self.assertEqual(probe.soh_preview(steps, finished), probe.soh_preview(original, finished))
                    self.assertEqual(probe.cycle_series(steps, finished), probe.cycle_series(original, finished))
                self.assertEqual(figures.cycles_of(steps), figures.cycles_of(original))
        ds = N.open_dataset(GOLDEN)
        new_detail = as_legacy("points", list(ds.iter_table()))
        raw_detail = figures.load_detail(GOLDEN / "detail.csv")
        self.assertEqual(figures.cycles_of_detail(new_detail), figures.cycles_of_detail(raw_detail))

    def test_reading_keeps_all_raw_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            before = {p.name: p.read_bytes() for p in bucket.iterdir()}
            ds = N.open_dataset(bucket)
            list(ds.iter_table())
            list(ds.iter_table("steps"))
            ds.metadata()
            ds.quality()
            self.assertEqual(before, {p.name: p.read_bytes() for p in bucket.iterdir()})


class MappingTest(unittest.TestCase):
    def test_alternative_columns_units_sign_enum_no_algorithm_change(self):
        with tempfile.TemporaryDirectory() as temp:
            original, dest, mapping = alternative(Path(temp))
            first = N.open_dataset(original)
            second = N.open_dataset(dest, mapping=mapping, dataset_id="lab:example:test-1")
            for table in ("steps", "points"):
                a, b = list(first.iter_table(table)), list(second.iter_table(table))
                self.assertEqual(len(a), len(b))
                for r1, r2 in zip(a, b):
                    for name in r1:
                        if name == "aux":
                            continue
                        if isinstance(r1[name], float):
                            self.assertAlmostEqual(r1[name], r2[name], places=12)
                        else:
                            self.assertEqual(r1[name], r2[name], name)
            legacy = as_legacy("steps", list(second.iter_table("steps")))
            self.assertEqual(probe.soh_preview(legacy, True), probe.soh_preview(figures.load_steps(original / "steps.csv"), True))
            self.assertEqual(second.metadata()["dataset_id"], "lab:example:test-1")

    def test_units_offsets_and_extensions(self):
        self.assertEqual(unit_conversion("mA", "A"), (.001, 0.))
        self.assertEqual(unit_conversion("Ω", "mOhm"), (1000., 0.))
        with self.assertRaises(ContractError):
            unit_conversion("mA", "V")
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            d = definition()
            d["tables"]["points"]["extras"] = {"T": {"name": "temperature_c", "source_unit": "K", "unit": "degC"}}
            rows = figures.load_detail(bucket / "detail.csv")
            for row in rows:
                row["T"] = "298.15"
                row["mystery"] = "not discarded"
            _write_csv(bucket / "detail.csv", list(rows[0]), rows)
            ds = N.open_dataset(bucket, mapping=Mapping.from_dict(d))
            point = next(ds.iter_table())
            self.assertAlmostEqual(point["aux"]["temperature_c"]["value"], 25.)
            self.assertEqual(point["aux"]["neware.mystery"]["value"], "not discarded")
            self.assertIsNone(point["aux"]["neware.mystery"]["unit"])

    def test_bad_mapping_rejected(self):
        variants = []
        d = definition(); d["tables"]["points"]["columns"]["current_a"]["unit"] = "V"; variants.append(d)
        d = definition(); del d["tables"]["points"]["columns"]["voltage_v"]; variants.append(d)
        d = definition(); d["tables"]["points"]["columns"]["cycle"] = {"source": "cycleid"}; variants.append(d)
        d = definition(); d["tables"]["points"]["file"] = "../detail.csv"; variants.append(d)
        d = definition(); d["timezone"] = "local"; variants.append(d)
        d = definition(); d["current_sign"] = "as_measured"; variants.append(d)
        d = definition(); d["unknown_transform"] = "x * 2"; variants.append(d)
        for d in variants:
            with self.subTest(definition=d), self.assertRaises(ContractError):
                Mapping.from_dict(d)
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "mapping.json"
            p.write_text('{"id":"a","id":"b"}')
            with self.assertRaises(ContractError):
                Mapping.load(p)

    def test_source_cycles_require_explicit_base(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            d = definition()
            d.update(cycle_rule="source", cycle_base=0)
            points = N.load_canonical(bucket, mapping=Mapping.from_dict(d))
            self.assertEqual(points[0]["source_cycle"], 0)
            self.assertEqual(points[0]["cycle"], 1)
            del d["cycle_base"]
            with self.assertRaises(ContractError):
                Mapping.from_dict(d)

    def test_registry_ambiguity_and_explicit_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            mappings = Path(temp) / "mappings"
            mappings.mkdir()
            d = definition()
            (mappings / "one.json").write_text(json.dumps(d))
            d["id"] = "two"
            (mappings / "two.json").write_text(json.dumps(d))
            reg = AdapterRegistry(mappings)
            with self.assertRaisesRegex(ContractError, "2 个映射"):
                N.open_dataset(bucket, registry=reg)
            self.assertEqual(N.open_dataset(bucket, registry=reg, mapping="one").metadata()["provenance"]["mapping_id"], "neware_bts")
            with self.assertRaises(ContractError):
                reg.register("csv", lambda *_: None)

    def test_custom_parser_registration(self):
        from adapters.mapping import MappingAdapter
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            d = definition(); d["adapter"] = "custom"
            reg = AdapterRegistry()
            reg.register("custom", MappingAdapter)
            ds = N.open_dataset(bucket, registry=reg, mapping=Mapping.from_dict(d), dataset_id="custom:1")
            self.assertGreater(len(list(ds.iter_table())), 0)


class InputTest(unittest.TestCase):
    def test_missing_required_header_and_value(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            rows = figures.load_detail(bucket / "detail.csv")
            del rows[0]["volt"]
            cols = [c for c in rows[1] if c != "volt"]
            _write_csv(bucket / "detail.csv", cols, [{k: v for k, v in r.items() if k != "volt"} for r in rows])
            with self.assertRaisesRegex(ContractError, "来源列"):
                N.open_dataset(bucket, mapping=MAPPING)
            rows[0]["volt"] = ""
            _write_csv(bucket / "detail.csv", list(rows[0]), rows)
            with self.assertRaisesRegex(ContractError, "voltage_v"):
                list(N.open_dataset(bucket).iter_table())

    def test_nonfinite_fractional_ids_and_bad_time(self):
        for key, value in (("curr", "NaN"), ("seqid", "1.5"), ("atime", "tomorrow"), ("steptype", "mystery")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                bucket = make_bucket(Path(temp))
                rows = figures.load_detail(bucket / "detail.csv")
                rows[0][key] = value
                _write_csv(bucket / "detail.csv", list(rows[0]), rows)
                with self.assertRaises(ContractError):
                    list(N.open_dataset(bucket).iter_table())

    def test_ragged_duplicate_header_and_sequence(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            path = bucket / "detail.csv"
            content = path.read_bytes()
            path.write_bytes(content + b"999,1\n")
            with self.assertRaisesRegex(ContractError, "列数"):
                list(N.open_dataset(bucket).iter_table())
            path.write_text("seqid,seqid\n1,1\n")
            with self.assertRaisesRegex(ContractError, "重复"):
                N.open_dataset(bucket, mapping=MAPPING)
            path.write_bytes(content)
            rows = figures.load_detail(path)
            rows[1]["seqid"] = rows[0]["seqid"]
            _write_csv(path, list(rows[0]), rows)
            with self.assertRaisesRegex(ContractError, "乱序或重复"):
                list(N.open_dataset(bucket).iter_table())

    def test_source_cycle_rule_requires_header_and_values(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            d = definition()
            d.update(cycle_rule="source", cycle_base=0)
            mapping = Mapping.from_dict(d)
            path = bucket / "detail.csv"
            rows = figures.load_detail(path)
            for row in rows:
                row.pop("cycleid")
            _write_csv(path, list(rows[0]), rows)
            with self.assertRaisesRegex(ContractError, "来源列"):
                N.open_dataset(bucket, mapping=mapping)
            for row in rows:
                row["cycleid"] = ""
            _write_csv(path, list(rows[0]), rows)
            with self.assertRaisesRegex(ContractError, "非空 source_cycle"):
                list(N.open_dataset(bucket, mapping=mapping).iter_table())

    def test_global_step_indices_cannot_repeat_or_go_backwards(self):
        for second in (1, 0):
            with self.subTest(second=second), tempfile.TemporaryDirectory() as temp:
                bucket = make_bucket(Path(temp))
                d = definition()
                d["tables"]["steps"]["columns"]["step_index"] = {"source": "global_index"}
                rows = figures.load_steps(bucket / "steps.csv")
                for i, row in enumerate(rows, 1):
                    row["global_index"] = i + 1
                rows[1]["global_index"] = second + 1
                _write_csv(bucket / "steps.csv", list(rows[0]), rows)
                with self.assertRaisesRegex(ContractError, "step_index.*乱序或重复"):
                    N.open_dataset(bucket, mapping=Mapping.from_dict(d))

    def test_missing_optional_is_null(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            rows = figures.load_detail(bucket / "detail.csv")
            for row in rows:
                row.pop("dcir")
            _write_csv(bucket / "detail.csv", list(rows[0]), rows)
            self.assertIsNone(next(N.open_dataset(bucket).iter_table())["dcir_mohm"])

    def test_interval_errors_and_no_guessed_cycle(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            ds = N.open_dataset(bucket)
            self.assertIsNone(next(ds.iter_table())["cycle"])
            rows = figures.load_steps(bucket / "steps.csv")
            for row in rows:
                row.update(startseqid=1, endseqid=10)
            _write_csv(bucket / "steps.csv", list(rows[0]), rows)
            with self.assertRaisesRegex(ContractError, "区间重叠"):
                N.open_dataset(bucket)

    def test_changed_input_requires_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            ds = N.open_dataset(bucket)
            gen = ds.iter_table()
            next(gen)
            with (bucket / "detail.csv").open("a") as fh:
                fh.write("\n")
            with self.assertRaisesRegex(ContractError, "发生变化"):
                list(gen)
            with self.assertRaises(ContractError):
                ds.metadata()

    def test_new_table_after_open_is_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp), with_detail=False)
            ds = N.open_dataset(bucket)
            (bucket / "detail.csv").write_text("seqid,stepid,steptype,volt,curr\n1,1,rest,0,0\n")
            with self.assertRaisesRegex(ContractError, "文件集合"):
                ds.metadata()


class MetadataTest(unittest.TestCase):
    def test_quality_fresh_stale_unknown_and_unbound(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            self.assertEqual(N.open_dataset(bucket).quality()["status"], "unassessed")
            DQ.analyze_bucket(bucket)
            ds = N.open_dataset(bucket, subjects={"sample_id": "S-01", "batch_id": "B-1"})
            self.assertEqual(ds.quality()["status"], "current")
            self.assertEqual(ds.metadata()["binding_status"], "bound")
            self.assertIsNone(ds.metadata()["subjects"]["experiment_id"])
            p = bucket / "progress.json"
            d = json.loads(p.read_text()); d["finished"] = False; p.write_text(json.dumps(d))
            reopened = N.open_dataset(bucket)
            self.assertEqual(reopened.quality()["status"], "stale")
            self.assertEqual(reopened.metadata()["binding_status"], "unbound")
            self.assertNotEqual(ds._hashes["progress"], reopened._hashes["progress"])
            q = DQ.read_quality(bucket); del q["source"]
            (bucket / "quality.json").write_text(json.dumps(q))
            self.assertEqual(N.open_dataset(bucket).quality()["status"], "unverified")

    def test_versions_separate_content_and_recipe(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            a = N.open_dataset(bucket).metadata()["provenance"]
            d = definition(); d["version"] = "1.1"
            b = N.open_dataset(bucket, mapping=Mapping.from_dict(d)).metadata()["provenance"]
            self.assertEqual(a["content_sha256"], b["content_sha256"])
            self.assertNotEqual(a["view_sha256"], b["view_sha256"])

    def test_eis_does_not_require_cycler_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "impedance.csv").write_text("n,f,re,im\n1,1000,2,-3\n")
            d = {"schema_version": "1.0", "id": "example_eis", "vendor": "example", "version": "1.0",
                 "adapter": "csv", "kind": "eis", "timezone": "+00:00", "current_sign": "as_measured",
                 "tables": {"eis": {"file": "impedance.csv", "columns": {
                     "seq": {"source": "n"}, "frequency_hz": {"source": "f", "unit": "Hz"},
                     "z_real_ohm": {"source": "re", "unit": "Ohm"}, "z_imag_ohm": {"source": "im", "unit": "Ohm"}}}}}
            ds = N.open_dataset(root, mapping=Mapping.from_dict(d), dataset_id="example:eis:01")
            self.assertEqual(next(ds.iter_table("eis"))["z_imag_ohm"], -3.)
            self.assertEqual(ds.metadata()["acquisition"]["status"], "unknown")
            with self.assertRaises(UnsupportedTable):
                list(ds.iter_table("points"))
            with self.assertRaises(ContractError):
                N.open_dataset(root, mapping=Mapping.from_dict(d))

    def test_cli_preview_and_failure(self):
        p = subprocess.run([sys.executable, str(APP_DIR / "normalized.py"), "--bucket", str(GOLDEN), "--limit", "2"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(json.loads(p.stdout)["preview"]), 2)
        p = subprocess.run([sys.executable, str(APP_DIR / "normalized.py"), "--bucket", str(GOLDEN), "--table", "eis"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("未提供 eis", p.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
