#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dataset_access / lab_cycle_metrics 快照一致性离线测试。

覆盖：
  · T1 旧消费者三条行为红测（现为回归：hash/data 同源、持锁 busy、坏 progress 报错）
  · R8：真实 244 golden/指纹/Run/MCP 输出稳定；快照独立性与 manifest 无关；
    progress 全分支与 steps_rows；锁四种保留/权限失败/不无锁读/Collector 双向互操作/
    替换锁不误删/成功无残留/解析锁外；错误无路径、data 验收字段与模型输出不泄漏；
    模块源码不依赖 collector/console；steps/progress 只读一次；
    真实 244 字面量 golden 不反向生成；临时副本性能 p50/p95/max 仅打印。

夹具只用 tests/fixtures/real_244_steps.csv 与系统临时目录里的合成数据，
不依赖 tests/fixtures/dev_data/，不触碰 runtime 生产桶。
"""
from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from _bootstrap import ROOT, TEST_DIR  # noqa: E402

BAR = "=" * 66
DID = "neware_bts_188:27-188-10-1:900"
DID_244 = "neware_bts_188:27-188-10-2:244"
REAL_244 = TEST_DIR / "fixtures" / "real_244_steps.csv"

# 真实 244 的字面量 golden（来自 2026-12-09 基线 / selftest_ui_ai 固化值；
# 不从 dataset_access 的计算结果反推）。
REAL_244_SHA_PREFIX = "b73521cb64c4"
REAL_244_SHA256 = ("b73521cb64c4e55bf9653c07df63eace035f455710df33b31f186d4587999bf5")
REAL_244_ROW_COUNT = 2305
REAL_244_GOLDEN = {
    "cycle_count": 576,
    "cycle_range": [1, 576],
    "dropped_last_cycle": None,
    "retention_baseline_cycle": 4,
    "capacity_retention_pct": 77.5,
    "first_discharge_cap_mah": 0.00287777,
    "last_discharge_cap_mah": 0.000489437,
    "coulomb_efficiency_first_pct": 734.92,
    "coulomb_efficiency_last_pct": 96.77,
    "dcir_first_mohm": 2400277.43569898,
    "dcir_last_mohm": 1874963.69639467,
}

HEADER = ("startseqid,endseqid,stepindex,stepid,cycleid,steptype,steptime,"
          "endatime,startvolt,endvolt,startcurr,endcurr,cap,eng,dcir,dbc")


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def ok(self, cond, label: str, extra: str = "") -> None:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


def _cycle_steps(cycles: int, *, start: float = 0.0010,
                 step: float = 0.00002) -> bytes:
    """合成先放后充的工步层（与 Na||HC 半电池同向）。"""
    lines = [HEADER]
    for i in range(1, cycles + 1):
        dis = start - step * (i - 1)
        chg = dis * 1.01
        n = i * 2
        lines.append(f"{n},{n},1,1,{i},dc,1000,2026-01-01 00:00:00,"
                     f"1,0,0,0,{dis!r},{dis * 2!r},{1000 + i},[]")
        lines.append(f"{n + 1},{n + 1},2,2,{i},cc,1000,2026-01-01 00:01:00,"
                     f"0,1,0,0,{chg!r},{chg * 2!r},0,[]")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _write_bucket(root: Path, *, steps: bytes | None = None,
                  progress: bytes | None = None,
                  channel: str = "27-188-10-1", testid: str = "900",
                  manifest: bool = True, version: str = "2026-01-01T00:00:00",
                  dir_override: str | None = None) -> Path:
    bucket = root / f"channel={channel}" / f"testid={testid}"
    bucket.mkdir(parents=True, exist_ok=True)
    if steps is not None:
        (bucket / "steps.csv").write_bytes(steps)
    if progress is not None:
        (bucket / "progress.json").write_bytes(progress)
    if manifest:
        rec = {"key": f"{channel}|{testid}", "channel": channel,
               "testid": testid, "devtype": 27, "devid": 188,
               "subdevid": 10, "chlid": 1,
               "collected_at": version,
               "upload_complete": True, "step_count": 16,
               "dir": dir_override or f"channel={channel}/testid={testid}"}
        (root / "manifest.jsonl").write_text(
            json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    return bucket


@contextmanager
def _temp_root(prefix: str):
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _has_abs_path(text, root: Path | None = None) -> bool:
    s = str(text)
    if root is not None:
        variants = {str(root), str(root.resolve())}
        for v in variants:
            if v and v.lower() in s.lower():
                return True
            if v and v.replace("\\", "/").lower() in s.replace("\\", "/").lower():
                return True
    if re.search(r"(?i)\b[a-z]:[\\/]", s):
        return True
    return False


def _load_da():
    """动态/隔离加载新模块；缺模块时返回 None，由调用方判定失败。"""
    try:
        import dataset_access
        return dataset_access
    except Exception:
        return None


def _expect_access_error(da, run, status: str):
    try:
        da.open_snapshot(run)
    except da.DatasetAccessError as exc:
        return exc
    except Exception as exc:  # noqa: BLE001
        return exc
    return None


# ---------------------------------------------------------------------------
# T1 旧消费者行为红测（现为回归）
# ---------------------------------------------------------------------------
def _old_consumer_hash_data_mismatch(c: Checker) -> None:
    import figures
    import mcp_actions as M
    import probe

    with _temp_root("dataset_access_toctou_") as tmp:
        orig_load_steps = figures.load_steps
        steps_a = _cycle_steps(8, start=0.0010, step=0.00002)
        steps_b = _cycle_steps(5, start=0.0020, step=0.00003)
        (tmp / "alt_steps.csv").write_bytes(steps_b)
        bucket = _write_bucket(
            tmp, steps=steps_a,
            progress=json.dumps({"finished": True, "steps_rows": 16}).encode())
        sha_a = hashlib.sha256(steps_a).hexdigest()
        sha_b = hashlib.sha256(steps_b).hexdigest()
        rows_a = orig_load_steps(bucket / "steps.csv")
        rows_b = orig_load_steps(tmp / "alt_steps.csv")
        ser_a = probe.cycle_series(rows_a, finished=True)
        ser_b = probe.cycle_series(rows_b, finished=True)

        def swapped(path):
            return orig_load_steps(tmp / "alt_steps.csv")

        figures.load_steps = swapped
        try:
            res = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        finally:
            figures.load_steps = orig_load_steps

        fp = (res.meta or {}).get("data_fingerprint")
        summary = ((res.data or {}).get("summary") or {})
        total = (res.meta or {}).get("total_cycles")
        fp_is_a, fp_is_b = fp == sha_a, fp == sha_b
        data_is_a = (total == ser_a.get("total")
                     and summary.get("cycle_count") == ser_a.get("total"))
        data_is_b = (total == ser_b.get("total")
                     and summary.get("cycle_count") == ser_b.get("total"))
        consistent = (fp_is_a and data_is_a) or (fp_is_b and data_is_b)
        c.ok(
            not res.is_error and consistent,
            "★ T1-1 data_fingerprint 必须与输出数据来自同一份 steps 字节",
            f"fp={str(fp)[:12]} A={sha_a[:12]} B={sha_b[:12]}; "
            f"total={total} A={ser_a.get('total')} B={ser_b.get('total')}; "
            f"fp_is_A={fp_is_a} data_is_B={data_is_b}",
        )


def _old_consumer_ignores_lock(c: Checker) -> None:
    import mcp_actions as M

    with _temp_root("dataset_access_t1_lock_") as tmp:
        bucket = _write_bucket(
            tmp, steps=_cycle_steps(8),
            progress=json.dumps({"finished": True}).encode())
        lock_bytes = str(os.getpid()).encode("ascii")
        (bucket / "collector.lock").write_bytes(lock_bytes)
        res = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        status = (res.meta or {}).get("status")
        lock_after = (bucket / "collector.lock").read_bytes()
        c.ok(
            res.is_error and status == "snapshot_busy" and lock_after == lock_bytes,
            "★ T1-2 已有 writer 锁 → snapshot_busy，且锁原样保留",
            f"is_error={res.is_error} status={status!r} "
            f"lock_same={lock_after == lock_bytes}",
        )


def _old_consumer_silently_accepts_bad_progress(c: Checker) -> None:
    import mcp_actions as M

    with _temp_root("dataset_access_t1_progress_") as tmp:
        _write_bucket(tmp, steps=_cycle_steps(8), progress=b"{bad json")
        res = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        status = (res.meta or {}).get("status")
        c.ok(
            res.is_error and status == "data_corrupt",
            "★ T1-3 坏 progress.json → data_corrupt，不得静默成功",
            f"is_error={res.is_error} status={status!r} "
            f"finished={(res.meta or {}).get('finished')!r}",
        )


# ---------------------------------------------------------------------------
# R8-1 真实 244 golden / 指纹 / Run / MCP 输出稳定
# ---------------------------------------------------------------------------
def _write_real244_root(tmp: Path) -> tuple[Path, bytes, bytes]:
    raw = REAL_244.read_bytes()
    progress = json.dumps(
        {"finished": True, "steps_rows": REAL_244_ROW_COUNT,
         "detail_count": 0, "rows_collected": REAL_244_ROW_COUNT,
         "step_count": 192}).encode("utf-8")
    bucket = _write_bucket(
        tmp, steps=raw, progress=progress,
        channel="27-188-10-2", testid="244",
        version="2026-12-09T00:00:00")
    return bucket, raw, progress


def test_real_244_golden(c: Checker) -> None:
    da = _load_da()
    c.ok(da is not None, "★ 新模块 app/dataset_access.py 可动态加载", "")
    if da is None:
        return
    import figures
    import mcp_actions as M

    raw = REAL_244.read_bytes()
    fixture_sha = hashlib.sha256(raw).hexdigest()
    c.ok(fixture_sha.startswith(REAL_244_SHA_PREFIX)
         and fixture_sha == REAL_244_SHA256,
         "★★ real-244 夹具 sha256 字面量锚点（b73521cb64c4…）不被动过",
         fixture_sha)
    ref_rows = figures.load_steps(REAL_244)
    parsed = da._parse_steps_bytes(raw)
    c.ok(parsed == ref_rows and len(parsed) == REAL_244_ROW_COUNT,
         "★★ dataset_access 解析结果与 figures.load_steps 对真实 244 完全一致",
         f"len={len(parsed)}/{len(ref_rows)} equal={parsed == ref_rows}")

    with _temp_root("dataset_access_real244_") as tmp:
        bucket, _, progress = _write_real244_root(tmp)
        run = da.resolve_run(tmp, DID_244)
        c.ok(run is not None, "★ resolve_run 真实 244 → Run", "")
        if run is None:
            return
        pub = run.public_dict()
        expected_pub = {
            "run_id": DID_244, "dataset_id": DID_244,
            "instrument": "neware_bts_188", "channel": "27-188-10-2",
            "short_channel": "10-2", "testid": "244",
            "dataset_version": "2026-12-09T00:00:00",
        }
        c.ok(pub == expected_pub and run.run_id == run.dataset_id,
             "★★ Run 公开字段完整且 dataset_id==run_id", str(pub))
        c.ok(not _has_abs_path(repr(run), tmp)
             and not _has_abs_path(json.dumps(pub, ensure_ascii=False), tmp)
             and "_bucket_dir" not in repr(run)
             and "bucket_dir" not in {f.name for f in dataclasses.fields(run)},
             "★★ Run 公开字段/repr 不含桶路径（桶路径仅私有字段）", repr(run))
        c.ok(not hasattr(run, "bucket_dir"),
             "★ Run 不公开 bucket_dir 属性", "")
        lock_path = bucket / "collector.lock"
        snap = da.open_snapshot(run)
        c.ok(snap.steps_bytes == raw and snap.steps_sha256 == REAL_244_SHA256,
             "★★ 快照 steps_sha256 = 原始 bytes sha256（b73521cb64c4…）",
             snap.steps_sha256)
        c.ok(snap.steps == ref_rows and snap.row_count == REAL_244_ROW_COUNT,
             "★★ 快照 steps/row_count 与真实 244 夹具一致",
             f"rows={snap.row_count}")
        c.ok(snap.progress_bytes == progress
             and snap.progress_sha256 == hashlib.sha256(progress).hexdigest()
             and snap.finished is True,
             "★ 快照 progress_bytes/sha256/finished 与捕获字节一致",
             f"finished={snap.finished!r}")
        c.ok(not lock_path.exists(),
             "★★ open_snapshot 成功后 collector.lock 无残留", "")
        c.ok(snap.snapshot_id.startswith(da.SNAPSHOT_ID_VERSION + ":")
             and snap.steps_sha256 in snap.snapshot_id
             and snap.progress_sha256 in snap.snapshot_id
             and "progress=missing" not in snap.snapshot_id,
             "★ snapshot_id 固定版本前缀 + steps/progress 字节 sha256 派生",
             snap.snapshot_id)
        fields = {f.name for f in dataclasses.fields(da.DatasetSnapshot)}
        c.ok(fields == {
            "run", "steps_bytes", "steps_sha256", "steps", "row_count",
            "progress_bytes", "progress_sha256", "finished", "snapshot_id",
            "lock_window_s"},
            "★★ DatasetSnapshot 字段集合与 Spec 一致", str(sorted(fields)))

        metrics = da.snapshot_metrics(snap)
        soh = metrics["soh"]
        series = metrics["series"]
        bad = [(k, soh.get(k), v) for k, v in REAL_244_GOLDEN.items()
               if soh.get(k) != v]
        c.ok(soh.get("available") is True and not bad,
             "★★ 真实 244 字面量 golden：576 圈 / 77.5 / 第 4 基准 / 首末 CE·DCIR",
             str(bad))
        c.ok(series.get("available") is True and series.get("total") == 576
             and series.get("baseline_cycle") == 4
             and series["cycles"][0]["ce_pct"] == 734.92
             and series["cycles"][-1]["ce_pct"] == 96.77
             and series["cycles"][0]["dcir_mohm"] == 2400277.43569898
             and series["cycles"][-1]["dcir_mohm"] == 1874963.69639467
             and series["cycles"][3]["retention_pct"] == 100.0,
             "★★ cycle_series golden 与字面量一致（576/基准第4/首末）",
             str({k: series.get(k) for k in ("total", "baseline_cycle")}))
        c.ok(metrics["finished"] is True
             and metrics["fingerprint"] == snap.steps_sha256
             and metrics["snapshot_id"] == snap.snapshot_id,
             "★ snapshot_metrics fingerprint/snapshot_id/finished 口径一致",
             str({k: metrics.get(k) for k in ("finished", "snapshot_id")}))

        # MCP 输出稳定：正文/meta/schema 不因快照层改变；仅 data 追加 run/snapshot
        r1 = M.tool_cycle_metrics(tmp, {"dataset_id": DID_244})
        r2 = M.tool_cycle_metrics(tmp, {"dataset_id": DID_244})
        r_ch = M.tool_cycle_metrics(tmp, {"channel": "10-2", "testid": "244"})
        c.ok(not r1.is_error and r1.text == r2.text == r_ch.text
             and r1.meta == r2.meta == r_ch.meta,
             "★★ 同一真实 244：两次调用/两条 locator 的正文与 meta 完全一致",
             f"len={len(r1.text.encode('utf-8'))} err={r1.is_error}")
        c.ok(r1.text.splitlines()[0] ==
             "dataset_id=neware_bts_188:27-188-10-2:244 ｜ "
             "数据集版本（临时：采集时间）=2026-12-09T00:00:00 ｜ "
             "共 576 圈（基准第4圈）"
             and r1.text.splitlines()[-1] ==
             "第576圈：放电 0.000489437 mAh，保持率 77.498%，CE 96.77%，"
             "DCIR 1874964 mΩ"
             and (r1.data or {}).get("summary", {}).get(
                 "capacity_retention_pct") == 77.5,
             "★★ 真实 244 正文首行/末圈/摘要 77.5 与旧格式逐字一致",
             r1.text.splitlines()[-1])
        meta_keys = set((r1.meta or {}).keys())
        expected_meta_keys = {
            "status", "dataset_ids", "total_cycles", "filtered_cycles",
            "shown", "sampled", "stride", "data_fingerprint", "finished",
            "warnings", "dataset_version",
        }
        c.ok(meta_keys == expected_meta_keys
             and r1.meta.get("data_fingerprint") == snap.steps_sha256
             and r1.meta.get("total_cycles") == 576
             and r1.meta.get("finished") is True
             and "snapshot_id" not in meta_keys,
             "★★ meta 字段集合/指纹/圈数/finished 与旧语义完全一致（无新字段）",
             str(sorted(meta_keys)))
        data = r1.data or {}
        c.ok(set(data.get("run", {}).keys()) == set(expected_pub)
             and data.get("run") == expected_pub
             and set(data.get("snapshot", {}).keys()) == {
                 "snapshot_id", "steps_sha256", "progress_sha256",
                 "finished", "row_count"}
             and data["snapshot"]["snapshot_id"] == snap.snapshot_id
             and data["snapshot"]["steps_sha256"] == snap.steps_sha256
             and data["snapshot"]["progress_sha256"] == snap.progress_sha256
             and data["snapshot"]["finished"] is True
             and data["snapshot"]["row_count"] == REAL_244_ROW_COUNT,
             "★★ 仅进程内 ToolResult.data 追加 run 公开字段与 snapshot 摘要",
             str(sorted(data.keys())))
        c.ok(set(data.keys()) == {
            "summary", "cycles", "total", "dropped_last_cycle",
            "baseline_cycle", "run", "snapshot"},
            "★ data 保留旧字段并仅追加 run/snapshot", str(sorted(data.keys())))
        data_json = json.dumps(data, ensure_ascii=False)
        c.ok(all(k not in data_json for k in
                 ("_bucket_dir", "bucket_dir", "steps_bytes", "progress_bytes",
                  '"steps"', str(tmp), str(bucket)))
             and "snapshot_id" in (data.get("snapshot") or {}),
             "★★ data 不泄漏桶路径/原始 bytes/steps 行",
             data_json[:120])

        rpc = M.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "lab_cycle_metrics",
                                   "arguments": {"dataset_id": DID_244}}}, tmp)
        result = rpc["result"]
        visible = json.dumps(
            {"content": result.get("content"),
             "structuredContent": result.get("structuredContent")},
            ensure_ascii=False)
        sc = result.get("structuredContent") or {}
        c.ok(result.get("isError") is False and set(sc.keys()) == {"meta"}
             and "data" not in sc
             and snap.snapshot_id not in visible
             and snap.progress_sha256 not in visible
             and "snapshot_id" not in visible
             and "progress_sha256" not in visible
             and not _has_abs_path(visible, tmp),
             "★★ 模型可见 content/structuredContent 不含 snapshot_id/路径/进度摘要",
             f"sc_keys={list(sc)} contains_sid={snap.snapshot_id in visible}")


# ---------------------------------------------------------------------------
# R8-2 快照独立性与 manifest/finished 变化
# ---------------------------------------------------------------------------
def test_snapshot_independence(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ 快照独立性：dataset_access 不存在", "")
        return
    with _temp_root("dataset_access_indep_") as tmp:
        steps = _cycle_steps(6)
        prog_a = json.dumps({"finished": True, "steps_rows": 12}).encode()
        bucket = _write_bucket(tmp, steps=steps, progress=prog_a,
                               version="2026-01-01T00:00:00")
        run1 = da.resolve_run(tmp, DID)
        snap_a = da.open_snapshot(run1)
        metrics_a = da.snapshot_metrics(snap_a)

        # 同 bytes 再开一次：snapshot_id 稳定（lock_window_s 不参与）
        snap_a2 = da.open_snapshot(da.resolve_run(tmp, DID))
        c.ok(snap_a.snapshot_id == snap_a2.snapshot_id
             and snap_a.steps_sha256 == snap_a2.steps_sha256,
             "★★ 同一份 bytes 两次 open_snapshot：snapshot_id 稳定",
             snap_a.snapshot_id)

        # steps 不变，progress/finished 变化：fingerprint 相同，snapshot_id 变化
        prog_b = json.dumps({"finished": False, "steps_rows": 12}).encode()
        (bucket / "progress.json").write_bytes(prog_b)
        snap_b = da.open_snapshot(da.resolve_run(tmp, DID))
        metrics_b = da.snapshot_metrics(snap_b)
        c.ok(snap_b.steps_sha256 == snap_a.steps_sha256
             and metrics_b["fingerprint"] == metrics_a["fingerprint"]
             and snap_b.finished is False and snap_a.finished is True
             and snap_b.progress_sha256 != snap_a.progress_sha256
             and snap_b.snapshot_id != snap_a.snapshot_id,
             "★★ steps 不变而 progress/finished 变：fingerprint 不变、snapshot_id 变",
             f"{snap_a.snapshot_id[-20:]} -> {snap_b.snapshot_id[-20:]}")
        c.ok(metrics_b["soh"].get("dropped_last_cycle") == 6
             and metrics_b["soh"].get("cycle_count") == 5
             and metrics_a["soh"].get("cycle_count") == 6,
             "★ finished 变化同步影响 probe 指标（末圈剔除），口径未重算",
             str({k: metrics_b["soh"].get(k) for k in
                  ("cycle_count", "dropped_last_cycle")}))

        # progress bytes 变化但 finished 不变：snapshot_id 仍随 progress 变
        prog_c = json.dumps({"finished": False, "steps_rows": 12,
                             "note": "changed"}).encode()
        (bucket / "progress.json").write_bytes(prog_c)
        snap_c = da.open_snapshot(da.resolve_run(tmp, DID))
        c.ok(snap_c.finished is False
             and snap_c.snapshot_id != snap_b.snapshot_id
             and snap_c.steps_sha256 == snap_b.steps_sha256,
             "★ progress bytes 变（finished 同）：snapshot_id 变、steps 指纹不变",
             "")

        # manifest 变化不影响已捕获 snapshot_id；也不影响已捕获快照的指标
        (bucket / "progress.json").write_bytes(prog_a)
        run_old_manifest = da.resolve_run(tmp, DID)
        snap_before_manifest = da.open_snapshot(run_old_manifest)
        c.ok(run_old_manifest.dataset_version == "2026-01-01T00:00:00",
             "★ manifest 版本初值读取正确", run_old_manifest.dataset_version)
        _write_bucket(tmp, steps=steps, progress=prog_a,
                      version="2099-12-31T23:59:59")
        run_new_manifest = da.resolve_run(tmp, DID)
        snap_after_manifest = da.open_snapshot(run_new_manifest)
        c.ok(run_new_manifest.dataset_version == "2099-12-31T23:59:59"
             and snap_before_manifest.snapshot_id == snap_after_manifest.snapshot_id
             and da.snapshot_metrics(snap_before_manifest)["snapshot_id"]
             == snap_before_manifest.snapshot_id,
             "★★ manifest 变化不改变已捕获 snapshot_id（也不重写旧快照）",
             f"{snap_before_manifest.snapshot_id[-16:]}")

        # 已捕获快照独立于桶后续变化/删除
        original_id = snap_before_manifest.snapshot_id
        original_soh = da.snapshot_metrics(snap_before_manifest)["soh"]
        (bucket / "steps.csv").write_bytes(_cycle_steps(2))
        (bucket / "progress.json").unlink()
        after = da.snapshot_metrics(snap_before_manifest)
        c.ok(after["snapshot_id"] == original_id
             and after["soh"] == original_soh
             and snap_before_manifest.steps == da._parse_steps_bytes(steps),
             "★★ 已捕获快照不随桶后续改写/删除而变（bytes 独立）", "")


# ---------------------------------------------------------------------------
# R8-3 progress 全分支 + steps_rows；steps 内容校验
# ---------------------------------------------------------------------------
def test_progress_branches(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ progress 分支：dataset_access 不存在", "")
        return
    with _temp_root("dataset_access_progress_") as tmp:
        steps = _cycle_steps(4)  # 8 数据行
        bucket = _write_bucket(tmp, steps=steps, progress=b"{}")
        run = da.resolve_run(tmp, DID)
        ppath = bucket / "progress.json"

        # 1) 缺失
        ppath.unlink()
        snap_missing = da.open_snapshot(run)
        c.ok(snap_missing.progress_bytes is None
             and snap_missing.progress_sha256 is None
             and snap_missing.finished is None
             and "progress=missing" in snap_missing.snapshot_id,
             "★★ progress 缺失 → bytes/sha None、finished None、id 显式 missing",
             snap_missing.snapshot_id)

        # 2) 缺 finished
        ppath.write_bytes(json.dumps({"steps_rows": 8}).encode())
        s2 = da.open_snapshot(run)
        c.ok(s2.finished is None and s2.progress_sha256 is not None
             and "progress=missing" not in s2.snapshot_id
             and s2.snapshot_id != snap_missing.snapshot_id,
             "★ progress 缺 finished → None（但字节指纹/id 仍区分于缺失）",
             s2.snapshot_id)

        # 3) finished null -> None
        ppath.write_bytes(json.dumps({"finished": None, "steps_rows": 8}).encode())
        s3 = da.open_snapshot(run)
        c.ok(s3.finished is None and s3.progress_bytes is not None,
             "★ progress finished=null → None", f"finished={s3.finished!r}")

        # 4/5) finished true / false
        ppath.write_bytes(json.dumps({"finished": True, "steps_rows": 8}).encode())
        s_true = da.open_snapshot(run)
        ppath.write_bytes(json.dumps({"finished": False, "steps_rows": 8}).encode())
        s_false = da.open_snapshot(run)
        c.ok(s_true.finished is True and s_false.finished is False
             and s_true.snapshot_id != s_false.snapshot_id,
             "★ progress finished=true/false 正确解析且 id 不同", "")

        # 6) 不校验 detail_count / rows_collected / step_count
        ppath.write_bytes(json.dumps({
            "finished": True, "steps_rows": 8,
            "detail_count": "garbage", "rows_collected": -99,
            "step_count": None}).encode())
        s_ignore = da.open_snapshot(run)
        c.ok(s_ignore.finished is True and s_ignore.row_count == 8,
             "★★ 不校验 detail_count/rows_collected/step_count", "")

        # 7) steps_rows 可缺失；存在时必须是非 bool int 且等于实际行数
        ppath.write_bytes(json.dumps({"finished": True}).encode())
        c.ok(da.open_snapshot(run).finished is True,
             "★ steps_rows 可缺失 → 通过", "")
        bad_rows = [True, False, "8", 8.0, None, [8], {"n": 8}, 0, 7, 9, -8]
        for value in bad_rows:
            ppath.write_bytes(json.dumps(
                {"finished": True, "steps_rows": value}).encode())
            exc = _expect_access_error(da, run, "data_corrupt")
            c.ok(isinstance(exc, da.DatasetAccessError)
                 and exc.status == "data_corrupt",
                 f"★★ steps_rows 非法/不等（{value!r}）→ data_corrupt",
                 f"{type(exc).__name__} {getattr(exc, 'status', '')}")

        # 8) 坏 progress 内容全部 data_corrupt
        bad_progress = [
            ("bad_utf8", b"\xff\xfe{},", "UnicodeDecodeError"),
            ("bad_json", b"{not-json", None),
            ("top_null", b"null", None),
            ("top_list", b"[]", None),
            ("top_str", b"\"x\"", None),
            ("top_int", b"1", None),
            ("finished_str", json.dumps({"finished": "yes"}).encode(), None),
            ("finished_int1", json.dumps({"finished": 1}).encode(), None),
            ("finished_int0", json.dumps({"finished": 0}).encode(), None),
            ("finished_list", json.dumps({"finished": []}).encode(), None),
            ("finished_obj", json.dumps({"finished": {}}).encode(), None),
            ("nul", b'{"finished": true\x00}', None),
        ]
        for name, payload, msg in bad_progress:
            ppath.write_bytes(payload)
            exc = _expect_access_error(da, run, "data_corrupt")
            ok = (isinstance(exc, da.DatasetAccessError)
                  and exc.status == "data_corrupt"
                  and not _has_abs_path(str(exc), tmp)
                  and (msg is None or exc.message == msg))
            c.ok(ok, f"★★ 坏 progress（{name}）→ data_corrupt 且消息无路径",
                 f"{type(exc).__name__} {getattr(exc, 'status', '')} "
                 f"{getattr(exc, 'message', '')}")

        # 9) progress 存在但不可读 → data_unavailable（锁释放、无残留）
        ppath.write_bytes(json.dumps({"finished": True, "steps_rows": 8}).encode())
        orig_read_bytes = Path.read_bytes

        def deny_progress(self):
            if self == ppath:
                raise PermissionError("denied progress")
            return orig_read_bytes(self)

        Path.read_bytes = deny_progress
        try:
            exc = _expect_access_error(da, run, "data_unavailable")
        finally:
            Path.read_bytes = orig_read_bytes
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and not _has_abs_path(str(exc), tmp)
             and not (bucket / "collector.lock").exists(),
             "★★ progress 存在但不可读 → data_unavailable，锁无残留",
             f"{type(exc).__name__} {getattr(exc, 'status', '')}")


def test_steps_validation(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ steps 校验：dataset_access 不存在", "")
        return
    import figures

    with _temp_root("dataset_access_steps_") as tmp:
        bucket = _write_bucket(
            tmp, progress=json.dumps({"finished": True}).encode())
        run = da.resolve_run(tmp, DID)
        spath = bucket / "steps.csv"

        # 缺失/空/仅表头 → no_steps
        for name, payload in [
            ("missing", None),
            ("empty", b""),
            ("header_only", (HEADER + "\n").encode()),
            ("blank_only", b"\n\n"),
        ]:
            if payload is None:
                spath.unlink(missing_ok=True)
            else:
                spath.write_bytes(payload)
            exc = _expect_access_error(da, run, "no_steps")
            c.ok(isinstance(exc, da.DatasetAccessError)
                 and exc.status == "no_steps"
                 and not _has_abs_path(str(exc), tmp),
                 f"★★ steps {name} → no_steps（无路径）",
                 f"{type(exc).__name__} {getattr(exc, 'status', '')}")

        # 坏内容 → data_corrupt
        valid_row = ("1,1,1,1,1,dc,1000,2026-01-01 00:00:00,"
                     "1,0,0,0,0.001,0.002,1000,[]")
        bad_steps = [
            ("bad_utf8", b"\xff\xfe,\n", "UnicodeDecodeError"),
            ("nul", (HEADER + "\n" + valid_row + "\x00\n").encode(), "NUL"),
            ("bad_quote", (HEADER + '\n"unterminated\n').encode(), "Error"),
            ("short_row", (HEADER + "\n1,2,3\n").encode(), "short_row"),
            ("extra_fields", (HEADER + "\n" + valid_row + ",extra\n").encode(),
             "extra_fields"),
        ]
        for name, payload, msg in bad_steps:
            spath.write_bytes(payload)
            exc = _expect_access_error(da, run, "data_corrupt")
            c.ok(isinstance(exc, da.DatasetAccessError)
                 and exc.status == "data_corrupt"
                 and exc.message == msg
                 and not _has_abs_path(str(exc), tmp),
                 f"★★ steps {name} → data_corrupt（{msg}）",
                 f"{type(exc).__name__} {getattr(exc, 'status', '')} "
                 f"{getattr(exc, 'message', '')}")

        # 合法新列保留、不误判为多余字段
        new_header = HEADER + ",newmetric"
        new_row = valid_row + ",hello"
        new_bytes = (new_header + "\n" + new_row + "\n").encode()
        spath.write_bytes(new_bytes)
        (bucket / "progress.json").write_bytes(
            json.dumps({"finished": True, "steps_rows": 1}).encode())
        snap_new = da.open_snapshot(run)
        ref_new = figures.load_steps(spath)
        c.ok(len(snap_new.steps) == 1
             and snap_new.steps == ref_new
             and snap_new.steps[0].get("newmetric") == "hello",
             "★★ 表头合法新列保留，不误判为「超出表头的多余字段」",
             str(snap_new.steps[:1]))
        c.ok(snap_new.row_count == 1
             and snap_new.snapshot_id == da._snapshot_id_for(
                 hashlib.sha256(new_bytes).hexdigest(),
                 hashlib.sha256((bucket / "progress.json").read_bytes()).hexdigest()),
             "★ 新列 CSV 的 row_count/snapshot_id 正常", "")

        # BOM / CRLF 与 figures.load_steps 等价
        crlf = (HEADER + "\r\n" + valid_row + "\r\n").encode("utf-8-sig")
        spath.write_bytes(crlf)
        ref_crlf = figures.load_steps(spath)
        c.ok(da._parse_steps_bytes(crlf) == ref_crlf,
             "★★ UTF-8 BOM + CRLF 解析与 figures.load_steps 完全一致",
             str(da._parse_steps_bytes(crlf)[:1]))

        # steps 存在不可读 → data_unavailable
        spath.write_bytes(_cycle_steps(2))
        orig_read_bytes = Path.read_bytes

        def deny_steps(self):
            if self == spath:
                raise PermissionError("denied steps")
            return orig_read_bytes(self)

        Path.read_bytes = deny_steps
        try:
            exc = _expect_access_error(da, run, "data_unavailable")
        finally:
            Path.read_bytes = orig_read_bytes
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and not _has_abs_path(str(exc), tmp)
             and not (bucket / "collector.lock").exists(),
             "★★ steps 存在但不可读 → data_unavailable，锁无残留",
             f"{type(exc).__name__} {getattr(exc, 'status', '')}")


# ---------------------------------------------------------------------------
# R8-4 锁协议、Collector 互操作、解析锁外
# ---------------------------------------------------------------------------
def test_lock_protocol(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ 锁协议：dataset_access 不存在", "")
        return
    import collector

    with _temp_root("dataset_access_locks_") as tmp:
        bucket = _write_bucket(
            tmp, steps=_cycle_steps(4),
            progress=json.dumps({"finished": True, "steps_rows": 8}).encode())
        run = da.resolve_run(tmp, DID)
        lock = bucket / "collector.lock"

        # 四种已有锁：空 / 坏 / 活 pid / 死 pid 都立即 snapshot_busy 且原样保留
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait(timeout=30)
        dead_pid = proc.pid
        cases = [
            ("empty", b""),
            ("bad", b"not-a-pid"),
            ("live_pid", str(os.getpid()).encode("ascii")),
            ("dead_pid", str(dead_pid).encode("ascii")),
        ]
        for name, content in cases:
            lock.write_bytes(content)
            old = time.time() - 3600
            try:
                os.utime(lock, (old, old))
            except OSError:
                pass
            before_stat = lock.stat()
            exc = _expect_access_error(da, run, "snapshot_busy")
            after_stat = lock.stat()
            c.ok(isinstance(exc, da.DatasetAccessError)
                 and exc.status == "snapshot_busy"
                 and lock.read_bytes() == content
                 and after_stat.st_mtime_ns == before_stat.st_mtime_ns
                 and not _has_abs_path(str(exc), tmp),
                 f"★★ 已有锁（{name}）→ 立即 snapshot_busy，原样保留不清理",
                 f"{type(exc).__name__} {getattr(exc, 'status', '')} "
                 f"content={lock.read_bytes()!r}")
            lock.unlink()

        # 锁创建失败（权限/OS）→ data_unavailable，且绝不无锁读
        reads = []
        orig_read_bytes = Path.read_bytes
        orig_os_open = os.open

        def count_read(self):
            if self in (bucket / "steps.csv", bucket / "progress.json"):
                reads.append(self.name)
            return orig_read_bytes(self)

        def deny_lock_open(path, flags, *args, **kwargs):
            if Path(path).name == "collector.lock":
                raise PermissionError("denied lock create")
            return orig_os_open(path, flags, *args, **kwargs)

        Path.read_bytes = count_read
        os.open = deny_lock_open
        try:
            exc = _expect_access_error(da, run, "data_unavailable")
        finally:
            os.open = orig_os_open
            Path.read_bytes = orig_read_bytes
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and not _has_abs_path(str(exc), tmp)
             and reads == [] and not lock.exists(),
             "★★ 锁不可创建 → data_unavailable，且 steps/progress 零读取（绝不无锁读）",
             f"{type(exc).__name__} {getattr(exc, 'status', '')} reads={reads}")

        # 桶目录缺失 / OS 失败 → data_unavailable（不 mkdir、不读）
        bucket2 = _write_bucket(
            tmp / "sub", steps=_cycle_steps(2),
            progress=json.dumps({"finished": True, "steps_rows": 4}).encode(),
            channel="27-188-10-1", testid="901")
        tmp_sub_manifest = tmp / "sub" / "manifest.jsonl"
        tmp_sub_manifest.write_text(tmp_sub_manifest.read_text(encoding="utf-8"),
                                    encoding="utf-8")
        run2 = da.resolve_run(tmp / "sub", DID[:-3] + "901")
        shutil.rmtree(bucket2)
        exc = _expect_access_error(da, run2, "data_unavailable")
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and not bucket2.exists(),
             "★★ 桶目录不存在/锁 OS 失败 → data_unavailable，且不自行 mkdir",
             f"{type(exc).__name__} {getattr(exc, 'status', '')}")

        # 成功无残留 + 锁内只写自身 ASCII pid
        lock_seen = {}

        def observe_read(path):
            if path.name == "steps.csv" and not lock_seen:
                lock_seen["exists"] = lock.exists()
                lock_seen["pid"] = lock.read_bytes() if lock.exists() else None
            return orig_read_bytes(path)

        orig_read_once = da._read_raw_once
        da._read_raw_once = observe_read
        try:
            da.open_snapshot(run)
        finally:
            da._read_raw_once = orig_read_once
        c.ok(lock_seen.get("exists") is True
             and lock_seen.get("pid") == str(os.getpid()).encode("ascii")
             and not lock.exists(),
             "★★ 锁内为自身 ASCII pid；成功后锁清理无残留",
             str(lock_seen))

        # 替换锁不被误删
        replacement = b"other-writer-replacement"
        replaced = {"done": False}

        def replace_lock_read(path):
            data = orig_read_bytes(path)
            if path.name == "steps.csv" and not replaced["done"]:
                lock.write_bytes(replacement)
                replaced["done"] = True
            return data

        da._read_raw_once = replace_lock_read
        try:
            snap_replaced = da.open_snapshot(run)
        finally:
            da._read_raw_once = orig_read_once
        c.ok(replaced["done"] is True and lock.exists()
             and lock.read_bytes() == replacement
             and snap_replaced.row_count == 8,
             "★★ 释放前发现锁被替换 → 不误删他人锁（内容原样保留）",
             f"lock_exists={lock.exists()} content={lock.read_bytes() if lock.exists() else None!r}")
        lock.unlink(missing_ok=True)

        # Collector 持锁 → 读取方 snapshot_busy；读取方持锁 → Collector BucketBusy
        coll = object.__new__(collector.Collector)
        with collector.Collector._bucket_lock(coll, bucket):
            held = lock.read_bytes()
            exc = _expect_access_error(da, run, "snapshot_busy")
            c.ok(isinstance(exc, da.DatasetAccessError)
                 and exc.status == "snapshot_busy"
                 and lock.exists() and lock.read_bytes() == held,
                 "★★ Collector 持锁期间读取方 snapshot_busy，且不破坏 Collector 锁",
                 f"{getattr(exc, 'status', '')}")
        c.ok(not lock.exists(), "★ Collector 释放后锁无残留", "")

        busy_inside = {}

        def check_collector_inside_lock(path):
            data = orig_read_bytes(path)
            if path.name == "steps.csv" and not busy_inside:
                try:
                    with collector.Collector._bucket_lock(coll, bucket):
                        busy_inside["busy"] = False
                except collector.BucketBusy:
                    busy_inside["busy"] = True
            return data

        da._read_raw_once = check_collector_inside_lock
        try:
            da.open_snapshot(run)
        finally:
            da._read_raw_once = orig_read_once
        c.ok(busy_inside.get("busy") is True and not lock.exists(),
             "★★ 读取方持锁期间 Collector 见 BucketBusy（双向互操作）",
             str(busy_inside))

        # 解析/哈希在锁外
        parse_observations = {}
        orig_parse_steps = da._parse_steps_bytes
        orig_parse_progress = da._parse_progress_bytes
        orig_sha = da._sha256_hex

        def observe_sha(raw):
            parse_observations.setdefault("sha", []).append(lock.exists())
            return orig_sha(raw)

        def observe_steps(raw):
            parse_observations["parse_steps"] = lock.exists()
            return orig_parse_steps(raw)

        def observe_progress(raw, row_count):
            parse_observations["parse_progress"] = lock.exists()
            return orig_parse_progress(raw, row_count)

        da._sha256_hex = observe_sha
        da._parse_steps_bytes = observe_steps
        da._parse_progress_bytes = observe_progress
        try:
            snap_outside = da.open_snapshot(run)
        finally:
            da._sha256_hex = orig_sha
            da._parse_steps_bytes = orig_parse_steps
            da._parse_progress_bytes = orig_parse_progress
        c.ok(snap_outside.row_count == 8
             and parse_observations.get("parse_steps") is False
             and parse_observations.get("parse_progress") is False
             and parse_observations.get("sha")
             and all(v is False for v in parse_observations["sha"]),
             "★★ 哈希/CSV/JSON 解析全部在锁外（解析时 collector.lock 不存在）",
             str(parse_observations))


# ---------------------------------------------------------------------------
# R3 异常路径：锁写入短写/失败必须释放自己创建的锁（且不删被替换的锁）
# ---------------------------------------------------------------------------
def test_lock_write_failure_cleanup(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ 写锁失败清理：dataset_access 不存在", "")
        return
    with _temp_root("dataset_access_lock_write_fail_") as tmp:
        bucket = _write_bucket(
            tmp, steps=_cycle_steps(4),
            progress=json.dumps({"finished": True, "steps_rows": 8}).encode())
        run = da.resolve_run(tmp, DID)
        lock = bucket / "collector.lock"
        orig_write = os.write
        orig_close = os.close

        # 1) 短写（只写了自身 pid 的前 2 字节就返回）：锁内容已非完整 own，
        #    但仍是本次创建的文件 → 必须删除，不得残留。
        def short_write(fd, data):
            orig_write(fd, bytes(data)[:2])
            return 2

        os.write = short_write
        try:
            exc = _expect_access_error(da, run, "data_unavailable")
        finally:
            os.write = orig_write
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and not lock.exists(),
             "★★ 锁写入短写 → data_unavailable 且清理自己刚创建的锁（无残留）",
             f"lock_exists={lock.exists()} "
             f"content={lock.read_bytes() if lock.exists() else None!r}")
        lock.unlink(missing_ok=True)      # 隔离下一子用例

        # 2) 写失败（os.write 抛 OSError）：空锁也属于本次创建 → 必须删除。
        def fail_write(fd, data):
            raise OSError("injected write failure")

        os.write = fail_write
        try:
            exc = _expect_access_error(da, run, "data_unavailable")
        finally:
            os.write = orig_write
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and not lock.exists(),
             "★★ 锁写入抛 OSError → data_unavailable 且清理空锁（无残留）",
             f"lock_exists={lock.exists()} "
             f"content={lock.read_bytes() if lock.exists() else None!r}")
        lock.unlink(missing_ok=True)      # 隔离下一子用例

        # 3) 写失败后、清理前锁已被其他写者替换：不得删除被替换的锁。
        replacement = b"other-writer-after-failure"

        def replace_on_close(fd):
            orig_close(fd)
            try:
                lock.unlink()
            except FileNotFoundError:
                pass
            lock.write_bytes(replacement)

        os.write = fail_write
        os.close = replace_on_close
        try:
            exc = _expect_access_error(da, run, "data_unavailable")
        finally:
            os.close = orig_close
            os.write = orig_write
        c.ok(isinstance(exc, da.DatasetAccessError)
             and exc.status == "data_unavailable"
             and lock.exists() and lock.read_bytes() == replacement,
             "★★ 写失败清理时若锁已被替换 → 只保留他人锁，不误删",
             f"lock_exists={lock.exists()} "
             f"content={lock.read_bytes() if lock.exists() else None!r}")
        lock.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# R8-6/7 源码导入约束 & steps/progress 只读一次
# ---------------------------------------------------------------------------
def test_source_and_read_once(c: Checker) -> None:
    src_path = ROOT / "app" / "dataset_access.py"
    src = src_path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
    c.ok("collector" not in imported and "console" not in imported,
         "★★ dataset_access 源码不 import collector / console",
         f"imports={sorted(imported)}")
    c.ok(re.search(r"^\s*(?:import|from)\s+(?:collector|console)\b",
                   src, re.MULTILINE) is None,
         "★★ 源码文本无 collector/console 导入语句", "")

    da = _load_da()
    if da is None:
        c.ok(False, "★ 只读一次：dataset_access 不存在", "")
        return
    with _temp_root("dataset_access_readonce_") as tmp:
        bucket = _write_bucket(
            tmp, steps=_cycle_steps(4),
            progress=json.dumps({"finished": True, "steps_rows": 8}).encode())
        run = da.resolve_run(tmp, DID)
        counts: dict[str, int] = {"steps.csv": 0, "progress.json": 0}
        orig_read_bytes = Path.read_bytes

        def count_target(self):
            if self.parent == bucket and self.name in counts:
                counts[self.name] += 1
            return orig_read_bytes(self)

        Path.read_bytes = count_target
        try:
            snap = da.open_snapshot(run)
            metrics = da.snapshot_metrics(snap)
        finally:
            Path.read_bytes = orig_read_bytes
        c.ok(counts == {"steps.csv": 1, "progress.json": 1}
             and snap.row_count == 8 and metrics["fingerprint"] == snap.steps_sha256,
             "★★ steps.csv / progress.json 在 open_snapshot+snapshot_metrics 全程各只读一次",
             str(counts))
        c.ok("snapshot_metrics" in src and "probe.soh_preview" in src
             and "probe.cycle_series" in src,
             "★ snapshot_metrics 直接调用 probe.soh_preview / cycle_series（不重算口径）",
             "")


# ---------------------------------------------------------------------------
# 错误区分无路径 / data 验收字段 / 模型输出不泄漏
# ---------------------------------------------------------------------------
def test_errors_and_mcp_leakage(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ 错误与泄漏：dataset_access 不存在", "")
        return
    import mcp_actions as M

    with _temp_root("dataset_access_errors_") as tmp:
        # no_steps 旧状态/文案逐字不变
        bucket = _write_bucket(
            tmp, steps=None, progress=json.dumps({"finished": True}).encode())
        r_ns = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        c.ok(r_ns.is_error and r_ns.meta.get("status") == "no_steps"
             and r_ns.text ==
             "这个数据集还没有工步层数据（steps.csv），暂时给不了逐圈指标。"
             and r_ns.meta.get("error") == {"code": "NO_STEPS", "message": ""}
             and r_ns.data == {"cycles": []}
             and not _has_abs_path(r_ns.text, tmp),
             "★★ 旧 no_steps 状态/文案/meta/data 逐字不变且无路径",
             str(r_ns.meta))

        # 坏 utf8 steps：旧 data_corrupt 文案/type 名保持不变
        bucket = _write_bucket(
            tmp, steps=b"\xff\xfe,\n",
            progress=json.dumps({"finished": True}).encode())
        r_bad = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        c.ok(r_bad.is_error and r_bad.meta.get("status") == "data_corrupt"
             and r_bad.meta.get("error") == {
                 "code": "DATA_CORRUPT", "message": "UnicodeDecodeError"}
             and r_bad.text ==
             "这个数据集的工步层数据读不出来：UnicodeDecodeError。"
             and not _has_abs_path(r_bad.text, tmp)
             and r_bad.data == {"cycles": []},
             "★★ 旧 data_corrupt 状态/文案/type 名逐字不变且无路径",
             str(r_bad.meta))

        # snapshot_busy：新状态固定无路径文案，锁保留
        bucket = _write_bucket(
            tmp, steps=_cycle_steps(4),
            progress=json.dumps({"finished": True, "steps_rows": 8}).encode())
        lock_bytes = b"live-writer"
        (bucket / "collector.lock").write_bytes(lock_bytes)
        r_busy = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        c.ok(r_busy.is_error and r_busy.meta.get("status") == "snapshot_busy"
             and r_busy.meta.get("error", {}).get("code") == "SNAPSHOT_BUSY"
             and "正在被采集器写入" in r_busy.text
             and not _has_abs_path(r_busy.text, tmp)
             and not _has_abs_path(json.dumps(r_busy.meta, ensure_ascii=False), tmp)
             and r_busy.data == {"cycles": []}
             and (bucket / "collector.lock").read_bytes() == lock_bytes,
             "★★ 新 snapshot_busy：固定无路径文案，isError/data 形状一致，锁保留",
             f"{r_busy.text} | {r_busy.meta}")
        (bucket / "collector.lock").unlink()

        # data_unavailable：新状态固定无路径文案
        spath = bucket / "steps.csv"
        orig_read_bytes = Path.read_bytes

        def deny_steps(self):
            if self == spath:
                raise PermissionError("denied")
            return orig_read_bytes(self)

        Path.read_bytes = deny_steps
        try:
            r_unav = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        finally:
            Path.read_bytes = orig_read_bytes
        c.ok(r_unav.is_error and r_unav.meta.get("status") == "data_unavailable"
             and r_unav.meta.get("error", {}).get("code") == "DATA_UNAVAILABLE"
             and "暂时无法读取" in r_unav.text
             and not _has_abs_path(r_unav.text, tmp)
             and not _has_abs_path(json.dumps(r_unav.meta, ensure_ascii=False), tmp)
             and r_unav.data == {"cycles": []}
             and not (bucket / "collector.lock").exists(),
             "★★ 新 data_unavailable：固定无路径文案，data 形状一致，锁无残留",
             f"{r_unav.text} | {r_unav.meta}")

        # 成功时 data 验收字段 / 模型可见输出不泄漏
        r_ok = M.tool_cycle_metrics(tmp, {"dataset_id": DID})
        data = r_ok.data or {}
        snap = data.get("snapshot") or {}
        run = data.get("run") or {}
        c.ok(not r_ok.is_error
             and set(run.keys()) == {
                 "run_id", "dataset_id", "instrument", "channel",
                 "short_channel", "testid", "dataset_version"}
             and set(snap.keys()) == {
                 "snapshot_id", "steps_sha256", "progress_sha256",
                 "finished", "row_count"}
             and all(not k.startswith("_") for k in run)
             and "_bucket_dir" not in json.dumps(data, ensure_ascii=False)
             and str(tmp) not in json.dumps(data, ensure_ascii=False),
             "★★ data.run/snapshot 验收字段精确、无私有路径/多余字段",
             f"run={list(run)} snapshot={list(snap)}")
        rpc = M.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                        "params": {"name": "lab_cycle_metrics",
                                   "arguments": {"channel": "10-1", "testid": "900"}}},
                       tmp)
        result = rpc["result"]
        visible = json.dumps(
            {"content": result.get("content"),
             "structuredContent": result.get("structuredContent")},
            ensure_ascii=False)
        c.ok(snap.get("snapshot_id") and snap["snapshot_id"] not in visible
             and snap.get("progress_sha256") not in visible
             and "snapshot" not in json.dumps(
                 result.get("structuredContent") or {}, ensure_ascii=False)
             and not _has_abs_path(visible, tmp)
             and result.get("isError") is False,
             "★★ 模型可见 content/structuredContent 不泄漏 snapshot_id/路径",
             visible[:180])

        # 参数校验与 schema 未变（抽查关键项）
        spec = next(t for t in M.TOOLS if t["name"] == "lab_cycle_metrics")
        props = (spec.get("inputSchema") or {}).get("properties") or {}
        c.ok(set(props) == {"dataset_id", "channel", "testid", "from_cycle",
                            "to_cycle", "limit"}
             and spec["inputSchema"].get("additionalProperties") is False,
             "★★ lab_cycle_metrics 参数 schema 完全不变", str(set(props)))


# ---------------------------------------------------------------------------
# Run 定位 / snapshot_metrics 只吃快照（不重算口径）
# ---------------------------------------------------------------------------
def test_resolve_run_and_metrics_contract(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ Run/指标契约：dataset_access 不存在", "")
        return
    import probe

    c.ok(da.resolve_run(Path("."), "bad") is None
         and da.resolve_run(Path("."), "neware_bts_188:10-1:900") is None
         and da.resolve_run(Path("."), "neware_bts_188:27-188-10-1:999999") is None,
         "★★ 非法/不存在 dataset_id → resolve_run None", "")
    with _temp_root("dataset_access_resolve_") as tmp:
        # live 无 manifest 目录仍可定位（旧 live 语义）
        live = tmp / "live" / "channel=27-188-10-1" / "testid=777"
        live.mkdir(parents=True)
        (live / "steps.csv").write_bytes(_cycle_steps(2))
        (live / "progress.json").write_bytes(b'{"finished": true, "steps_rows": 4}')
        run_live = da.resolve_run(tmp, "neware_bts_188:27-188-10-1:777")
        c.ok(run_live is not None and run_live.dataset_version == ""
             and da.open_snapshot(run_live).row_count == 4,
             "★★ live 无 manifest 目录仍按旧 locator 定位并捕获",
             getattr(run_live, "dataset_version", None))

        # manifest 记录缺 collected_at 时 dataset_version 回退 step_count
        bucket = _write_bucket(
            tmp, steps=_cycle_steps(4),
            progress=json.dumps({"finished": True, "steps_rows": 8}).encode())
        rec = {"key": "27-188-10-1|900", "channel": "27-188-10-1",
               "testid": "900", "devtype": 27, "devid": 188,
               "subdevid": 10, "chlid": 1, "step_count": 8,
               "dir": "channel=27-188-10-1/testid=900"}
        (tmp / "manifest.jsonl").write_text(json.dumps(rec) + "\n",
                                            encoding="utf-8")
        run = da.resolve_run(tmp, DID)
        c.ok(run is not None and run.dataset_version == "8",
             "★ resolve_run 复用 data_contract.dataset_version（step_count 回退）",
             getattr(run, "dataset_version", None))
        run_short = da.resolve_run(tmp, DID)
        c.ok(run_short.short_channel == "10-1"
             and run_short.channel == "27-188-10-1",
             "★ Run short_channel/channel 派生正确", "")

        # snapshot_metrics 只吃 snapshot，原样传 rows/finished 给 probe
        snap = da.open_snapshot(run)
        calls = {}
        orig_soh = probe.soh_preview
        orig_series = probe.cycle_series

        def fake_soh(steps, finished=None):
            calls["soh"] = (steps, finished)
            return {"sentinel": "soh", "available": True}

        def fake_series(steps, finished=None):
            calls["series"] = (steps, finished)
            return {"sentinel": "series", "available": True}

        probe.soh_preview = fake_soh
        probe.cycle_series = fake_series
        try:
            out = da.snapshot_metrics(snap)
        finally:
            probe.soh_preview = orig_soh
            probe.cycle_series = orig_series
        c.ok(calls.get("soh") == (snap.canonical_steps, snap.finished)
             and calls.get("series") == (snap.canonical_steps, snap.finished)
             and out["soh"] == {"sentinel": "soh", "available": True}
             and out["series"] == {"sentinel": "series", "available": True}
             and out["finished"] == snap.finished
             and out["fingerprint"] == snap.steps_sha256
             and out["snapshot_id"] == snap.snapshot_id,
             "★★ snapshot_metrics 只吃快照、同 rows/finished 原样调 probe（不重算口径）",
             str(calls.keys()))
        orig_soh2 = probe.soh_preview
        probe.soh_preview = lambda *a, **k: (_ for _ in ()).throw(
            ValueError("boom"))
        try:
            exc = None
            try:
                da.snapshot_metrics(snap)
            except da.DatasetAccessError as e:
                exc = e
        finally:
            probe.soh_preview = orig_soh2
        c.ok(exc is not None and exc.status == "data_corrupt"
             and exc.message == "ValueError"
             and not _has_abs_path(str(exc), tmp),
             "★ probe 异常 → data_corrupt（消息无路径）",
             str(getattr(exc, "status", "")))

        # 解析锁外另测 probe 也绝不在锁内：open_snapshot 已返回后 lock 不存在
        lock = bucket / "collector.lock"
        c.ok(not lock.exists(), "★ 调用 snapshot_metrics 前锁已释放", "")


# ---------------------------------------------------------------------------
# 性能：只在临时副本重复 open_snapshot，仅打印 p50/p95/max，不设阈值
# ---------------------------------------------------------------------------
def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1,
                     int((pct / 100.0) * len(ordered) + 0.999999) - 1))
    return ordered[idx]


def test_performance_print(c: Checker) -> None:
    da = _load_da()
    if da is None:
        c.ok(False, "★ 性能：dataset_access 不存在", "")
        return
    with _temp_root("dataset_access_perf_") as tmp:
        bucket, _, _ = _write_real244_root(tmp)
        run = da.resolve_run(tmp, DID_244)
        windows: list[float] = []
        walls: list[float] = []
        ok_all = True
        for _ in range(80):
            t0 = time.perf_counter()
            try:
                snap = da.open_snapshot(run)
            except Exception:
                ok_all = False
                break
            walls.append(time.perf_counter() - t0)
            windows.append(float(snap.lock_window_s))
            if (bucket / "collector.lock").exists():
                ok_all = False
                break
        c.ok(ok_all and len(windows) == 80,
             "★ 临时副本重复 open_snapshot 80 次全部成功且无锁残留",
             f"ok_all={ok_all} n={len(windows)}")
        print(f"  性能（临时 244 副本 open_snapshot 80 次，单位秒）：")
        print(f"    lock_window_s  p50={_percentile(windows, 50):.6f} "
              f"p95={_percentile(windows, 95):.6f} "
              f"max={max(windows) if windows else 0.0:.6f}")
        print(f"    wall_total     p50={_percentile(walls, 50):.6f} "
              f"p95={_percentile(walls, 95):.6f} "
              f"max={max(walls) if walls else 0.0:.6f}")
        # 仅打印、不设阈值；这里只断言生成了指标（无性能门限）
        c.ok(bool(windows), "★ 性能数值已打印（不设阈值）", "")


def main() -> int:
    c = Checker()
    print(BAR)
    print("dataset_access / lab_cycle_metrics 快照一致性测试（R8）")
    print(BAR)
    sections = [
        ("T1 旧消费者行为回归", lambda: (
            _old_consumer_hash_data_mismatch(c),
            _old_consumer_ignores_lock(c),
            _old_consumer_silently_accepts_bad_progress(c),
        )),
        ("R8-1 真实 244 golden / 指纹 / Run / MCP", lambda: test_real_244_golden(c)),
        ("R8-2 快照独立性 / manifest", lambda: test_snapshot_independence(c)),
        ("R8-3 progress 分支 / steps_rows", lambda: test_progress_branches(c)),
        ("R8-3b steps 校验", lambda: test_steps_validation(c)),
        ("R8-4 锁协议 / Collector 互操作", lambda: test_lock_protocol(c)),
        ("R3 锁写入失败异常路径", lambda: test_lock_write_failure_cleanup(c)),
        ("R8-6/7 源码导入 / 只读一次", lambda: test_source_and_read_once(c)),
        ("R8-5 错误无路径 / data 与模型输出不泄漏",
         lambda: test_errors_and_mcp_leakage(c)),
        ("Run 定位 / snapshot_metrics 契约",
         lambda: test_resolve_run_and_metrics_contract(c)),
        ("性能打印（仅打印不设阈值）", lambda: test_performance_print(c)),
    ]
    for name, fn in sections:
        print(f"\n--- {name} ---")
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            c.ok(False, f"测试段 '{name}' 未抛异常", f"{type(exc).__name__}: {exc}")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
