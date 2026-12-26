#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""展示层 SOH 口径统一自检（批次 7 R5/R6）。

只用临时目录里的合成 5 圈桶（第 4 圈基准，末圈 / 第 4 圈 = 90%）和投毒
manifest 缓存（99 圈 / 12.34%），不依赖 dev_data / 设备 / 网络。

覆盖：
  · views_home.render_home、datasets_neware(.214) 页面、derive_experiments、
    today recent、grid_live（_manifest_index/current_soh/build_snapshot）、
    214 流式行都显示现算真值，不显示投毒缓存；
  · 无桶 / 无 steps / 坏 progress / 锁占用时回退 manifest 缓存、不抛错、
    不删/不留锁；
  · 成功结果按桶指纹缓存（open_snapshot 不重复调用、不重复取锁/读文件），
    steps/progress 变化后重新现算，不同桶不串，失败不缓存；
  · dataset_access.resolve_run_for_record helper 与 soh_view.display_soh 契约。
"""
from __future__ import annotations

import importlib
import json
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402,F401

import channel_test_ledger  # noqa: E402
import data_contract  # noqa: E402
import dataset_access  # noqa: E402
import dataset_info  # noqa: E402
import grid_live  # noqa: E402
import instruments  # noqa: E402
import views_home  # noqa: E402
from adapters.neware_stream import NewareStreamAdapter  # noqa: E402
from adapters.readonly import ReadOnlyClient  # noqa: E402
from neware_client import NewareClient, Transport  # noqa: E402
from ui import view_models as vm  # noqa: E402
from ui.pages import datasets_neware, datasets_neware214, today as today_page  # noqa: E402

BAR = "=" * 66
CH1 = "27-188-10-1"
CH2 = "27-188-10-2"
CH214 = "27-214-1-1"
TID = "900"
TID214 = "332"
HEADER = "cycleid,stepid,steptype,cap,eng,dcir"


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
# 夹具
# ---------------------------------------------------------------------------

def make_steps(cycles: int = 5, *, last_dis: float | None = None,
               charge_only: bool = False) -> bytes:
    """合成先充后放工步。默认 5 圈、第 4 圈 0.00050、末圈 0.00045 → 90.0%。"""
    dis_values = [0.00050] * cycles
    if last_dis is not None and dis_values:
        dis_values[-1] = last_dis
    lines = [HEADER]
    for i in range(1, cycles + 1):
        dis = dis_values[i - 1]
        chg = dis * 1.01
        lines.append(f"{i},1,cc,{chg!r},{chg * 2!r},0")
        if not charge_only:
            lines.append(f"{i},2,dc,{dis!r},{dis * 2!r},{1000 + i}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def progress_bytes(*, finished: bool = True, steps_rows: int | None = None) -> bytes:
    payload: dict = {"finished": finished}
    if steps_rows is not None:
        payload["steps_rows"] = steps_rows
    return json.dumps(payload).encode("utf-8")


def poison(cycle_count: int = 99, retention: float = 12.34) -> dict:
    return {
        "available": True,
        "cycle_count": cycle_count,
        "cycle_range": [1, cycle_count],
        "capacity_retention_pct": retention,
        "coulomb_efficiency_last_pct": 11.11,
        "energy_efficiency_last_pct": 22.22,
        "dcir_growth_pct": 33.33,
        "retention_curve": [
            {"cycle": 1, "dis_cap": 1.0, "retention_pct": 100.0},
            {"cycle": 2, "dis_cap": 0.1, "retention_pct": 10.0},
        ],
    }


def make_rec(channel: str = CH1, testid: str = TID, *,
             devid: int = 188, devtype: int = 27,
             collected_at: str = "2026-12-18T10:00:00",
             soh: object = None, dir_value: str | None = None,
             upload_complete: bool = True) -> dict:
    rec = {
        "key": f"{channel}|{testid}",
        "channel": channel,
        "devtype": devtype,
        "devtype_name": "BTS85",
        "devid": devid,
        "subdevid": 10,
        "chlid": 1,
        "testid": str(testid),
        "barcode": f"B:{channel}-{testid}",
        "collected_at": collected_at,
        "upload_complete": upload_complete,
        "step_count": 10,
        "detail_count": 10,
        "dir": (dir_value if dir_value is not None
                else f"channel={channel}/testid={testid}"),
        "parser_version": "collector 1.0",
    }
    if soh is not None:
        rec["soh"] = soh
    return rec


def write_record(root: Path, rec: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    with (root / "manifest.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def write_bucket(root: Path, *, channel: str = CH1, testid: str = TID,
                 steps: bytes | None = None, progress: bytes | None = None,
                 manifest_soh: object = None, make_dir: bool = True,
                 write_manifest: bool = True, devid: int = 188,
                 devtype: int = 27, lock: bytes | None = None,
                 collected_at: str = "2026-12-18T10:00:00",
                 rec: dict | None = None) -> tuple[Path, dict]:
    bucket = root / f"channel={channel}" / f"testid={testid}"
    if make_dir:
        bucket.mkdir(parents=True, exist_ok=True)
        if steps is not None:
            (bucket / "steps.csv").write_bytes(steps)
        if progress is not None:
            (bucket / "progress.json").write_bytes(progress)
        if lock is not None:
            (bucket / "collector.lock").write_bytes(lock)
    if rec is None:
        rec = make_rec(channel, testid, devid=devid, devtype=devtype,
                       collected_at=collected_at, soh=manifest_soh)
    elif manifest_soh is not None:
        rec = dict(rec, soh=manifest_soh)
    if write_manifest:
        write_record(root, rec)
    return bucket, rec


def load_rec(root: Path, channel: str = CH1, testid: str = TID) -> dict | None:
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


def _html(render, *args) -> tuple[str | None, str]:
    try:
        out = render(*args)
        if isinstance(out, bytes):
            out = out.decode("utf-8")
        return out, ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


class FakeClient:
    """grid_live.build_snapshot 的最小客户端（八路 working，testid 给定）。"""

    def __init__(self, testid: str = TID):
        self.testid = str(testid)

    def getchlstatus(self, channels):
        return list(channels)

    @staticmethod
    def parse_status(channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, status="working") for c in channels]

    def inquire(self, channels):
        return list(channels)

    @staticmethod
    def parse_inquire(channels):
        return [dict(dev=c.key + "-0", voltage="3.42", current="-0.2",
                     capacity="1.5", energy="2.4", cycle_id="7",
                     step_type="dc", barcode=None) for c in channels]

    def inquiredf(self, channels, testid=0):
        return list(channels)

    def parse_inquiredf(self, channels):
        return [dict(devtype=c.devtype, devid=c.devid, subdevid=c.subdevid,
                     chlid=c.chlid, testid=self.testid) for c in channels]


class DummyTransport(Transport):
    name = "dummy"

    def connect(self) -> None:
        pass

    def send_recv(self, payload: bytes, timeout: float | None = None) -> bytes:
        raise AssertionError("dummy transport must not be called")

    def close(self) -> None:
        pass


class DummySink:
    def publish(self, instrument_id: str, rows: list[dict]) -> None:
        pass


def _spec_214() -> instruments.InstrumentSpec:
    channels = tuple(instruments.derive_channels(27, 214, 10, 8))
    return instruments.InstrumentSpec(
        instrument_id="neware_bts_214", label="新威 214 80 通道",
        kind="neware_bts", host="10.201.38.28", port=502, legacy=False,
        collect="none", channels=channels, devid=214, devtype=27,
        subdevices=10, channels_per_subdevice=8, live_interval=5.0,
        control=False, testid_probe_per_tick=4, testid_burst_per_tick=16)


def _adapter_214(root: Path) -> NewareStreamAdapter:
    ledger = channel_test_ledger.ChannelTestLedger(
        root / "channel_tests.jsonl", "neware_bts_214")
    return NewareStreamAdapter(
        _spec_214(), DummySink(), ledger, root,
        client_factory=lambda: ReadOnlyClient(NewareClient(DummyTransport(), 1.0)))


# ---------------------------------------------------------------------------
# ① 首页 / 页面 / 视图模型
# ---------------------------------------------------------------------------

def test_render_home(c: Checker) -> None:
    print(BAR); print("① views_home.render_home 现算 + 回退/容错"); print(BAR)
    with temp_root("soh_home_fresh_") as root:
        bucket, _rec = write_bucket(
            root, steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True, steps_rows=10),
            manifest_soh=poison(99, 12.34))
        html, err = _html(views_home.render_home, root, None)
        c.ok(html is not None, "render_home 有桶正常渲染", err)
        if html is not None:
            c.ok("90.0 %" in html and "<td>5</td>" in html,
                 "render_home 显示真值 5 圈 / 90.0%",
                 f"has90={'90.0 %' in html} has5={'<td>5</td>' in html}")
            c.ok("12.34" not in html and "<td>99</td>" not in html,
                 "render_home 不含投毒 99 圈 / 12.34%")
        c.ok(not (bucket / "collector.lock").exists(),
             "render_home 成功后无 collector.lock 残留")

    with temp_root("soh_home_nobucket_") as root:
        write_record(root, make_rec(CH1, "21", soh={
            "available": True, "cycle_count": 38,
            "capacity_retention_pct": 95.8}))
        html, err = _html(views_home.render_home, root, None)
        c.ok(html is not None and "95.8 %" in html and "<td>38</td>" in html,
             "render_home 无桶回退缓存 38 圈 / 95.8%", err)

    with temp_root("soh_home_nosteps_") as root:
        bucket = root / f"channel={CH1}" / f"testid={TID}"
        bucket.mkdir(parents=True)
        (bucket / "progress.json").write_bytes(progress_bytes(finished=True))
        write_record(root, make_rec(CH1, TID, soh={
            "available": True, "cycle_count": 77,
            "capacity_retention_pct": 91.0}))
        html, err = _html(views_home.render_home, root, None)
        c.ok(html is not None and "91.0 %" in html and "<td>77</td>" in html,
             "render_home 无 steps 回退缓存 77 圈 / 91.0%", err)
        c.ok(not (bucket / "collector.lock").exists(),
             "render_home 无 steps 后无锁残留")

    with temp_root("soh_home_badprog_") as root:
        bucket, _rec = write_bucket(
            root, steps=make_steps(5, last_dis=0.00045),
            progress=b"{ broken progress",
            manifest_soh=poison(44, 66.0))
        html, err = _html(views_home.render_home, root, None)
        c.ok(html is not None and "66.0 %" in html and "<td>44</td>" in html,
             "render_home 坏 progress 回退缓存 44 圈 / 66.0%", err)
        c.ok(html is not None and "90.0 %" not in html,
             "render_home 坏 progress 不冒充现算 90.0%")
        c.ok(not (bucket / "collector.lock").exists(),
             "render_home 坏 progress 后无锁残留")

    with temp_root("soh_home_busy_") as root:
        lock_raw = b"writer-pid-12345\n"
        bucket, _rec = write_bucket(
            root, steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True), lock=lock_raw,
            manifest_soh=poison(33, 77.0))
        html, err = _html(views_home.render_home, root, None)
        c.ok(html is not None and "77.0 %" in html and "<td>33</td>" in html,
             "render_home 锁占用回退缓存 33 圈 / 77.0%", err)
        c.ok(html is not None and "90.0 %" not in html,
             "render_home 锁占用不冒充现算 90.0%")
        lock_path = bucket / "collector.lock"
        c.ok(lock_path.exists() and lock_path.read_bytes() == lock_raw,
             "render_home 不删/不改已有 collector.lock")

    with temp_root("soh_home_nondict_") as root:
        write_record(root, make_rec(CH1, TID, soh="not-a-dict"))
        html, err = _html(views_home.render_home, root, None)
        c.ok(html is not None and "未到基准圈" in html,
             "render_home 缓存 soh 非 dict 时降级为 {} 不抛错", err)


def test_pages(c: Checker) -> None:
    print(BAR); print("② datasets_neware / datasets_neware214 每行现算"); print(BAR)
    with temp_root("soh_pages_188_") as root:
        write_bucket(root, channel=CH1, testid=TID,
                     steps=make_steps(5, last_dis=0.00045),
                     progress=progress_bytes(finished=True, steps_rows=10),
                     manifest_soh=poison(99, 12.34))
        html, err = _html(datasets_neware.render, root)
        c.ok(html is not None, "datasets_neware 渲染成功", err)
        if html is not None:
            c.ok("90.0%" in html and '<td class="num">5</td>' in html,
                 "datasets_neware 显示真值 5 圈 / 90.0%")
            c.ok("12.3%" not in html and "12.34" not in html,
                 "datasets_neware 不含投毒 12.34%")
        html2, err2 = _html(datasets_neware214.render, root)
        c.ok(html2 is not None and "本期没有数据集" in html2,
             "datasets_neware214 不混入 188 数据", err2)

    with temp_root("soh_pages_214_") as root:
        write_bucket(root, channel=CH214, testid=TID214, devid=214,
                     devtype=27,
                     steps=make_steps(5, last_dis=0.00045),
                     progress=progress_bytes(finished=True, steps_rows=10),
                     manifest_soh=poison(99, 12.34))
        html, err = _html(datasets_neware214.render, root)
        c.ok(html is not None, "datasets_neware214 渲染成功", err)
        if html is not None:
            c.ok("90.0%" in html and '<td class="num">5</td>' in html,
                 "datasets_neware214 显示真值 5 圈 / 90.0%")
            c.ok("12.3%" not in html and "12.34" not in html,
                 "datasets_neware214 不含投毒 12.34%")
        html2, err2 = _html(datasets_neware.render, root)
        c.ok(html2 is not None and "还没有数据集" in html2,
             "datasets_neware 不混入 214 数据", err2)

    with temp_root("soh_pages_unavail_") as root:
        write_bucket(root, channel=CH1, testid=TID,
                     steps=make_steps(2, charge_only=True),
                     progress=progress_bytes(finished=True),
                     manifest_soh=poison(77, 55.5))
        html, err = _html(datasets_neware.render, root)
        c.ok(html is not None, "可用性=false 的桶页面仍渲染", err)
        if html is not None:
            c.ok("55.5%" not in html and "77" not in html,
                 "datasets_neware 快照成功但 available=false 时不回退缓存")
            c.ok("—" in html, "datasets_neware available=false 显示无保持率")

    with temp_root("soh_pages_214_fallback_") as root:
        write_record(root, make_rec(
            CH214, "332", devid=214, devtype=27,
            soh={"available": True, "cycle_count": 12,
                 "capacity_retention_pct": 88.0}))
        html, err = _html(datasets_neware214.render, root)
        c.ok(html is not None and "88.0%" in html,
             "datasets_neware214 无桶回退缓存 88.0%", err)

    with temp_root("soh_pages_history_") as root:
        write_bucket(root, channel=CH1, testid="900",
                     steps=make_steps(5, last_dis=0.00045),
                     progress=progress_bytes(finished=True, steps_rows=10),
                     write_manifest=False)
        write_bucket(root, channel=CH2, testid="901",
                     steps=make_steps(4), progress=progress_bytes(finished=False),
                     write_manifest=False)
        html, err = _html(datasets_neware.render, root)
        c.ok(html is not None and "90.0%" in html and ">900<" in html
             and ">901<" in html,
             "★ 仅磁盘有桶（manifest 未登记）的历史/进行中数据也能在列表找到", err)
        html_fin, err_fin = _html(
            lambda: datasets_neware.render(root, None, "finished"))
        c.ok(html_fin is not None and ">900<" in html_fin and ">901<" not in html_fin,
             "★ 状态筛选「已采完」只列完成数据", err_fin)
        html_run, err_run = _html(
            lambda: datasets_neware.render(root, None, "running"))
        c.ok(html_run is not None and ">901<" in html_run and ">900<" not in html_run,
             "★ 状态筛选「采集中」只列进行中数据", err_run)
        rec900 = next((r for r in dataset_info.bucket_only_records(root)
                       if r["testid"] == "900"), None)
        c.ok(rec900 is not None and rec900.get("upload_complete") is True,
             "★ bucket_only_records 补录记录带完成状态")
        if rec900 is not None:
            detail = views_home.render_dataset(root, rec900).decode("utf-8")
            c.ok("数据集详情" in detail and "90.0 %" in detail,
                 "★ 补录的历史数据集可打开详情页（不只列表可见）")
        import ui_analysis
        analysis = ui_analysis.datasets(root)
        c.ok(any(str(r.get("testid")) == "900" for r in analysis),
             "★ 分析工作台数据集枚举也包含补录的历史桶")
        only188 = vm.all_records(root, "neware_bts_188")
        c.ok(sorted(str(r.get("testid")) for r in only188) == ["900", "901"],
             "★ all_records 按设备过滤且不重复", str([r.get("testid") for r in only188]))


def test_view_models(c: Checker) -> None:
    print(BAR); print("③ view_models.derive_experiments / today recent"); print(BAR)
    with temp_root("soh_vm_") as root:
        write_bucket(root, channel=CH1, testid=TID,
                     steps=make_steps(5, last_dis=0.00045),
                     progress=progress_bytes(finished=True, steps_rows=10),
                     manifest_soh=poison(99, 12.34),
                     collected_at="2026-12-18T10:00:00")
        write_bucket(root, channel=CH214, testid=TID214, devid=214,
                     devtype=27,
                     steps=make_steps(6, last_dis=0.00040),
                     progress=progress_bytes(finished=True, steps_rows=12),
                     manifest_soh=poison(77, 23.45),
                     collected_at="2026-12-18T11:00:00")

        exps, err = _html(lambda: vm.derive_experiments(root))
        c.ok(exps is not None, "derive_experiments 正常返回", err)
        if exps is not None:
            by_ch = {e["samples"][0]["channel"]: e for e in exps if e["samples"]}
            e188 = by_ch.get(CH1, {})
            e214 = by_ch.get(CH214, {})
            c.ok(e188.get("cycles") == 5 and e188.get("retention") == 90.0,
                 "derive_experiments 188 真值 5 圈 / 90.0",
                 str((e188.get("cycles"), e188.get("retention"))))
            c.ok(e214.get("cycles") == 6 and e214.get("retention") == 80.0,
                 "derive_experiments 214 真值 6 圈 / 80.0",
                 str((e214.get("cycles"), e214.get("retention"))))

        data, err = _html(lambda: vm.today(root, None))
        c.ok(data is not None, "vm.today 正常返回", err)
        if data is not None:
            recent = data.get("recent") or []
            by_recent_ch = {str(r.get("channel")): r for r in recent}
            r188 = by_recent_ch.get(CH1, {})
            r214 = by_recent_ch.get(CH214, {})
            s188 = r188.get("soh") if isinstance(r188.get("soh"), dict) else {}
            s214 = r214.get("soh") if isinstance(r214.get("soh"), dict) else {}
            c.ok(s188.get("cycle_count") == 5
                 and s188.get("capacity_retention_pct") == 90.0,
                 "vm.today recent 188 真值 5 圈 / 90.0", str(s188))
            c.ok(s214.get("cycle_count") == 6
                 and s214.get("capacity_retention_pct") == 80.0,
                 "vm.today recent 214 真值 6 圈 / 80.0", str(s214))
            c.ok(len(recent) == 2 and recent[0].get("channel") == CH214,
                 "vm.today recent 仍按时间倒序（最多 7 条）", str(len(recent)))

        html, err = _html(today_page.render, root)
        c.ok(html is not None and "90.0%" in html and "80.0%" in html,
             "today 页面通过 recent 显示真值 90.0% / 80.0%", err)
        if html is not None:
            c.ok("12.3%" not in html and "23.4%" not in html,
                 "today 页面不含投毒缓存值")

    with temp_root("soh_vm_fallback_") as root:
        write_record(root, make_rec(CH1, "21", soh={
            "available": True, "cycle_count": 38,
            "capacity_retention_pct": 95.8}))
        write_record(root, make_rec(CH214, "332", devid=214, devtype=27, soh={
            "available": True, "cycle_count": 12,
            "capacity_retention_pct": 88.0}))
        exps = vm.derive_experiments(root)
        by_ch = {e["samples"][0]["channel"]: e for e in exps if e["samples"]}
        c.ok(by_ch.get(CH1, {}).get("cycles") == 38
             and by_ch.get(CH1, {}).get("retention") == 95.8,
             "derive_experiments 无桶回退 38 圈 / 95.8")
        today = vm.today(root, None)
        recent = {str(r.get("channel")): r for r in today.get("recent", [])}
        c.ok(recent.get(CH1, {}).get("soh", {}).get("capacity_retention_pct") == 95.8
             and recent.get(CH214, {}).get("soh", {}).get(
                 "capacity_retention_pct") == 88.0,
             "vm.today recent 无桶回退 95.8 / 88.0")


# ---------------------------------------------------------------------------
# ④ grid_live + 214 流式行
# ---------------------------------------------------------------------------

def test_grid_live(c: Checker) -> None:
    print(BAR); print("④ grid_live._manifest_index/current_soh/build_snapshot + 214 行"); print(BAR)
    with temp_root("soh_grid_") as root:
        write_bucket(root, channel=CH1, testid=TID,
                     steps=make_steps(5, last_dis=0.00045),
                     progress=progress_bytes(finished=True, steps_rows=10),
                     manifest_soh=poison(99, 12.34),
                     collected_at="2026-12-18T10:00:00")
        write_bucket(root, channel=CH214, testid=TID214, devid=214,
                     devtype=27,
                     steps=make_steps(6, last_dis=0.00040),
                     progress=progress_bytes(finished=True, steps_rows=12),
                     manifest_soh=poison(77, 23.45),
                     collected_at="2026-12-18T11:00:00")
        with (root / "manifest.jsonl").open("a", encoding="utf-8") as fh:
            fh.write('{"channel": "27-188-10-1", "testid": \n')  # 坏行必须跳过

        index, err = _html(grid_live._manifest_index, root)
        c.ok(index is not None, "_manifest_index 正常返回", err)
        if index is not None:
            key188 = (CH1, TID)
            key214 = (CH214, TID214)
            c.ok(key188 in index["keys"] and key214 in index["keys"],
                 "_manifest_index keys 保留（含 188/214，坏行跳过）",
                 str(sorted(index["keys"])))
            c.ok(index["soh"].get(key188) == 90.0,
                 "_manifest_index 188 soh 真值 90.0", str(index["soh"].get(key188)))
            c.ok(index["soh"].get(key214) == 80.0,
                 "_manifest_index 214(devtype/devid) soh 真值 80.0",
                 str(index["soh"].get(key214)))
            c.ok(isinstance(index["soh"].get(key188), float),
                 "_manifest_index soh 类型是 float")

        soh188, err = _html(grid_live.current_soh, root, CH1, TID)
        c.ok(soh188 == 90.0, "current_soh 188 真值 90.0", f"{err} {soh188!r}")
        soh214, err = _html(grid_live.current_soh, root, CH214, TID214)
        c.ok(soh214 == 80.0, "current_soh 214 真值 80.0", f"{err} {soh214!r}")

        rows, err = _html(grid_live.build_snapshot, FakeClient(TID), root)
        c.ok(rows is not None and len(rows) == 8,
             "build_snapshot 返回 8 行", err)
        if rows:
            c.ok(rows[0]["channel"] == CH1 and rows[0]["soh"] == 90.0,
                 "build_snapshot 10-1 行 soh 真值 90.0",
                 str(rows[0].get("soh")))
            c.ok(rows[0]["hasDataset"] is True and rows[1]["hasDataset"] is False,
                 "build_snapshot hasDataset 语义保留")
            c.ok(rows[1]["soh"] is None,
                 "build_snapshot 不匹配通道 soh 为 None", str(rows[1].get("soh")))

        adapter = _adapter_214(root)
        adapter._testid_cache[CH214] = TID214
        rows214, err = _html(adapter._build_rows, {}, {}, False)
        c.ok(rows214 is not None and len(rows214) == 80,
             "214 _build_rows 返回 80 行", err)
        if rows214:
            first = rows214[0]
            c.ok(first["channel"] == CH214 and first["soh"] == 80.0,
                 "214 流式行 soh 真值 80.0", str(first.get("soh")))
            c.ok(first["hasDataset"] is True,
                 "214 流式行 hasDataset 来自同一 manifest 索引")

        # steps 变化（manifest 不变，行数不变）→ _manifest_index / current_soh 立即刷新
        (root / f"channel={CH1}" / f"testid={TID}" / "steps.csv").write_bytes(
            make_steps(5, last_dis=0.00042))
        index2 = grid_live._manifest_index(root)
        c.ok(index2["soh"].get((CH1, TID)) == 84.0,
             "_manifest_index steps 变化后重新现算为 84.0",
             str(index2["soh"].get((CH1, TID))))
        c.ok(index2["soh"].get((CH214, TID214)) == 80.0,
             "_manifest_index 另一桶缓存不串（仍 80.0）",
             str(index2["soh"].get((CH214, TID214))))
        c.ok(grid_live.current_soh(root, CH1, TID) == 84.0,
             "current_soh steps 变化后为 84.0")
        c.ok(grid_live.current_soh(root, CH214, TID214) == 80.0,
             "current_soh 214 通道不受 188 桶变化影响")

    with temp_root("soh_grid_unavail_") as root:
        write_bucket(root, channel=CH2, testid="901",
                     steps=make_steps(2, charge_only=True),
                     progress=progress_bytes(finished=True),
                     manifest_soh=poison(55, 44.4))
        c.ok(grid_live.current_soh(root, CH2, "901") is None,
             "快照成功但 available=false → current_soh 为 None（不回退缓存）",
             repr(grid_live.current_soh(root, CH2, "901")))
        idx = grid_live._manifest_index(root)
        c.ok(idx["soh"].get((CH2, "901")) is None,
             "_manifest_index available=false → None")

    with temp_root("soh_grid_nondict_") as root:
        write_record(root, make_rec(CH2, "902", soh=["bad"]))
        idx = grid_live._manifest_index(root)
        c.ok((CH2, "902") in idx["keys"] and idx["soh"].get((CH2, "902")) is None,
             "_manifest_index 非 dict soh 值守降级为 None 不抛错")


# ---------------------------------------------------------------------------
# ⑤ 缓存：命中 / 文件变化 / 不串 / 失败不缓存
# ---------------------------------------------------------------------------

def test_cache_hit_and_refresh(c: Checker) -> None:
    print(BAR); print("⑤ 缓存命中不重复取锁/读盘 + steps/progress 变化后刷新"); print(BAR)
    with temp_root("soh_cache_") as root:
        bucket, _rec = write_bucket(
            root, channel=CH1, testid=TID,
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True),
            manifest_soh=poison(99, 12.34))
        calls = {"open": 0, "lock": 0, "reads": 0}
        orig_open = dataset_access.open_snapshot
        orig_lock = dataset_access._acquire_lock
        orig_read = Path.read_bytes

        def spy_open(run):
            calls["open"] += 1
            return orig_open(run)

        def spy_lock(lock_path):
            calls["lock"] += 1
            return orig_lock(lock_path)

        def spy_read(self):
            if self.parent == bucket and self.name in ("steps.csv", "progress.json"):
                calls["reads"] += 1
            return orig_read(self)

        with patch_attr(dataset_access, "open_snapshot", spy_open), \
                patch_attr(dataset_access, "_acquire_lock", spy_lock), \
                patch_attr(Path, "read_bytes", spy_read):
            html1, err1 = _html(views_home.render_home, root, None)
            after1 = dict(calls)
            html2, err2 = _html(views_home.render_home, root, None)
            after2 = dict(calls)

        c.ok(html1 is not None and "90.0 %" in html1, "首次渲染真值 90.0%", err1)
        c.ok(after1["open"] == 1 and after1["lock"] == 1,
             "首次渲染取锁/快照各 1 次", str(after1))
        c.ok(after1["reads"] == 2,
             "首次渲染 steps/progress 各读一次", str(after1))
        c.ok(html2 is not None and "90.0 %" in html2, "二次渲染真值 90.0%", err2)
        c.ok(after2["open"] == 1 and after2["lock"] == 1 and after2["reads"] == 2,
             "缓存命中不重复 open_snapshot/取锁/读文件",
             f"after1={after1} after2={after2}")
        c.ok(not (bucket / "collector.lock").exists(),
             "缓存命中路径无锁残留")

        # steps 内容变化（4 圈）→ 重新现算
        (bucket / "steps.csv").write_bytes(make_steps(4))
        with patch_attr(dataset_access, "open_snapshot", spy_open), \
                patch_attr(dataset_access, "_acquire_lock", spy_lock), \
                patch_attr(Path, "read_bytes", spy_read):
            html3, err3 = _html(views_home.render_home, root, None)
            after3 = dict(calls)
        c.ok(after3["open"] == 2,
             "steps 变化后重新 open_snapshot 现算", str(after3))
        c.ok(html3 is not None and "<td>4</td>" in html3 and "100.0 %" in html3,
             "steps 变化后显示 4 圈 / 100.0%", err3)

        # 回到 5 圈，再改 progress finished=false（剔末圈 → 4 圈 / 100.0%）
        (bucket / "steps.csv").write_bytes(make_steps(5, last_dis=0.00045))
        with patch_attr(dataset_access, "open_snapshot", spy_open), \
                patch_attr(dataset_access, "_acquire_lock", spy_lock), \
                patch_attr(Path, "read_bytes", spy_read):
            html4, err4 = _html(views_home.render_home, root, None)
            after4 = dict(calls)
        c.ok(after4["open"] == 3 and html4 is not None and "90.0 %" in html4,
             "steps 回写后重新现算 5 圈 / 90.0%", f"{after4} {err4}")
        (bucket / "progress.json").write_bytes(progress_bytes(finished=False))
        with patch_attr(dataset_access, "open_snapshot", spy_open), \
                patch_attr(dataset_access, "_acquire_lock", spy_lock), \
                patch_attr(Path, "read_bytes", spy_read):
            html5, err5 = _html(views_home.render_home, root, None)
            after5 = dict(calls)
        c.ok(after5["open"] == 4,
             "progress 变化后重新 open_snapshot 现算", str(after5))
        c.ok(html5 is not None and "<td>4</td>" in html5 and "100.0 %" in html5,
             "progress finished=false 剔末圈显示 4 圈 / 100.0%", err5)
        c.ok(not (bucket / "collector.lock").exists(), "多次刷新后无锁残留")

    with temp_root("soh_cache_fail_") as root:
        write_bucket(root, channel=CH1, testid=TID,
                     steps=make_steps(5, last_dis=0.00045),
                     progress=b"{ bad json",
                     manifest_soh=poison(44, 66.0))
        calls = {"open": 0}
        orig_open = dataset_access.open_snapshot

        def spy_open2(run):
            calls["open"] += 1
            return orig_open(run)

        with patch_attr(dataset_access, "open_snapshot", spy_open2):
            html_a, _err = _html(views_home.render_home, root, None)
            html_b, _err = _html(views_home.render_home, root, None)
        c.ok(html_a is not None and html_b is not None
             and "66.0 %" in html_a and "66.0 %" in html_b,
             "坏 progress 两次均回退缓存")
        c.ok(calls["open"] == 2,
             "失败结果不缓存：坏 progress 两次都尝试快照", str(calls))


def test_cache_isolation_buckets(c: Checker) -> None:
    print(BAR); print("⑥ 不同桶缓存隔离（同 testid 不同 channel）"); print(BAR)
    with temp_root("soh_cache_iso_") as root:
        write_bucket(root, channel=CH1, testid=TID,
                     steps=make_steps(5, last_dis=0.00045),
                     progress=progress_bytes(finished=True),
                     manifest_soh=poison(99, 12.34),
                     collected_at="2026-12-18T10:00:00")
        write_bucket(root, channel=CH2, testid=TID,
                     steps=make_steps(6, last_dis=0.00040),
                     progress=progress_bytes(finished=True),
                     manifest_soh=poison(77, 23.45),
                     collected_at="2026-12-18T11:00:00")
        a1 = grid_live.current_soh(root, CH1, TID)
        b1 = grid_live.current_soh(root, CH2, TID)
        a2 = grid_live.current_soh(root, CH1, TID)
        c.ok(a1 == 90.0 and b1 == 80.0 and a2 == 90.0,
             "同 testid 不同通道桶各自现算不串",
             f"a1={a1!r} b1={b1!r} a2={a2!r}")
        (root / f"channel={CH2}" / f"testid={TID}" / "steps.csv").write_bytes(
            make_steps(4))
        b2 = grid_live.current_soh(root, CH2, TID)
        a3 = grid_live.current_soh(root, CH1, TID)
        c.ok(b2 == 100.0 and a3 == 90.0,
             "改一个桶不影响另一个桶缓存",
             f"b2={b2!r} a3={a3!r}")


# ---------------------------------------------------------------------------
# ⑦ dataset_access helper / soh_view 直接契约
# ---------------------------------------------------------------------------

def test_dataset_access_helper(c: Checker) -> None:
    print(BAR); print("⑦ dataset_access.resolve_run_for_record helper"); print(BAR)
    helper = getattr(dataset_access, "resolve_run_for_record", None)
    c.ok(callable(helper), "dataset_access 提供 resolve_run_for_record helper")
    if not callable(helper):
        return
    with temp_root("soh_helper_") as root:
        bucket, rec = write_bucket(
            root, channel=CH1, testid=TID,
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True), manifest_soh=poison())
        run = helper(root, rec)
        c.ok(run is not None, "helper 有效记录返回 Run")
        if run is not None:
            c.ok(run.dataset_id == f"neware_bts_188:{CH1}:{TID}",
                 "helper dataset_id 由记录派生", run.dataset_id)
            c.ok(run.channel == CH1 and run.testid == TID,
                 "helper channel/testid 正确")
            c.ok(Path(getattr(run, "_bucket_dir", "")).resolve() == bucket.resolve(),
                 "helper 私有 _bucket_dir 指向桶",
                 str(getattr(run, "_bucket_dir", None)))
            existing = dataset_access.resolve_run(root, run.dataset_id)
            c.ok(existing is not None
                 and existing.public_dict() == run.public_dict(),
                 "既有 resolve_run 行为保持不变")
        c.ok(helper(root, {}) is None, "helper 非法空记录返回 None")
        c.ok(helper(root, {"channel": "bad", "testid": "x"}) is None,
             "helper 非法 channel/testid 返回 None")
        c.ok(helper(root, make_rec(CH2, "999")) is None,
             "helper 无目录返回 None")

        bucket214, rec214 = write_bucket(
            root, channel=CH214, testid=TID214, devid=214, devtype=27,
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True), manifest_soh=poison())
        run214 = helper(root, rec214)
        c.ok(run214 is not None
             and run214.dataset_id == f"neware_bts_214:{CH214}:{TID214}"
             and Path(getattr(run214, "_bucket_dir", "")).resolve()
             == bucket214.resolve(),
             "helper 支持 214 记录（含 devtype/devid）",
             str(getattr(run214, "dataset_id", None)))
    c.ok(dataset_access.resolve_run(Path("."), "bad-id") is None,
         "resolve_run 非法 id 仍返回 None")


def test_soh_view_direct(c: Checker) -> None:
    print(BAR); print("⑧ soh_view.display_soh 直接契约"); print(BAR)
    try:
        soh_view = importlib.import_module("soh_view")
    except Exception as exc:  # noqa: BLE001
        c.ok(False, "soh_view 模块可导入", f"{type(exc).__name__}: {exc}")
        return
    display = getattr(soh_view, "display_soh", None)
    c.ok(callable(display), "soh_view.display_soh 可调用")
    if not callable(display):
        return
    c.ok(int(getattr(soh_view, "_CACHE_MAX", 0)) >= 2048,
         "soh_view 缓存上限 >= 2048",
         str(getattr(soh_view, "_CACHE_MAX", None)))
    c.ok(getattr(soh_view, "_CACHE_LOCK", None) is not None,
         "soh_view 使用 threading.Lock")

    with temp_root("soh_view_direct_") as root:
        _bucket, rec = write_bucket(
            root, channel=CH1, testid=TID,
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True),
            manifest_soh=poison(99, 12.34))
        fresh = display(root, rec)
        c.ok(isinstance(fresh, dict)
             and fresh.get("cycle_count") == 5
             and fresh.get("capacity_retention_pct") == 90.0,
             "display_soh 成功返回现算 dict", str(fresh)[:120])
        cached_fallback = {
            "available": True, "cycle_count": 38, "capacity_retention_pct": 95.8}
        rec_nodir = make_rec(CH1, "21", soh=cached_fallback)
        got = display(root, rec_nodir)
        c.ok(all(got.get(k) == v for k, v in cached_fallback.items())
             and got.get("data_status") == "cached",
             "display_soh 无目录回退 rec['soh']")
        got_non = display(root, make_rec(CH1, "22", soh="bad"))
        c.ok(got_non == {}, "display_soh 缓存非 dict → {}", repr(got_non))
        c.ok(display(root, {}) == {}, "display_soh 空记录返回 {} 不抛错")

        # 快照成功但 metrics['soh'] 非 dict → {}，不回退缓存
        _b2, rec2 = write_bucket(
            root, channel=CH2, testid="903",
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True),
            manifest_soh=poison(66, 55.0))
        orig_metrics = dataset_access.snapshot_metrics
        with patch_attr(dataset_access, "snapshot_metrics",
                        lambda _snap: {"soh": "not-a-dict"}):
            got2 = display(root, rec2)
        c.ok(got2 == {}, "display_soh metrics['soh'] 非 dict → {} 不回退缓存",
             repr(got2))
        with patch_attr(dataset_access, "snapshot_metrics",
                        lambda _snap: "not-a-dict"):
            got3 = display(root, rec2)
        c.ok(got3 == {}, "display_soh metrics 非 dict → {} 不回退缓存",
             repr(got3))

        # available=false 的快照结果也原样返回（不回退缓存）
        _b3, rec3 = write_bucket(
            root, channel=CH2, testid="904",
            steps=make_steps(2, charge_only=True),
            progress=progress_bytes(finished=True),
            manifest_soh=poison(77, 55.5))
        got4 = display(root, rec3)
        c.ok(isinstance(got4, dict) and got4.get("available") is False
             and "capacity_retention_pct" not in got4,
             "display_soh available=false 返回快照 soh 不回退", str(got4)[:120])

        # 任何异常 → 回退缓存，绝不抛错
        _b4, rec4 = write_bucket(
            root, channel=CH2, testid="905",
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True),
            manifest_soh=poison(88, 77.7))
        with patch_attr(dataset_access, "open_snapshot",
                        lambda _run: (_ for _ in ()).throw(RuntimeError("boom"))):
            got5 = display(root, rec4)
        c.ok(all(got5.get(k) == v for k, v in rec4["soh"].items())
             and got5.get("data_status") == "cached",
             "display_soh 任意异常回退缓存不抛错", str(got5)[:120])

        # 缓存命中不重复调用 snapshot_metrics/open_snapshot
        calls = {"open": 0, "metrics": 0}
        orig_open = dataset_access.open_snapshot
        orig_metrics = dataset_access.snapshot_metrics

        def spy_open(run):
            calls["open"] += 1
            return orig_open(run)

        def spy_metrics(snap):
            calls["metrics"] += 1
            return orig_metrics(snap)

        _b5, rec5 = write_bucket(
            root, channel=CH1, testid="906",
            steps=make_steps(5, last_dis=0.00045),
            progress=progress_bytes(finished=True),
            manifest_soh=poison(99, 12.34))
        with patch_attr(dataset_access, "open_snapshot", spy_open), \
                patch_attr(dataset_access, "snapshot_metrics", spy_metrics):
            first = display(root, rec5)
            second = display(root, rec5)
        c.ok(calls == {"open": 1, "metrics": 1}
             and first.get("capacity_retention_pct") == 90.0
             and second.get("capacity_retention_pct") == 90.0,
             "display_soh 命中缓存不重复快照/指标解析", str(calls))
        c.ok(not (_b5 / "collector.lock").exists(),
             "display_soh 成功后无锁残留")


def main() -> int:
    c = Checker()
    test_render_home(c)
    test_pages(c)
    test_view_models(c)
    test_grid_live(c)
    test_cache_hit_and_refresh(c)
    test_cache_isolation_buckets(c)
    test_dataset_access_helper(c)
    test_soh_view_direct(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
