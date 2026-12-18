"""标准契约与原有 11 列契约兼容；不涉及设备或运行数据。"""
import unittest
from _bootstrap import APP_DIR
import data_contract as DC
import measurement_contract as C


def row(table, **values):
    return {**dict.fromkeys(C.TABLES[table]), "aux": {}, **values}


class ContractTest(unittest.TestCase):
    def test_existing_contract_is_preserved(self):
        self.assertEqual(tuple(C.POINT_FIELDS)[:11], DC.CANONICAL_COLUMNS)
        self.assertEqual(DC.CONTRACT_VERSION, "1.0")
        self.assertEqual(C.POINT_FIELDS["dcir_mohm"].unit, "mOhm")

    def test_cycler_null_and_zero_are_different(self):
        r = row("points", seq=1, step=0, kind="rest", voltage_v=0.0, current_a=0.0)
        C.validate_row("points", r)
        self.assertIsNone(r["capacity_ah"])
        for value in (None, float("nan"), float("inf"), "0", True):
            with self.subTest(value=value), self.assertRaises(C.ContractError):
                C.validate_row("points", {**r, "current_a": value})

    def test_steps_keep_interval_and_snapshots(self):
        r = row("steps", step_index=1, step=2, kind="dc", start_seq=40, end_seq=50,
                start_voltage_v=1.1, end_voltage_v=0.1)
        C.validate_row("steps", r)
        with self.assertRaises(C.ContractError):
            C.validate_row("steps", {**r, "end_seq": None})

    def test_eis_and_sweeps_have_own_required_fields(self):
        C.validate_row("eis", row("eis", seq=1, frequency_hz=1000., z_real_ohm=2., z_imag_ohm=-3.))
        for table in ("cv", "lsv"):
            C.validate_row(table, row(table, seq=1, potential_v=.1, current_a=-.001))
        with self.assertRaises(C.ContractError):
            C.validate_row("eis", row("eis", seq=1, frequency_hz=0, z_real_ohm=2., z_imag_ohm=-3.))

    def test_time_must_have_timezone(self):
        r = row("points", seq=1, step=1, kind="cc", voltage_v=1., current_a=.1,
                t_abs="2026-12-17T12:00:00+08:00")
        C.validate_row("points", r)
        with self.assertRaises(C.ContractError):
            C.validate_row("points", {**r, "t_abs": "2026-12-17 12:00:00"})

    def test_schema_description(self):
        d = C.describe_schema()
        self.assertTrue(d["tables"]["points"]["voltage_v"]["required"])
        self.assertTrue(d["tables"]["points"]["cycle"]["nullable"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
