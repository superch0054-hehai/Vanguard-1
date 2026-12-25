"""来源绑定业务验收；第二来源为明确标识的合成 CSV，无设备连接。"""
from __future__ import annotations
import copy
import json
from pathlib import Path
import tempfile
import unittest
from _bootstrap import ROOT
from selftest_normalized import alternative
from source_binding import register_source, read_binding
from measurement_contract import ContractError
import dataset_access as DA
import dataset_info as DI
import normalized as N
import mcp_actions as M
import report_pack as RP
import figures as F
import probe
import console
import subprocess
import sys
import re
import shutil
import os
from _bootstrap import SCAFFOLD_DIR
import ui_analysis
import views_home
import soh_view

DID = 'lab_cycler:sampleA:run-A'


class SourceBindingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original, self.other, self.mapping = alternative(self.root)
        self.subjects = {'sample_id': 'sample-A', 'batch_id': 'batch-1'}
        self.rec = register_source(self.root, self.other, dataset_id=DID,
                                   mapping=self.mapping, subjects=self.subjects)

    def test_binding_persists_and_algorithms_share_results(self):
        self.assertEqual(read_binding(self.other)['mapping_sha256'], self.mapping.sha256)
        view = N.open_dataset(self.other)
        self.assertEqual(view.metadata()['dataset_id'], DID)
        self.assertEqual(view.metadata()['subjects']['sample_id'], 'sample-A')
        run = DA.resolve_run(self.root, DID)
        snap = DA.open_snapshot(run)
        expected = probe.soh_preview(F.load_steps(self.original / 'steps.csv'), True)
        self.assertEqual(DA.snapshot_metrics(snap)['soh'], expected)
        self.assertEqual(snap.canonical_steps, list(view.iter_table('steps')))
        records = DI.query_datasets(self.root, instrument='lab_cycler', testid='run-A')
        self.assertEqual(records['dataset_ids'], [DID])
        result = M.tool_cycle_metrics(self.root, {'dataset_id': DID})
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.meta['total_cycles'], expected['cycle_count'])
        result2 = M.tool_cycle_metrics(self.root, {'channel': 'sampleA', 'testid': 'run-A'})
        self.assertFalse(result2.is_error, result2.text)
        cell = RP.load_cell(self.root, DID, 2.)
        self.assertNotIn('error', cell, cell.get('error'))
        self.assertTrue(cell['cs'])
        from report_build import normalize_channel
        self.assertEqual(normalize_channel(DID), DID)
        self.assertEqual(normalize_channel('10-1'), '27-188-10-1')

    def test_registered_source_is_visible_on_pages(self):
        self.assertIn(DID, [DI.data_contract.dataset_id_for_record(r)
                            for r in ui_analysis.datasets(self.root)])
        main = ui_analysis.read_dataset(self.root, self.rec)
        self.assertEqual(main['metrics']['cycleCount'], 5)
        html = ui_analysis.render_analysis(self.root, 'sampleA|run-A').decode()
        self.assertIn('sampleA', html)
        detail = views_home.render_dataset(self.root, self.rec).decode()
        self.assertIn('数据集详情', detail)
        self.assertNotIn('数据文件损坏', detail)
        home = views_home.render_home(self.root, None).decode()
        self.assertIn('run-A', home)

    def test_standalone_report_cli_uses_registered_source(self):
        deploy_script = ROOT / "部署.sh"
        if not deploy_script.is_file():
            self.skipTest("盒子上按约定不带 部署.sh；独立报告包清单检查只在本地仓库跑")
        target = self.root / "standalone"
        target.mkdir()
        deploy = deploy_script.read_text()
        def entries(name):
            return re.search(r'^' + name + r'="([^"\n]+)"', deploy, re.M).group(1).split()
        for entry in entries("SHARE_TOOLS_PY"):
            shutil.copyfile(ROOT / entry, target / Path(entry).name)
        (target / "adapters").mkdir()
        for entry in entries("SHARE_ADAPTERS"):
            shutil.copyfile(ROOT / entry, target / "adapters" / Path(entry).name)
        shutil.copytree(ROOT / "config/mappings", target / "mappings")
        env = {k: v for k, v in os.environ.items() if not k.startswith("BATTERYLAB_") and k != "PYTHONPATH"}
        env["BATTERYLAB_ROOT"] = str(self.root / "absent")
        out = self.root / "report"
        second = self.root / "second"
        second.mkdir()
        for path in self.other.iterdir():
            if path.suffix == ".csv" or path.name == "progress.json":
                shutil.copyfile(path, second / path.name)
        second_id = "lab_cycler:sampleB:run-B"
        register_source(self.root, second, dataset_id=second_id, mapping=self.mapping)
        result = subprocess.run([sys.executable, str(target / "report_build.py"),
                                 "--data-dir", str(self.root), "--ch-a", DID,
                                 "--ch-b", second_id, "--label-a", "sampleA",
                                 "--label-b", "sampleB", "--mass-mg", "2",
                                 "--scaffold-dir", str(SCAFFOLD_DIR), "--out", str(out)],
                                cwd=target, env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr[-1800:] + result.stdout[-1200:])
        self.assertTrue(list(out.rglob("global_context.json")))
        self.assertGreaterEqual(len(list(out.rglob("*.svg"))), 6)

    def test_registration_is_idempotent_and_preserves_raw_files(self):
        before = {p.name: p.read_bytes() for p in self.other.glob('*.csv')}
        register_source(self.root, self.other, dataset_id=DID, mapping=self.mapping,
                        subjects=self.subjects)
        self.assertEqual(len(DI.load_manifest(self.root)), 1)
        self.assertEqual(len((self.root / 'manifest.jsonl').read_text(encoding='utf-8').splitlines()), 1)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.other.glob('*.csv')})
        self.assertFalse((self.other / 'collector.lock').exists())
        self.assertFalse((self.root / 'source_registration.lock').exists())
        changed = copy.deepcopy(self.mapping.definition)
        changed['version'] = '2'
        with self.assertRaises(ContractError):
            register_source(self.root, self.other, dataset_id=DID,
                            mapping=N.Mapping.from_dict(changed), subjects=self.subjects)

    def test_broken_binding_never_falls_back_to_neware(self):
        path = self.other / 'source.json'
        obj = json.loads(path.read_text())
        obj['mapping']['version'] = 'tampered'
        path.write_text(json.dumps(obj))
        with self.assertRaises(ContractError):
            N.open_dataset(self.other)
        result = M.tool_cycle_metrics(self.root, {'dataset_id': DID})
        self.assertTrue(result.is_error)
        self.assertEqual(result.meta['status'], 'data_corrupt')
        self.assertNotIn(str(self.root), result.text)
        self.assertIn('error', RP.load_cell(self.root, DID, 2.))

    def test_explicit_override_and_missing_binding_are_rejected(self):
        other_map = copy.deepcopy(self.mapping.definition)
        other_map['version'] = '2'
        with self.assertRaises(ContractError):
            N.open_dataset(self.other, mapping=N.Mapping.from_dict(other_map))
        run = DA.resolve_run(self.root, DID)
        with self.assertRaises(DA.DatasetAccessError):
            DA.open_snapshot(run, mapping=N.Mapping.from_dict(other_map))
        (self.other / 'source.json').unlink()
        result = M.tool_cycle_metrics(self.root, {'dataset_id': DID})
        self.assertTrue(result.is_error)
        self.assertEqual(result.meta['status'], 'data_corrupt')

    def test_http_export_and_agent_rpc_use_registered_source(self):
        import threading
        import urllib.request
        import urllib.parse
        from http.server import ThreadingHTTPServer
        class Handler(console.Handler):
            data_dir = self.root
            share_dir = None
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            query = urllib.parse.urlencode({"channel": "sampleA", "testid": "run-A", "what": "csv"})
            with urllib.request.urlopen(base + "/export?" + query, timeout=10) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
                self.assertIn("充电容量", response.read().decode("utf-8-sig"))
            result = M.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "lab_cycle_metrics",
                                          "arguments": {"dataset_id": DID}}}, self.root)
            self.assertFalse(result["result"].get("isError"), str(result))
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)

    def test_invalid_profile_conflicts_and_reserved_files_rejected(self):
        from adapters.mapping import Mapping
        before = (self.root / "manifest.jsonl").read_bytes()
        definition = copy.deepcopy(self.mapping.definition)
        definition["analysis_profile"] = "unknown_profile"
        with self.assertRaises(ContractError):
            register_source(self.root, self.other, dataset_id=DID, mapping=Mapping.from_dict(definition))
        definition = copy.deepcopy(self.mapping.definition)
        definition["tables"]["steps"]["file"] = "source.json"
        with self.assertRaises(ContractError):
            register_source(self.root, self.other, dataset_id=DID, mapping=Mapping.from_dict(definition))
        self.assertEqual(before, (self.root / "manifest.jsonl").read_bytes())
        self.assertFalse((self.root / "source_registration.lock").exists())

    def test_record_from_another_identity_cannot_read_bound_bucket(self):
        wrong = {**self.rec, 'dataset_id': 'other:sampleA:run-A', 'instrument_id': 'other'}
        with self.assertRaises(DA.DatasetAccessError):
            DA.resolve_run_for_record(self.root, wrong)

    def test_registration_failure_preserves_other_writer_lock(self):
        lock = self.other / 'collector.lock'
        lock.write_bytes(b'other-writer')
        with self.assertRaises(DA.DatasetAccessError):
            register_source(self.root, self.other, dataset_id=DID, mapping=self.mapping)
        self.assertEqual(lock.read_bytes(), b'other-writer')
        self.assertFalse((self.root / 'source_registration.lock').exists())

    def test_missing_declared_table_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, dest, mapping = alternative(root)
            (dest / 'records.csv').unlink()
            with self.assertRaisesRegex(ContractError, '缺少已声明'):
                register_source(root, dest, dataset_id='lab_cycler:sampleX:run-X',
                                mapping=mapping)
            self.assertFalse((dest / 'source.json').exists())
            self.assertFalse((root / 'manifest.jsonl').exists())

    def test_cache_invalidated_by_binding_and_fallback_identified(self):
        result = soh_view.display_soh(self.root, self.rec)
        self.assertTrue(result['available'])
        # A caller changing a returned nested curve must not poison later reads.
        result['retention_curve'][0]['dis_cap'] = 999
        self.assertNotEqual(soh_view.display_soh(self.root, self.rec)['retention_curve'][0]['dis_cap'], 999)
        rec = {**self.rec, 'soh': {'available': True, 'cycle_count': 123}}
        (self.other / 'collector.lock').write_bytes(b'writer')
        soh_view._CACHE.clear()
        fallback = soh_view.display_soh(self.root, rec)
        self.assertEqual(fallback['data_status'], 'cached')
        self.assertEqual(fallback['fallback_reason'], 'snapshot_busy')
        self.assertNotIn('data_status', rec['soh'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
