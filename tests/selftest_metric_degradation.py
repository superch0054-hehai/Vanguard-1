"""缺能量按圈/分支降级，真实零不混同缺失；原完整结果由 golden 套件保护。"""
import tempfile
import unittest
from pathlib import Path
from _bootstrap import ROOT
from selftest_data_quality import make_bucket, _write_csv
import normalized as N
import figures as F
import probe
import report_pack as RP
from analysis_data import capabilities


class MetricDegradationTest(unittest.TestCase):
    def test_missing_discharge_energy_does_not_create_zero_efficiency(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_steps(bucket / 'steps.csv')
            for row in rows:
                if row['steptype'] == 'dc':
                    row['eng'] = ''
            _write_csv(bucket / 'steps.csv', list(rows[0]), rows)
            standard = F.load_analysis_steps(bucket / 'steps.csv')
            cs = F.cycles_of(standard)
            self.assertTrue(all(c['dis_eng'] is None and c['ee'] is None for c in cs))
            self.assertTrue(all(c['chg_eng'] is not None for c in cs))
            self.assertTrue(probe.soh_preview(standard, True)['available'])
            self.assertIsNone(probe.soh_preview(standard, True)['energy_efficiency_last_pct'])
            self.assertEqual(capabilities(standard)['energy']['status'], 'partial')
            F.chart_avgv('missing energy', [{'label': 'sample', 'cs': cs}])

    def test_one_missing_point_endpoint_only_affects_that_cycle(self):
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            rows = F.load_detail(bucket / 'detail.csv')
            first_cycle = rows[0]['cycleid']
            for row in rows:
                if row['cycleid'] == first_cycle and row['steptype'] == 'dc':
                    row['eng'] = ''
            _write_csv(bucket / 'detail.csv', list(rows[0]), rows)
            standard = F.load_analysis_detail(bucket / 'detail.csv')
            cs = F.cycles_of_detail(standard, .002)
            self.assertIsNone(cs[0]['dis_eng'])
            self.assertIsNone(cs[0]['ee'])
            self.assertIsNotNone(cs[-1]['dis_eng'])
            cell = RP.load_cell(bucket.parent.parent, '27-188-10-4', 2.)
            self.assertNotIn('error', cell, cell.get('error'))

    def test_measured_zero_and_missing_values_differ(self):
        rows = [{'steptype': 'cc', 'cap': 1, 'eng': 2},
                {'steptype': 'dc', 'cap': 1, 'eng': 0}]
        self.assertEqual(F.cycles_of(rows)[0]['dis_eng'], 0)
        self.assertEqual(F.cycles_of(rows)[0]['ee'], 0)
        rows[1]['eng'] = None
        self.assertIsNone(F.cycles_of(rows)[0]['dis_eng'])
        self.assertIsNone(F.cycles_of(rows)[0]['ee'])
        self.assertIsNone(probe.soh_preview(rows, True)['energy_efficiency_last_pct'])
        rows[1]['eng'] = ''
        self.assertIsNone(F.cycles_of(rows)[0]['dis_eng'])
        self.assertIsNone(F.cycles_of(rows)[0]['ee'])

    def test_steps_only_quality_does_not_compare_to_full_scope(self):
        import data_quality
        with tempfile.TemporaryDirectory() as td:
            bucket = make_bucket(Path(td), cycles=5)
            data_quality.analyze_bucket(bucket)
            self.assertEqual(N.open_dataset(bucket).quality()['status'], 'current')
            self.assertEqual(N.open_dataset(bucket, table='steps').quality()['status'], 'scope_mismatch')


if __name__ == '__main__':
    unittest.main(verbosity=2)
