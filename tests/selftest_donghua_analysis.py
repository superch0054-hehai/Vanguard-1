#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华分析页（/neware/analysis/donghua）与数据接口自检（A5 / T2-02）。

    python tests/selftest_donghua_analysis.py
    bash scripts/check.sh --only selftest_donghua_analysis.py

使用临时 data-dir / 临时端口，不写 runtime/data，不碰既有服务。
"""
from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from _bootstrap import ROOT, TMP, APP_DIR  # noqa: E402

import donghua_parse as P  # noqa: E402
import donghua_store as S  # noqa: E402
import ui_analysis_donghua as A  # noqa: E402

BAR = "=" * 66
SAMPLE_ROOT = ROOT / "东华测试软件原数据"
EIS_ID = "DH-47a99787"
LSV_ID = "DH-9fba050a"
BIG_CV_ID = "DH-391ccebc"
INCOMPLETE_ID = "DH-6f1a4f63"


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


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _embedded_payload(page: str) -> dict:
    match = re.search(
        r'<script type="application/json" id="dh-data">(.*?)</script>',
        page, re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(1))
    except ValueError:
        return {}


def _shape_ok(obj: dict) -> bool:
    if not isinstance(obj, dict):
        return False
    required = ("experiment_id", "kind", "meta", "metrics", "charts")
    if not all(key in obj for key in required):
        return False
    if not isinstance(obj.get("meta"), dict) or not isinstance(obj.get("metrics"), dict):
        return False
    if not isinstance(obj.get("charts"), list):
        return False
    try:
        json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        return False
    return True


def _http_get(url: str) -> tuple:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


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
    return proc, base, ready


def main() -> int:
    c = Checker()
    if not SAMPLE_ROOT.is_dir():
        print("SKIP 本地样本目录不存在：%s" % SAMPLE_ROOT)
        return 0

    with tempfile.TemporaryDirectory(prefix="dh_analysis_selftest_", dir=TMP) as td:
        base = Path(td)
        data_dir = base / "data"
        share_dir = base / "share"
        src_dir = base / "src"
        data_dir.mkdir()
        share_dir.mkdir()
        src_dir.mkdir()

        # ------------------------------------------------ 准备夹具
        c.section("① 夹具：EIS / LSV / 大 CV / 空跑 / provisional / unknown / 损坏")
        discovered = {P.experiment_id_for(item["rel_path"]): item
                      for item in P.discover_experiments(SAMPLE_ROOT)}
        for eid in (EIS_ID, LSV_ID, BIG_CV_ID, INCOMPLETE_ID):
            item = discovered[eid]
            P.build_experiment(
                item["experiment_dir"], rel_path=item["rel_path"],
                data_dir=data_dir, synced_at="2026-12-28T00:00:00+08:00",
                stability_ok=True)
        prov_exp = P.build_experiment(
            discovered[EIS_ID]["experiment_dir"],
            rel_path="PROV/EIS-provisional", data_dir=data_dir,
            synced_at="2026-12-28T00:00:00+08:00", stability_ok=False)
        prov_id = prov_exp["experiment_id"]

        neutral_src = src_dir / "neutral"
        neutral_src.mkdir()
        lsv_dat = sorted(discovered[LSV_ID]["experiment_dir"].glob("*.dat"))[0]
        shutil.copy2(lsv_dat, neutral_src / "data.dat")
        unknown_exp = P.build_experiment(
            neutral_src, rel_path="NEUTRAL/neutral-exp", data_dir=data_dir,
            synced_at="2026-12-28T00:00:00+08:00", stability_ok=True)
        unknown_id = unknown_exp["experiment_id"]

        corrupt_exp = P.build_experiment(
            discovered[EIS_ID]["experiment_dir"],
            rel_path="CORRUPT/EIS-bad", data_dir=data_dir,
            synced_at="2026-12-28T00:00:00+08:00", stability_ok=True)
        corrupt_id = corrupt_exp["experiment_id"]
        corrupt_points = (
            data_dir / "donghua" / "parsed" / corrupt_id
            / corrupt_exp["revision_id"] / "points" / "0.json"
        )
        corrupt_points.write_text("{ this is not json", encoding="utf-8")

        manifest_path = data_dir / "donghua" / "manifest.jsonl"
        with open(manifest_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "experiment_id": "DH-deadbeef", "revision_id": "r-000000000000",
                "label": "broken-exp", "types": ["EIS"], "status": "ready",
                "points": 10, "channel": {"source_channel_text": None},
                "synced_at": "2026-12-28T00:00:00+08:00",
            }, ensure_ascii=False) + "\n")

        c.ok(prov_exp.get("status") == "provisional"
             and prov_exp.get("types") == ["EIS"],
             "provisional 夹具构建正确",
             "%r %r" % (prov_exp.get("status"), prov_exp.get("types")))
        c.ok(unknown_exp.get("status") == "ready"
             and unknown_exp.get("types") == ["unknown"],
             "unknown 类型夹具构建正确",
             "%r %r" % (unknown_exp.get("status"), unknown_exp.get("types")))
        c.ok(len(S.list_experiments(data_dir)) >= 8, "临时 data-dir 可被 donghua_store 读取")

        # ------------------------------------------------ EIS
        c.section("② EIS：Nyquist + Bode 数据、指标摘要与页面")
        eis_obj, eis_code = A.chart_data(data_dir, EIS_ID)
        c.ok(eis_code == 200 and eis_obj.get("ok") is True, "EIS 接口 code=200 ok=true")
        c.ok(_shape_ok(eis_obj), "EIS 接口 JSON 形状符合 §2.9")
        c.ok(eis_obj.get("kind") == "eis", "EIS kind=eis")
        charts = eis_obj.get("charts") or []
        c.ok([chart.get("id") for chart in charts] == ["nyquist", "bode"],
             "EIS 生成 Nyquist + Bode 两张图卡",
             str([chart.get("id") for chart in charts]))
        nyquist = charts[0] if charts else {}
        bode = charts[1] if len(charts) > 1 else {}
        nyq_series = (nyquist.get("series") or [{}])[0]
        c.ok(nyquist.get("title") == "Nyquist 图"
             and nyquist.get("x_label") == "Z' (Ω)"
             and nyquist.get("y_label") == "Z'' (Ω)",
             "Nyquist 标题/轴标签正确",
             "%r %r %r" % (nyquist.get("title"), nyquist.get("x_label"),
                           nyquist.get("y_label")))
        c.ok(len(nyq_series.get("points") or []) == 68
             and nyq_series.get("name") == "Nyquist",
             "Nyquist 序列 68 点",
             str(len(nyq_series.get("points") or [])))
        c.ok(bode.get("title") == "Bode 图"
             and bode.get("x_label") == "f (Hz)"
             and "|Z|" in str(bode.get("y_label"))
             and "phase" in str(bode.get("y_label")),
             "Bode 标题/轴标签（|Z| 与 phase）正确",
             str(bode.get("y_label")))
        bode_series = bode.get("series") or []
        c.ok(len(bode_series) == 2
             and all(len(item.get("points") or []) == 68 for item in bode_series)
             and [item.get("name") for item in bode_series]
             == ["Bode |Z|", "Bode phase"],
             "Bode 两条序列各 68 点",
             str([(item.get("name"), len(item.get("points") or []))
                  for item in bode_series]))
        eis_meta = eis_obj.get("meta") or {}
        c.ok(eis_meta.get("points_total") == 68
             and eis_meta.get("truncated") is False,
             "EIS meta points_total=68 / 未抽稀")
        eis_metrics = eis_obj.get("metrics") or {}
        c.ok(eis_metrics.get("ok") is True and eis_metrics.get("points") == 68,
             "EIS 指标摘要 ok/points")
        c.ok(eis_metrics.get("freq_min") is not None
             and eis_metrics.get("freq_max") is not None
             and eis_metrics["freq_min"] < eis_metrics["freq_max"],
             "EIS 频率范围有 min/max",
             str((eis_metrics.get("freq_min"), eis_metrics.get("freq_max"))))
        c.ok(eis_metrics.get("zre_min") is not None
             and eis_metrics.get("zre_max") is not None
             and eis_metrics.get("zim_min") is not None
             and eis_metrics.get("zim_max") is not None,
             "EIS Zre/Zim 范围完整")
        eis_exp = S.get_experiment(data_dir, EIS_ID) or {}
        eis_page = A.render(data_dir, EIS_ID).decode("utf-8")
        c.ok("电化学分析" in eis_page
             and "EIS-HC-醚类（STD）-1C-50圈-1" in eis_page,
             "EIS 页面含标题与数据集名")
        c.ok("返回东华数据集" in eis_page
             and 'href="/neware/datasets/donghua"' in eis_page,
             "EIS 页面有「返回东华数据集」入口")
        for label in ("Nyquist 图", "Bode 图", "频率范围", "Zre 范围",
                      "Zim 范围", "通道", "来源文件", "sha1 前缀"):
            c.ok(label in eis_page, "EIS 页面含「%s」" % label)
        c.ok("6.dat" in eis_page, "EIS 页面显示来源文件 6.dat")
        c.ok(str(eis_exp.get("content_sha1") or "")[:12] in eis_page,
             "EIS 页面显示 sha1 前缀")
        c.ok("/assets/echarts.min.js" in eis_page, "使用本地 /assets/echarts.min.js")
        c.ok('id="dh-data"' in eis_page and "data-dl=\"0\"" in eis_page
             and "data-dl=\"1\"" in eis_page, "页面内嵌数据与 PNG 下载按钮")
        c.ok("style=\"" not in eis_page, "EIS 页面无内联 style=")
        embedded = _embedded_payload(eis_page)
        c.ok(embedded.get("ok") is True and embedded.get("kind") == "eis"
             and len(embedded.get("charts") or []) == 2,
             "页面内嵌 JSON 可解析且结构正确")

        # ------------------------------------------------ 大 CV
        c.section("③ CV（大文件抽稀 ≤4000 点且保极值）")
        cv_obj, cv_code = A.chart_data(data_dir, BIG_CV_ID)
        c.ok(cv_code == 200 and cv_obj.get("ok") is True and cv_obj.get("kind") == "cv",
             "大 CV 接口 code=200 ok=true kind=cv")
        c.ok(_shape_ok(cv_obj), "CV 接口 JSON 形状符合 §2.9")
        cv_charts = cv_obj.get("charts") or []
        c.ok(len(cv_charts) == 1 and cv_charts[0].get("id") == "cv"
             and cv_charts[0].get("title") == "CV 曲线",
             "CV 生成一张 CV 曲线图卡")
        cv_chart = cv_charts[0] if cv_charts else {}
        cv_series = (cv_chart.get("series") or [{}])[0]
        cv_points = cv_series.get("points") or []
        c.ok(cv_chart.get("x_label") == "E (V)"
             and cv_chart.get("y_label") == "I (A)",
             "CV 轴标签为 E (V) / I (A)")
        c.ok(cv_series.get("name") == "CV", "CV 序列名为 CV")
        cv_meta = cv_obj.get("meta") or {}
        c.ok(cv_meta.get("points_total", 0) > 90000,
             "CV 全量点数 > 90000", str(cv_meta.get("points_total")))
        c.ok(0 < len(cv_points) <= 4000,
             "CV 抽稀后 ≤4000 点", str(len(cv_points)))
        c.ok(cv_meta.get("truncated") is True
             and cv_meta.get("downsample") == "minmax"
             and cv_meta.get("max_points") == 4000,
             "CV meta 标记 truncated / downsample=minmax / max_points=4000",
             str({k: cv_meta.get(k) for k in
                  ("truncated", "downsample", "max_points")}))
        cv_metrics = cv_obj.get("metrics") or {}
        xs = [pair[0] for pair in cv_points if isinstance(pair, list) and len(pair) >= 2]
        ys = [pair[1] for pair in cv_points if isinstance(pair, list) and len(pair) >= 2]
        c.ok(xs and abs(min(xs) - cv_metrics.get("e_min", 0)) < 1e-12
             and abs(max(xs) - cv_metrics.get("e_max", 0)) < 1e-12,
             "CV 抽稀保留电位极值",
             str((min(xs) if xs else None, max(xs) if xs else None,
                  cv_metrics.get("e_min"), cv_metrics.get("e_max"))))
        c.ok(ys and abs(min(ys) - cv_metrics.get("i_min", 0)) < 1e-12
             and abs(max(ys) - cv_metrics.get("i_max", 0)) < 1e-12,
             "CV 抽稀保留电流极值",
             str((min(ys) if ys else None, max(ys) if ys else None,
                  cv_metrics.get("i_min"), cv_metrics.get("i_max"))))
        c.ok(cv_metrics.get("t_min") is not None
             and cv_metrics.get("t_max") is not None,
             "CV 指标含时间范围")
        cv_page = A.render(data_dir, BIG_CV_ID).decode("utf-8")
        for label in ("CV 曲线", "电位窗口", "电流极值", "时间范围", "mA",
                      "返回东华数据集"):
            c.ok(label in cv_page, "CV 页面含「%s」" % label)
        c.ok("style=\"" not in cv_page, "CV 页面无内联 style=")
        cv_embedded = _embedded_payload(cv_page)
        cv_embedded_points = (
            ((cv_embedded.get("charts") or [{}])[0].get("series") or [{}])[0]
            .get("points") or []
        )
        c.ok(0 < len(cv_embedded_points) <= 4000,
             "页面内嵌 CV 数据同样 ≤4000 点", str(len(cv_embedded_points)))

        # ------------------------------------------------ LSV
        c.section("④ LSV：曲线数据、指标摘要与页面")
        lsv_obj, lsv_code = A.chart_data(data_dir, LSV_ID)
        c.ok(lsv_code == 200 and lsv_obj.get("ok") is True
             and lsv_obj.get("kind") == "lsv", "LSV 接口 code=200 kind=lsv")
        c.ok(_shape_ok(lsv_obj), "LSV 接口 JSON 形状符合 §2.9")
        lsv_charts = lsv_obj.get("charts") or []
        c.ok(len(lsv_charts) == 1 and lsv_charts[0].get("id") == "lsv"
             and lsv_charts[0].get("title") == "LSV 曲线",
             "LSV 生成一张 LSV 曲线图卡")
        lsv_series = ((lsv_charts[0].get("series") or [{}])[0]
                      if lsv_charts else {})
        c.ok(lsv_series.get("name") == "LSV"
             and len(lsv_series.get("points") or []) > 0,
             "LSV 序列为非空曲线", str(len(lsv_series.get("points") or [])))
        lsv_metrics = lsv_obj.get("metrics") or {}
        c.ok(lsv_metrics.get("ok") is True
             and lsv_metrics.get("e_min") is not None
             and lsv_metrics.get("e_max") is not None
             and lsv_metrics.get("i_min") is not None
             and lsv_metrics.get("i_max") is not None
             and lsv_metrics.get("t_min") is not None
             and lsv_metrics.get("t_max") is not None,
             "LSV 指标含电位/电流/时间范围")
        lsv_page = A.render(data_dir, LSV_ID).decode("utf-8")
        for label in ("LSV 曲线", "电位窗口", "电流极值", "时间范围", "mA"):
            c.ok(label in lsv_page, "LSV 页面含「%s」" % label)
        c.ok("style=\"" not in lsv_page, "LSV 页面无内联 style=")

        # ------------------------------------------------ 降级
        c.section("⑤ 降级：incomplete / provisional / unknown / 损坏 / 不存在")
        inc_obj, inc_code = A.chart_data(data_dir, INCOMPLETE_ID)
        c.ok(inc_code == 200 and inc_obj.get("ok") is False
             and inc_obj.get("error") == "incomplete"
             and inc_obj.get("state") == "incomplete"
             and inc_obj.get("charts") == [],
             "incomplete 接口：200 / ok=false / state=incomplete / charts=[]",
             "%s %r" % (inc_code, inc_obj.get("error")))
        c.ok(_shape_ok(inc_obj), "incomplete 接口 JSON 形状稳定")
        inc_reasons = (inc_obj.get("experiment") or {}).get("reasons") or []
        c.ok(bool(inc_reasons), "incomplete 接口带 quality.reasons", str(inc_reasons))
        inc_page = A.render(data_dir, INCOMPLETE_ID).decode("utf-8")
        c.ok("空跑/解码 0 点" in inc_page, "incomplete 页面含「空跑/解码 0 点」")
        c.ok("原因：" in inc_page
             and any(str(reason) in inc_page for reason in inc_reasons),
             "incomplete 页面显示 quality.reasons 原因")
        c.ok("dh-ch-0" not in inc_page and "style=\"" not in inc_page,
             "incomplete 页面不渲染空图且无内联 style=")

        prov_obj, prov_code = A.chart_data(data_dir, prov_id)
        c.ok(prov_code == 200 and prov_obj.get("ok") is False
             and prov_obj.get("error") == "provisional"
             and prov_obj.get("state") == "provisional"
             and prov_obj.get("charts") == [],
             "provisional 接口：200 / ok=false / error=provisional")
        c.ok(_shape_ok(prov_obj), "provisional 接口 JSON 形状稳定")
        prov_page = A.render(data_dir, prov_id).decode("utf-8")
        c.ok("文件仍在变化，暂不提供解析" in prov_page,
             "provisional 页面提示「文件仍在变化，暂不提供解析」")
        c.ok("dh-ch-0" not in prov_page, "provisional 页面不渲染空图")

        unk_obj, unk_code = A.chart_data(data_dir, unknown_id)
        c.ok(unk_code == 200 and unk_obj.get("ok") is False
             and unk_obj.get("error") == "unknown_type"
             and unk_obj.get("charts") == [],
             "unknown 类型接口：200 / ok=false / error=unknown_type")
        c.ok(_shape_ok(unk_obj), "unknown 类型接口 JSON 形状稳定")
        unk_page = A.render(data_dir, unknown_id).decode("utf-8")
        c.ok("实验类型未知" in unk_page and "dh-ch-0" not in unk_page,
             "unknown 类型页面友好提示且无图")
        c.ok("style=\"" not in unk_page, "unknown 页面无内联 style=")

        for label, exp_id in (("manifest 损坏", "DH-deadbeef"),
                              ("逐点文件损坏", corrupt_id)):
            obj, code = A.chart_data(data_dir, exp_id)
            c.ok(code == 200 and obj.get("ok") is False
                 and obj.get("error") == "corrupt"
                 and obj.get("charts") == [],
                 "%s 接口：200 / ok=false / error=corrupt" % label,
                 "%s %r" % (code, obj.get("error")))
            c.ok(_shape_ok(obj), "%s 接口 JSON 形状稳定" % label)
            page = A.render(data_dir, exp_id).decode("utf-8")
            c.ok("实验数据缺失或损坏" in page and exp_id in page,
                 "%s 页面友好提示并回显实验编号" % label)
            c.ok("style=\"" not in page, "%s 页面无内联 style=" % label)

        missing_obj, missing_code = A.chart_data(data_dir, "")
        c.ok(missing_code == 400 and missing_obj.get("ok") is False
             and missing_obj.get("error") == "missing_exp"
             and missing_obj.get("charts") == [],
             "exp 缺失接口：400 / error=missing_exp")
        c.ok(_shape_ok(missing_obj), "exp 缺失 JSON 形状稳定")
        missing_page = A.render(data_dir, "").decode("utf-8")
        c.ok("未指定实验" in missing_page and "返回东华数据集" in missing_page,
             "exp 缺失页面友好提示并可返回")

        invalid_obj, invalid_code = A.chart_data(data_dir, "bad id!")
        c.ok(invalid_code == 400 and invalid_obj.get("ok") is False
             and invalid_obj.get("error") == "invalid_id",
             "非法 exp 接口：400 / error=invalid_id")
        c.ok(_shape_ok(invalid_obj), "非法 exp JSON 形状稳定")
        escaped_page = A.render(data_dir, "<script>alert(1)</script>").decode(
            "utf-8")
        c.ok("实验编号不合法" in escaped_page
             and "<script>alert(1)</script>" not in escaped_page,
             "非法 exp 页面转义输出")
        c.ok("style=\"" not in escaped_page, "非法 exp 页面无内联 style=")

        notfound_obj, notfound_code = A.chart_data(data_dir, "DH-00000000")
        c.ok(notfound_code == 404 and notfound_obj.get("ok") is False
             and notfound_obj.get("error") == "not_found"
             and notfound_obj.get("charts") == [],
             "不存在 exp 接口：404 / error=not_found")
        c.ok(_shape_ok(notfound_obj), "不存在 exp JSON 形状稳定")
        notfound_page = A.render(data_dir, "DH-00000000").decode("utf-8")
        c.ok("没有这份实验" in notfound_page and "DH-00000000" in notfound_page,
             "不存在 exp 页面友好提示")
        c.ok("style=\"" not in notfound_page, "不存在 exp 页面无内联 style=")

        # ------------------------------------------------ 页面不抛异常
        c.section("⑥ 页面渲染健壮性")
        for raw_exp in (None, 123, "DH-zzzz", "../../etc/passwd"):
            try:
                rendered = A.render(data_dir, raw_exp)
                ok = isinstance(rendered, bytes) and b"<html" in rendered
            except Exception as exc:  # noqa: BLE001
                ok = False
                rendered = repr(exc)
            c.ok(ok, "render(exp=%r) 不抛异常并返回整页" % (raw_exp,))

        # ------------------------------------------------ 路由（临时 console）
        c.section("⑦ 路由：/neware/analysis/donghua 与 /data（临时 console）")
        proc = None
        try:
            proc, http_base, ready = _start_console(data_dir, share_dir)
            c.ok(ready, "临时控制台启动")
            if ready:
                code, headers, body = _http_get(
                    http_base + "/neware/analysis/donghua?exp=" + EIS_ID)
                text = body.decode("utf-8", "replace")
                c.ok(code == 200 and "Nyquist 图" in text and "Bode 图" in text,
                     "GET /neware/analysis/donghua?exp=EIS 返回分析页", str(code))

                code, headers, body = _http_get(
                    http_base + "/neware/analysis/donghua/data?exp=" + EIS_ID)
                c.ok(code == 200
                     and "application/json" in headers.get("Content-Type", ""),
                     "/data 成功返回 application/json",
                     "%s %s" % (code, headers.get("Content-Type")))
                payload = json.loads(body.decode("utf-8"))
                c.ok(payload.get("ok") is True and payload.get("kind") == "eis"
                     and len(payload.get("charts") or []) == 2,
                     "/data 成功 JSON 结构正确")

                code, headers, body = _http_get(
                    http_base + "/neware/analysis/donghua/data?exp=" + INCOMPLETE_ID)
                c.ok(code == 200
                     and "application/json" in headers.get("Content-Type", ""),
                     "/data incomplete 返回 JSON 而非 HTML 500",
                     "%s %s" % (code, headers.get("Content-Type")))
                payload = json.loads(body.decode("utf-8"))
                c.ok(payload.get("ok") is False
                     and payload.get("error") == "incomplete",
                     "/data incomplete 结构化错误正确")

                code, headers, body = _http_get(
                    http_base + "/neware/analysis/donghua/data?exp=DH-00000000")
                c.ok(code == 404
                     and "application/json" in headers.get("Content-Type", ""),
                     "/data 不存在 exp 返回 404 JSON",
                     "%s %s" % (code, headers.get("Content-Type")))
                payload = json.loads(body.decode("utf-8"))
                c.ok(payload.get("ok") is False
                     and payload.get("error") == "not_found",
                     "/data 404 JSON 结构正确")

                code, headers, body = _http_get(
                    http_base + "/neware/analysis/donghua/data")
                c.ok(code == 400
                     and "application/json" in headers.get("Content-Type", ""),
                     "/data 缺 exp 返回 400 JSON",
                     "%s %s" % (code, headers.get("Content-Type")))
                payload = json.loads(body.decode("utf-8"))
                c.ok(payload.get("ok") is False
                     and payload.get("error") == "missing_exp",
                     "/data 400 JSON 结构正确")
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    return c.report()


if __name__ == "__main__":
    sys.exit(main())
