#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华数据集页 + 导航移除 + 路由重定向 + 新威页面零回归自检（A5 / T2-01/T2-03）。

    python tests/selftest_donghua_ui.py
    bash scripts/check.sh --only selftest_donghua_ui.py

全部使用临时 data-dir / 临时端口，不写 runtime/data，不碰既有服务。
"""
from __future__ import annotations

import hashlib
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from _bootstrap import ROOT, TMP, APP_DIR  # noqa: E402

import donghua_parse as P  # noqa: E402
from ui import layout  # noqa: E402
from ui.pages import datasets_donghua, datasets_neware  # noqa: E402

BAR = "=" * 66
SAMPLE_ROOT = ROOT / "东华测试软件原数据"

# 新威 8 通道页 / 新威分析页基线（改动前 git HEAD 文件 sha256；红线：不得改动）
NEWARE_BASELINE_SHA256 = {
    "app/ui/pages/datasets_neware.py":
        "9c52482d2a12d0383465d3fc8c3a25e57ef83d05b11ed785c68e67e159b6b636",
    "app/ui_analysis.py":
        "5e81ec1fe58cc3989273446ab5bd0c0aa1b8eba9efe7deb433162911c75b1b4b",
}
# 固定新威 fixture（仅 manifest，无桶目录；无 status.json → 顶栏文案固定）
NEWARE_FIXTURE_RECS = [
    {
        "key": "27-188-10-1|247", "channel": "27-188-10-1", "devtype": 27,
        "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 1,
        "testid": "247", "barcode": "fixture-A",
        "collected_at": "2026-09-25T13:52:55", "upload_complete": True,
        "step_count": 3, "detail_count": 1241,
        "dir": "channel=27-188-10-1/testid=247", "parser_version": "collector 1.0",
        "soh": {"available": True, "cycle_count": 55, "cycle_range": [1, 55],
                "capacity_retention_pct": 57.06,
                "coulomb_efficiency_last_pct": 98.7,
                "energy_efficiency_last_pct": 88.1, "dcir_growth_pct": 173.55},
    },
    {
        "key": "27-188-10-2|244", "channel": "27-188-10-2", "devtype": 27,
        "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 2,
        "testid": "244", "barcode": "fixture-B",
        "collected_at": "2026-09-25T13:53:01", "upload_complete": False,
        "step_count": 9, "detail_count": 59253,
        "dir": "channel=27-188-10-2/testid=244", "parser_version": "collector 1.0",
        "soh": {"available": True, "cycle_count": 185, "cycle_range": [1, 185],
                "capacity_retention_pct": 17.24},
    },
]
# 改前（layout 仍含「设备→东华」）整页 / 主内容区 sha256
NEWARE_FIXTURE_FULL_SHA256 = (
    "5b7aed0a935b353ecf5fcfebf0ba665a52088318dbd7e885dd8fec694d2881d3"
)
NEWARE_FIXTURE_MAIN_SHA256 = (
    "96799023104191713ad9abb441903efe9990b047345f335482e69219d17efdf4"
)
OLD_DEVICE_NAV = '<a class="ui-subitem" href="/neware/devices/dh">东华</a>'
OLD_SEARCH_ITEM = (
    '<a class="ui-search-item" href="/neware/devices/dh" '
    'data-search="设备 · 东华 DH7006B 电化学表征">'
    "<b>设备 · 东华</b><span>DH7006B 电化学表征</span></a>"
)


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.failures: list[str] = []

    def section(self, title: str) -> None:
        print(BAR)
        print(title)
        print(BAR)

    def ok(self, cond, label: str, extra: str = "") -> bool:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
            return True
        self.failed += 1
        self.failures.append(label)
        print("  FAIL  " + label + ("   <- " + str(extra) if extra else ""))
        return False

    def report(self) -> int:
        print("-" * 66)
        print("通过 %d 项，失败 %d 项" % (self.passed, self.failed))
        if self.failures:
            print("失败列表：")
            for name in self.failures:
                print("  - " + name)
        return 0 if self.failed == 0 else 1


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _tbody_rows(page: str) -> list:
    match = re.search(r"<tbody>(.*?)</tbody>", page, re.S)
    if not match:
        return []
    return re.findall(r"<tr>.*?</tr>", match.group(1), re.S)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _raw_request(port: int, path: str) -> tuple:
    """不跟随重定向的 HTTP/1.1 GET，返回 (status, headers, body_bytes)。"""
    with socket.create_connection(("127.0.0.1", port), timeout=20) as sock:
        request = (
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Connection: close\r\n\r\n"
        )
        sock.sendall(request.encode("ascii"))
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks)
    head, _sep, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", "replace").split("\r\n")
    status = 0
    if lines and lines[0].startswith("HTTP/"):
        parts = lines[0].split()
        if len(parts) >= 2 and parts[1].isdigit():
            status = int(parts[1])
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return status, headers, body


def _start_console(data_dir: Path, share_dir: Path) -> tuple:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"),
         "--data-dir", str(data_dir), "--share-dir", str(share_dir),
         "--port", str(port)],
        cwd=str(APP_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:%d" % port
    ready = False
    for _ in range(60):
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen(base + "/health", timeout=2) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.2)
    return proc, port, ready


def _write_sync_state(data_dir: Path, payload: dict) -> None:
    path = data_dir / "donghua" / "state" / "sync.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    c = Checker()
    if not SAMPLE_ROOT.is_dir():
        print("SKIP 本地样本目录不存在：%s" % SAMPLE_ROOT)
        return 0

    with tempfile.TemporaryDirectory(prefix="dh_ui_selftest_", dir=TMP) as td:
        base = Path(td)
        data_dir = base / "data"
        share_dir = base / "share"
        data_dir.mkdir()
        share_dir.mkdir()

        # ------------------------------------------------ 准备 31 个真实实验
        c.section("① 准备临时 data-dir（真实样本 31 实验）")
        t0 = time.time()
        built = P.build_all_from_root(
            SAMPLE_ROOT, data_dir, synced_at="2026-12-28T00:00:00+08:00",
            stability_ok=True,
        )
        c.ok(len(built) == 31, "build_all_from_root 产出 31 个实验", str(len(built)))
        print("  （构建耗时 %.1fs）" % (time.time() - t0))

        # ------------------------------------------------ 页面结构 / 筛选
        c.section("② 东华数据集页：页头 / 列 / 筛选 / 行 / 链接 / 状态")
        page = datasets_donghua.render(data_dir, "").decode("utf-8")
        c.ok("数据集 · 东华" in page, "标题为「数据集 · 东华」")
        c.ok("电化学表征 · 来自采集 PC 的只读拉取" in page,
             "副标题为「电化学表征 · 来自采集 PC 的只读拉取」")
        c.ok("文件时间仅溯源，实验时间未知" in page, "注明文件时间仅溯源")
        header_match = re.search(r"<thead><tr>(.*?)</tr></thead>", page, re.S)
        headers = re.findall(r"<th>(.*?)</th>", header_match.group(1)) if header_match else []
        c.ok(headers == ["数据集", "类型", "通道", "状态", "点数", "同步时间", "操作"],
             "表头 7 列顺序固定", str(headers))
        rows = _tbody_rows(page)
        c.ok(len(rows) == 31, "全部筛选下 31 行", str(len(rows)))
        c.ok(page.count("已解析") == 30 and page.count("数据不完整") >= 1,
             "状态文本：30 已解析 + 1 数据不完整")
        c.ok('class="btn primary" href="/neware/datasets/donghua?state=all">'
             "<span>全部 31</span>" in page,
             "默认当前筛选为「全部 31」primary")
        c.ok('class="btn ghost" href="/neware/datasets/donghua?state=ready">'
             "<span>可用 30</span>" in page,
             "筛选「可用 30」ghost")
        c.ok('class="btn ghost" href="/neware/datasets/donghua?state=incomplete">'
             "<span>数据不完整 1</span>" in page,
             "筛选「数据不完整 1」ghost")
        ids = set(re.findall(
            r'href="/neware/analysis/donghua\?exp=(DH-[0-9a-f]{8})"', page))
        c.ok(len(ids) == 31, "31 行都有「分析 →」链接且实验编号唯一", str(len(ids)))
        c.ok("DH-47a99787" in ids and "DH-6f1a4f63" in ids,
             "样例 DH-47a99787 与空跑 DH-6f1a4f63 均出现")
        c.ok(page.count("分析 →") == 31, "每行一个「分析 →」按钮")
        c.ok(all(re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", row) for row in rows),
             "同步时间均为 YYYY-MM-DD HH:MM")
        c.ok("2026-12-28 00:00" in page, "同步时间取自 synced_at")
        c.ok("6通道" in page, "通道显示 channel.source_channel_text")
        c.ok("EIS" in page and "CV" in page and "LSV" in page and "未知" in page,
             "类型显示 EIS / CV / LSV / 未知")
        c.ok("style=\"" not in page, "页面 HTML 无内联 style=")
        for forbidden in ("打开东华控制台", "去运行台", "东华服务未启动", "8095"):
            c.ok(forbidden not in page, "页面不含「%s」" % forbidden)

        # ------------------------------------------------ 筛选状态
        c.section("③ 筛选 state=ready / incomplete / 未知值")
        ready_page = datasets_donghua.render(data_dir, "ready").decode("utf-8")
        ready_rows = _tbody_rows(ready_page)
        c.ok(len(ready_rows) == 30, "state=ready 显示 30 行", str(len(ready_rows)))
        c.ok("全部 31" in ready_page and "可用 30" in ready_page
             and "数据不完整 1" in ready_page,
             "筛选计数始终取全量")
        c.ok('class="btn primary" href="/neware/datasets/donghua?state=ready">'
             "<span>可用 30</span>" in ready_page,
             "state=ready 时「可用」为 primary")
        c.ok(all("已解析" in row for row in ready_rows), "ready 行状态均为已解析")
        inc_page = datasets_donghua.render(data_dir, "incomplete").decode("utf-8")
        inc_rows = _tbody_rows(inc_page)
        c.ok(len(inc_rows) == 1, "state=incomplete 显示 1 行", str(len(inc_rows)))
        c.ok("DH-6f1a4f63" in inc_page and "数据不完整" in inc_page,
             "空跑行显示数据不完整")
        c.ok("未知" in inc_page, "空跑 unknown 类型显示「未知」")
        c.ok('href="/neware/analysis/donghua?exp=DH-6f1a4f63"' in inc_page,
             "incomplete 行仍可进入分析页")
        c.ok('class="btn primary" href="/neware/datasets/donghua?state=incomplete">'
             "<span>数据不完整 1</span>" in inc_page,
             "state=incomplete 时为 primary")
        for bogus in ("bogus", "ALL", "provisional"):
            bogus_page = datasets_donghua.render(data_dir, bogus).decode("utf-8")
            c.ok(len(_tbody_rows(bogus_page)) == 31,
                 "未知 state=%r 按 all 处理" % bogus)
        c.ok('class="btn primary" href="/neware/datasets/donghua?state=all">'
             "<span>全部 31</span>" in datasets_donghua.render(
                 data_dir, "bogus").decode("utf-8"),
             "未知 state 时「全部」为 primary")

        # ------------------------------------------------ 空态 / 同步状态
        c.section("④ 空态 / 同步状态条 / 同步失败保留旧列表 + warning")
        empty_dir = base / "empty_data"
        empty_dir.mkdir()
        empty_page = datasets_donghua.render(empty_dir, "").decode("utf-8")
        c.ok("盒子上执行一次同步后出现" in empty_page, "空态文案含「盒子上执行一次同步后出现」")
        c.ok("bash scripts/dh_sync.sh" in empty_page, "空态含同步命令提示")
        c.ok("style=\"" not in empty_page, "空态页面无内联 style=")
        c.ok(not _tbody_rows(empty_page), "空态不渲染表格行")

        _write_sync_state(data_dir, {
            "last_ok_at": "2026-12-28T01:02:03+08:00",
            "last_scan_at": "2026-12-28T01:02:03+08:00",
            "errors": [],
            "remote_root": "D:\\测试数据\\HK",
            "files": {},
        })
        ok_page = datasets_donghua.render(data_dir, "").decode("utf-8")
        c.ok("最近同步 2026-12-28 01:02" in ok_page, "正常状态条显示「最近同步 <时间>」")
        c.ok("最近同步失败" not in ok_page, "无错误时不显示失败 warning")
        c.ok("D:\\测试数据" not in ok_page and "测试数据\\HK" not in ok_page,
             "不显示 remote_root 绝对路径")

        _write_sync_state(data_dir, {
            "last_ok_at": "2026-12-28T01:02:03+08:00",
            "last_scan_at": "2026-12-28T02:03:04+08:00",
            "errors": ["3.dat: 读取失败（连接超时）"],
            "remote_root": "D:\\测试数据\\HK",
            "files": {},
        })
        fail_page = datasets_donghua.render(data_dir, "").decode("utf-8")
        c.ok("最近同步失败：" in fail_page, "同步失败显示「最近同步失败：」")
        c.ok("3.dat: 读取失败（连接超时）" in fail_page, "warning 显示原因摘要")
        c.ok(len(_tbody_rows(fail_page)) == 31, "同步失败仍保留旧列表 31 行")
        c.ok(fail_page.index("最近同步失败：") < fail_page.index("<table"),
             "warning 显示在列表上方")

        _write_sync_state(data_dir, {
            "last_ok_at": "2026-12-28T01:02:03+08:00",
            "last_scan_at": "2026-12-28T02:03:04+08:00",
            "errors": ["<script>alert(1)</script>: 损坏"],
            "files": {},
        })
        esc_page = datasets_donghua.render(data_dir, "").decode("utf-8")
        c.ok("<script>alert(1)</script>" not in esc_page,
             "同步错误文本经过 HTML 转义")

        _write_sync_state(data_dir, {
            "last_ok_at": "2026-12-28T01:02:03+08:00",
            "last_scan_at": "2026-12-28T02:03:04+08:00",
            "errors": [],
            "files": {},
        })
        late_page = datasets_donghua.render(data_dir, "").decode("utf-8")
        c.ok("最近同步失败：" in late_page,
             "last_scan_at 晚于 last_ok_at 也显示失败 warning")
        # 清理状态文件，恢复默认（不影响后续路由断言）
        (data_dir / "donghua" / "state" / "sync.json").unlink()

        # ------------------------------------------------ provisional pill
        c.section("⑤ provisional 状态（解析中 warn）")
        prov_dir = base / "prov_data"
        prov_dir.mkdir()
        sample_dir = SAMPLE_ROOT / (
            "EIS-PBSF/PBSF/2026.9.29/EIS-HC-醚类（STD）-1C-50圈-1")
        prov_exp = P.build_experiment(
            sample_dir, rel_path="PROV/EIS-provisional", data_dir=prov_dir,
            synced_at="2026-12-28T00:00:00+08:00", stability_ok=False)
        prov_page = datasets_donghua.render(prov_dir, "").decode("utf-8")
        c.ok(prov_exp.get("status") == "provisional", "夹具状态为 provisional")
        c.ok("解析中" in prov_page and "pill warn" in prov_page,
             "provisional 行显示「解析中」warn pill")
        c.ok("全部 1" in prov_page and "可用 0" in prov_page
             and "数据不完整 0" in prov_page,
             "provisional 计数：全部 1 / 可用 0 / 数据不完整 0")

        # ------------------------------------------------ 静态红线
        c.section("⑥ 静态检查：不调 8095 / 无内联 style")
        src = (APP_DIR / "ui" / "pages" / "datasets_donghua.py").read_text(
            encoding="utf-8")
        c.ok("_donghua_json" not in src, "datasets_donghua.py 不含 _donghua_json")
        c.ok("donghua_proxy" not in src, "datasets_donghua.py 不含 donghua_proxy")
        c.ok("8095" not in src, "datasets_donghua.py 不引用 8095")
        c.ok("打开东华控制台" not in src and "去运行台" not in src,
             "旧 8095 入口文案已删除")

        # ------------------------------------------------ 导航
        c.section("⑦ 导航：设备无东华；数据集/报告→东华保留")
        devices = next(item for item in layout.NAV_TREE if item.get("key") == "devices")
        dev_hrefs = [child.get("href") for child in devices.get("children") or []]
        c.ok(dev_hrefs == ["/neware/devices/bts", "/neware/devices/bts214"],
             "NAV_TREE 设备子项只剩新威 / 新威 214", str(dev_hrefs))
        ds_item = next(item for item in layout.NAV_TREE if item.get("key") == "datasets")
        ds_hrefs = [child.get("href") for child in ds_item.get("children") or []]
        c.ok("/neware/datasets/donghua" in ds_hrefs, "数据集→东华仍在")
        rp_item = next(item for item in layout.NAV_TREE if item.get("key") == "reports")
        rp_hrefs = [child.get("href") for child in rp_item.get("children") or []]
        c.ok("/neware/reports/donghua" in rp_hrefs, "报告→东华仍在")
        c.ok("/neware/reports/fusion" in rp_hrefs
             and "/neware/reports" in rp_hrefs
             and "/neware/reports/donghua" in rp_hrefs,
             "报告组含新威/东华/融合（A6 W3 段）")
        nav_html = layout.page(empty_dir, "导航检查", "<p>x</p>", "/neware").decode(
            "utf-8")
        c.ok('href="/neware/devices/dh"' not in nav_html,
             "渲染 HTML 不含 /neware/devices/dh")
        c.ok("设备 · 东华" not in nav_html, "搜索帮助不含「设备 · 东华」")
        c.ok('href="/neware/datasets/donghua"' in nav_html
             and "数据集 · 东华" in nav_html, "数据集→东华入口与搜索项仍在")
        c.ok('href="/neware/reports/donghua"' in nav_html
             and "报告库 · 东华" in nav_html, "报告→东华入口与搜索项仍在")

        # ------------------------------------------------ 新威零回归（三层）
        c.section("⑧ 新威 8 通道页零回归（三层断言）")
        for rel, expected_hash in NEWARE_BASELINE_SHA256.items():
            actual_hash = _sha256_file(ROOT / rel)
            c.ok(actual_hash == expected_hash,
                 "① %s 与改动前基线 hash 一致" % rel,
                 actual_hash)
        neware_dir = base / "neware_fixture"
        neware_dir.mkdir()
        (neware_dir / "manifest.jsonl").write_text(
            "\n".join(json.dumps(rec, ensure_ascii=False)
                      for rec in NEWARE_FIXTURE_RECS) + "\n",
            encoding="utf-8",
        )
        neware_html = datasets_neware.render(neware_dir, None, "").decode("utf-8")
        main_match = re.search(r"<main class=\"ui-main\">.*?</main>",
                               neware_html, re.S)
        main_html = main_match.group(0) if main_match else ""
        c.ok(_sha256_bytes(main_html.encode("utf-8")) == NEWARE_FIXTURE_MAIN_SHA256,
             "② 主内容区（去公共侧栏）与基线逐字节一致",
             _sha256_bytes(main_html.encode("utf-8")))
        anchor = 'href="/neware/devices/bts214">新威 214（80 通道）</a>'
        search_next = '<a class="ui-search-item" href="/neware/datasets/neware"'
        fusion_nav = '<a class="ui-subitem" href="/neware/reports/fusion">融合</a>'
        c.ok(anchor in neware_html and search_next in neware_html
             and neware_html.count(fusion_nav) == 1,
             "③ 侧栏/搜索插入点存在，且报告→融合新项唯一，可还原改前整页")
        restored = neware_html.replace(fusion_nav, "", 1).replace(
            anchor, anchor + OLD_DEVICE_NAV, 1).replace(
            search_next, OLD_SEARCH_ITEM + search_next, 1)
        c.ok(_sha256_bytes(restored.encode("utf-8")) == NEWARE_FIXTURE_FULL_SHA256,
             "③ 整页相对改前仅差两处（设备→东华删除、报告→融合新增）；还原后与基线逐字节一致",
             _sha256_bytes(restored.encode("utf-8")))
        c.ok("/neware/devices/dh" not in neware_html
             and "设备 · 东华" not in neware_html,
             "③ 新威整页当前不含设备→东华项")
        c.ok("数据集 · 新威 8 通道" in main_html and "分析 →" in main_html,
             "新威主内容仍正常渲染")

        # ------------------------------------------------ 路由（临时 console）
        c.section("⑨ 路由：重定向 302 与本地渲染（临时 console，测完关闭）")
        proc = None
        try:
            proc, port, ready = _start_console(data_dir, share_dir)
            c.ok(ready, "临时控制台启动")
            if ready:
                status, headers, body = _raw_request(port, "/neware/devices/dh")
                c.ok(status == 302, "/neware/devices/dh 返回 302", str(status))
                c.ok(headers.get("location") == "/neware/datasets/donghua",
                     "/neware/devices/dh Location=/neware/datasets/donghua",
                     str(headers.get("location")))
                status, headers, _body = _raw_request(port, "/donghua")
                c.ok(status == 302, "/donghua 返回 302", str(status))
                c.ok(headers.get("location") == "/neware/datasets/donghua",
                     "/donghua Location=/neware/datasets/donghua",
                     str(headers.get("location")))

                status, _headers, body = _raw_request(
                    port, "/neware/datasets/donghua")
                body_text = body.decode("utf-8", "replace")
                c.ok(status == 200 and "数据集 · 东华" in body_text,
                     "/neware/datasets/donghua 200 且为东华数据集页", str(status))
                c.ok(len(_tbody_rows(body_text)) == 31,
                     "/neware/datasets/donghua 显示 31 行",
                     str(len(_tbody_rows(body_text))))
                c.ok("全部 31" in body_text and "可用 30" in body_text
                     and "数据不完整 1" in body_text, "页面筛选计数正确")

                status, _headers, body = _raw_request(
                    port, "/neware/datasets/donghua?state=incomplete")
                body_text = body.decode("utf-8", "replace")
                c.ok(status == 200 and len(_tbody_rows(body_text)) == 1
                     and "DH-6f1a4f63" in body_text,
                     "?state=incomplete 只显示空跑 1 行", str(status))

                status, _headers, body = _raw_request(
                    port, "/neware/analysis/donghua?exp=DH-47a99787")
                body_text = body.decode("utf-8", "replace")
                c.ok(status == 200 and "Nyquist 图" in body_text
                     and "Bode 图" in body_text,
                     "/neware/analysis/donghua 页面可打开", str(status))

                status, headers, body = _raw_request(
                    port, "/neware/analysis/donghua/data?exp=DH-47a99787")
                c.ok(status == 200
                     and "application/json" in headers.get("content-type", ""),
                     "/neware/analysis/donghua/data 返回 JSON",
                     headers.get("content-type", ""))
                try:
                    payload = json.loads(body.decode("utf-8"))
                except ValueError:
                    payload = {}
                c.ok(payload.get("ok") is True and payload.get("kind") == "eis"
                     and bool(payload.get("charts")),
                     "/neware/analysis/donghua/data 结构正确")

                status, headers, body = _raw_request(
                    port, "/neware/analysis/donghua/data?exp=DH-6f1a4f63")
                c.ok(status == 200
                     and "application/json" in headers.get("content-type", ""),
                     "incomplete 数据接口返回 JSON（不 500）",
                     "%s %s" % (status, headers.get("content-type", "")))
                try:
                    degraded = json.loads(body.decode("utf-8"))
                except ValueError:
                    degraded = {}
                c.ok(degraded.get("ok") is False
                     and degraded.get("error") == "incomplete"
                     and degraded.get("charts") == [],
                     "incomplete 接口结构稳定（ok=false / error / charts=[]）")
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

        console_src = (APP_DIR / "console.py").read_text(encoding="utf-8")
        c.ok('"/donghua/chat"' in console_src and '"/donghua/reports"' in console_src,
             "旧 /donghua/chat 与 /donghua/reports 路由保留")
        c.ok("proxy_donghua_api" in console_src and "DH_WORK_PREFIX" in console_src,
             "旧东华代理路由保留")
        c.ok("device_dh" not in console_src,
             "console.py 不再调用 device_dh.render")

    return c.report()


if __name__ == "__main__":
    sys.exit(main())
