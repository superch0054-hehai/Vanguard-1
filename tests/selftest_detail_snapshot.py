#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据集详情页（/neware/dataset）只读快照接入测试（批次 5 T1–T3）。

只使用 tests/fixtures/real_244_steps.csv 与系统临时目录里的合成数据，
不依赖 tests/fixtures/dev_data/，不访问网络/设备。

覆盖 R5：
  1. 跨时刻一致性（旧实现读盘多次会混用 v1 soh + v2 曲线/预览）；
  2. 预存 collector.lock 的 busy 固定页与锁保护；
  3. 坏 progress / 坏 steps / 指标损坏 → data_corrupt 固定页且无锁残留；
  4. 旧读盘入口全部隔离、快照四入口各一次、cycles_of 失败降级/generic；
  5. 错误页矩阵（直接函数 + 真实 HTTP）：busy/unavailable/corrupt/generic、
     ID 空/resolve_run None、无目录/no_steps 兼容、no_steps+锁 busy 优先；
  6. 静态 AST：快照四入口、cycles_of(snapshot.canonical_steps, mass_g=MASS_G)、
     无旧读取调用、成功页 DETAIL_CSS 结构保留。
另含真实 244 golden 的详情页关键内容（576 圈 / 77.5 / 无 300 截断 / 无锁残留）。
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

from _bootstrap import ROOT, TEST_DIR  # noqa: E402

import console        # noqa: E402
import data_contract   # noqa: E402
import dataset_access  # noqa: E402
import dataset_info    # noqa: E402
import figures         # noqa: E402
import probe           # noqa: E402
import views_home      # noqa: E402
from ui.css import DETAIL_CSS  # noqa: E402

BAR = "=" * 66
REAL_244 = TEST_DIR / "fixtures" / "real_244_steps.csv"
HEADER = ("startseqid,endseqid,stepid,cycleid,steptype,steptime,"
          "startvolt,endvolt,startcurr,cap,eng,dcir")
CHANNEL = "27-188-10-1"
TESTID = "900"
TITLE = "数据详情暂不可用"
BUSY_TEXT = "数据集正在被采集器写入，请稍后重试。"
UNAVAILABLE_TEXT = "数据集暂时无法读取，请稍后重试。"
CORRUPT_TEXT = "数据文件损坏或格式不正确，无法查看详情。"
GENERIC_TEXT = "数据详情暂时无法使用，请稍后重试。"
LINK_HTML = ('<a class="btn" href="/neware/datasets/neware">'
             '打开数据集页</a>')
POISON_SOH = {
    "available": True, "cycle_count": 185, "cycle_range": [1, 185],
    "capacity_retention_pct": 17.24,
    "coulomb_efficiency_last_pct": 88.88,
    "energy_efficiency_last_pct": 77.77,
    "dcir_growth_pct": 66.66,
    "retention_curve": (
        [{"cycle": 1, "dis_cap": 1.0, "retention_pct": 100.0}]
        + [{"cycle": i, "dis_cap": 0.1, "retention_pct": 10.0}
           for i in range(2, 13)]),
}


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


# ---------------------------------------------------------------------------
# 夹具与工具
# ---------------------------------------------------------------------------

def cycle_steps(cycles: int, *, start: float = 0.0005, step: float = 0.0,
                first_mult: float = 1.0, dcir_start: int = 1000,
                steptime: int = 60000, startcurr: float = 0.0002) -> bytes:
    """合成先充后放的工步层（带详情页工步预览会显示的列）。"""
    lines = [HEADER]
    for i in range(1, cycles + 1):
        dis = start * first_mult if i == 1 else start - step * (i - 1)
        if dis < 0:
            dis = 0.0
        chg = dis * 1.01
        seq = (i - 1) * 2
        lines.append(
            f"{seq + 1},{seq + 1},1,{i},cc,{steptime},0.3,3.2,"
            f"{startcurr!r},{chg!r},{chg * 2!r},0")
        lines.append(
            f"{seq + 2},{seq + 2},2,{i},dc,{steptime},3.1,0.5,"
            f"{-startcurr!r},{dis!r},{dis * 2!r},{dcir_start + i}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def progress(finished=None, *, rows: int | None = None) -> bytes:
    payload: dict = {}
    if finished is not None:
        payload["finished"] = finished
    if rows is not None:
        payload["steps_rows"] = rows
    return json.dumps(payload).encode("utf-8")


def write_bucket(root: Path, *, channel: str = CHANNEL, testid: str = TESTID,
                 steps: bytes | None = None,
                 progress_bytes: bytes | None = None,
                 manifest: bool = True, make_dir: bool = True,
                 lock: bytes | None = None, soh: dict | None = None,
                 dir_override: str | None = None, step_count: int = 12,
                 detail_count: int = 5,
                 barcode: str = "D:detail-fixture") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    bucket = root / f"channel={channel}" / f"testid={testid}"
    if make_dir:
        bucket.mkdir(parents=True, exist_ok=True)
        if steps is not None:
            (bucket / "steps.csv").write_bytes(steps)
        if progress_bytes is not None:
            (bucket / "progress.json").write_bytes(progress_bytes)
        if lock is not None:
            (bucket / "collector.lock").write_bytes(lock)
    elif lock is not None:
        # make_dir=False 的锁夹具不建桶（调用方自己保证）
        pass
    if manifest:
        rec = {
            "key": f"{channel}|{testid}", "channel": channel,
            "devtype": 27, "devtype_name": "BTS85", "devid": 188,
            "subdevid": 10, "chlid": 1, "testid": testid,
            "barcode": barcode,
            "collected_at": "2026-12-17T00:00:00",
            "upload_complete": True, "step_count": step_count,
            "detail_count": detail_count,
            "dir": dir_override or f"channel={channel}/testid={testid}",
            "parser_version": "collector 1.0",
        }
        if soh is not None:
            rec["soh"] = soh
        with (root / "manifest.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return bucket


def load_rec(root: Path, channel: str = CHANNEL,
             testid: str = TESTID) -> dict | None:
    for rec in dataset_info.load_manifest(root):
        if (str(rec.get("channel")) == channel
                and str(rec.get("testid")) == testid):
            return rec
    return None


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


def _boom(*args, **kwargs):
    raise AssertionError("old disk reader must not be called")


def has_abs_path(text: str, root: Path | None = None) -> bool:
    s = str(text)
    if root is not None:
        for v in {str(root), str(root.resolve())}:
            if v and (v.lower() in s.lower()
                      or v.replace("\\", "/").lower()
                      in s.replace("\\", "/").lower()):
                return True
    return bool(re.search(r"(?i)\b[a-z]:[\\/]", s))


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
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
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


def http_get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def dataset_url(base: str, channel: str = CHANNEL,
                testid: str = TESTID) -> str:
    qs = urllib.parse.urlencode({"channel": channel, "testid": testid})
    return base + "/neware/dataset?" + qs


def _visible(html: str) -> str:
    t = re.sub(r"<style[\s\S]*?</style>", "", html)
    return re.sub(r"<script[\s\S]*?</script>", "", t)


def _main(html: str) -> str:
    m = re.search(r'<main class="ui-main">([\s\S]*?)</main>', html)
    return m.group(1) if m else ""


def _main_option(html: str) -> dict | None:
    for line in html.splitlines():
        s = line.strip()
        if s.startswith("const mainOption ="):
            raw = s[len("const mainOption ="):].strip().rstrip(";")
            try:
                return json.loads(raw)
            except ValueError:
                return None
    return None


def _preview_section(html: str) -> str:
    try:
        start = html.index("<h2>这个测试做了什么</h2>")
        end = html.index("<h2>导出", start)
    except ValueError:
        return ""
    return html[start:end]


def _preview_row_count(section: str) -> int:
    return len(re.findall(r"<tr><td>(\d+)</td>", section))


def check_error_page(c: Checker, html: str, text: str, label: str, *,
                     root: Path | None = None, rec: dict | None = None,
                     extra_secret: tuple = ()) -> None:
    c.ok(isinstance(html, str) and html.startswith("<!doctype html>"),
         f"{label} 返回固定整页 HTML")
    c.ok(html.count("<html") == 1 and html.count("<body") == 1
         and html.rstrip().endswith("</html>"),
         f"{label} 无半页（单 html/body 且闭合）")
    c.ok(f"<title>{TITLE} · " in html, f"{label} 固定页面标题")
    c.ok(f"<h1>{TITLE}</h1>" in html, f"{label} 固定 h1 为「{TITLE}」")
    c.ok(text in html, f"{label} 固定文案：{text}")
    c.ok(LINK_HTML in html, f"{label} 有「打开数据集页」btn 链接")
    c.ok('class="banner"' in html and 'class="btn"' in html,
         f"{label} 使用 banner/btn")
    c.ok('class="ui-topbar"' in html and 'class="ui-rail"' in html
         and '<footer class="ui-foot">' in html,
         f"{label} 套平台外壳（顶栏/侧栏/footer）")
    c.ok(DETAIL_CSS in html, f"{label} 带 DETAIL_CSS")
    c.ok("/assets/ui/app.css" in html
         and html.index("/assets/ui/app.css") < html.index(DETAIL_CSS),
         f"{label} DETAIL_CSS 在 app.css 之后")
    body = _main(html)
    c.ok(bool(body), f"{label} 有 <main class=\"ui-main\"> 主体")
    c.ok("<h1>数据集详情</h1>" not in html
         and "容量保持率" not in _visible(html)
         and "循环数范围" not in _visible(html)
         and "这个测试做了什么" not in _visible(html),
         f"{label} 无成功页 h1/指标/工步预览")
    visible = _visible(html)
    c.ok(all(x not in visible for x in (
        "mainOption", "ch-main", "ch-dcir", "data-series=",
        "echarts.min.js", "chart-panel", "dataset-table-scroll")),
        f"{label} 无图表脚本/容器元素")
    c.ok("<table" not in body and "class=\"muted\"" not in body,
         f"{label} 主体无成功页表格/数据标签")
    c.ok("style=" not in html and "<style" not in body,
         f"{label} 无内联样式")
    if rec is not None:
        chan = str(rec.get("channel") or "")
        tid = str(rec.get("testid") or "")
        barcode = str(rec.get("barcode") or "")
        if chan:
            c.ok(chan not in html, f"{label} 不泄漏通道 {chan}")
        if tid:
            c.ok(tid not in body, f"{label} 不泄漏 testid {tid}")
        if barcode:
            c.ok(barcode not in html, f"{label} 不泄漏条码")
    if root is not None:
        c.ok(not has_abs_path(html, root), f"{label} 不泄漏绝对路径")
    for s in extra_secret:
        if s:
            c.ok(str(s) not in html, f"{label} 不泄漏异常/秘密 {s}")
    c.ok(not any(x in html for x in (
        "Traceback", "PermissionError", "UnicodeDecodeError",
        "JSONDecodeError", "RuntimeError", "DatasetAccessError",
        "snapshot_busy", "data_unavailable", "data_corrupt")),
        f"{label} 不回显异常类型/状态原文")


# ---------------------------------------------------------------------------
# R5-1 跨时刻一致性
# ---------------------------------------------------------------------------

def test_t1_cross_time_consistency(c: Checker) -> None:
    v1_steps = cycle_steps(6, start=0.0005, step=0.0, steptime=60000,
                           dcir_start=1000)
    v1_prog = progress(True, rows=12)
    v2_steps = cycle_steps(5, start=0.0004, step=0.0, steptime=1000,
                           dcir_start=2000)
    v2_prog = progress(False, rows=10)
    with temp_root("detail_snap_cross_") as tmp:
        bucket = write_bucket(
            tmp, steps=v1_steps, progress_bytes=v1_prog,
            soh=POISON_SOH, step_count=12)
        rec = load_rec(tmp)
        c.ok(rec is not None, "T1-1 夹具 manifest 记录在")
        if rec is None:
            return
        orig_resolve_soh = views_home.resolve_soh
        swaps = {"n": 0}

        def resolve_then_swap(root, record):
            result = orig_resolve_soh(root, record)
            if swaps["n"] == 0:
                swaps["n"] += 1
                (bucket / "steps.csv").write_bytes(v2_steps)
                (bucket / "progress.json").write_bytes(v2_prog)
            return result

        try:
            with patch_attr(views_home, "resolve_soh", resolve_then_swap):
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            c.ok(False, "T1-1 首次读后换盘仍能渲染成功页",
                 f"{type(exc).__name__}: {exc}")
            return
        c.ok("<h1>数据集详情</h1>" in html, "T1-1 成功页渲染")
        c.ok("<td>循环数</td><td><b>6</b></td>" in html,
             "T1-1 ★ 指标全为 v1：6 圈（不是 v2 的 5/4 圈）")
        c.ok("循环数范围 1 → 6" in html, "T1-1 ★ 圈数范围全为 v1：1 → 6")
        c.ok("<td>容量保持率</td><td><b>100.0 %</b></td>" in html,
             "T1-1 ★ 保持率全为 v1：第 4 圈基准→100.0 %")
        opt = _main_option(html)
        cap = (opt or {}).get("series", [{}])[0].get("data", [])
        c.ok([pt[0] for pt in cap] == [1, 2, 3, 4, 5, 6],
             "T1-1 ★ 曲线全为 v1 圈号 1..6（旧混入 v2 5 圈的末圈）",
             str([pt[0] for pt in cap]))
        expected = round(0.0005 * 1000 / figures.MASS_G, 6)
        v2_value = round(0.0004 * 1000 / figures.MASS_G, 6)
        c.ok(bool(cap) and expected != v2_value
             and all(pt[1] == expected for pt in cap),
             "T1-1 ★ 曲线容量全为 v1 数值（不混 v2 容量）",
             f"expected={expected} v2={v2_value} got={cap[:2]}")
        prev = _preview_section(html)
        c.ok(_preview_row_count(prev) == 12,
             "T1-1 ★ 工步预览全为 v1 的 12 行（旧混入 v2 的 10 行）",
             str(_preview_row_count(prev)))
        c.ok("这里只列前 12 个" in prev and "1 分 0 秒" in prev
             and "1 秒" not in prev,
             "T1-1 ★ 工步预览内容/总数均为 v1（时长 60 秒，不是 v2 的 1 秒）")
        c.ok("<b>185</b>" not in html and "17.24 %" not in html,
             "T1-1 成功路径不回落 manifest 缓存 soh")
        c.ok(not (bucket / "collector.lock").exists(),
             "T1-1 成功渲染后无锁残留")


# ---------------------------------------------------------------------------
# R5-2 预存锁 busy
# ---------------------------------------------------------------------------

def test_t1_existing_lock(c: Checker) -> None:
    lock_bytes = b"writer-pid-4321"
    with temp_root("detail_snap_lock_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            lock=lock_bytes, soh=POISON_SOH, step_count=8)
        rec = load_rec(tmp)
        c.ok(rec is not None, "T1-2 夹具 manifest 记录在")
        if rec is None:
            return
        try:
            html = views_home.render_dataset(tmp, rec).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            c.ok(False, "T1-2 预存锁时返回固定 busy 页",
                 f"{type(exc).__name__}: {exc}")
            return
        check_error_page(c, html, BUSY_TEXT, "T1-2 busy", root=tmp, rec=rec)
        c.ok((bucket / "collector.lock").read_bytes() == lock_bytes,
             "T1-2 ★ 预存锁字节原样保留")
        c.ok(sorted(p.name for p in bucket.iterdir())
             == ["collector.lock", "progress.json", "steps.csv"],
             "T1-2 桶内无本次新增/残留文件",
             str(sorted(p.name for p in bucket.iterdir())))


# ---------------------------------------------------------------------------
# R5-3 坏 progress / 坏 steps / 指标损坏
# ---------------------------------------------------------------------------

def test_t1_bad_progress_and_steps(c: Checker) -> None:
    bad_progress_variants = [
        ("bad-json", b"{bad json"),
        ("not-object", b"[]"),
        ("finished-not-bool", json.dumps({"finished": "yes"}).encode()),
        ("steps_rows-mismatch", json.dumps(
            {"finished": True, "steps_rows": 999}).encode()),
    ]
    for name, prog in bad_progress_variants:
        with temp_root(f"detail_snap_badprog_{name}_") as tmp:
            bucket = write_bucket(
                tmp, steps=cycle_steps(4), progress_bytes=prog,
                soh=POISON_SOH, step_count=8)
            rec = load_rec(tmp)
            try:
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, f"T1-3 坏 progress（{name}）返回 corrupt 页",
                     f"{type(exc).__name__}: {exc}")
                continue
            check_error_page(c, html, CORRUPT_TEXT,
                             f"T1-3 bad-progress-{name}", root=tmp, rec=rec)
            c.ok(not (bucket / "collector.lock").exists(),
                 f"T1-3 坏 progress（{name}）无锁残留")

    bad_steps_variants = [
        ("decode", b"\xff\xfe,\n"),
        ("nul", (HEADER + "\n1,1,1,1,cc,1,0,0,0,0.001,0.001,0\x00\n").encode()),
        ("short-row", (HEADER + "\n1,2\n").encode()),
        ("extra-fields", (HEADER + "\n1,1,1,1,cc,1,0,0,0,0.001,0.001,0,9\n")
         .encode()),
        ("bad-quote", (HEADER + '\n1,1,1,1,cc,1,0,0,0,"bad\n').encode()),
    ]
    for name, steps in bad_steps_variants:
        with temp_root(f"detail_snap_badsteps_{name}_") as tmp:
            bucket = write_bucket(
                tmp, steps=steps, progress_bytes=progress(True, rows=8),
                soh=POISON_SOH, step_count=8)
            rec = load_rec(tmp)
            try:
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, f"T1-3 坏 steps（{name}）返回 corrupt 页",
                     f"{type(exc).__name__}: {exc}")
                continue
            check_error_page(c, html, CORRUPT_TEXT,
                             f"T1-3 bad-steps-{name}", root=tmp, rec=rec,
                             extra_secret=("secret",))
            c.ok(not (bucket / "collector.lock").exists(),
                 f"T1-3 坏 steps（{name}）无锁残留")

    # 指标损坏：probe.soh_preview 抛 ValueError -> snapshot_metrics -> data_corrupt
    with temp_root("detail_snap_badmetrics_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            soh=POISON_SOH, step_count=8)
        rec = load_rec(tmp)
        orig_soh = probe.soh_preview

        def broken_soh(*a, **k):
            raise ValueError(f"secret-value {tmp}")

        try:
            with patch_attr(probe, "soh_preview", broken_soh):
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            c.ok(False, "T1-3 指标损坏返回 corrupt 页",
                 f"{type(exc).__name__}: {exc}")
        else:
            check_error_page(c, html, CORRUPT_TEXT, "T1-3 bad-metrics",
                             root=tmp, rec=rec,
                             extra_secret=("secret-value", "ValueError"))
            c.ok(not (bucket / "collector.lock").exists(),
                 "T1-3 指标损坏无锁残留")
        c.ok(probe.soh_preview is orig_soh, "T1-3 probe.soh_preview 已恢复")


# ---------------------------------------------------------------------------
# R5-4 旧入口隔离 / 快照四入口各一次 / cycles_of 降级与 generic
# ---------------------------------------------------------------------------

def _snapshot_calls_with(rec: dict, root: Path, fn):
    calls = {"dataset_id": 0, "resolve": 0, "open": 0, "metrics": 0}
    orig_ds_id = data_contract.dataset_id_for_record
    orig_resolve = dataset_access.resolve_run
    orig_open = dataset_access.open_snapshot
    orig_metrics = dataset_access.snapshot_metrics

    def spy_ds_id(rec, devices=None):
        # 只计 render_dataset 的直接调用（resolve_run 内部 resolve_dataset
        # 也会带 devices=... 调用一次，不算详情页自己的入口）。
        if devices is None:
            calls["dataset_id"] += 1
        return orig_ds_id(rec, devices=devices) if devices is not None else orig_ds_id(rec)

    def spy_resolve(root_arg, dataset_id):
        calls["resolve"] += 1
        return orig_resolve(root_arg, dataset_id)

    def spy_open(run):
        calls["open"] += 1
        return orig_open(run)

    def spy_metrics(snapshot):
        calls["metrics"] += 1
        return orig_metrics(snapshot)

    with patch_attr(data_contract, "dataset_id_for_record", spy_ds_id), \
            patch_attr(dataset_access, "resolve_run", spy_resolve), \
            patch_attr(dataset_access, "open_snapshot", spy_open), \
            patch_attr(dataset_access, "snapshot_metrics", spy_metrics):
        result = fn()
    return result, calls


def test_t1_old_readers_isolated(c: Checker) -> None:
    with temp_root("detail_snap_isolate_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            soh=POISON_SOH, step_count=8)
        rec = load_rec(tmp)
        c.ok(rec is not None, "T1-4 夹具 manifest 记录在")
        if rec is None:
            return

        targets = [
            (dataset_info, "resolve_soh"),
            (dataset_info, "load_steps"),
            (dataset_info, "bucket_finished"),
            (dataset_info, "steps_preview"),
            (probe, "bucket_finished"),
            (figures, "load_steps"),
        ]
        # views_home 仍然存在的旧绑定（render_home 还会用到 resolve_soh）
        for name in ("resolve_soh", "load_steps", "bucket_finished",
                     "steps_preview"):
            if hasattr(views_home, name):
                targets.append((views_home, name))
        for obj, name in targets:
            label = f"{getattr(obj, '__name__', obj)}.{name}"
            try:
                with patch_attr(obj, name, _boom):
                    html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, f"T1-4 旧入口 {label} 抛错时新实现仍成功",
                     f"{type(exc).__name__}: {exc}")
                continue
            opt = _main_option(html)
            c.ok("<h1>数据集详情</h1>" in html and opt is not None
                 and "<b>4</b>" in html,
                 f"T1-4 旧入口 {label} 抛错时新实现仍成功",
                 f"opt={bool(opt)}")
        c.ok(not (bucket / "collector.lock").exists(),
             "T1-4 旧入口抛错循环后无锁残留")

        # 单次 render_dataset 的快照四入口各 1 次；cycles_of 吃到 snapshot.canonical_steps
        seen = {"cycles": 0, "steps_len": None, "mass_g": None}
        orig_cycles = views_home.cycles_of
        snap_holder = {}
        orig_open = dataset_access.open_snapshot

        def spy_open(run):
            snap = orig_open(run)
            snap_holder["snapshot"] = snap
            return snap

        def spy_cycles(steps, *a, **k):
            seen["cycles"] += 1
            seen["steps"] = steps
            seen["mass_g"] = k.get("mass_g")
            return orig_cycles(steps, *a, **k)

        with patch_attr(views_home, "cycles_of", spy_cycles), \
                patch_attr(dataset_access, "open_snapshot", spy_open):
            html, calls = _snapshot_calls_with(
                rec, tmp, lambda: views_home.render_dataset(tmp, rec).decode(
                    "utf-8"))
        c.ok(calls == {"dataset_id": 1, "resolve": 1, "open": 1,
                       "metrics": 1},
             "T1-4 ★ 单次 render_dataset：dataset_id(直调)/resolve/open/metrics 各 1 次",
             str(calls))
        c.ok(seen["cycles"] == 1 and seen["mass_g"] == figures.MASS_G
             and "snapshot" in snap_holder
             and seen.get("steps") is snap_holder["snapshot"].canonical_steps,
             "T1-4 ★ cycles_of 只调用 1 次且参数是 snapshot.canonical_steps / mass_g=MASS_G",
             f"cycles={seen['cycles']} mass_g={seen['mass_g']}")
        c.ok("<h1>数据集详情</h1>" in html and _main_option(html) is not None,
             "T1-4 快照调用后成功页仍带图表")

        # cycles_of OSError/ValueError/TypeError -> cs=[] 降级（仍显示指标）
        for exc_type in (OSError, ValueError, TypeError):
            def boom_cycles(*a, _t=exc_type, **k):
                raise _t(f"secret-{_t.__name__} {tmp}")

            with patch_attr(views_home, "cycles_of", boom_cycles):
                try:
                    html = views_home.render_dataset(tmp, rec).decode("utf-8")
                except Exception as exc:  # noqa: BLE001
                    c.ok(False,
                         f"T1-4 cycles_of 抛 {exc_type.__name__} 降级 cs=[]",
                         f"{type(exc).__name__}: {exc}")
                    continue
            c.ok(TITLE not in html and "<h1>数据集详情</h1>" in html
                 and "暂无有效逐圈数据" in html
                 and "mainOption" not in html
                 and "<td>循环数</td><td><b>4</b></td>" in html,
                 f"T1-4 ★ cycles_of {exc_type.__name__}→cs=[] 降级仍显示指标",
                 f"title={TITLE in html}")
        c.ok(not (bucket / "collector.lock").exists(),
             "T1-4 cycles_of 降级后无锁残留")

        # cycles_of 其他异常 -> generic 固定错误页
        def runtime_cycles(*a, **k):
            raise RuntimeError(f"secret-runtime {tmp}")

        with patch_attr(views_home, "cycles_of", runtime_cycles):
            try:
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, "T1-4 cycles_of 其他异常返回 generic 错误页",
                     f"{type(exc).__name__}: {exc}")
            else:
                check_error_page(c, html, GENERIC_TEXT,
                                 "T1-4 cycles_of-runtime", root=tmp, rec=rec,
                                 extra_secret=("secret-runtime",
                                               "RuntimeError"))
        c.ok(not (bucket / "collector.lock").exists(),
             "T1-4 cycles_of 其他异常后无锁残留")


# ---------------------------------------------------------------------------
# R5-5 / R2 错误页矩阵 + 降级兼容（直接函数）
# ---------------------------------------------------------------------------

def test_r3_error_matrix_direct(c: Checker) -> None:
    with temp_root("detail_snap_matrix_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            soh=POISON_SOH, step_count=8)
        rec = load_rec(tmp)

        def run_patch_patch(label, text, targets, secret=None):
            """targets: list[(obj, name, replacement)]"""
            from contextlib import ExitStack
            try:
                with ExitStack() as stack:
                    for obj, name, value in targets:
                        stack.enter_context(patch_attr(obj, name, value))
                    html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, f"R3 {label} 返回固定错误页",
                     f"{type(exc).__name__}: {exc}")
                return
            check_error_page(c, html, text, f"R3 {label}", root=tmp, rec=rec,
                             extra_secret=(secret,) if secret else ())
            c.ok(not (bucket / "collector.lock").exists(),
                 f"R3 {label} 无本次锁残留")

        # ID 空 / resolve_run None -> unavailable，不回落缓存
        run_patch_patch(
            "id-empty->unavailable", UNAVAILABLE_TEXT,
            [(data_contract, "dataset_id_for_record", lambda *a, **k: "")])
        run_patch_patch(
            "resolve-none->unavailable", UNAVAILABLE_TEXT,
            [(dataset_access, "resolve_run", lambda *a, **k: None)])

        # 权限/IO 读取失败 -> data_unavailable
        spath = bucket / "steps.csv"
        orig_read = Path.read_bytes

        def deny_steps(self):
            if self == spath:
                raise PermissionError(f"secret-perm {tmp}")
            return orig_read(self)

        run_patch_patch(
            "permission->unavailable", UNAVAILABLE_TEXT,
            [(Path, "read_bytes", deny_steps)], secret="secret-perm")

        # DatasetAccessError -> 固定映射
        da = dataset_access
        for status, text, label in (
                ("snapshot_busy", BUSY_TEXT, "busy-status"),
                ("data_unavailable", UNAVAILABLE_TEXT, "unavailable-status"),
                ("data_corrupt", CORRUPT_TEXT, "corrupt-status"),
                ("mystery_status", GENERIC_TEXT, "unknown-status")):
            def raiser(*a, _s=status, **k):
                raise da.DatasetAccessError(_s, f"secret-{_s} {tmp}")
            run_patch_patch(
                f"{label} via open_snapshot", text,
                [(da, "open_snapshot", raiser)], secret="secret-")

        # snapshot_metrics 的 DatasetAccessError(corrupt) / 未知状态
        def metrics_corrupt(*a, **k):
            raise da.DatasetAccessError("data_corrupt", f"secret-m {tmp}")
        run_patch_patch(
            "metrics-corrupt", CORRUPT_TEXT,
            [(da, "snapshot_metrics", metrics_corrupt)], secret="secret-m")

        # 外部异常（非 DatasetAccessError）-> generic
        def runtime_open(*a, **k):
            raise RuntimeError(f"secret-open {tmp}")
        run_patch_patch(
            "open_runtime->generic", GENERIC_TEXT,
            [(da, "open_snapshot", runtime_open)], secret="secret-open")

        def runtime_resolve(*a, **k):
            raise RuntimeError(f"secret-resolve {tmp}")
        run_patch_patch(
            "resolve_runtime->generic", GENERIC_TEXT,
            [(da, "resolve_run", runtime_resolve)], secret="secret-resolve")

        def runtime_dsid(*a, **k):
            raise RuntimeError(f"secret-dsid {tmp}")
        run_patch_patch(
            "dataset_id_runtime->generic", GENERIC_TEXT,
            [(data_contract, "dataset_id_for_record", runtime_dsid)],
            secret="secret-dsid")

        # resolve_run 抛 DatasetAccessError 已知状态同样映射
        def resolve_unavail(*a, **k):
            raise da.DatasetAccessError("data_unavailable",
                                        f"secret-ru {tmp}")
        run_patch_patch(
            "resolve_DatasetAccessError->unavailable", UNAVAILABLE_TEXT,
            [(da, "resolve_run", resolve_unavail)], secret="secret-ru")

        # cycles_of 抛其他异常 -> generic
        def runtime_cycles(*a, **k):
            raise RuntimeError(f"secret-cyc {tmp}")
        run_patch_patch(
            "cycles_runtime->generic", GENERIC_TEXT,
            [(views_home, "cycles_of", runtime_cycles)], secret="secret-cyc")


def test_r2_fallback_compat(c: Checker) -> None:
    # ① ddir None：旧缓存无目录页，不进入快照链
    with temp_root("detail_snap_nodir_") as tmp:
        write_bucket(tmp, make_dir=False, soh=POISON_SOH, testid="9996")
        rec = load_rec(tmp, testid="9996")
        c.ok(rec is not None, "R2 无目录夹具记录在")
        if rec is None:
            return
        with patch_attr(data_contract, "dataset_id_for_record", _boom), \
                patch_attr(dataset_access, "resolve_run", _boom), \
                patch_attr(dataset_access, "open_snapshot", _boom), \
                patch_attr(dataset_access, "snapshot_metrics", _boom):
            try:
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, "R2 无目录走旧缓存无目录页（不进快照链）",
                     f"{type(exc).__name__}: {exc}")
                return
        c.ok("<h1>数据集详情</h1>" in html and TITLE not in html,
             "R2 无目录返回旧详情页（不是错误页）")
        c.ok("本地数据目录不存在" in html, "R2 无目录保留原文案")
        c.ok("<td>循环数</td><td><b>185</b></td>" in html
             and "17.24 %" in html,
             "R2 无目录用 rec 缓存 soh（185 圈 / 17.24 %）")
        c.ok("第 1 圈是化成（预充）循环" in html and "10.0 倍" in html,
             "R2 无目录缓存 soh 的化成警告保留")
        c.ok("mainOption" not in html and "找不到 steps.csv。" in html
             and "找不到数据集目录。" in html,
             "R2 无目录空图/空工步/空文件列表原文案")
        c.ok(not (tmp / "channel=27-188-10-1" / "testid=9996"
                  / "collector.lock").exists(),
             "R2 无目录不建桶/不建锁")

    # ② no_steps（缺 steps / 空 / 仅表头）→ 旧空图降级，保留 ddir 文件列表
    no_steps_variants = [
        ("missing", None, progress(True, rows=0)),
        ("empty", b"", b"{bad progress"),        # 不解析 progress
        ("header-only", (HEADER + "\n").encode(), progress(True, rows=0)),
    ]
    for name, steps, prog in no_steps_variants:
        with temp_root(f"detail_snap_nosteps_{name}_") as tmp:
            bucket = write_bucket(
                tmp, steps=steps, progress_bytes=prog, soh=POISON_SOH,
                step_count=8)
            (bucket / "detail.csv").write_text(
                "seqid,volt,curr\n1,0.49,0.0002\n", encoding="utf-8")
            rec = load_rec(tmp)
            try:
                html = views_home.render_dataset(tmp, rec).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                c.ok(False, f"R2 no_steps（{name}）旧空图降级",
                     f"{type(exc).__name__}: {exc}")
                continue
            c.ok("<h1>数据集详情</h1>" in html and TITLE not in html,
                 f"R2 no_steps（{name}）返回旧空图页（不是错误页）")
            c.ok("暂无有效逐圈数据" in html and "找不到 steps.csv。" in html,
                 f"R2 no_steps（{name}）保留空图文案")
            c.ok("<td>循环数</td><td><b>185</b></td>" in html
                 and "17.24 %" in html,
                 f"R2 no_steps（{name}）用 rec 缓存 soh")
            c.ok("<code>detail.csv</code>" in html,
                 f"R2 no_steps（{name}）保留 ddir 文件列表")
            c.ok("mainOption" not in html,
                 f"R2 no_steps（{name}）不生成图表脚本")
            c.ok(not (bucket / "collector.lock").exists(),
                 f"R2 no_steps（{name}）无锁残留")

    # ③ no_steps + 预存锁 -> busy 优先
    with temp_root("detail_snap_nosteps_busy_") as tmp:
        lock_bytes = b"writer-pid-7777"
        bucket = write_bucket(
            tmp, steps=(HEADER + "\n").encode(),
            progress_bytes=progress(True, rows=0), lock=lock_bytes,
            soh=POISON_SOH, testid="9995")
        rec = load_rec(tmp, testid="9995")
        try:
            html = views_home.render_dataset(tmp, rec).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            c.ok(False, "R2 no_steps+锁 busy 优先",
                 f"{type(exc).__name__}: {exc}")
        else:
            check_error_page(c, html, BUSY_TEXT, "R2 no-steps-busy",
                             root=tmp, rec=rec)
            c.ok((bucket / "collector.lock").read_bytes() == lock_bytes,
                 "R2 no_steps+锁：预存锁字节不变")


# ---------------------------------------------------------------------------
# R5-5 真实 HTTP /neware/dataset
# ---------------------------------------------------------------------------

def test_r3_http_routes(c: Checker) -> None:
    # 成功路由 + 与直接函数输出字节一致
    with temp_root("detail_snap_http_ok_") as tmp:
        write_bucket(tmp, steps=cycle_steps(4),
                     progress_bytes=progress(True, rows=8), step_count=8)
        rec = load_rec(tmp)
        direct = views_home.render_dataset(tmp, rec)
        with ApiServer(tmp) as srv:
            code, text = http_get(dataset_url(srv.base))
        c.ok(code == 200 and "<h1>数据集详情</h1>" in text
             and _main_option(text) is not None,
             "R5 HTTP 成功详情页 200", str(code))
        c.ok(text == direct.decode("utf-8"),
             "R5 HTTP 成功页与直接 render_dataset 字节一致")

    # busy
    with temp_root("detail_snap_http_busy_") as tmp:
        lock_bytes = b"writer-pid-8888"
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=progress(True, rows=8),
            lock=lock_bytes, soh=POISON_SOH, testid="9901")
        rec = load_rec(tmp, testid="9901")
        with ApiServer(tmp) as srv:
            code, text = http_get(dataset_url(srv.base, testid="9901"))
        c.ok(code == 200, "R5 HTTP busy 仍 200", str(code))
        check_error_page(c, text, BUSY_TEXT, "R5 HTTP busy", root=tmp,
                         rec=rec)
        c.ok((bucket / "collector.lock").read_bytes() == lock_bytes,
             "R5 HTTP busy 预存锁保留")

    # corrupt（坏 progress）
    with temp_root("detail_snap_http_corrupt_") as tmp:
        bucket = write_bucket(
            tmp, steps=cycle_steps(4), progress_bytes=b"{bad json",
            soh=POISON_SOH, testid="9902")
        rec = load_rec(tmp, testid="9902")
        with ApiServer(tmp) as srv:
            code, text = http_get(dataset_url(srv.base, testid="9902"))
        c.ok(code == 200, "R5 HTTP corrupt 仍 200", str(code))
        check_error_page(c, text, CORRUPT_TEXT, "R5 HTTP corrupt", root=tmp,
                         rec=rec)
        c.ok(not (bucket / "collector.lock").exists(),
             "R5 HTTP corrupt 无锁残留")

    # unavailable（resolve_run None）
    with temp_root("detail_snap_http_unavail_") as tmp:
        write_bucket(tmp, steps=cycle_steps(4),
                     progress_bytes=progress(True, rows=8),
                     soh=POISON_SOH, testid="9903")
        rec = load_rec(tmp, testid="9903")
        with ApiServer(tmp) as srv:
            with patch_attr(dataset_access, "resolve_run",
                            lambda *a, **k: None):
                code, text = http_get(dataset_url(srv.base, testid="9903"))
        c.ok(code == 200, "R5 HTTP unavailable 仍 200", str(code))
        check_error_page(c, text, UNAVAILABLE_TEXT, "R5 HTTP unavailable",
                         root=tmp, rec=rec)

    # generic（open_snapshot 外部异常）
    with temp_root("detail_snap_http_generic_") as tmp:
        write_bucket(tmp, steps=cycle_steps(4),
                     progress_bytes=progress(True, rows=8),
                     soh=POISON_SOH, testid="9904")
        rec = load_rec(tmp, testid="9904")
        with ApiServer(tmp) as srv:
            def boom_open(*a, **k):
                raise RuntimeError(f"secret-http {tmp}")
            with patch_attr(dataset_access, "open_snapshot", boom_open):
                code, text = http_get(dataset_url(srv.base, testid="9904"))
        c.ok(code == 200, "R5 HTTP generic 仍 200", str(code))
        check_error_page(c, text, GENERIC_TEXT, "R5 HTTP generic", root=tmp,
                         rec=rec, extra_secret=("secret-http",))

    # 无目录 + HTTP 仍为旧详情页；缺失数据集仍 404
    with temp_root("detail_snap_http_nodir_") as tmp:
        write_bucket(tmp, make_dir=False, soh=POISON_SOH, testid="9905")
        rec = load_rec(tmp, testid="9905")
        with ApiServer(tmp) as srv:
            code, text = http_get(dataset_url(srv.base, testid="9905"))
            miss_code, miss_text = http_get(
                dataset_url(srv.base, channel="x", testid="y"))
        c.ok(code == 200 and "本地数据目录不存在" in text
             and "<h1>数据集详情</h1>" in text,
             "R5 HTTP 无目录仍 200 旧详情页", str(code))
        c.ok(miss_code == 404 and "没有这个数据集" in miss_text,
             "R5 HTTP 缺失数据集仍 404（show_dataset 未改）", str(miss_code))


# ---------------------------------------------------------------------------
# R5-6 静态 / AST
# ---------------------------------------------------------------------------

def test_static_ast(c: Checker) -> None:
    src = (ROOT / "app" / "views_home.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    def chain(node):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
        return ".".join(reversed(parts))

    fn = next((n for n in tree.body
               if isinstance(n, ast.FunctionDef)
               and n.name == "render_dataset"), None)
    c.ok(fn is not None, "R5-6 views_home.render_dataset 存在")
    if fn is None:
        return
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
    call_chains = [chain(n.func) for n in calls]
    call_names = [n.func.id for n in calls if isinstance(n.func, ast.Name)]

    for entry in ("data_contract.dataset_id_for_record",
                  "dataset_access.resolve_run",
                  "dataset_access.open_snapshot",
                  "dataset_access.snapshot_metrics"):
        c.ok(entry in call_chains,
             f"R5-6 render_dataset 调用快照入口 {entry}（经模块属性）")
    c.ok(call_chains.count("find_dataset_dirs") == 1,
         "R5-6 render_dataset 只调用一次 find_dataset_dirs",
         str(call_chains.count("find_dataset_dirs")))
    for banned in ("resolve_soh", "load_steps", "bucket_finished",
                   "steps_preview"):
        c.ok(banned not in call_names,
             f"R5-6 render_dataset 无旧读取调用 {banned}")
        c.ok(not any(c.endswith("." + banned) for c in call_chains),
             f"R5-6 render_dataset 无旧读取属性调用 .{banned}")

    cycles_calls = [n for n in calls
                    if isinstance(n.func, ast.Name)
                    and n.func.id == "cycles_of"]
    c.ok(len(cycles_calls) == 1,
         "R5-6 render_dataset 有且仅有一次 cycles_of 调用",
         str(len(cycles_calls)))
    if cycles_calls:
        cc = cycles_calls[0]
        c.ok(bool(cc.args) and isinstance(cc.args[0], ast.Attribute)
             and chain(cc.args[0]) == "snapshot.canonical_steps",
             "R5-6 cycles_of 第一个参数是 snapshot.canonical_steps")
        c.ok(any(kw.arg == "mass_g" and chain(kw.value) == "MASS_G"
                 for kw in cc.keywords),
             "R5-6 cycles_of 保留 mass_g=MASS_G")

    slices = [n for n in ast.walk(fn)
              if isinstance(n, ast.Subscript)
              and chain(n.value) == "snapshot.steps"
              and isinstance(n.slice, ast.Slice)
              and chain(n.slice.upper) == "STEPS_PREVIEW_ROWS"]
    c.ok(bool(slices),
         "R5-6 工步预览取 snapshot.steps[:STEPS_PREVIEW_ROWS]")

    soh_subs = [n for n in ast.walk(fn)
                if isinstance(n, ast.Subscript)
                and isinstance(n.value, ast.Name)
                and n.value.id == "metrics"
                and isinstance(n.slice, ast.Constant)
                and n.slice.value == "soh"]
    c.ok(bool(soh_subs), 'R5-6 成功路径读取 metrics["soh"]')

    page_calls = [n for n in calls if chain(n.func) == "ui_layout.page"]
    c.ok(any(any(kw.arg == "extra_css"
                 and chain(kw.value) == "DETAIL_CSS"
                 for kw in n.keywords) for n in page_calls),
         "R5-6 成功/错误页仍经 ui_layout.page(extra_css=DETAIL_CSS)")
    c.ok("DETAIL_CSS" in src, "R5-6 views_home 仍保留 DETAIL_CSS")
    c.ok("dataset_access.DatasetAccessError" in src,
         "R5-6 错误映射识别 DatasetAccessError")


# ---------------------------------------------------------------------------
# R4 真实 244 详情页 golden
# ---------------------------------------------------------------------------

def test_real_244_detail_golden(c: Checker) -> None:
    raw = REAL_244.read_bytes()
    with temp_root("detail_snap_real244_") as tmp:
        channel, testid = "27-188-10-2", "244"
        bucket = write_bucket(
            tmp, channel=channel, testid=testid, steps=raw,
            progress_bytes=json.dumps(
                {"finished": True, "steps_rows": 2305}).encode("utf-8"),
            soh=POISON_SOH, step_count=2305,
            barcode="<script>alert(1)</script>")
        rec = load_rec(tmp, channel=channel, testid=testid)
        c.ok(rec is not None, "R4 real-244 夹具记录在")
        if rec is None:
            return
        try:
            html = views_home.render_dataset(tmp, rec).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            c.ok(False, "R4 real-244 详情页成功渲染",
                 f"{type(exc).__name__}: {exc}")
            return
        c.ok("<h1>数据集详情</h1>" in html and TITLE not in html,
             "R4 real-244 详情页返回成功页")
        c.ok("<td>循环数</td><td><b>576</b></td>" in html,
             "R4 real-244 golden：576 圈")
        c.ok("循环数范围 1 → 576" in html,
             "R4 real-244 golden：圈数范围 1 → 576")
        c.ok("<td>容量保持率</td><td><b>77.5 %</b></td>" in html,
             "R4 real-244 golden：容量保持率 77.5 %")
        opt = _main_option(html)
        cap = (opt or {}).get("series", [{}])[0].get("data", [])
        c.ok(len(cap) == 576 and cap[0][0] == 1 and cap[-1][0] == 576,
             "R4 real-244 详情页曲线 576 圈（无 300 截断）",
             f"len={len(cap)}")
        c.ok("&lt;script&gt;alert(1)&lt;/script&gt;" in html
             and "<script>alert(1)</script>" not in html,
             "R4 real-244 条码仍被转义")
        c.ok("第 1 圈是化成（预充）循环" in html,
             "R4 real-244 首圈化成告警保留")
        c.ok("17.24 %" not in html and "<b>185</b>" not in html,
             "R4 real-244 不回落 manifest 缓存 soh")
        c.ok(not (bucket / "collector.lock").exists(),
             "R4 real-244 成功页无锁残留")


def _scale_cfg(html: str) -> dict | None:
    for line in html.splitlines():
        s = line.strip()
        if s.startswith("const scaleCfg ="):
            raw = s[len("const scaleCfg ="):].strip().rstrip(";")
            try:
                return json.loads(raw)
            except ValueError:
                return None
    return None


def test_first_cycle_axis_and_scale(c: Checker) -> None:
    with temp_root("detail_snap_first_cycle_") as tmp:
        write_bucket(tmp, steps=cycle_steps(6, first_mult=3.0),
                     progress_bytes=progress(True, rows=12), soh=None,
                     step_count=12)
        rec = load_rec(tmp)
        c.ok(rec is not None, "首圈夹具记录在")
        if rec is None:
            return
        html = views_home.render_dataset(tmp, rec).decode("utf-8")
        opt = _main_option(html)
        cap = (opt or {}).get("series", [{}])[0].get("data", [])
        ymax = ((opt or {}).get("yAxis") or [{}])[0].get("max")
        peak = max((pt[1] for pt in cap if isinstance(pt[1], (int, float))), default=0)
        c.ok(cap and cap[0][0] == 1 and cap[0][1] > cap[1][1] * 2,
             "首圈容量夹具确实高于后续圈（化成峰）")
        c.ok(isinstance(ymax, (int, float)) and ymax >= peak,
             "★ 容量轴上限显式覆盖首圈峰值（不把首圈截掉）",
             f"peak={peak} ymax={ymax}")
        c.ok('id="chart-scale"' in html and "全部（含首圈）" in html
             and "第 2 圈起" in html,
             "★ 图表提供「容量轴量程」下拉（含首圈 / 第 2 圈起）")
        cfg = _scale_cfg(html)
        c.ok(isinstance(cfg, dict)
             and cfg.get("all") is not None and cfg.get("later") is not None
             and cfg["all"] >= peak and cfg["later"] < cfg["all"]
             and cfg.get("laterFrom") == 2,
             "★ 下拉两种量程都带真实上限（聚焦后段时不会裁错）", str(cfg))
        c.ok("首圈放电容量" in html and "首圈放电比容量" in html,
             "★ 关键指标直接列出首圈容量/比容量")
        c.ok("chart-scale" in html and "applyScale" in html
             and "scaleCfg.laterFrom" in html,
             "★ 下拉切换逻辑接线（切到第 2 圈起会同步 x 范围与 y 上限）")
        node = shutil.which("node")
        if not node:
            print("  SKIP  本机没有 node：跳过容量轴下拉 JS 运行时")
            return
        m = re.search(r"<script>\s*(// Local-only chart interactions.*?)</script>",
                      html, re.S)
        c.ok(m is not None, "详情页内联图表脚本可提取")
        if m is None:
            return
        harness = r"""
const fs=require('fs'), vm=require('vm');
const code=fs.readFileSync(process.argv[2],'utf8');
function el(id){ return {id, style:{}, hidden:false, textContent:'', value:'all', dataset:{},
  clientWidth:800, parentElement:{}, _attrs:{},
  setAttribute(k,v){this._attrs[k]=String(v)}, getAttribute(k){return this._attrs[k]||null},
  addEventListener(){}}; }
const ids={};
['chart-status','chart-controls','ch-main','ch-dcir','dcir-empty','chart-range',
 'chart-reset','chart-select','chart-scale'].forEach(id=>ids[id]=el(id));
const doc={getElementById:id=>ids[id]||null, querySelectorAll:()=>[],
  createElement:()=>({click(){}}), body:{}, documentElement:{}};
const charts=[], calls=[];
const echarts={
  init(node){ const c={node,
    setOption(o){calls.push({chart:charts.indexOf(c),type:'setOption',option:o});},
    resize(){},
    dispatchAction(a){calls.push({chart:charts.indexOf(c),type:'dispatchAction',action:a});},
    on(){}, getOption(){return {dataZoom:[{start:0,end:100}],
      yAxis:[{max:null},{max:110}]};}, getDataURL(){return '';}};
    charts.push(c); return c; },
  connect(){}, disconnect(){}
};
const win={echarts, matchMedia:()=>({matches:false, addEventListener(){}}), addEventListener(){}};
const sandbox={window:win, document:doc, echarts, matchMedia:win.matchMedia,
  ResizeObserver:class{constructor(f){this.f=f} observe(){}},
  console, Number, Math, Array, Object, String, JSON};
vm.runInNewContext(code, sandbox);
ids['chart-scale'].value='later'; ids['chart-scale'].onchange();
const afterLater=calls.splice(0);
ids['chart-scale'].value='all'; ids['chart-scale'].onchange();
const afterAll=calls.splice(0);
ids['chart-scale'].value='later'; ids['chart-scale'].onchange(); calls.splice(0);
ids['chart-reset'].onclick();
const afterReset=calls.splice(0);
console.log('RESULT '+JSON.stringify({afterLater,afterAll,afterReset,
  status:ids['chart-status'].textContent, range:ids['chart-range'].textContent}));
"""
        tmp = Path(tempfile.mkdtemp(prefix="detail_chart_js_"))
        try:
            (tmp / "chart.js").write_text(m.group(1), encoding="utf-8")
            (tmp / "harness.js").write_text(harness, encoding="utf-8")
            r = subprocess.run([node, str(tmp / "harness.js"), str(tmp / "chart.js")],
                               capture_output=True, text=True, encoding="utf-8",
                               timeout=60)
            c.ok(r.returncode == 0 and "RESULT " in (r.stdout or ""),
                 "★ 容量轴下拉脚本在 Node 桩里可运行",
                 f"rc={r.returncode} err={(r.stderr or '')[-300:]}")
            if r.returncode == 0 and "RESULT " in (r.stdout or ""):
                js = json.loads(r.stdout.split("RESULT ", 1)[1])
                later_opt = [c_ for c_ in js["afterLater"]
                             if c_["type"] == "setOption" and c_["chart"] == 0]
                later_max = (((later_opt[-1]["option"].get("yAxis") or [{}])[0])
                             .get("max") if later_opt else None)
                zoom_later = [c_["action"] for c_ in js["afterLater"]
                              if c_["type"] == "dispatchAction"
                              and c_["action"].get("type") == "dataZoom"
                              and c_["action"].get("startValue") == cfg["laterFrom"]]
                all_opt = [c_ for c_ in js["afterAll"]
                           if c_["type"] == "setOption" and c_["chart"] == 0]
                all_max = (((all_opt[-1]["option"].get("yAxis") or [{}])[0])
                           .get("max") if all_opt else None)
                reset_opt = [c_ for c_ in js["afterReset"]
                             if c_["type"] == "setOption" and c_["chart"] == 0]
                reset_max = (((reset_opt[-1]["option"].get("yAxis") or [{}])[0])
                             .get("max") if reset_opt else None)
                c.ok(later_max == cfg["later"] and bool(zoom_later),
                     "★ 切到第 2 圈起：容量轴上限变 later 且 x 轴从第 2 圈开始",
                     f"max={later_max} zoom={zoom_later}")
                c.ok(all_max == cfg["all"] and reset_max == cfg["all"],
                     "★ 切回全部 / 点恢复：容量轴上限回到含首圈的全量上限",
                     f"all={all_max} reset={reset_max}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    c = Checker()
    print(BAR)
    print("数据集详情页只读快照 / 错误页测试（批次 5 T1–T3）")
    print(BAR)
    sections = [
        ("T1-1 跨时刻一致性", lambda: test_t1_cross_time_consistency(c)),
        ("首圈容量纵轴与量程下拉", lambda: test_first_cycle_axis_and_scale(c)),
        ("T1-2 预存 collector.lock", lambda: test_t1_existing_lock(c)),
        ("T1-3 坏 progress / 坏 steps / 指标损坏",
         lambda: test_t1_bad_progress_and_steps(c)),
        ("T1-4 旧入口隔离 / 四入口各一次 / cycles_of 降级",
         lambda: test_t1_old_readers_isolated(c)),
        ("R3 错误页矩阵（直接函数）",
         lambda: test_r3_error_matrix_direct(c)),
        ("R2 无目录 / no_steps 兼容降级",
         lambda: test_r2_fallback_compat(c)),
        ("R5 HTTP /neware/dataset 路由",
         lambda: test_r3_http_routes(c)),
        ("R5-6 静态 / AST", lambda: test_static_ast(c)),
        ("R4 真实 244 详情页 golden",
         lambda: test_real_244_detail_golden(c)),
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
