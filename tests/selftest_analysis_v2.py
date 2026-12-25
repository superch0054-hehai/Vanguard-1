"""Absolute cycle evidence, frozen profiles and request-scoped degradation."""
import copy
import tempfile
import unittest
from pathlib import Path
from _bootstrap import ROOT
from adapters.mapping import Mapping
from analysis_profile import profile_spec
import figures as F
import normalized as N
import probe
import report_pack as RP
from measurement_contract import ContractError
from selftest_data_quality import make_bucket, _write_csv
from selftest_normalized import GOLDEN, alternative, definition


class AnalysisV2Test(unittest.TestCase):
    def test_266_absolute_and_legacy_window_are_separate(self):
        ds = N.open_dataset(GOLDEN)
        absolute = ds.analyze(["capacity", "ce", "retention"], table="points")
        legacy = ds.analyze(["capacity", "ce", "retention"], table="points", mode="legacy")
        self.assertEqual([c["cycle"] for c in absolute["cycles"]], list(range(64, 79)))
        self.assertEqual([c["analysis_index"] for c in absolute["cycles"]], list(range(1, 16)))
        self.assertEqual(absolute["cycles"][0]["source_cycles"][0], 53)
        self.assertEqual(absolute["baseline"]["reason"], "baseline_cycle_unavailable")
        self.assertTrue(all(c["values"]["retention"] is None for c in absolute["cycles"]))
        self.assertEqual(legacy["baseline"]["basis"], "window_local")
        self.assertEqual(legacy["cycles"][3]["values"]["retention"], 100)
        old = F.cycles_of_detail(list(ds.iter_table("points")))
        self.assertEqual([c["cycle"] for c in old], list(range(1, 16)))
        self.assertNotEqual(absolute["result_sha256"], legacy["result_sha256"])

    def test_complete_real_steps_match_legacy_capacity_ce_dcir_and_baseline(self):
        import shutil
        for fixture in (GOLDEN / "steps.csv", ROOT / "tests/fixtures/real_244_steps.csv"):
            with self.subTest(fixture=fixture), tempfile.TemporaryDirectory() as td:
                bucket = Path(td) / "channel=27-188-10-4/testid=266"
                bucket.mkdir(parents=True)
                shutil.copy2(fixture, bucket / "steps.csv")
                ds = N.open_dataset(bucket)
                result = ds.analyze(["capacity", "ce", "dcir", "retention"])
                old = F.cycles_of(F.load_steps(fixture))
                self.assertEqual(len(result["cycles"]), len(old))
                base = old[3]["dis"]
                for current, expected in zip(result["cycles"], old):
                    self.assertAlmostEqual(current["values"]["capacity"]["discharge_ah"] * 1000, expected["dis"], places=10)
                    if expected["ce"] is not None:
                        self.assertAlmostEqual(current["values"]["ce"], expected["ce"], places=8)
                    self.assertEqual(current["values"]["dcir"], expected["dcir_mohm"])
                    if base:
                        self.assertAlmostEqual(current["values"]["retention"], expected["dis"] / base * 100, places=8)
                self.assertEqual(result["baseline"]["cycle"], 4)
                self.assertEqual(result["baseline"]["basis"], "absolute")
                self.assertEqual(ds.metadata()["provenance"]["analysis_configuration_v1"]["sha256"], result["profile"]["sha256"])

    def test_voltage_time_survives_missing_capacity_and_points_only_source_rule(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_detail(bucket / "detail.csv")
            for row in rows:
                row["cap"] = ""
            _write_csv(bucket / "detail.csv", list(rows[0]), rows)
            (bucket / "steps.csv").unlink()
            mapping = definition()
            mapping.update(cycle_rule="source", cycle_base=0)
            result = N.open_dataset(bucket, mapping=Mapping.from_dict(mapping)).analyze(["capacity", "voltage_time"], table="points")
            self.assertEqual(result["capabilities"]["voltage_time"]["status"], "available")
            self.assertEqual(result["capabilities"]["capacity"]["status"], "unavailable")
            self.assertEqual(len(result["time_series"]["voltage_time"]), len(rows))
            self.assertEqual([c["cycle"] for c in result["cycles"]], list(range(1, 6)))

    def test_no_steps_never_infers_absolute_cycles_from_window(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            (bucket / "steps.csv").unlink()
            ds = N.open_dataset(bucket)
            result = ds.analyze(["capacity", "retention", "voltage_time"], table="points")
            self.assertEqual(result["absolute_cycle_status"], "unavailable")
            self.assertTrue(all(c["cycle"] is None for c in result["cycles"]))
            self.assertTrue(all(c["values"]["capacity"]["discharge_ah"] is None for c in result["cycles"]))
            self.assertIn("absolute_cycle_unavailable", result["cycles"][0]["reasons"]["capacity"])
            self.assertEqual(ds.analyze(["capacity"])["capabilities"]["capacity"]["status"], "unavailable")

    def test_missing_capacity_only_degrades_affected_cycle_and_metrics(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_steps(bucket / "steps.csv")
            rows[2]["cap"] = ""
            _write_csv(bucket / "steps.csv", list(rows[0]), rows)
            result = N.open_dataset(bucket).analyze(["capacity", "ce", "energy", "retention"])
            self.assertEqual(result["capabilities"]["capacity"]["status"], "partial")
            bad = [c for c in result["cycles"] if c["reasons"].get("capacity")]
            self.assertEqual(len(bad), 1)
            self.assertIsNone(bad[0]["values"]["ce"])
            self.assertTrue(any(c["values"]["ce"] is not None for c in result["cycles"]))
            self.assertEqual(result["capabilities"]["energy"]["status"], "available")

    def test_missing_baseline_capacity_never_selects_another_cycle(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            ds = N.open_dataset(bucket)
            steps = list(ds.iter_table("steps"))
            raw = F.load_steps(bucket / "steps.csv")
            for standard, source in zip(steps, raw):
                if standard["cycle"] == 4 and standard["kind"] == "dc":
                    source["cap"] = ""
            _write_csv(bucket / "steps.csv", list(raw[0]), raw)
            result = N.open_dataset(bucket).analyze(["retention"])
            self.assertIsNone(result["baseline"]["capacity_ah"])
            self.assertTrue(all(c["values"]["retention"] is None for c in result["cycles"]))

    def test_energy_time_and_steps_only(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_steps(bucket / "steps.csv")
            for row in rows:
                row["eng"] = ""
            _write_csv(bucket / "steps.csv", list(rows[0]), rows)
            (bucket / "detail.csv").unlink()
            result = N.open_dataset(bucket).analyze(["capacity", "ce", "energy_efficiency", "voltage_time"])
            self.assertEqual(result["capabilities"]["capacity"]["status"], "available")
            self.assertEqual(result["capabilities"]["ce"]["status"], "available")
            self.assertEqual(result["capabilities"]["energy_efficiency"]["status"], "unavailable")
            self.assertEqual(result["capabilities"]["voltage_time"]["reasons"], ["points_required"])
            self.assertTrue(all(c["values"]["energy_efficiency"] is None for c in result["cycles"]))

    def test_time_missing_does_not_block_capacity_or_ce(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_detail(bucket / "detail.csv")
            for row in rows:
                row["atime"] = ""
            _write_csv(bucket / "detail.csv", list(rows[0]), rows)
            mapping = definition()
            mapping.update(cycle_rule="source", cycle_base=0)
            result = N.open_dataset(bucket, mapping=Mapping.from_dict(mapping)).analyze(["voltage_time", "current_time", "capacity", "ce"], table="points")
            self.assertEqual(result["capabilities"]["voltage_time"]["status"], "unavailable")
            self.assertEqual(result["capabilities"]["capacity"]["status"], "available")
            self.assertEqual(result["capabilities"]["ce"]["status"], "available")

    def test_measured_zero_capacity_preserved_but_ce_undefined(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_steps(bucket / "steps.csv")
            for row in rows:
                if row["steptype"] == "cc":
                    row["cap"] = "0"
            _write_csv(bucket / "steps.csv", list(rows[0]), rows)
            result = N.open_dataset(bucket).analyze(["capacity", "ce"])
            self.assertEqual(result["capabilities"]["capacity"]["status"], "available")
            self.assertEqual(result["capabilities"]["ce"]["status"], "unavailable")
            self.assertTrue(all(c["values"]["ce"] is None for c in result["cycles"]))
            self.assertTrue(all(c["values"]["capacity"]["charge_ah"] == 0 for c in result["cycles"]))

    def test_profiles_are_required_for_analysis_and_unknown_ids_rejected(self):
        bad = definition()
        bad["analysis_profile"] = "unknown_system_v1"
        with self.assertRaises(ContractError):
            Mapping.from_dict(bad)
        with tempfile.TemporaryDirectory() as td:
            _, other, mapping = alternative(Path(td))
            data = copy.deepcopy(mapping.definition)
            data.pop("analysis_profile")
            unbound = Mapping.from_dict(data)
            ds = N.open_dataset(other, mapping=unbound, dataset_id="lab:example:1")
            self.assertTrue(list(ds.iter_table("steps")))
            with self.assertRaisesRegex(ContractError, "analysis_profile"):
                ds.analyze(["ce"])
            with self.assertRaisesRegex(ContractError, "analysis_profile"):
                F.load_analysis_steps(other / "stages.csv", mapping=unbound, dataset_id="lab:example:1")
            self.assertEqual(N.open_dataset(other, mapping=mapping, dataset_id="lab:example:1").analyze(["ce"])["profile"]["version"], "1.0")
        a = profile_spec("legacy_neware_soh_v1")
        a["baseline_cycle"] = 99
        self.assertEqual(profile_spec("legacy_neware_soh_v1")["baseline_cycle"], 4)

    def test_report_context_labels_legacy_basis_and_v2_keeps_absolute_evidence(self):
        legacy = RP.load_cell(GOLDEN.parent.parent, "27-188-10-4", 2., testid=266)
        result = RP.load_cell_v2(GOLDEN.parent.parent, "27-188-10-4", 2., testid=266)
        self.assertEqual(result["legacy"], legacy)
        self.assertEqual(result["absolute"]["cycles"][0]["cycle"], 64)
        self.assertIsNone(result["absolute"]["baseline"]["capacity_ah"])
        context = RP.build_global_context({"27-188-10-4": "STD"}, {"27-188-10-4": legacy}, 2., "2026-12-23")
        self.assertEqual(context["cycle_coordinates_v2"]["baseline_basis"], "window_local")


if __name__ == "__main__":
    unittest.main(verbosity=2)
