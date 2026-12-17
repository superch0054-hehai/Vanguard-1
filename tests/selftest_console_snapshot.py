#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""console 导出快照一致性 / 错误映射离线测试（批次 3 T1–T3）。

只使用 tests/fixtures/real_244_steps.csv 与系统临时目录里的合成数据，
不依赖 tests/fixtures/dev_data/，不触碰生产桶，不访问网络/设备。
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

from _bootstrap import TEST_DIR  # noqa: E402

import console          # noqa: E402
import dataset_info     # noqa: E402
import probe            # noqa: E402

BAR = "=" * 66
REAL_244 = TEST_DIR / "fixtures" / "real_244_steps.csv"
HEADER = "startseqid,endseqid,stepid,cycleid,steptype,cap,eng,dcir"
CHANNEL = "27-188-10-1"
TESTID = "900"
BUSY_TEXT = "数据集正在被采集器写入，请稍后重试"
UNAVAILABLE_TEXT = "数据集暂时无法读取，请稍后重试"
CORRUPT_TEXT = "数据文件损坏或格式不正确，无法生成导出文件。"
COMPUTE_ERROR_TEXT = "计算逐圈数据时出错，请稍后重试。"
NO_CYCLES_TEXT = "算不出逐圈数据（可能没有完整的充放电对）"
NOT_FOUND_TEXT = "没有这个数据集"
NO_STEPS_FILE_TEXT = "这个数据集没有 steps.csv"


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


def _expected_header() -> list[str]:
    base = console.RETENTION_BASELINE_CYCLE
    return [
        "循环号", "充电容量(mAh)", "放电容量(mAh)",
        "充电比容量(mAh/g)", "放电比容量(mAh/g)",
        "库仑效率(%)", "能量效率(%)", "DCIR(mΩ)",
        f"容量保持率(% 基准=第{base}圈)",
    ]


def cycle_steps(cycles: int, *, start: float = 0.0005,
                step: float = 0.000005, first_mult: float = 1.0,
                zero_cycles: tuple[int, ...] = (),
                dcir_start: int = 1000) -> bytes:
    """合成先充后放的工步层（与 selftest_console 夹具同构）。"""
    lines = [HEADER]
    for i in range(1, cycles + 1):
        dis = start * first_mult if i == 1 else start - step * (i - 1)
        if i in zero_cycles or dis < 0:
            dis = 0.0
        chg = start * 1.01
        seq = (i - 1) * 2
        lines.append(f"{seq + 1},{seq + 1},1,{i},cc,{chg!r},{chg * 2!r},0")
        lines.append(
            f"{seq + 2},{seq + 2},2,{i},dc,{dis!r},{dis * 2!r},{dcir_start + i}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def progress(finished=None, *, rows: int | None = None) -> bytes:
    payload: dict = {}
    if finished is not None:
        payload["finished"] = finished
    if rows is not None:
        payload["steps_rows"] = rows
    return json.dumps(payload).encode("utf-8")


def write_bucket(root: Path, *, channel: str = CHANNEL, testid: str = TESTID,
                 steps: bytes | None = None, progress_bytes: bytes | None = None,
                 manifest: bool = True, make_dir: bool = True,
                 lock: bytes | None = None, soh: dict | None = None,
                 dir_override: str | None = None) -> Path:
    bucket = root / f"channel={channel}" / f"testid={testid}"
    if make_dir:
        bucket.mkdir(parents=True, exist_ok=True)
    if make_dir and steps is not None:
        (bucket / "steps.csv").write_bytes(steps)
    if make_dir and progress_bytes is not None:
        (bucket / "progress.json").write_bytes(progress_bytes)
    if lock is not None and make_dir:
        (bucket / "collector.lock").write_bytes(lock)
    if manifest:
        rec = {
            "key": f"{channel}|{testid}", "channel": channel,
            "devtype": 27, "devtype_name": "BTS85", "devid": 188,
            "subdevid": 10, "chlid": 1, "testid": testid,
            "barcode": f"D:snapshot-{testid}",
            "collected_at": "2026-12-17T00:00:00",
            "upload_complete": True, "step_count": 8, "detail_count": 0,
            "dir": dir_override or f"channel={channel}/testid={testid}",
            "parser_version": "collector 1.0",
        }
        if soh is not None:
            rec["soh"] = soh
        with (root / "manifest.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return bucket


class ApiServer:
    """把 console.Handler 绑到 127.0.0.1 临时端口（同进程，可 monkeypatch）。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.srv = None
        self.thread = None
        self.base = ""
        self._old = (getattr(console.Handler, "data_dir", None),
                     getattr(console.Handler, "share_dir", None),
                     getattr(console.Handler, "log_message", None))

    def __enter__(self):
        console.Handler.data_dir = self.data_dir
        console.Handler.share_dir = None
        console.Handler.log_message = lambda *a, **k: None
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"
        return self

    def __exit__(self, *exc):
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        (console.Handler.data_dir, console.Handler.share_dir,
         console.Handler.log_message) = self._old
        return False


@contextmanager
def temp_root(prefix: str):
    root = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@contextmanager
def patch_attr(obj, name: str, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def http_get(url: str) -> tuple[int, dict[str, str], str]:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            headers = {k.lower(): v for k, v in r.headers.items()}
            return r.status, headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, headers, exc.read().decode("utf-8", "replace")


def export(base: str, channel: str = CHANNEL, testid: str = TESTID,
           what: str = "csv") -> tuple[int, dict[str, str], str]:
    qs = urllib.parse.urlencode({"channel": channel, "testid": testid,
                                 "what": what})
    return http_get(base + "/export?" + qs)


def parse_csv_body(text: str) -> tuple[list[str], list[list[str]]]:
    raw = text.lstrip("\ufeff")
    lines = raw.splitlines()
    comments = [ln for ln in lines if ln.startswith("#")]
    data_lines = [ln for ln in lines if ln.strip() and not ln.startswith("#")]
    return comments, list(csv.reader(data_lines))


def no_download(headers: dict[str, str]) -> bool:
    return "content-disposition" not in headers


def has_abs_path(text: str, root: Path | None = None) -> bool:
    s = str(text)
    if root is not None:
        variants = {str(root), str(root.resolve())}
        for v in variants:
            if v and v.lower() in s.lower():
                return True
            if v and v.replace("\\", "/").lower() in s.replace("\\", "/").lower():
                return True
    return bool(re.search(r"(?i)\b[a-z]:[\\/]", s))


def _boom(*args, **kwargs):
    raise AssertionError("old disk reader must not be called")


# ---------------------------------------------------------------------------
# T1 三条旧行为红测
# ---------------------------------------------------------------------------
def test_t1_cross_time_consistency(c: Checker) -> None:
    """包装 console.cycles_of 首次调用时同时换磁盘 steps v2 / progress v2。"""
    steps_v1 = cycle_steps(4, start=0.0005, step=0.0)
    progress_v1 = progress(True, rows=8)
    steps_v2 = cycle_steps(5, start=0.0005, step=0.0, first_mult=5.0)
    progress_v2 = progress(False, rows=10)

    with temp_root("console_snap_t1_cross_") as tmp:
        bucket = write_bucket(tmp, steps=steps_v1, progress_bytes=progress_v1)
        with ApiServer(tmp) as srv:
            calls = {"n": 0}
            orig_cycles_of = console.cycles_of

            def swapped_cycles_of(steps, *args, **kwargs):
                if calls["n"] == 0:
                    calls["n"] += 1
                    (bucket / "steps.csv").write_bytes(steps_v2)
                    (bucket / "progress.json").write_bytes(progress_v2)
                return orig_cycles_of(steps, *args, **kwargs)

            with patch_attr(console, "cycles_of", swapped_cycles_of):
                code, headers, text = export(srv.base, what="csv")

            comments, table = parse_csv_body(text) if code == 200 else ([], [])
            rows = table[1:] if len(table) > 1 else []
            by_cycle = {r[0]: r[8] for r in rows if len(r) >= 9}
            c.ok(calls["n"] == 1,
                 "T1-1 包装 console.cycles_of 首次调用已触发换盘",
                 f"calls={calls['n']}")
            c.ok(code == 200, "T1-1 导出返回 200", str(code))
            c.ok([r[0] for r in rows] == ["1", "2", "3", "4"],
                 "T1-1 ★ 输出始终基于 v1（4 行，不混入 v2 的 5 圈）",
                 str([r[0] for r in rows]))
            c.ok(not any(("疑似化成" in ln or "按化成解读" in ln
                          or "容量是后续圈的" in ln) for ln in comments),
                 "T1-1 ★ 不混入 v2 的首圈化成告警",
                 " | ".join(comments[:8]))
            c.ok(by_cycle.get("4") == "100",
                 "T1-1 ★ 第 4 圈保持率=100（不混入 v2 finished=false 的末圈剔除）",
                 str(by_cycle))


def test_t1_existing_lock(c: Checker) -> None:
    lock_bytes = b"writer-pid-4321"
    with temp_root("console_snap_t1_lock_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            lock=lock_bytes)
        with ApiServer(tmp) as srv:
            code, headers, text = export(srv.base, what="csv")
        lock_after = (bucket / "collector.lock").read_bytes()
        c.ok(code == 503,
             "T1-2 ★ 预存 collector.lock → 503（不是旧行为的 200）",
             f"code={code}")
        c.ok(BUSY_TEXT in text,
             "T1-2 ★ 返回固定忙文案",
             text[:120])
        c.ok(lock_after == lock_bytes,
             "T1-2 ★ 已有锁字节原样保留",
             f"{lock_after!r}")
        c.ok(no_download(headers),
             "T1-2 ★ 失败响应没有下载头",
             str(headers.get("content-disposition")))


def test_t1_bad_progress(c: Checker) -> None:
    with temp_root("console_snap_t1_progress_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=b"{bad json")
        with ApiServer(tmp) as srv:
            code, headers, text = export(srv.base, what="csv")
        c.ok(code == 500,
             "T1-3 ★ 坏 progress → 500（不是旧行为的 200）",
             f"code={code}")
        c.ok("<h1>算不出逐圈数据</h1>" in text,
             "T1-3 ★ 500 页面 h1=算不出逐圈数据",
             text[:200])
        c.ok(CORRUPT_TEXT in text,
             "T1-3 ★ 固定损坏说明出现",
             text[:300])
        c.ok(not any(x in text for x in (
            "JSONDecodeError", "Traceback", "secret", str(tmp))),
             "T1-3 ★ 不回显异常/路径",
             text[:300])
        c.ok(no_download(headers),
             "T1-3 ★ 失败响应没有下载头",
             str(headers.get("content-disposition")))
        c.ok(not (bucket / "collector.lock").exists(),
             "T1-3 ★ 结束后无本次锁残留")


# ---------------------------------------------------------------------------
# R2 成功输出兼容
# ---------------------------------------------------------------------------
def test_r2_csv_compat(c: Checker) -> None:
    with temp_root("console_snap_r2_csv_") as tmp:
        poisoned = {
            "available": True,
            "retention_curve": [
                {"cycle": i, "dis_cap": 1.0 if i == 1 else 0.1,
                 "retention_pct": 100.0} for i in range(1, 13)
            ],
        }
        write_bucket(
            tmp, channel=CHANNEL, testid="901",
            steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            soh=poisoned)
        write_bucket(
            tmp, channel=CHANNEL, testid="902",
            steps=cycle_steps(5), progress_bytes=progress(False, rows=10))
        write_bucket(
            tmp, channel=CHANNEL, testid="903",
            steps=cycle_steps(5, zero_cycles=(2,)),
            progress_bytes=progress(True, rows=10))
        write_bucket(
            tmp, channel=CHANNEL, testid="904",
            steps=cycle_steps(3), progress_bytes=progress(True, rows=6))
        with ApiServer(tmp) as srv:
            # ① 4 圈完成态 + manifest 缓存 soh 投毒（不得使用 rec["soh"]）
            code, headers, text = export(srv.base, testid="901", what="csv")
            comments, table = parse_csv_body(text)
            rows = table[1:] if len(table) > 1 else []
            c.ok(code == 200, "R2 CSV 4圈完成态 200", str(code))
            c.ok(text.startswith("\ufeff"), "R2 CSV 仍带 BOM")
            c.ok(headers.get("content-type") == "text/csv; charset=utf-8",
                 "R2 CSV Content-Type 不变", str(headers.get("content-type")))
            cd = urllib.parse.unquote(headers.get("content-disposition") or "")
            c.ok("attachment" in cd
                 and f"{CHANNEL}_test901_逐圈指标.csv" in cd,
                 "R2 CSV 文件名/Content-Disposition 不变", cd)
            c.ok(table and table[0] == _expected_header(),
                 "R2 CSV 9 列表头顺序/基准圈不变",
                 str(table[0] if table else ""))
            c.ok([r[0] for r in rows] == ["1", "2", "3", "4"],
                 "R2 CSV 4圈圈号 1..4", str([r[0] for r in rows]))
            c.ok(all(len(r) == 9 for r in rows),
                 "R2 CSV 每行 9 列", str([len(r) for r in rows]))
            by_cycle = {r[0]: r for r in rows if len(r) >= 9}
            c.ok(by_cycle.get("4", [""] * 9)[8] == "100",
                 "R2 CSV 第4圈保持率 100", str(by_cycle.get("4")))
            c.ok(by_cycle.get("4", [""] * 9)[7] == "1004",
                 "R2 CSV DCIR .6g 兼容（第4圈 1004）",
                 str(by_cycle.get("4")))
            c.ok(not any("疑似化成" in ln for ln in comments),
                 "R2 CSV 忽略 manifest 缓存 soh（无化成告警）",
                 " | ".join(comments[:6]))
            c.ok(not (tmp / f"channel={CHANNEL}" / "testid=901" /
                      "collector.lock").exists(),
                 "R2 CSV 成功无锁残留")

            # ② 进行中 5 圈：第 5 圈保留行但保持率留空，第 4 圈=100
            code, _h, text = export(srv.base, testid="902", what="csv")
            _comments, table = parse_csv_body(text)
            rows = table[1:] if len(table) > 1 else []
            by_cycle = {r[0]: r[8] for r in rows if len(r) >= 9}
            c.ok(code == 200 and [r[0] for r in rows] == ["1", "2", "3", "4", "5"],
                 "R2 CSV 进行中 5 圈仍输出 5 行（9列来自 cycles_of）",
                 str([r[0] for r in rows]))
            c.ok(by_cycle.get("4") == "100" and by_cycle.get("5") == "",
                 "R2 CSV 进行中第4圈=100、末圈保持率空",
                 str(by_cycle))

            # ③ 物理第 2 圈零放电：行保留、圈号不压缩、保持率空、第4圈=100
            code, _h, text = export(srv.base, testid="903", what="csv")
            _comments, table = parse_csv_body(text)
            rows = table[1:] if len(table) > 1 else []
            by_cycle = {r[0]: r[8] for r in rows if len(r) >= 9}
            c.ok(code == 200 and [r[0] for r in rows] == ["1", "2", "3", "4", "5"],
                 "R2 CSV 零放电圈不压缩圈号", str([r[0] for r in rows]))
            c.ok(by_cycle.get("2") == "" and by_cycle.get("4") == "100",
                 "R2 CSV 零放电行保持率空、第4圈100", str(by_cycle))

            # ④ 不足 4 圈：保持率全空
            code, _h, text = export(srv.base, testid="904", what="csv")
            _comments, table = parse_csv_body(text)
            rows = table[1:] if len(table) > 1 else []
            c.ok(code == 200 and [r[0] for r in rows] == ["1", "2", "3"]
                 and all(r[8] == "" for r in rows),
                 "R2 CSV 不足4圈保持率全空",
                 str([r[8] for r in rows]))


def test_r2_svg_compat(c: Checker) -> None:
    with temp_root("console_snap_r2_svg_") as tmp:
        write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8))
        with ApiServer(tmp) as srv:
            # 不传 what 默认仍出 SVG
            code, headers, text = export(srv.base, what="")
        c.ok(code == 200, "R2 SVG 默认 what 空仍返回 200", str(code))
        c.ok(headers.get("content-type") == "image/svg+xml; charset=utf-8",
             "R2 SVG Content-Type 不变", str(headers.get("content-type")))
        cd = urllib.parse.unquote(headers.get("content-disposition") or "")
        c.ok(f"{CHANNEL}_test{TESTID}_容量与效率.svg" in cd,
             "R2 SVG 文件名不变", cd)
        c.ok("<svg" in text, "R2 SVG 响应是 SVG")
        for needle in (f"通道 {CHANNEL}", f"测试 {TESTID}", "放电比容量",
                       "库仑效率", "Neware BTS85", "比容量按活性物质"):
            c.ok(needle in text, f"R2 SVG 标题/轴/图注元素在：{needle}")
        c.ok(not (tmp / f"channel={CHANNEL}" / f"testid={TESTID}" /
                  "collector.lock").exists(),
             "R2 SVG 成功无锁残留")


def test_real_244_export(c: Checker) -> None:
    raw = REAL_244.read_bytes()
    with temp_root("console_snap_244_") as tmp:
        channel, testid = "27-188-10-2", "244"
        bucket = write_bucket(
            tmp, channel=channel, testid=testid, steps=raw,
            progress_bytes=json.dumps({"steps_rows": 2305}).encode("utf-8"))
        with ApiServer(tmp) as srv:
            code, headers, text = export(srv.base, channel=channel,
                                         testid=testid, what="csv")
            c.ok(code == 200, "244 CSV 返回 200", str(code))
            c.ok(text.startswith("\ufeff"), "244 CSV BOM")
            c.ok(headers.get("content-type") == "text/csv; charset=utf-8",
                 "244 CSV type", str(headers.get("content-type")))
            cd = urllib.parse.unquote(headers.get("content-disposition") or "")
            c.ok(f"27-188-10-2_test244_逐圈指标.csv" in cd,
                 "244 CSV 文件名", cd)
            comments, table = parse_csv_body(text)
            rows = table[1:] if len(table) > 1 else []
            c.ok(table and table[0] == _expected_header(),
                 "244 CSV 9 列表头", str(table[0] if table else ""))
            c.ok(len(rows) == 576, "244 CSV 576 数据行", str(len(rows)))
            c.ok([r[0] for r in rows[:1] + rows[-1:]] == ["1", "576"],
                 "244 CSV 圈号 1..576")
            c.ok(all(len(r) == 9 for r in rows),
                 "244 CSV 每行 9 列")
            by_cycle = {r[0]: r[8] for r in rows if len(r) >= 9}
            c.ok(by_cycle.get("4") == "100", "244 CSV 第4圈 100",
                 str(by_cycle.get("4")))
            c.ok(by_cycle.get("576") == "77.5", "244 CSV 末圈 77.5",
                 str(by_cycle.get("576")))
            c.ok(any("疑似化成" in ln for ln in comments),
                 "244 CSV 首圈化成告警保留",
                 " | ".join(comments[:6]))
            c.ok(not (bucket / "collector.lock").exists(),
                 "244 CSV 无锁残留")

            code, headers, text = export(srv.base, channel=channel,
                                         testid=testid, what="svg")
            c.ok(code == 200, "244 SVG 返回 200", str(code))
            c.ok(headers.get("content-type") == "image/svg+xml; charset=utf-8",
                 "244 SVG type", str(headers.get("content-type")))
            cd = urllib.parse.unquote(headers.get("content-disposition") or "")
            c.ok("27-188-10-2_test244_容量与效率.svg" in cd,
                 "244 SVG 文件名", cd)
            c.ok("通道 27-188-10-2" in text and "测试 244" in text,
                 "244 SVG 标题关键")
            c.ok("Neware BTS85" in text and "比容量按活性物质" in text,
                 "244 SVG caption 关键")
            c.ok("疑似化成" in text and "5 倍" in text,
                 "244 SVG caption 化成告警关键")
            c.ok(not (bucket / "collector.lock").exists(),
                 "244 SVG 无锁残留")


# ---------------------------------------------------------------------------
# 新实现不依赖旧读盘入口 / 快照只读一次
# ---------------------------------------------------------------------------
def test_monkeypatch_old_readers_and_read_once(c: Checker) -> None:
    poisoned = {
        "available": True,
        "retention_curve": [
            {"cycle": i, "dis_cap": 1.0 if i == 1 else 0.1,
             "retention_pct": 100.0} for i in range(1, 13)
        ],
    }
    with temp_root("console_snap_isolate_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            soh=poisoned)
        with ApiServer(tmp) as srv:
            targets = [
                (console, "load_steps"), (console, "resolve_soh"),
                (console, "bucket_finished"), (console, "cycle_series"),
                (dataset_info, "resolve_soh"), (dataset_info, "load_steps"),
                (dataset_info, "bucket_finished"), (dataset_info, "soh_preview"),
                (probe, "bucket_finished"),
            ]
            for obj, name in targets:
                with patch_attr(obj, name, _boom):
                    code, _h, text = export(srv.base, what="csv")
                _comments, table = parse_csv_body(text) if code == 200 else ([], [])
                rows = table[1:] if len(table) > 1 else []
                c.ok(code == 200 and [r[0] for r in rows] == ["1", "2", "3", "4"]
                     and "疑似化成" not in text,
                     f"★ 旧入口 {getattr(obj, '__name__', obj)}.{name} 抛错时新导出仍 200",
                     f"code={code} rows={len(rows)}")

            # steps/progress 各只读一次（同一次 open_snapshot 捕获）
            counts = {"steps.csv": 0, "progress.json": 0}
            orig_read_bytes = Path.read_bytes

            def counting_read_bytes(self):
                if self.parent == bucket and self.name in counts:
                    counts[self.name] += 1
                return orig_read_bytes(self)

            with patch_attr(Path, "read_bytes", counting_read_bytes):
                code, _h, text = export(srv.base, what="csv")
            c.ok(code == 200 and counts == {"steps.csv": 1, "progress.json": 1},
                 "★★ 导出 steps/progress 各只读一次",
                 f"code={code} counts={counts}")

            # 成功路径确实走 dataset_access 快照链（各一次）
            import dataset_access as da
            calls = {"resolve": 0, "open": 0, "metrics": 0}
            orig_resolve = da.resolve_run
            orig_open = da.open_snapshot
            orig_metrics = da.snapshot_metrics

            def spy_resolve(root, dataset_id):
                calls["resolve"] += 1
                return orig_resolve(root, dataset_id)

            def spy_open(run):
                calls["open"] += 1
                return orig_open(run)

            def spy_metrics(snapshot):
                calls["metrics"] += 1
                return orig_metrics(snapshot)

            with patch_attr(da, "resolve_run", spy_resolve), \
                    patch_attr(da, "open_snapshot", spy_open), \
                    patch_attr(da, "snapshot_metrics", spy_metrics):
                code, _h, _text = export(srv.base, what="csv")
            c.ok(code == 200 and calls == {"resolve": 1, "open": 1, "metrics": 1},
                 "★★ 成功导出仅走 resolve_run→open_snapshot→snapshot_metrics 各一次",
                 f"code={code} calls={calls}")


# ---------------------------------------------------------------------------
# R3 错误严格优先级 / 状态映射 / 锁行为
# ---------------------------------------------------------------------------
def test_r3_manifest_and_path_priority(c: Checker) -> None:
    # 1) manifest 无记录：即使桶里有锁也必须 404（不碰锁）
    with temp_root("console_snap_r3_1_") as tmp:
        bucket = write_bucket(
            tmp, manifest=False, steps=cycle_steps(4),
            progress_bytes=progress(True, rows=8), lock=b"existing-lock")
        with ApiServer(tmp) as srv:
            code, headers, text = export(srv.base, what="csv")
        c.ok(code == 404 and f"<h1>{NOT_FOUND_TEXT}</h1>" in text,
             "R3-1 manifest 无记录 → 404 没有这个数据集",
             f"code={code}")
        c.ok(no_download(headers), "R3-1 无下载头")
        c.ok((bucket / "collector.lock").read_bytes() == b"existing-lock",
             "R3-1 不取锁/不改锁")

    # 2) find_dataset_dirs 无目录 / 无 steps.csv：只查存在，不读内容不取锁
    with temp_root("console_snap_r3_2_") as tmp:
        write_bucket(tmp, channel=CHANNEL, testid="910", steps=None,
                     progress_bytes=None, make_dir=False)
        b2 = write_bucket(tmp, channel=CHANNEL, testid="911", steps=None,
                          progress_bytes=b"{bad progress", lock=b"keep-lock")
        with ApiServer(tmp) as srv:
            code1, h1, t1 = export(srv.base, testid="910", what="csv")
            code2, h2, t2 = export(srv.base, testid="911", what="csv")
        c.ok(code1 == 404 and f"<h1>{NO_STEPS_FILE_TEXT}</h1>" in t1,
             "R3-2 无目录 → 404 这个数据集没有 steps.csv",
             f"code={code1}")
        c.ok(not (tmp / f"channel={CHANNEL}" / "testid=910" /
                  "collector.lock").exists(),
             "R3-2 无目录不建锁/不建桶")
        c.ok(code2 == 404 and f"<h1>{NO_STEPS_FILE_TEXT}</h1>" in t2,
             "R3-2 有目录无 steps.csv → 404（优先于读 progress/锁）",
             f"code={code2}")
        c.ok((b2 / "collector.lock").read_bytes() == b"keep-lock",
             "R3-2 不取锁/不改已有锁")
        c.ok(no_download(h1) and no_download(h2), "R3-2 无下载头")

    # 3) 路径存在但 dataset_id_for_record 空 / resolve_run None / 特定状态
    with temp_root("console_snap_r3_3_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8))
        import data_contract
        import dataset_access as da
        with ApiServer(tmp) as srv:
            with patch_attr(data_contract, "dataset_id_for_record",
                            lambda *a, **k: ""):
                code, _h, text = export(srv.base, what="csv")
            c.ok(code == 404 and f"<h1>{NOT_FOUND_TEXT}</h1>" in text,
                 "R3-3 dataset_id_for_record 空 → 404 没有这个数据集",
                 f"code={code}")
            c.ok(not (bucket / "collector.lock").exists(),
                 "R3-3 dataset_id 空时不取锁")

            with patch_attr(da, "resolve_run", lambda *a, **k: None):
                code, _h, text = export(srv.base, what="csv")
            c.ok(code == 404 and f"<h1>{NOT_FOUND_TEXT}</h1>" in text,
                 "R3-3 resolve_run None → 404 没有这个数据集（不回退）",
                 f"code={code}")
            for status in ("dataset_not_found", "invalid_argument"):
                def raising(status=status):
                    raise da.DatasetAccessError(status, f"secret {tmp}")
                with patch_attr(da, "resolve_run", lambda *a, _f=raising, **k: _f()):
                    code, headers, text = export(srv.base, what="csv")
                c.ok(code == 404 and f"<h1>{NOT_FOUND_TEXT}</h1>" in text
                     and "secret" not in text and not has_abs_path(text, tmp)
                     and no_download(headers),
                     f"R3-3 resolve_run 抛 {status} → 404 没有这个数据集且不泄路径",
                     f"code={code}")
            c.ok(not (bucket / "collector.lock").exists(),
                 "R3-3 resolve 阶段不取锁/无残留")


def test_r3_busy_and_unavailable(c: Checker) -> None:
    lock_bytes = b"writer-pid-9999"
    with temp_root("console_snap_r3_busy_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            lock=lock_bytes)
        with ApiServer(tmp) as srv:
            code, headers, text = export(srv.base, what="csv")
        c.ok(code == 503 and BUSY_TEXT in text,
             "R3-4 已有 collector.lock → 503 固定文案",
             f"code={code}")
        c.ok((bucket / "collector.lock").read_bytes() == lock_bytes,
             "R3-4 已有锁字节/存在不变")
        c.ok(no_download(headers) and "secret" not in text,
             "R3-4 无下载头/无路径")
        c.ok(not has_abs_path(text, tmp), "R3-4 响应无绝对路径")

    with temp_root("console_snap_r3_unavail_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8))
        spath = bucket / "steps.csv"
        orig_read = Path.read_bytes

        def deny_steps(self):
            if self == spath:
                raise PermissionError("secret-permission")
            return orig_read(self)

        with ApiServer(tmp) as srv:
            with patch_attr(Path, "read_bytes", deny_steps):
                code, headers, text = export(srv.base, what="csv")
        c.ok(code == 503 and UNAVAILABLE_TEXT in text,
             "R3-5 读取失败 → 503 固定不可用文案",
             f"code={code}")
        c.ok(not any(x in text for x in ("PermissionError", "secret-permission",
                                         str(tmp))) and no_download(headers),
             "R3-5 不泄底层异常/路径且无下载头")
        c.ok(not (bucket / "collector.lock").exists(),
             "R3-5 结束后无本次锁残留")


def test_r3_no_steps_and_lock_priority(c: Checker) -> None:
    with temp_root("console_snap_r3_nosteps_") as tmp:
        b_empty = write_bucket(
            tmp, channel=CHANNEL, testid="920", steps=b"",
            progress_bytes=progress(True, rows=0))
        b_header = write_bucket(
            tmp, channel=CHANNEL, testid="921",
            steps=(HEADER + "\n").encode("utf-8"),
            progress_bytes=progress(True, rows=0))
        b_locked = write_bucket(
            tmp, channel=CHANNEL, testid="922", steps=b"",
            progress_bytes=progress(True, rows=0), lock=b"busy-lock")
        b_delete = write_bucket(
            tmp, channel=CHANNEL, testid="923", steps=cycle_steps(4),
            progress_bytes=progress(True, rows=8))
        with ApiServer(tmp) as srv:
            code1, h1, t1 = export(srv.base, testid="920", what="csv")
            code2, h2, t2 = export(srv.base, testid="921", what="csv")
            code3, h3, t3 = export(srv.base, testid="922", what="csv")
            import dataset_access as da
            orig_open = da.open_snapshot

            def delete_then_open(run):
                (b_delete / "steps.csv").unlink()
                return orig_open(run)

            with patch_attr(da, "open_snapshot", delete_then_open):
                code4, h4, t4 = export(srv.base, testid="923", what="csv")
            code5, h5, t5 = export(srv.base, testid="923", what="csv")

        c.ok(code1 == 404 and f"<h1>{NO_CYCLES_TEXT}</h1>" in t1,
             "R3-6 空 steps（路径存在→取锁后无数据行）→ 404 算不出逐圈",
             f"code={code1}")
        c.ok(code2 == 404 and f"<h1>{NO_CYCLES_TEXT}</h1>" in t2,
             "R3-6 仅表头 steps → 404 算不出逐圈",
             f"code={code2}")
        c.ok(code3 == 503 and BUSY_TEXT in t3,
             "R3-6 ★ 空 steps + 已有锁 → 优先 503 busy",
             f"code={code3}")
        c.ok((b_locked / "collector.lock").read_bytes() == b"busy-lock",
             "R3-6 已有锁保持原样")
        c.ok(code4 == 404 and f"<h1>{NO_CYCLES_TEXT}</h1>" in t4,
             "R3-6 路径检查后被删 → open_snapshot no_steps → 404 算不出逐圈",
             f"code={code4}")
        c.ok(code5 == 404 and f"<h1>{NO_STEPS_FILE_TEXT}</h1>" in t5,
             "R3-2 缺 steps 文件 → 404 这个数据集没有 steps.csv",
             f"code={code5}")
        c.ok(all(no_download(h) for h in (h1, h2, h3, h4, h5)),
             "R3-6 各错误均无下载头")
        c.ok(not (b_empty / "collector.lock").exists()
             and not (b_header / "collector.lock").exists()
             and not (b_delete / "collector.lock").exists(),
             "R3-6 无本次锁残留")


def test_r3_data_corrupt(c: Checker) -> None:
    variants = [
        ("bad-utf8", b"\xff\xfe,\n", progress(True, rows=1)),
        ("nul", (HEADER + "\n").encode() + b"1,1,1,1,cc,0,0,0\x00\n",
         progress(True, rows=1)),
        ("csv-extra", (HEADER + "\n1,2,3,4\n").encode(),
         progress(True, rows=1)),
        ("csv-short", (HEADER + "\n1,2\n").encode(),
         progress(True, rows=1)),
        ("bad-progress-json", cycle_steps(4), b"{bad json"),
        ("progress-not-object", cycle_steps(4), b"[]"),
        ("progress-finished-type", cycle_steps(4),
         json.dumps({"finished": "yes", "steps_rows": 8}).encode()),
        ("progress-steps_rows-type", cycle_steps(4),
         json.dumps({"finished": True, "steps_rows": "8"}).encode()),
        ("progress-steps_rows-mismatch", cycle_steps(4),
         json.dumps({"finished": True, "steps_rows": 999}).encode()),
    ]
    for name, steps, prog in variants:
        with temp_root(f"console_snap_r3_corrupt_{name}_") as tmp:
            bucket = write_bucket(tmp, steps=steps, progress_bytes=prog)
            with ApiServer(tmp) as srv:
                code, headers, text = export(srv.base, what="csv")
            c.ok(code == 500 and "<h1>算不出逐圈数据</h1>" in text
                 and CORRUPT_TEXT in text,
                 f"R3-7 坏数据（{name}）→ 500 固定损坏说明",
                 f"code={code}")
            c.ok(not any(x in text for x in (
                "UnicodeDecodeError", "JSONDecodeError", "steps_rows",
                "secret", str(tmp), "Traceback"))
                 and no_download(headers),
                 f"R3-7 坏数据（{name}）不回显异常/路径无下载头",
                 text[:200])
            c.ok(not (bucket / "collector.lock").exists(),
                 f"R3-7 坏数据（{name}）无锁残留")

    # 指标损坏：probe 抛 ValueError → snapshot_metrics -> data_corrupt -> 500
    with temp_root("console_snap_r3_corrupt_metric_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8))
        orig_soh = probe.soh_preview

        def broken_soh(*a, **k):
            raise ValueError(f"secret {tmp}")

        with ApiServer(tmp) as srv:
            with patch_attr(probe, "soh_preview", broken_soh):
                code, headers, text = export(srv.base, what="csv")
        c.ok(code == 500 and "<h1>算不出逐圈数据</h1>" in text
             and CORRUPT_TEXT in text,
             "R3-7 指标损坏 → 500 固定损坏说明", f"code={code}")
        c.ok("secret" not in text and not has_abs_path(text, tmp)
             and "ValueError" not in text and no_download(headers),
             "R3-7 指标损坏不回显异常/路径无下载头")
        c.ok(not (bucket / "collector.lock").exists(),
             "R3-7 指标损坏无锁残留")
        c.ok(probe.soh_preview is orig_soh, "R3-7 probe 恢复")


def test_r3_empty_cycles_and_compute_errors(c: Checker) -> None:
    # cycles_of 后 cs 空（实际数据：单条 dc 行 group_cycles 返回 None）
    one_row = (HEADER + "\n1,1,1,1,dc,0.0005,0.001,1000\n").encode("utf-8")
    with temp_root("console_snap_r3_emptycyc_") as tmp:
        b1 = write_bucket(
            tmp, channel=CHANNEL, testid="930", steps=one_row,
            progress_bytes=progress(True, rows=1))
        b2 = write_bucket(
            tmp, channel=CHANNEL, testid="931", steps=cycle_steps(4),
            progress_bytes=progress(True, rows=8))
        with ApiServer(tmp) as srv:
            code, h, text = export(srv.base, testid="930", what="csv")
            c.ok(code == 404 and f"<h1>{NO_CYCLES_TEXT}</h1>" in text,
                 "R3-8 cycles_of 后 cs 空 → 404 算不出逐圈",
                 f"code={code}")
            c.ok(no_download(h), "R3-8 无下载头")
            c.ok(not (b1 / "collector.lock").exists(),
                 "R3-8 无锁残留")

            with patch_attr(console, "cycles_of", lambda *a, **k: []):
                code, h, text = export(srv.base, testid="931", what="csv")
            c.ok(code == 404 and f"<h1>{NO_CYCLES_TEXT}</h1>" in text,
                 "R3-8 cycles_of 返回空列表 → 404 算不出逐圈",
                 f"code={code}")

            def boom(*a, **k):
                raise RuntimeError(f"secret {tmp}")

            with patch_attr(console, "cycles_of", boom):
                code, h, text = export(srv.base, testid="931", what="csv")
            c.ok(code == 500 and "<h1>算不出逐圈数据</h1>" in text
                 and COMPUTE_ERROR_TEXT in text,
                 "R3-9 cycles_of 异常 → 500 固定计算错误说明",
                 f"code={code}")
            c.ok("secret" not in text and "RuntimeError" not in text
                 and not has_abs_path(text, tmp) and no_download(h),
                 "R3-9 计算异常不回显异常/路径无下载头")
            c.ok(not (b2 / "collector.lock").exists(),
                 "R3-9 无锁残留")

    # SVG 渲染异常 → 500 固定说明，不产生半截/下载头
    with temp_root("console_snap_r3_svgboom_") as tmp:
        b = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8))
        import figures_mpl
        orig_cls = figures_mpl.MplCycleChart

        class BoomChart:
            def __init__(self, *a, **k):
                raise RuntimeError(f"secret-render {tmp}")

        with ApiServer(tmp) as srv:
            with patch_attr(figures_mpl, "MplCycleChart", BoomChart):
                code, h, text = export(srv.base, what="svg")
        c.ok(code == 500 and "<h1>算不出逐圈数据</h1>" in text
             and COMPUTE_ERROR_TEXT in text,
             "R3-9 SVG 渲染异常 → 500 固定说明",
             f"code={code}")
        c.ok("secret-render" not in text and "RuntimeError" not in text
             and not has_abs_path(text, tmp) and no_download(h)
             and "<svg" not in text,
             "R3-9 SVG 渲染失败无半截/无下载头/不泄路径")
        c.ok(not (b / "collector.lock").exists(), "R3-9 SVG 失败无锁残留")
        c.ok(figures_mpl.MplCycleChart is orig_cls, "R3-9 figures_mpl 恢复")


def test_r3_status_mapping_unit(c: Checker) -> None:
    import dataset_access as da
    with temp_root("console_snap_r3_unit_") as tmp:
        write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8))
        with ApiServer(tmp) as srv:
            expectations = [
                ("snapshot_busy", 503, BUSY_TEXT, "忙碌"),
                ("data_unavailable", 503, UNAVAILABLE_TEXT, "不可用"),
                ("no_steps", 404, NO_CYCLES_TEXT, "无工步"),
                ("data_corrupt", 500, CORRUPT_TEXT, "损坏"),
                ("dataset_not_found", 404, NOT_FOUND_TEXT, "不存在"),
                ("invalid_argument", 404, NOT_FOUND_TEXT, "非法"),
            ]
            for status, want_code, want_text, label in expectations:
                def raiser(*a, _status=status, **k):
                    raise da.DatasetAccessError(_status, f"secret {tmp}")
                with patch_attr(da, "open_snapshot", raiser):
                    code, headers, text = export(srv.base, what="csv")
                extra_ok = True
                if want_code == 500:
                    extra_ok = "<h1>算不出逐圈数据</h1>" in text
                else:
                    extra_ok = f"<h1>{want_text}</h1>" in text
                c.ok(code == want_code and want_text in text and extra_ok,
                     f"R3 状态映射 open_snapshot {status} → {want_code} {label}",
                     f"code={code} body={text[:120]}")
                c.ok("secret" not in text and not has_abs_path(text, tmp)
                     and no_download(headers),
                     f"R3 状态映射 {status} 不泄底层路径/无下载头")

            # 未知状态不得泄露异常：归入固定计算错误 500
            def unknown(*a, **k):
                raise da.DatasetAccessError("mystery_status", f"secret {tmp}")
            with patch_attr(da, "open_snapshot", unknown):
                code, headers, text = export(srv.base, what="csv")
            c.ok(code == 500 and COMPUTE_ERROR_TEXT in text
                 and "mystery_status" not in text and "secret" not in text
                 and no_download(headers),
                 "R3 未知 DatasetAccessError 状态 → 固定 500 不泄底层",
                 f"code={code}")


def main() -> int:
    c = Checker()
    print(BAR)
    print("console 导出快照一致性 / 错误映射测试（批次 3 T1–T3）")
    print(BAR)
    sections = [
        ("T1-1 跨时刻一致性", lambda: test_t1_cross_time_consistency(c)),
        ("T1-2 预存 collector.lock", lambda: test_t1_existing_lock(c)),
        ("T1-3 坏 progress", lambda: test_t1_bad_progress(c)),
        ("R2 CSV 兼容", lambda: test_r2_csv_compat(c)),
        ("R2 SVG 兼容", lambda: test_r2_svg_compat(c)),
        ("R2 真实 244 导出", lambda: test_real_244_export(c)),
        ("快照链 / 旧入口隔离 / 只读一次",
         lambda: test_monkeypatch_old_readers_and_read_once(c)),
        ("R3 manifest/路径优先级", lambda: test_r3_manifest_and_path_priority(c)),
        ("R3 busy/unavailable", lambda: test_r3_busy_and_unavailable(c)),
        ("R3 no_steps/锁优先级", lambda: test_r3_no_steps_and_lock_priority(c)),
        ("R3 data_corrupt", lambda: test_r3_data_corrupt(c)),
        ("R3 cs 空/计算渲染异常",
         lambda: test_r3_empty_cycles_and_compute_errors(c)),
        ("R3 状态映射单元", lambda: test_r3_status_mapping_unit(c)),
    ]
    for name, fn in sections:
        print(f"\n--- {name} ---")
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            c.ok(False, f"测试段 '{name}' 未抛异常",
                 f"{type(exc).__name__}: {exc}")
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
