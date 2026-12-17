#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""data_quality 的离线测试：指纹稳定、体检生效、坏文件不炸、上限会跳过。

全部离线：用临时目录现造桶，不连设备、不写仓库里的 runtime/data。
"""
from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from _bootstrap import APP_DIR  # noqa: E402  （把 app/ 放进 sys.path）

import data_quality as DQ  # noqa: E402

STEP_COLS = ["seqid", "stepid", "cycleid", "steptype",
             "startvolt", "endvolt", "startcurr", "cap", "eng", "dcir"]
DETAIL_COLS = ["seqid", "stepid", "cycleid", "steptype", "testtime", "atime",
               "volt", "curr", "cap", "eng", "dcir"]


def make_bucket(root: Path, cycles: int = 3, points: int = 5,
                reverse_current: bool = False, with_detail: bool = True,
                finished: bool = True) -> Path:
    """造一个结构正确的桶：dc(放电,负电流) → cc(充电,正电流)，时间单调递增。"""
    ddir = root / "channel=27-188-10-1" / "testid=999"
    ddir.mkdir(parents=True, exist_ok=True)

    steps: list[dict] = []
    detail: list[dict] = []
    seq = 0
    minute = 0
    for cyc in range(cycles):
        for kind, sign, v0, v1 in (("dc", -1, 1.2, 0.005), ("cc", 1, 0.005, 1.2)):
            if reverse_current:
                sign = -sign
            stepid = len(steps) + 1
            for i in range(points):
                seq += 1
                minute += 1
                frac = (i + 1) / points
                detail.append({
                    "seqid": seq, "stepid": stepid, "cycleid": cyc, "steptype": kind,
                    "testtime": i * 1000,
                    "atime": f"2026-12-12 10:{minute // 60:02d}:{minute % 60:02d}",
                    "volt": round(v0 + (v1 - v0) * frac, 4),
                    "curr": sign * 1e-4,
                    "cap": round(0.0005 * frac, 8),
                    "eng": round(0.0002 * frac, 8),
                    "dcir": 5.0 if kind == "dc" else "",
                })
            steps.append({
                "seqid": seq, "stepid": stepid, "cycleid": cyc, "steptype": kind,
                "startvolt": v0, "endvolt": v1, "startcurr": sign * 1e-4,
                "cap": 0.0005, "eng": 0.0002,
                "dcir": 5.0 if kind == "dc" else "",
            })

    _write_csv(ddir / "steps.csv", STEP_COLS, steps)
    if with_detail:
        _write_csv(ddir / "detail.csv", DETAIL_COLS, detail)
    (ddir / "progress.json").write_text(json.dumps({
        "testid": "999", "rows_collected": len(detail),
        "total_on_device": len(detail), "finished": finished,
    }, ensure_ascii=False), encoding="utf-8")
    return ddir


def _write_csv(path: Path, cols: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


class FingerprintTest(unittest.TestCase):
    def test_fingerprint_is_stable(self) -> None:
        """同一个桶连算两次，两份指纹必须完全一致（否则"哪一版"无从谈起）。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            a = DQ.fingerprint_bucket(ddir)
            b = DQ.fingerprint_bucket(ddir)
            self.assertEqual(a["detail_sha256"], b["detail_sha256"])
            self.assertEqual(a["steps_sha256"], b["steps_sha256"])
            self.assertEqual(len(a["detail_sha256"]), 64)
            self.assertEqual(a["detail_rows"], 30)
            self.assertEqual(a["contract_version"], "1.0")

    def test_detail_changes_steps_stays(self) -> None:
        """追加一行明细：detail 指纹必变，steps 指纹不动（分清"数据变了"与"只重下了工步层"）。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            before = DQ.fingerprint_bucket(ddir)
            with (ddir / "detail.csv").open("a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow([999, 6, 2, "cc", 4000, "2026-12-12 10:59:00",
                            1.2, 1e-4, 0.0005, 0.0002, ""])
            after = DQ.fingerprint_bucket(ddir)
            self.assertNotEqual(before["detail_sha256"], after["detail_sha256"])
            self.assertEqual(before["steps_sha256"], after["steps_sha256"])
            self.assertEqual(after["detail_rows"], before["detail_rows"] + 1)

    def test_missing_detail_is_null_not_crash(self) -> None:
        """只有工步层的老桶：不崩，明细相关字段为 None/0，体检仍能给结论。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp), with_detail=False)
            fp = DQ.fingerprint_bucket(ddir)
            self.assertIsNone(fp["detail_sha256"])
            self.assertEqual(fp["detail_rows"], 0)
            self.assertIsNotNone(fp["steps_sha256"])
            q = DQ.check_bucket(ddir)
            self.assertIn(q["verdict"], ("PASS", "WARN", "FAIL"))


class QualityTest(unittest.TestCase):
    def test_clean_bucket_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            q = DQ.check_bucket(ddir)
            self.assertEqual(q["verdict"], "PASS", q.get("items"))
            self.assertEqual(q["summary"]["failed"], 0)
            self.assertGreaterEqual(q["summary"]["total"], 7)
            self.assertTrue(q["checks_version"].startswith("dq-"))

    def test_reversed_current_fails(self) -> None:
        """电流符号反了 → MUST 判 FAIL，且能点名是哪一项。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp), reverse_current=True)
            q = DQ.check_bucket(ddir)
            self.assertEqual(q["verdict"], "FAIL")
            failed = [i for i in q["items"] if i["verdict"] == "FAIL"]
            self.assertTrue(failed)
            names = " ".join(i["name"] for i in failed)
            self.assertIn("电流符号", names)

    def test_too_many_rows_is_skipped(self) -> None:
        """明细超过上限 → SKIPPED + too_large，而不是硬算把进程拖死。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            q = DQ.check_bucket(ddir, max_rows=5)
            self.assertEqual(q["verdict"], "SKIPPED")
            self.assertEqual(q["reason"], "too_large")
            self.assertEqual(q["items"], [])


class PersistTest(unittest.TestCase):
    def test_analyze_writes_two_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            res = DQ.analyze_bucket(ddir)
            self.assertTrue((ddir / "fingerprint.json").is_file())
            self.assertTrue((ddir / "quality.json").is_file())
            back_fp = json.loads((ddir / "fingerprint.json").read_text(encoding="utf-8"))
            back_q = json.loads((ddir / "quality.json").read_text(encoding="utf-8"))
            self.assertEqual(back_fp["detail_sha256"], res["fingerprint"]["detail_sha256"])
            self.assertEqual(back_q["verdict"], res["quality"]["verdict"])
            # 落盘后能读回来，且与重新计算的一致
            self.assertIsNotNone(DQ.read_fingerprint(ddir))
            self.assertIsNotNone(DQ.read_quality(ddir))

    def test_no_write_leaves_bucket_untouched(self) -> None:
        """--no-write 只算不写：桶里不该多出任何文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            before = sorted(p.name for p in ddir.iterdir())
            DQ.analyze_bucket(ddir, write=False)
            after = sorted(p.name for p in ddir.iterdir())
            self.assertEqual(before, after)

    def test_corrupt_quality_returns_none(self) -> None:
        """坏文件不许抛异常 —— 调用方按"没有体检结论"处理。"""
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            (ddir / "quality.json").write_text("{ not json", encoding="utf-8")
            self.assertIsNone(DQ.read_quality(ddir))
            self.assertIsNone(DQ.read_fingerprint(ddir))

    def test_disable_flag(self) -> None:
        """BATTERYLAB_QUALITY=0 时 disabled() 为真（采集侧据此整段跳过）。"""
        import os
        old = os.environ.get(DQ.ENV_DISABLE)
        try:
            os.environ[DQ.ENV_DISABLE] = "0"
            self.assertTrue(DQ.disabled())
            os.environ[DQ.ENV_DISABLE] = "1"
            self.assertFalse(DQ.disabled())
        finally:
            if old is None:
                os.environ.pop(DQ.ENV_DISABLE, None)
            else:
                os.environ[DQ.ENV_DISABLE] = old


class ContentVersionTest(unittest.TestCase):
    """`data_contract.content_version`：指纹优先，没有指纹就回退采集时间。"""

    def test_prefers_detail_fingerprint(self) -> None:
        import data_contract as DC
        rec = {"collected_at": "2026-12-12T10:00:00",
               "fingerprint": {"detail_sha256": "a" * 64, "steps_sha256": "b" * 64}}
        self.assertEqual(DC.content_version(rec), "a" * 12)

    def test_falls_back_to_steps_fingerprint(self) -> None:
        import data_contract as DC
        rec = {"collected_at": "2026-12-12T10:00:00",
               "fingerprint": {"detail_sha256": None, "steps_sha256": "b" * 64}}
        self.assertEqual(DC.content_version(rec), "b" * 12)

    def test_without_fingerprint_uses_collected_at(self) -> None:
        """老记录没有 fingerprint → 与加这个函数之前的行为一致（不改变既有结果）。"""
        import data_contract as DC
        rec = {"collected_at": "2026-12-12T10:00:00"}
        self.assertEqual(DC.content_version(rec), "2026-12-12T10:00:00")
        self.assertEqual(DC.content_version(rec), DC.dataset_version(rec))

    def test_garbage_input_is_empty(self) -> None:
        import data_contract as DC
        self.assertEqual(DC.content_version(None), "")          # type: ignore[arg-type]
        self.assertEqual(DC.content_version({"fingerprint": "x"}), "")


class CollectorHookTest(unittest.TestCase):
    """采集端接入：指纹/体检并入**同一条** manifest 记录（不追加第二行）。"""

    def _collector(self, tmp: Path):
        import collector as C
        cfg = C.Config()
        cfg.data_dir = tmp / "data"
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        return C.Collector(cfg)

    def test_annotate_record_returns_short_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            col = self._collector(Path(tmp))
            ann = col._annotate_record(ddir)
            self.assertEqual(len(ann["fingerprint"]["detail_sha256"]), 12)
            self.assertEqual(len(ann["fingerprint"]["steps_sha256"]), 12)
            self.assertEqual(ann["fingerprint"]["detail_rows"], 30)
            self.assertEqual(ann["quality"]["verdict"], "PASS")
            # 落盘也在这一步完成：桶是自描述的，整桶复制时结论跟着走
            self.assertTrue((ddir / "fingerprint.json").is_file())
            self.assertTrue((ddir / "quality.json").is_file())
            back = json.loads((ddir / "quality.json").read_text(encoding="utf-8"))
            self.assertEqual(back["verdict"], "PASS")

    def test_sidecar_write_failure_keeps_manifest_annotation(self) -> None:
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            with patch.object(DQ, "write_json_atomic", side_effect=OSError("disk unavailable")):
                ann = DQ.analyze_for_record(ddir)
            self.assertEqual(ann["quality"]["verdict"], "PASS")
            self.assertEqual(len(ann["fingerprint"]["content_sha256"]), 64)
            self.assertFalse((ddir / "quality.json").exists())

    def test_manifest_upsert_merges_into_one_record(self) -> None:
        """★ 关键不变量：一次采集只写一条记录，指纹/体检是并入而不是追加。"""
        import collector as C
        from neware_client import parse_channel
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ddir = make_bucket(root)
            col = self._collector(root)
            ch = parse_channel("27-188-10-1")
            ann = col._annotate_record(ddir)
            col._manifest_upsert(ch, "999", ddir, [], "BARCODE", complete=True,
                                 detail_count=30, annotation=ann)
            lines = (col.root / "manifest.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1, "一次 upsert 只能有一行")
            rec = json.loads(lines[0])
            self.assertEqual(rec["key"], "27-188-10-1|999")
            self.assertIn("fingerprint", rec)
            self.assertIn("quality", rec)

    def test_disabled_returns_empty(self) -> None:
        import os
        with tempfile.TemporaryDirectory() as tmp:
            ddir = make_bucket(Path(tmp))
            col = self._collector(Path(tmp))
            old = os.environ.get(DQ.ENV_DISABLE)
            os.environ[DQ.ENV_DISABLE] = "0"
            try:
                self.assertEqual(col._annotate_record(ddir), {})
            finally:
                if old is None:
                    os.environ.pop(DQ.ENV_DISABLE, None)
                else:
                    os.environ[DQ.ENV_DISABLE] = old

    def test_bad_dir_never_raises(self) -> None:
        """桶目录不存在 —— 只返回空 dict，不抛（采集流程不能被它打断）。"""
        with tempfile.TemporaryDirectory() as tmp:
            col = self._collector(Path(tmp))
            self.assertEqual(col._annotate_record(Path(tmp) / "nope"), {})
            self.assertFalse((Path(tmp) / "nope").exists())


class ConsistencyTest(unittest.TestCase):
    def test_csv_record_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "detail.csv"
            for data, expected in [(b"a,b\n1,2", 1), (b"a,b\n", 0),
                                   (b"a,b\n1,\"two\nlines\"\n", 1), (b"", 0)]:
                p.write_bytes(data)
                self.assertEqual(DQ.count_rows(p), expected)

    def test_steps_only_change_changes_new_content_version(self):
        import data_contract as DC
        with tempfile.TemporaryDirectory() as tmp:
            d = make_bucket(Path(tmp))
            first = DQ.analyze_for_record(d)
            p = d / "steps.csv"
            p.write_bytes(p.read_bytes().replace(b"0.0005", b"0.0006", 1))
            second = DQ.analyze_for_record(d)
            self.assertEqual(first["fingerprint"]["detail_sha256"],
                             second["fingerprint"]["detail_sha256"])
            self.assertNotEqual(DC.content_version(first), DC.content_version(second))
            q = DQ.read_quality(d)
            self.assertEqual(q["source"]["content_sha256"],
                             second["fingerprint"]["content_sha256"])
            self.assertEqual(q["source"]["progress_sha256"], DQ.hash_file(d / "progress.json"))

    def test_rule_implementation_participates_in_version(self):
        from unittest.mock import patch
        with patch.object(DQ, "hash_file", return_value="a"):
            a = DQ.checks_version()
        with patch.object(DQ, "hash_file", return_value="b"):
            b = DQ.checks_version()
        self.assertNotEqual(a, b)

    def test_upsert_updates_in_memory_idempotence(self):
        from collector import Collector, Config
        from neware_client import parse_channel
        with tempfile.TemporaryDirectory() as tmp:
            d = make_bucket(Path(tmp))
            col = Collector(Config(data_dir=Path(tmp)))
            rec = col._manifest_upsert(parse_channel("27-188-10-1"), "999", d, [], "", True)
            self.assertIn(rec["key"], col.collected)

    def test_full_collect_quality_reads_current_progress(self):
        from collector import Collector, Config
        from neware_client import NewareClient, parse_channel
        from selftest_collector import FakeTransport
        from unittest.mock import patch
        import contextlib, io
        with tempfile.TemporaryDirectory() as tmp:
            col = Collector(Config(data_dir=Path(tmp), settle_seconds=0))
            fake = FakeTransport()
            fake.uploaded = 30
            col.client = NewareClient(fake)
            with patch.object(col, "_wait_upload_complete", return_value=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertTrue(col.collect(parse_channel("27-188-10-2"), "244"))
            d = Path(tmp) / "channel=27-188-10-2" / "testid=244"
            q = DQ.read_quality(d)
            item = next(i for i in q["items"] if i["name"] == "数据上传完整性")
            self.assertEqual(item["verdict"], "PASS", item)
            self.assertEqual(q["source"]["progress_sha256"], DQ.hash_file(d / "progress.json"))

    def test_backfill_preserves_business_record_and_raw_bytes(self):
        from collector import Manifest
        import data_contract as DC
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = make_bucket(root)
            raw = {p.name: p.read_bytes() for p in d.iterdir()}
            manifest = Manifest(root / "manifest.jsonl")
            original = {"key": "27-188-10-1|999", "channel": "27-188-10-1", "testid": "999",
                        "collected_at": "2026-12-01", "soh": {"custom": 123}, "barcode": "sample"}
            manifest.append(original)
            result = DQ.analyze_indexed_bucket(d)
            latest = manifest.load_all()[0]
            self.assertEqual({k: latest[k] for k in original}, original)
            self.assertEqual(DC.content_version(latest), result["fingerprint"]["content_sha256"][:12])
            for name, data in raw.items():
                self.assertEqual((d / name).read_bytes(), data)
            DQ.analyze_indexed_bucket(d)
            self.assertEqual(len(manifest.load_all(dedupe=False)), 2)
            self.assertFalse((d / "collector.lock").exists())

    def test_backfill_honors_busy_lock_and_no_write(self):
        from collector import Collector, Config, BucketBusy
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = make_bucket(root)
            col = Collector(Config(data_dir=root))
            with col._bucket_lock(d):
                with self.assertRaises(BucketBusy):
                    DQ.analyze_indexed_bucket(d)
            before = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            DQ.analyze_indexed_bucket(d, write=False)
            after = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
