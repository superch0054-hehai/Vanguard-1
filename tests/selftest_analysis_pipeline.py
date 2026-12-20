"""真实数据经统一入口进入现有指标/图表/报告；含独立部署包验证。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import time
import urllib.error
import urllib.request
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from _bootstrap import ROOT, APP_DIR, SCAFFOLD_DIR
from analysis_data import value
from adapters.mapping import Mapping
import dataset_info
import figures as F
from measurement_contract import ContractError
import mcp_actions
import normalized as N
import probe
import report_pack as RP
from selftest_data_quality import make_bucket, _write_csv
from selftest_normalized import GOLDEN, alternative, definition


class PipelineTest(unittest.TestCase):
    def test_standard_rows_feed_actual_algorithms_without_reverse_mapping(self):
        for fixture in (GOLDEN / "steps.csv", ROOT / "tests/fixtures/real_244_steps.csv"):
            with self.subTest(fixture=fixture), tempfile.TemporaryDirectory() as temp:
                bucket = Path(temp) / "channel=27-188-10-4/testid=266"
                bucket.mkdir(parents=True)
                shutil.copy2(fixture, bucket / "steps.csv")
                steps = F.load_analysis_steps(bucket / "steps.csv")
                raw = F.load_steps(fixture)
                self.assertIn("capacity_ah", steps[0])
                self.assertNotIn("cap", steps[0])
                for finished in (True, False, None):
                    self.assertEqual(probe.soh_preview(steps, finished), probe.soh_preview(raw, finished))
                    self.assertEqual(probe.cycle_series(steps, finished), probe.cycle_series(raw, finished))
                self.assertEqual(F.cycles_of(steps), F.cycles_of(raw))
                self.assertEqual(F.cycle_rates(steps), F.cycle_rates(raw))
        points = F.load_analysis_detail(GOLDEN / "detail.csv")
        raw = F.load_detail(GOLDEN / "detail.csv")
        self.assertEqual(F.cycles_of_detail(points, .002), F.cycles_of_detail(raw, .002))
        for cycle in (1, 5, 15, 64):
            self.assertEqual(F.vq_curves(points, cycle, exact=True), F.vq_curves(raw, cycle, exact=True))
        self.assertEqual(RP.platform_share_by_cycle(points, .1), RP.platform_share_by_cycle(raw, .1))
        self.assertEqual(F.dqdv_per_cycle(points, [1, 5]), F.dqdv_per_cycle(raw, [1, 5]))

    def test_report_summary_and_snapshot_agent_match_unified_reader(self):
        root = GOLDEN.parent.parent
        channel = "27-188-10-4"
        rec = {"channel": channel, "testid": "266", "dir": str(GOLDEN)}
        expected = probe.soh_preview(F.load_steps(GOLDEN / "steps.csv"), probe.bucket_finished(GOLDEN))
        from make_share import resolve_soh as share_resolve_soh
        with patch.object(N, "open_dataset", wraps=N.open_dataset) as opened:
            self.assertEqual(dataset_info.resolve_soh(root, rec), expected)
            self.assertEqual(share_resolve_soh(rec, GOLDEN)[0], expected)
            result = mcp_actions.tool_cycle_metrics(root, {"dataset_id": "neware_bts_188:27-188-10-4:266"})
            self.assertFalse(result.is_error, result.text)
            self.assertEqual(result.meta["total_cycles"], expected["cycle_count"])
            standard_cell = RP.load_cell(root, channel, 2.0, testid=266)
            self.assertNotIn("error", standard_cell)
            self.assertGreaterEqual(opened.call_count, 3)
        with patch.object(F, "load_analysis_detail", side_effect=lambda path: F.load_detail(path)):
            original_cell = RP.load_cell(root, channel, 2.0, testid=266)
        self.assertEqual(standard_cell, original_cell)

    def test_alternative_source_feeds_same_analysis_functions(self):
        with tempfile.TemporaryDirectory() as temp:
            original, other, mapping = alternative(Path(temp))
            raw = F.load_steps(original / "steps.csv")
            standard = F.load_analysis_steps(other / "stages.csv", mapping=mapping,
                                             dataset_id="example:experiment:1")
            self.assertEqual(probe.soh_preview(standard, True), probe.soh_preview(raw, True))
            for a, b in zip(F.cycles_of(standard), F.cycles_of(raw)):
                for key in a:
                    if isinstance(a[key], float):
                        self.assertAlmostEqual(a[key], b[key], places=10)
                    else:
                        self.assertEqual(a[key], b[key])

    def test_step_read_is_independent_and_bad_capacity_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            bucket = make_bucket(Path(temp))
            # 无关的明细损坏不影响工步分析；逐点分析仍明确失败。
            (bucket / "detail.csv").write_text("broken\n1\n")
            self.assertTrue(probe.soh_preview(F.load_analysis_steps(bucket / "steps.csv"), True)["available"])
            with self.assertRaises(ContractError):
                F.load_analysis_detail(bucket / "detail.csv")
            rows = F.load_steps(bucket / "steps.csv")
            rows[0]["cap"] = ""
            _write_csv(bucket / "steps.csv", list(rows[0]), rows)
            with self.assertRaisesRegex(ContractError, "capacity_ah"):
                F.load_analysis_steps(bucket / "steps.csv")
            self.assertIsNone(value({"capacity_ah": None, "cap": 99}, "capacity_ah"))
            wrong = bucket / "another.csv"
            wrong.write_text("n,v\n1,2\n")
            with self.assertRaisesRegex(ContractError, "未将该文件声明"):
                F.load_analysis_steps(wrong)

    def test_real_fixture_through_running_console_and_mcp(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            root = target / "data"
            bucket = root / "channel=27-188-10-4/testid=266"
            shutil.copytree(GOLDEN, bucket)
            (root / "manifest.jsonl").write_text(json.dumps({
                "key": "27-188-10-4|266", "channel": "27-188-10-4", "testid": "266",
                "devtype": 27, "devid": 188, "dir": str(bucket), "collected_at": "2026-12-17T00:00:00"}) + "\n")
            config = target / "config"
            config.mkdir()
            (config / "devices.json").write_text('{"devices": []}')
            shutil.copytree(ROOT / "config/mappings", config / "mappings")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            token_file = target / "mcp_token"
            token_file.write_text("test-mcp-token", encoding="utf-8")
            env = {**os.environ, "BATTERYLAB_CONFIG_DIR": str(config),
                   "MCP_TOKEN_FILE": str(token_file)}
            cmd = [sys.executable, str(APP_DIR / "console.py"), "--data-dir", str(root),
                   "--share-dir", str(target / "share"), "--port", str(port)]
            with (target / "console.log").open("w+") as log:
                process = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
                try:
                    base = f"http://127.0.0.1:{port}"
                    for _ in range(60):
                        try:
                            with urllib.request.urlopen(base + "/health", timeout=.5) as response:
                                self.assertEqual(response.status, 200)
                            break
                        except (OSError, urllib.error.URLError):
                            time.sleep(.1)
                    else:
                        log.seek(0)
                        self.fail(log.read()[-3000:])
                    with urllib.request.urlopen(base + "/neware/analysis?ds=27-188-10-4%7C266", timeout=10) as response:
                        html = response.read().decode()
                    self.assertIn("analysis-page", html)
                    request = urllib.request.Request(base + "/mcp", data=json.dumps({
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "lab_cycle_metrics", "arguments": {
                            "dataset_id": "neware_bts_188:27-188-10-4:266"}}}).encode(),
                        headers={"Content-Type": "application/json",
                                 "X-Lab-Token": "test-mcp-token"})
                    with urllib.request.urlopen(request, timeout=10) as response:
                        reply = json.load(response)
                    self.assertFalse(reply["result"].get("isError"), reply)
                    text = reply["result"]["content"][0]["text"]
                    self.assertIn("共 78 圈", text)
                    self.assertIn("第78圈", text)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)

    def test_report_cli_from_actual_standalone_deploy_manifest(self):
        deploy_script = ROOT / "部署.sh"
        if not deploy_script.is_file():
            self.skipTest("盒子上按约定不带 部署.sh；独立部署包清单检查只在本地仓库跑")
        script = deploy_script.read_text()
        def files(name):
            return re.search(r'^' + name + r'="([^"\n]+)"', script, re.M).group(1).split()
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            tools = target / "报告工具"
            tools.mkdir()
            for name in files("SHARE_TOOLS_PY"):
                shutil.copy2(ROOT / name, tools / Path(name).name)
            (tools / "adapters").mkdir()
            for name in files("SHARE_ADAPTERS"):
                shutil.copy2(ROOT / name, tools / "adapters" / Path(name).name)
            shutil.copytree(ROOT / "config/mappings", tools / "mappings")
            data = target / "data"
            for channel in ("27-188-10-3", "27-188-10-4"):
                shutil.copytree(GOLDEN, data / f"channel={channel}" / "testid=266")
            before = {str(p.relative_to(data)): p.read_bytes() for p in data.rglob("*") if p.is_file()}
            env = {k: v for k, v in os.environ.items() if not k.startswith("BATTERYLAB_") and k != "PYTHONPATH"}
            env["BATTERYLAB_ROOT"] = str(target / "absent-runtime")
            out = target / "report"
            args = [sys.executable, str(tools / "report_build.py"), "--data-dir", str(data),
                    "--ch-a", "10-3", "--ch-b", "10-4", "--label-a", "STD", "--label-b", "1% PBSF",
                    "--mass-mg", "2", "--scaffold-dir", str(SCAFFOLD_DIR), "--out", str(out)]
            result = subprocess.run(args, env=env, cwd=target, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr[-2500:] + result.stdout[-1500:])
            self.assertTrue(list(out.rglob("global_context.json")))
            images = list(out.rglob("*.svg"))
            self.assertGreaterEqual(len(images), 6)
            self.assertTrue(all(p.stat().st_size > 1000 for p in images))
            check = subprocess.run([sys.executable, "-c", "import report_pack, normalized, sys; assert 'neware_client' not in sys.modules"],
                                   env=env, cwd=tools, capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertEqual(before, {str(p.relative_to(data)): p.read_bytes() for p in data.rglob("*") if p.is_file()})


if __name__ == "__main__":
    unittest.main(verbosity=2)
