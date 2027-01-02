from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from summary_importer.detail import DetailStepAggregate
from summary_importer.sql_writer import build_import_script, materialize
from summary_importer.workbooks import (
    parse_cycle_workbook,
    parse_statis_workbook,
    reconcile_cycle_and_statis,
)
from test_core import make_xlsx


CYCLE_HEADER = [
    "Cycle_Index",
    "Charge_Capacity_(Ah)",
    "Discharge_Capacity_(Ah)",
    "Discharge_Capacity_Decay_Rate_(%)",
]

STATIS_HEADER = [
    "Cycle",
    "Steps",
    "Original_Steps",
    "State",
    "Starting_Voltage_(V)",
    "Ending_Voltage_(V)",
    "Starting_Current_(mA)",
    "Ending_Current_(mA)",
    "Capacity_(Ah)",
    "Duration_(h:min:s.ms)",
    "Relative_Time_(h:min:s.ms)",
    "Absolute_Time",
    "Net_Discharge_Capacity_(Ah)",
    "Charge_Capacity_(Ah)",
    "Discharge_Capacity_(Ah)",
    "Net_Discharge_Energy_(Wh)",
    "Charge_Energy_(Wh)",
    "Discharge_Energy_(Wh)",
]


class SummaryImporterTests(unittest.TestCase):
    def test_parse_reconcile_materialize_and_build_sql(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cycle_path = root / "Dongzhen_002_Cycle.xlsx"
            statis_path = root / "Dongzhen_002_Statis.xlsx"
            make_xlsx(
                cycle_path,
                [
                    CYCLE_HEADER,
                    [1, 0.1, 0.5, 100],
                    [2, 0.12, 0.49, 98],
                    [3, 0, 0, 0],
                ],
            )
            make_xlsx(
                statis_path,
                [
                    STATIS_HEADER,
                    [
                        1, 1, 1, "Suspending", 4.0, 4.0, 0, 0, 0,
                        "0:00:01.000", "0:00:01.000", "2021-01-01 00:00:01",
                        0, 0, 0, 0, 0, 0,
                    ],
                    [
                        1, 2, 2, "Constant_Current_Charging", 4.0, 4.2, 100, 100,
                        0.1, "0:00:02.000", "0:00:03.000", "2021-01-01 00:00:03",
                        -0.1, 0.1, 0, -0.1, 0.1, 0,
                    ],
                    [
                        1, 3, 3, "Constant_Current_Discharging", 4.2, 3.0, -100, -100,
                        0.5, "0:00:03.000", "0:00:06.000", "2021-01-01 00:00:06",
                        0.5, 0, 0.5, 0.5, 0, 0.5,
                    ],
                    [
                        2, 4, 1, "Mixed", 4.0, 3.0, -100, 100,
                        0.37, "0:00:01.000", "0:00:07.000", "2021-01-01 00:00:07",
                        0.37, 0.12, 0.49, 0.37, 0.12, 0.49,
                    ],
                    [
                        2, 5, 4, "Suspending", 3.0, 3.0, 0, 0,
                        0, "0:00:01.000", "0:00:08.000", "2021-01-01 00:00:08",
                        0, 0, 0, 0, 0, 0,
                    ],
                    [
                        3, 6, 1, "Suspending", 3.0, 3.0, 0, 0,
                        0, "0:00:01.000", "0:00:09.000", "2021-01-01 00:00:09",
                        0, 0, 0, 0, 0, 0,
                    ],
                ],
            )
            cycle = parse_cycle_workbook(cycle_path)
            statis = parse_statis_workbook(statis_path)
            warnings = reconcile_cycle_and_statis(cycle, statis)
            self.assertEqual(len(cycle.rows), 3)
            self.assertEqual(len(statis.rows), 6)
            self.assertEqual(warnings[0]["issue_code"], "ZERO_DISCHARGE_CAPACITY")

            base = 1640966400000
            aggregates = {
                (1, 1): DetailStepAggregate(1, 1, 2, 1, 2, base, base + 1000, 0),
                (1, 2): DetailStepAggregate(1, 2, 3, 3, 5, base + 1000, base + 3000, 1),
                (1, 3): DetailStepAggregate(1, 3, 2, 6, 7, base + 3000, base + 6000, 0),
                (2, 4): DetailStepAggregate(2, 4, 1, 8, 8, base + 6000, base + 7000, 0),
                (2, 5): DetailStepAggregate(2, 5, 1, 9, 9, base + 7000, base + 8000, 0),
                (3, 6): DetailStepAggregate(3, 6, 1, 10, 10, base + 8000, base + 9000, 0),
            }
            cycles, steps = materialize(
                "Data_Original_1000mAh/Dongzhen_Lyu_002",
                cycle,
                statis,
                aggregates,
            )
            self.assertEqual(cycles[0].point_count, 7)
            self.assertEqual(cycles[0].qc_point_count, 1)
            self.assertEqual(steps[0].first_source_seq, 1)
            self.assertEqual(steps[-1].last_source_seq, 10)

            sql = build_import_script(
                dataset_id="Data_Original_1000mAh/Dongzhen_Lyu_002",
                display_name="Dongzhen_Lyu_002",
                detail_table="detail_5704f7053dc488ab89b409f4",
                cycle=cycle,
                statis=statis,
                cycles=cycles,
                steps=steps,
                warnings=warnings,
                cycle_file_name=cycle_path.name,
                cycle_file_sha256="a" * 64,
                statis_file_name=statis_path.name,
                statis_file_sha256="b" * 64,
            )
            self.assertIn("source_cycle", sql)
            self.assertIn("source_statis", sql)
            self.assertIn("detail_5704f7053dc488ab89b409f4", sql)
            self.assertIn("ZERO_DISCHARGE_CAPACITY", sql)
            self.assertIn("INSERT INTO cycle.step_summary", sql)
            self.assertTrue(sql.rstrip().endswith("COMMIT;"))


if __name__ == "__main__":
    unittest.main()

