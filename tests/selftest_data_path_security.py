"""数据读取边界回归：仅在临时目录创建来源和链接。"""
import tempfile
import unittest
from pathlib import Path
from _bootstrap import ROOT
from adapters.mapping import Mapping, MappingAdapter
import dataset_access as da
import dataset_info
from data_paths import source_file


class PathSecurityTest(unittest.TestCase):
    def test_outside_manifest_directory_is_not_read(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'data'
            root.mkdir()
            outside = Path(td) / 'private'
            outside.mkdir()
            for raw in (str(outside), '../private'):
                self.assertIsNone(dataset_info.find_dataset_dirs(root, {'dir': raw}))
            (root / 'linked').symlink_to(outside, target_is_directory=True)
            self.assertIsNone(dataset_info.find_dataset_dirs(root, {'dir': 'linked'}))

    def test_valid_legacy_absolute_and_relocated_path(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bucket = root / 'channel=27-188-10-1' / 'testid=1'
            bucket.mkdir(parents=True)
            for raw in (str(bucket), '/old/machine/missing'):
                self.assertEqual(dataset_info.find_dataset_dirs(root, {
                    'dir': raw, 'channel': '27-188-10-1', 'testid': '1'}), bucket)

    def test_csv_and_snapshot_reject_external_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'data'
            bucket = root / 'channel=27-188-10-1' / 'testid=1'
            bucket.mkdir(parents=True)
            private = Path(td) / 'private.csv'
            private.write_text('stepid,steptype,cap\n1,dc,1\n')
            (bucket / 'steps.csv').symlink_to(private)
            mapping = Mapping.load(ROOT / 'config/mappings/neware_bts.json')
            with self.assertRaises(ValueError):
                MappingAdapter(bucket, mapping)
            run = da.resolve_run(root, 'neware_bts_188:27-188-10-1:1')
            with self.assertRaises(da.DatasetAccessError) as err:
                da.open_snapshot(run)
            self.assertEqual(err.exception.status, 'data_unavailable')
            self.assertNotIn(str(private), str(err.exception))
            self.assertFalse((bucket / 'collector.lock').exists())
            for name in ('../private.csv', str(private), '..', 'x\\y'):
                with self.assertRaises(ValueError):
                    source_file(bucket, name)


if __name__ == '__main__':
    unittest.main(verbosity=2)
