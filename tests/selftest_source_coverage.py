"""Coverage exposes preserved evidence, rejected records and unconsumed inputs."""
import json
import tempfile
import unittest
from pathlib import Path
from _bootstrap import ROOT
from adapters.mapping import Mapping
from measurement_contract import ContractError
import normalized as N
from source_coverage import source_coverage
from selftest_data_quality import make_bucket
from selftest_normalized import definition


class CoverageTest(unittest.TestCase):
    def test_declared_actual_metadata_attachments_unknown_and_raw_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            (bucket / "manual.bin").write_bytes(bytes(range(256)))
            (bucket / "attachments").mkdir()
            (bucket / "attachments/probe.bin").write_bytes(b"uninterpreted probe")
            (bucket / "meta.json").write_text(json.dumps({"comment": "original"}))
            (bucket / "quality.json").write_text("{}")
            (bucket / "detail.csv").unlink()
            before = {p.name: p.read_bytes() for p in bucket.iterdir() if p.is_file()}
            report = N.open_dataset(bucket).coverage()
            files = {f["path"]: f for f in report["files"]}
            self.assertEqual(files["detail.csv"]["status"], "missing")
            self.assertTrue(files["detail.csv"]["declared"])
            self.assertEqual(files["manual.bin"]["status"], "preserved_uninterpreted")
            self.assertEqual(files["manual.bin"]["accepted"], 0)
            self.assertEqual(files["attachments/probe.bin"]["role"], "attachment")
            self.assertEqual(len(files["manual.bin"]["sha256"]), 64)
            self.assertEqual(files["meta.json"]["status"], "parsed_metadata")
            self.assertEqual(files["quality.json"]["status"], "excluded")
            unknown = [c for c in files["steps.csv"]["columns"].values() if c["status"] == "uninterpreted"]
            self.assertTrue(all(c["unit"] is None for c in unknown))
            self.assertEqual(before, {p.name: p.read_bytes() for p in bucket.iterdir() if p.is_file()})
            self.assertEqual(source_coverage(bucket, Mapping.from_dict(definition()))["files"], N.open_dataset(bucket).coverage()["files"])

    def test_steps_read_scope_does_not_erase_full_source_declaration(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            ds = N.open_dataset(bucket, table="steps")
            report = ds.coverage()
            self.assertEqual(report["read_scope"], ["steps"])
            point = next(f for f in report["files"] if f["table"] == "points")
            self.assertTrue(point["declared"])
            self.assertEqual(point["status"], "parsed")
            self.assertEqual(point["accepted"], 50)
            self.assertEqual(report["mapping_sha256"], Mapping.from_dict(definition()).sha256)

    def test_rejected_rows_and_blank_records_are_counted_with_reasons(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            path = bucket / "detail.csv"
            with path.open("a") as stream:
                stream.write("\nwrong,shape\n")
            before = {p.name: p.read_bytes() for p in bucket.iterdir()}
            report = N.open_dataset(bucket).coverage()
            point = next(f for f in report["files"] if f["table"] == "points")
            self.assertGreater(point["accepted"], 0)
            self.assertEqual(point["rejected"], 1)
            self.assertEqual(point["ignored"], 1)
            self.assertEqual(point["status"], "contains_rejected_rows")
            self.assertEqual({r["action"] for r in point["reasons"]}, {"ignored", "rejected"})
            self.assertEqual(before, {p.name: p.read_bytes() for p in bucket.iterdir()})
            with self.assertRaises(ContractError):
                list(N.open_dataset(bucket).iter_table("points"))

    def test_bad_headers_and_metadata_are_reportable_even_when_open_fails(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td))
            (bucket / "steps.csv").write_text("unexpected\n1\n")
            (bucket / "meta.json").write_text("not json")
            report = source_coverage(bucket, Mapping.from_dict(definition()))
            files = {f["path"]: f for f in report["files"]}
            self.assertEqual(files["steps.csv"]["status"], "incomplete")
            self.assertEqual(files["meta.json"]["rejected"], 1)
            self.assertEqual(files["meta.json"]["status"], "rejected_metadata")

    def test_unknown_column_and_extension_collision_cannot_overwrite_evidence(self):
        mapping = definition()
        mapping["tables"]["points"]["extras"] = {"T": {"name": "neware.Mystery", "source_unit": "K", "unit": "degC"}}
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td))
            import csv
            path = bucket / "detail.csv"
            with path.open() as stream:
                reader = csv.DictReader(stream)
                fields, rows = reader.fieldnames, list(reader)
            for row in rows:
                row.update(T="298.15", Mystery="17")
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields + ["T", "Mystery"])
                writer.writeheader()
                writer.writerows(rows)
            regular = N.open_dataset(bucket).coverage()
            points = next(f for f in regular["files"] if f["table"] == "points")
            self.assertEqual(points["columns"]["Mystery"]["unit"], None)
            self.assertEqual(points["columns"]["Mystery"]["status"], "uninterpreted")
            with self.assertRaisesRegex(ContractError, "冲突"):
                N.open_dataset(bucket, mapping=Mapping.from_dict(mapping))
            report = source_coverage(bucket, Mapping.from_dict(mapping))
            self.assertEqual(next(f for f in report["files"] if f["table"] == "points")["status"], "incomplete")

    def test_coverage_respects_path_boundary_for_undeclared_attachments(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bucket = make_bucket(root)
            outside = root / "private.bin"
            outside.write_bytes(b"private")
            (bucket / "outside.bin").symlink_to(outside)
            with self.assertRaises(ValueError):
                N.open_dataset(bucket).coverage()


if __name__ == "__main__":
    unittest.main(verbosity=2)
