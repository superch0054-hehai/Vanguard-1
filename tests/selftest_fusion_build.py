#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合 / 单设备报告构建自检（A7 / T3-03、T3-04）。

覆盖：
  · 单设备（新威 / 东华）与融合（东华 × 新威）--mock-ai 构建；
  · metrics.json 顶层键、chart_data.json、figures 命名/数量、sections/*.json；
  · 块位矩阵、4 表行列数、8 图位、参数来源脚注（默认假设/数据集配置/用户提供）；
  · 校验器正/负例（白名单外数字、占位符、缺必需块、表行数）；
  · 失败路径（缺 inputs、坏 job-dir、真实 AI 调用失败）不抛未捕获异常。

测试只写临时目录，不写 runtime/data，不调用真实 AI/不启动真实子进程。
真实 A4 report_metrics 只在“单设备东华”跑一次（约 45s）；融合构建复用同源结果
（monkeypatch 返回单设备东华捕获的结果），以控制测试耗时。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from _bootstrap import ROOT, APP_DIR  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

import donghua_metrics as DM  # noqa: E402
import donghua_parse as DP  # noqa: E402
import fusion_report as F  # noqa: E402
import fusion_report_build as B  # noqa: E402
import report_sets as R  # noqa: E402
from selftest_console import Checker  # noqa: E402

BAR = "=" * 66
NEW = "neware_bts_188"
DH = "donghua_dh7006b"


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

class _Proc:
    def __init__(self, pid):
        self.pid = pid


def _spawn_stub(captured):
    def _spawn(cmd, cwd=None, log_path=None):
        captured.append(list(cmd))
        return _Proc(os.getpid())
    return _spawn


def _make_neware(data_dir: Path) -> dict:
    """用 tests/fixtures/dev_data 复制 4 份数据集作为新威四角色（a/b/c/d）。"""
    src = ROOT / "tests" / "fixtures" / "dev_data" / "channel=27-188-10-4" / "testid=266"
    manifest = ROOT / "tests" / "fixtures" / "dev_data" / "manifest.jsonl"
    rec0 = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    specs = [("a", "27-188-10-1", "447"), ("b", "27-188-10-2", "448"),
             ("c", "27-188-10-3", "449"), ("d", "27-188-10-4", "450")]
    lines = []
    ids = {}
    for role, channel, testid in specs:
        ddir = data_dir / ("channel=%s" % channel) / ("testid=%s" % testid)
        shutil.copytree(src, ddir)
        rec = dict(rec0)
        rec.update({"channel": channel, "testid": testid,
                    "key": "%s|%s" % (channel, testid), "dir": str(ddir)})
        lines.append(json.dumps(rec, ensure_ascii=False))
        ids[role] = "neware_bts_188:%s:%s" % (channel, testid)
    with open(data_dir / "manifest.jsonl", "w", encoding="utf-8",
              newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return ids


def _neware_set(set_id: str, ids: dict) -> dict:
    return {
        "schema_version": R.SCHEMA_VERSION,
        "id": set_id,
        "device_id": NEW,
        "name": "新威四角色组（自测）",
        "status": "confirmed",
        "groups": {role: {"label": R.NEWARE_ROLE_LABELS[role]}
                   for role in ("a", "b", "c", "d")},
        "roles": {role: {"dataset_id": ids[role]}
                  for role in ("a", "b", "c", "d")},
        "params": {},
    }


def _clean_set(draft: dict) -> dict:
    return {k: v for k, v in draft.items() if k not in ("missing", "warnings")}


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _start_job(data_dir: Path, payload: dict) -> Path:
    captured = []
    res = F.start_job(data_dir, payload, spawn=_spawn_stub(captured))
    if not res.get("ok"):
        raise AssertionError("start_job 失败：%s" % res)
    return data_dir / "reports" / "fusion" / res["job_id"]


def _table_dims(html: str, bid: str):
    m = re.search(r'<table class="report-table" data-table="%s">(.*?)</table>'
                  % re.escape(bid), html, re.S)
    if not m:
        return None
    seg = m.group(1)
    head = re.search(r"<thead>(.*?)</thead>", seg, re.S)
    body = re.search(r"<tbody>(.*?)</tbody>", seg, re.S)
    headers = re.findall(r"<th>.*?</th>", head.group(1) if head else "")
    rows = re.findall(r"<tr>(.*?)</tr>", body.group(1) if body else "", re.S)
    cells = [len(re.findall(r"<td[^>]*>.*?</td>", r, re.S)) for r in rows]
    return len(headers), len(rows), cells


def _figures(job_dir: Path) -> list:
    d = job_dir / "figures"
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.glob("*.png"))


# ---------------------------------------------------------------------------
# ① 单设备：新威
# ---------------------------------------------------------------------------

def test_single_neware(c: Checker, data_dir: Path) -> None:
    print(BAR); print("① 单设备（新威）--mock-ai 构建"); print(BAR)
    job_dir = _start_job(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_selftest"},
        "params": {"temperature": "30 ℃"},
    })
    before = _read_json(job_dir / "state.json")
    t0 = time.time()
    rc = B.main(["--job-dir", str(job_dir), "--data-dir", str(data_dir),
                 "--mock-ai"])
    elapsed = time.time() - t0
    c.ok(rc == 0, "构建退出码 0（%.1fs）" % elapsed,
         "log=" + (job_dir / "build.log").read_text(encoding="utf-8")[-400:])
    state = _read_json(job_dir / "state.json")
    c.ok(state.get("state") == "done" and state.get("stage") == "render"
         and state.get("ended_at") and state.get("error") is None,
         "state=done / stage=render / ended_at / error=null", str(state))
    c.ok(state.get("job_id") == before.get("job_id")
         and state.get("pid") == before.get("pid")
         and state.get("report_type") == "single_neware"
         and state.get("started_at") == before.get("started_at"),
         "更新 state.json 保留 job_id/pid/report_type/started_at 既有字段")

    metrics_path = job_dir / "metrics.json"
    metrics_text = metrics_path.read_text(encoding="utf-8")
    metrics = json.loads(metrics_text)
    c.ok(set(("neware", "donghua", "meta")).issubset(metrics),
         "metrics.json 顶层键 neware/donghua/meta 齐全", str(list(metrics)))
    nw = metrics.get("neware") or {}
    c.ok(all(k in nw for k in ("first_cycle", "long_cycle", "rate",
                               "voltage", "dqdv")),
         "neware.{first_cycle,long_cycle,rate,voltage,dqdv} 齐全", str(list(nw)))
    dh = metrics.get("donghua") or {}
    c.ok(all(k in dh for k in ("cv", "eis", "lsv")),
         "donghua.{cv,eis,lsv} 顶层键保留（单设备新威为空对象）", str(list(dh)))
    c.ok("NaN" not in metrics_text and "Infinity" not in metrics_text,
         "metrics.json 无 NaN/Infinity")
    c.ok(metrics["neware"]["first_cycle"]["experimental"].get("ce") is not None
         and metrics["neware"]["long_cycle"]["experimental"].get(
             "effective_cycles") is not None,
         "新威首圈/长循环指标由程序计算（非空）",
         str(metrics["neware"]["first_cycle"]["experimental"]))
    c.ok(len(metrics["neware"]["rate"]["steps"]) >= 1
         and metrics["neware"]["dqdv"]["experimental"].get("cycles_drawn"),
         "倍率分档与多圈 dQ/dV 圈次记录存在")
    c.ok(isinstance(_read_json(job_dir / "chart_data.json"), dict),
         "chart_data.json 存在且可解析")
    figs = _figures(job_dir)
    c.ok(figs == ["01_first_cycle.png", "03_long_cycle.png", "05_rate.png",
                  "07_avg_voltage_dv.png", "08_dqdv_multicycle.png"],
         "单设备新威生成 5 张图（01/03/05/07/08）", str(figs))
    c.ok(all((job_dir / "figures" / f).stat().st_size > 0 for f in figs),
         "5 张图文件非空")
    sec_files = sorted(p.stem for p in (job_dir / "sections").glob("*.json"))
    c.ok(set(sec_files) == set(B.REQUIRED_BLOCKS["single_neware"]),
         "sections/*.json 覆盖单设备新威必需块（28 块）", str(len(sec_files)))
    html = (job_dir / "report.html").read_text(encoding="utf-8")
    c.ok(all(('data-block="%s"' % bid) in html
             for bid in B.REQUIRED_BLOCKS["single_neware"]),
         "HTML 含单设备新威全部必需块 ID")
    c.ok(all(('data-block="%s"' % bid) not in html
             for bid in ("2.2", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")),
         "单设备新威不含跨设备块/缺失设备块（2.2/TBL_2_3/TBL_3_5/4.3_*）")
    c.ok("<!--BLOCK:" not in html and "{{" not in html and "}}" not in html
         and "TBD" not in html and "TODO" not in html and "待填" not in html,
         "HTML 无未替换占位/占位符")
    c.ok(_table_dims(html, "TBL_MAIN")[:2] == (3, 4)
         and _table_dims(html, "TBL_APPX")[:2] == (3, 3),
         "单设备表：TBL_MAIN 3 列×4 行、TBL_APPX 3 列×3 行",
         str((_table_dims(html, "TBL_MAIN"), _table_dims(html, "TBL_APPX"))))
    c.ok(html.count("<img ") == 5
         and all(("figures/%s" % f) in html for f in figs),
         "HTML 5 个图位与实际 figures/*.png 对应")
    c.ok("默认假设" in html and "用户提供" in html,
         "参数来源脚注包含默认假设/用户提供（新威组无 from_set 参数）")
    low = html.lower()
    c.ok(str(data_dir).lower() not in low and str(job_dir).lower() not in low
         and not re.search(r"[a-z]:[\\/]", html),
         "HTML 不含本机绝对路径")
    log_text = (job_dir / "build.log").read_text(encoding="utf-8")
    c.ok(all(("[%s]" % st) in log_text for st in B.STAGES),
         "build.log 记录全部阶段前缀")
    c.ok(str(data_dir).lower() not in log_text.lower()
         and str(job_dir).lower() not in log_text.lower(),
         "build.log 不含本机绝对路径")
    c.ok(B.validate_job(job_dir, _read_json(job_dir / "inputs.json")) == [],
         "校验器对合法单设备新威产物通过")


# ---------------------------------------------------------------------------
# ② 单设备：东华（真实 A4 report_metrics 一次）
# ---------------------------------------------------------------------------

def test_single_donghua(c: Checker, data_dir: Path, captured: dict) -> float:
    print(BAR); print("② 单设备（东华）--mock-ai + 真实 A4 report_metrics"); print(BAR)
    job_dir = _start_job(data_dir, {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
    })
    orig = DM.report_metrics

    def wrapped(*args, **kwargs):
        res = orig(*args, **kwargs)
        captured["result"] = res
        return res

    DM.report_metrics = wrapped
    try:
        t0 = time.time()
        rc = B.main(["--job-dir", str(job_dir), "--data-dir", str(data_dir),
                     "--mock-ai"])
        elapsed = time.time() - t0
    finally:
        DM.report_metrics = orig
    c.ok(rc == 0, "构建退出码 0（真实 A4 %.1fs）" % elapsed,
         "log=" + (job_dir / "build.log").read_text(encoding="utf-8")[-400:])
    c.ok("result" in captured and captured["result"].get("ok") is True,
         "真实 A4 report_metrics 被调用且 ok=True")
    state = _read_json(job_dir / "state.json")
    c.ok(state.get("state") == "done" and state.get("stage") == "render",
         "state=done / stage=render", str(state))
    metrics = _read_json(job_dir / "metrics.json")
    dh = metrics.get("donghua") or {}
    c.ok(dh.get("cv", {}).get("ok") is True
         and dh.get("eis", {}).get("ok") is True
         and dh.get("lsv", {}).get("ok") is True,
         "metrics.json.donghua 直接来自 A4（cv/eis/lsv ok=True）")
    c.ok(dh["cv"].get("comparison", {}).get("Dapp_a", {}).get("experimental")
         is not None
         and dh["lsv"]["oxidation"]["groups"]["experimental"]["display"].get(
             "I_4_5_ma_cm2") is not None,
         "东华关键指标写入 metrics.json（CV Dapp / LSV 4.5V）")
    figs = _figures(job_dir)
    c.ok(figs == ["02_lsv_reduction_oxidation.png",
                  "04_eis_nyquist_4states.png", "06_cv_rs.png"],
         "单设备东华生成 3 张图（02/04/06）", str(figs))
    sec_files = sorted(p.stem for p in (job_dir / "sections").glob("*.json"))
    c.ok(set(sec_files) == set(B.REQUIRED_BLOCKS["single_donghua"]),
         "sections/*.json 覆盖单设备东华必需块（28 块）", str(len(sec_files)))
    html = (job_dir / "report.html").read_text(encoding="utf-8")
    c.ok(all(('data-block="%s"' % bid) in html
             for bid in B.REQUIRED_BLOCKS["single_donghua"]),
         "HTML 含单设备东华全部必需块 ID")
    c.ok(all(('data-block="%s"' % bid) not in html
             for bid in ("2.1", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")),
         "单设备东华不含跨设备块/缺失设备块（2.1/TBL_2_3/TBL_3_5/4.3_*）")
    c.ok("数据来源表" not in html
         and html.count('data-table="TBL_MAIN"') == 1,
         "HTML 表格位置正常（TBL_MAIN 存在）")
    c.ok(_table_dims(html, "TBL_MAIN")[:2] == (3, 4)
         and _table_dims(html, "TBL_APPX")[:2] == (3, 3),
         "单设备表：TBL_MAIN 3 列×4 行、TBL_APPX 3 列×3 行")
    c.ok(html.count("<img ") == 4
         and html.count("figures/02_lsv_reduction_oxidation.png") == 2,
         "东华 3 图实际文件 + 3.4 复用图 02（HTML 4 个图位/不新增图位）")
    c.ok("数据集配置" in html and "默认假设" in html,
         "参数来源脚注包含数据集配置/默认假设")
    c.ok(B.validate_job(job_dir, _read_json(job_dir / "inputs.json")) == [],
         "校验器对合法单设备东华产物通过")
    c.ok(str(data_dir).lower() not in html.lower()
         and str(job_dir).lower() not in html.lower(),
         "HTML 不含本机绝对路径")
    return elapsed


# ---------------------------------------------------------------------------
# ③ 融合（东华 × 新威，复用 A4 同源结果）
# ---------------------------------------------------------------------------

def test_fusion(c: Checker, data_dir: Path, captured: dict) -> None:
    print(BAR); print("③ 融合（东华 × 新威）--mock-ai 构建"); print(BAR)
    job_dir = _start_job(data_dir, {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        "device_2": {"device_id": NEW, "set_id": "neware_selftest"},
        "params": {"temperature": "30 ℃"},
    })
    inputs = _read_json(job_dir / "inputs.json")
    c.ok(inputs.get("report_type") == "fusion",
         "A6 start_job 生成 fusion inputs.json")
    orig = DM.report_metrics
    DM.report_metrics = lambda *a, **k: captured["result"]
    try:
        t0 = time.time()
        rc = B.main(["--job-dir", str(job_dir), "--data-dir", str(data_dir),
                     "--mock-ai"])
        elapsed = time.time() - t0
    finally:
        DM.report_metrics = orig
    c.ok(rc == 0, "融合构建退出码 0（复用 A4 结果 %.1fs）" % elapsed,
         "log=" + (job_dir / "build.log").read_text(encoding="utf-8")[-500:])
    state = _read_json(job_dir / "state.json")
    c.ok(state.get("state") == "done" and state.get("stage") == "render"
         and state.get("report_type") == "fusion",
         "state=done / stage=render / report_type=fusion")

    metrics = _read_json(job_dir / "metrics.json")
    c.ok(set(("neware", "donghua", "meta")).issubset(metrics)
         and all(k in metrics["neware"] for k in
                 ("first_cycle", "long_cycle", "rate", "voltage", "dqdv"))
         and all(k in metrics["donghua"] for k in ("cv", "eis", "lsv")),
         "融合 metrics.json 顶层键/子键齐全")
    meta = metrics.get("meta") or {}
    c.ok(meta.get("report_type") == "fusion"
         and meta.get("job_id") == state.get("job_id")
         and meta.get("params_sources", {}).get("temperature", {}).get("source")
         == "user"
         and meta.get("params_sources", {}).get("area_cm2", {}).get("source")
         == "from_set"
         and meta.get("params_sources", {}).get("active_mass_mg", {}).get(
             "source") == "default",
         "meta 记录 report_type/job_id/params_sources（default/from_set/user）",
         str(meta.get("params_sources", {}).get("temperature")))
    c.ok(meta.get("decoder_versions") and meta.get("generated_at"),
         "meta 记录 generated_at 与 decoder_versions")

    figs = _figures(job_dir)
    expected_figs = ["01_first_cycle.png", "02_lsv_reduction_oxidation.png",
                     "03_long_cycle.png", "04_eis_nyquist_4states.png",
                     "05_rate.png", "06_cv_rs.png", "07_avg_voltage_dv.png",
                     "08_dqdv_multicycle.png"]
    c.ok(figs == expected_figs, "融合生成全部 8 张图（命名按 §2.8）", str(figs))
    c.ok(all((job_dir / "figures" / f).stat().st_size > 1000 for f in figs),
         "8 张图文件均非空（>1000 字节）",
         str([(f, (job_dir / "figures" / f).stat().st_size) for f in figs]))
    chart = _read_json(job_dir / "chart_data.json")
    c.ok(len(chart.get("figures") or []) == 8
         and all(("neware" in chart, "donghua" in chart)),
         "chart_data.json 记录 8 张图元信息与两类设备图数据")

    sec_files = sorted(p.stem for p in (job_dir / "sections").glob("*.json"))
    c.ok(set(sec_files) == set(B.REQUIRED_BLOCKS["fusion"]),
         "sections/*.json 覆盖融合全部 33 个块 ID", str(len(sec_files)))
    html = (job_dir / "report.html").read_text(encoding="utf-8")
    c.ok(all(('data-block="%s"' % bid) in html
             for bid in B.REQUIRED_BLOCKS["fusion"]),
         "融合 HTML 含 §2.10/§8.2 全部块 ID")
    for bid in ("2.1", "2.2", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"):
        c.ok(('data-block="%s"' % bid) in html, "融合 HTML 含块 %s" % bid)
    c.ok("4.3　联合机制判断" in html, "融合 HTML 含 4.3 联合机制判断标题")
    dims = {
        "TBL_MAIN": _table_dims(html, "TBL_MAIN"),
        "TBL_2_3": _table_dims(html, "TBL_2_3"),
        "TBL_3_5": _table_dims(html, "TBL_3_5"),
        "TBL_APPX": _table_dims(html, "TBL_APPX"),
    }
    c.ok(dims["TBL_MAIN"] == (4, 4, [4, 4, 4, 4]),
         "TBL_MAIN 4 列 × 4 行", str(dims["TBL_MAIN"]))
    c.ok(dims["TBL_2_3"] == (3, 4, [3, 3, 3, 3]),
         "TBL_2_3 3 列 × 4 行", str(dims["TBL_2_3"]))
    c.ok(dims["TBL_3_5"] == (5, 4, [5, 5, 5, 5]),
         "TBL_3_5 5 列 × 4 行", str(dims["TBL_3_5"]))
    c.ok(dims["TBL_APPX"] == (3, 6, [3, 3, 3, 3, 3, 3]),
         "TBL_APPX 3 列 × 6 行", str(dims["TBL_APPX"]))
    c.ok(html.count("<img ") == 8
         and all(("figures/%s" % f) in html for f in expected_figs),
         "融合 HTML 8 个图位与实际 figures/*.png 对应")
    c.ok("默认假设" in html and "数据集配置" in html and "用户提供" in html,
         "参数来源脚注呈现 默认假设/数据集配置/用户提供 三种来源")
    c.ok("<!--BLOCK:" not in html and "{{" not in html and "}}" not in html
         and "TBD" not in html and "TODO" not in html and "待填" not in html,
         "融合 HTML 无未替换占位/占位符")
    low = html.lower()
    c.ok(str(data_dir).lower() not in low and str(job_dir).lower() not in low
         and not re.search(r"[a-z]:[\\/]", html),
         "融合 HTML 不含本机绝对路径")
    c.ok(all(("figures/%s" % f) in html for f in expected_figs)
         and "src=\"figures/" in html,
         "HTML 图片均使用相对 figures/ 路径")
    log_text = (job_dir / "build.log").read_text(encoding="utf-8")
    seq = re.findall(r"^\[[^\]]+\]\s+\[([^\]]+)\]", log_text, re.M)
    it = iter(seq)
    c.ok(all(any(x == st for x in it) for st in B.STAGES),
         "build.log 按阶段顺序记录 validate→…→render", str(seq))
    c.ok(str(data_dir).lower() not in log_text.lower()
         and str(job_dir).lower() not in log_text.lower(),
         "融合 build.log 不含本机绝对路径")
    c.ok(B.validate_job(job_dir, inputs) == [],
         "校验器对合法融合产物通过")

    # 打印 metrics 样例摘要（供交接/QA 抽检）
    sample = {
        "neware.first_cycle.experimental": metrics["neware"]["first_cycle"][
            "experimental"],
        "neware.long_cycle.experimental": metrics["neware"]["long_cycle"][
            "experimental"],
        "neware.rate.retention": metrics["neware"]["rate"]["retention"],
        "donghua.cv.comparison.Dapp_a": metrics["donghua"]["cv"]["comparison"][
            "Dapp_a"],
        "donghua.eis.max_rmse_rel": metrics["donghua"]["eis"]["max_rmse_rel"],
        "donghua.lsv.oxidation.I45": metrics["donghua"]["lsv"]["oxidation"][
            "groups"]["experimental"]["display"]["I_4_5_ma_cm2"],
    }
    print("  metrics 摘要：")
    for k, v in sample.items():
        print("    %s = %s" % (k, json.dumps(v, ensure_ascii=False)[:200]))


# ---------------------------------------------------------------------------
# ④ 校验器正/负例
# ---------------------------------------------------------------------------

def test_validator_negative(c: Checker, data_dir: Path) -> None:
    print(BAR); print("④ 校验器正/负例"); print(BAR)
    job_dir = None
    for p in sorted((data_dir / "reports" / "fusion").iterdir()):
        st = _read_json(p / "state.json")
        if st.get("report_type") == "fusion" and st.get("state") == "done":
            job_dir = p
            break
    c.ok(job_dir is not None, "找到已完成融合任务用于校验器负例")
    if job_dir is None:
        return
    inputs = _read_json(job_dir / "inputs.json")
    c.ok(B.validate_job(job_dir, inputs) == [], "正例：合法融合产物校验通过")
    sum1 = job_dir / "sections" / "SUM1.json"
    original = sum1.read_text(encoding="utf-8")

    def restore():
        sum1.write_text(original, encoding="utf-8", newline="\n")

    # 1) 白名单外数字
    doc = json.loads(original)
    doc["text"] = "该检测数值为 123.456%，不在白名单内。"
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(any("白名单外数字" in e and "123.456" in e for e in errs),
         "负例：AI 段含白名单外数字 → 校验失败", str(errs[:3]))
    restore()

    # 2) 占位符
    for token in ("TBD", "{{X}}"):
        doc = json.loads(original)
        doc["text"] = "本段包含占位符 %s 需要处理。" % token
        sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                        newline="\n")
        errs = B.validate_job(job_dir, inputs)
        c.ok(any("占位" in e for e in errs),
             "负例：AI 段含 %s → 校验失败" % token, str(errs[:3]))
        restore()

    # 3) 合法引用白名单数字
    metrics = _read_json(job_dir / "metrics.json")
    ce = metrics["neware"]["first_cycle"]["experimental"]["ce"]
    doc = json.loads(original)
    doc["text"] = "首圈库伦效率约为 %.2f%%，与程序指标一致。" % ce
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(errs == [], "正例：AI 段引用白名单内数字（%.2f%%）通过" % ce, str(errs))
    restore()

    # 4) 缺少必需块
    target = job_dir / "sections" / "4.4_5.json"
    saved = target.read_text(encoding="utf-8")
    target.unlink()
    errs = B.validate_job(job_dir, inputs)
    c.ok(any("必需块缺失 4.4_5" in e for e in errs),
         "负例：缺少必需块 4.4_5 → 校验失败", str(errs[:3]))
    target.write_text(saved, encoding="utf-8", newline="\n")

    # 5) 表行数不符
    tbl = job_dir / "sections" / "TBL_MAIN.json"
    saved_tbl = tbl.read_text(encoding="utf-8")
    doc = json.loads(saved_tbl)
    doc["rows"] = doc["rows"][:3]
    tbl.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                   newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(any("TBL_MAIN 行数应为 4" in e for e in errs),
         "负例：TBL_MAIN 仅 3 行 → 校验失败", str(errs[:3]))
    tbl.write_text(saved_tbl, encoding="utf-8", newline="\n")
    c.ok(B.validate_job(job_dir, inputs) == [], "恢复后校验重新通过")


# ---------------------------------------------------------------------------
# ⑤ 失败路径
# ---------------------------------------------------------------------------

def test_failures(c: Checker, data_dir: Path) -> None:
    print(BAR); print("⑤ 失败路径（缺 inputs / 坏 job-dir / AI 调用失败）"); print(BAR)
    root = data_dir.parent

    # 缺 inputs.json
    job_dir = root / "job_missing_inputs"
    job_dir.mkdir(parents=True, exist_ok=True)
    rc = B.main(["--job-dir", str(job_dir), "--data-dir", str(data_dir),
                 "--mock-ai"])
    state = _read_json(job_dir / "state.json")
    c.ok(rc != 0 and state.get("state") == "failed"
         and "inputs.json" in str(state.get("error")),
         "缺 inputs.json → state=failed + error，退出码非 0", str(state))
    c.ok(not (job_dir / "report.html").exists(),
         "缺 inputs.json 时不产出 report.html")

    # 坏 JSON inputs
    job_bad = root / "job_bad_json"
    job_bad.mkdir(parents=True, exist_ok=True)
    (job_bad / "inputs.json").write_text("{bad json", encoding="utf-8")
    rc = B.main(["--job-dir", str(job_bad), "--data-dir", str(data_dir),
                 "--mock-ai"])
    st_bad = _read_json(job_bad / "state.json")
    c.ok(rc != 0 and st_bad.get("state") == "failed"
         and st_bad.get("error"),
         "坏 JSON inputs.json → state=failed + error", str(st_bad))
    c.ok(not (job_bad / "report.html").exists(),
         "坏 JSON inputs.json 时不产出 report.html")

    # 坏 job-dir（路径是一个文件）
    bad = root / "bad_job_file"
    bad.write_text("not a directory", encoding="utf-8")
    rc = B.main(["--job-dir", str(bad), "--data-dir", str(data_dir),
                 "--mock-ai"])
    c.ok(rc != 0, "坏 job-dir（文件路径）→ 返回非 0，不抛未捕获异常")

    # 真实 AI 调用失败（不联网：monkeypatch call_ai_model 抛错）
    job2 = _start_job(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_selftest"},
    })
    orig = B.call_ai_model

    def _boom(prompt, job_id="fusion-build"):
        raise B.BuildError("AI 模型调用失败：模拟故障")

    B.call_ai_model = _boom
    try:
        rc = B.main(["--job-dir", str(job2), "--data-dir", str(data_dir)])
    finally:
        B.call_ai_model = orig
    st2 = _read_json(job2 / "state.json")
    c.ok(rc != 0 and st2.get("state") == "failed"
         and "AI" in str(st2.get("error")),
         "真实 AI 失败 → state=failed + error（不静默降级）", str(st2))
    c.ok(not (job2 / "report.html").exists(),
         "AI 失败时不产出 report.html；产物保留供排查")
    c.ok((job2 / "metrics.json").exists() and (job2 / "figures").is_dir(),
         "失败时保留已生成产物（metrics/figures）")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> int:
    c = Checker()
    sample_dh = ROOT / "东华测试软件原数据"
    dev_data = ROOT / "tests" / "fixtures" / "dev_data"
    if not sample_dh.is_dir() or not dev_data.is_dir():
        print("SKIP 缺少本地样本目录：%s / %s" % (sample_dh, dev_data))
        return 0
    for mod in ("numpy", "scipy", "matplotlib"):
        try:
            __import__(mod)
        except Exception as exc:  # noqa: BLE001
            print("SKIP 缺少依赖 %s（%s）：无法运行报告构建自测"
                  % (mod, type(exc).__name__))
            return 0
    root = Path(tempfile.mkdtemp(prefix="fusion_build_selftest_"))
    try:
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        ids = _make_neware(data_dir)
        t0 = time.time()
        DP.build_all_from_root(sample_dh, data_dir)
        print("  （东华本地样本建库 %.1fs）" % (time.time() - t0))
        draft = R.draft_donghua_set(data_dir, "donghua/datasets/pbsf_compare.json")
        dh_set = _clean_set(draft)
        dh_set["status"] = "confirmed"
        R.save_set(data_dir, dh_set)
        R.save_set(data_dir, _neware_set("neware_selftest", ids))

        test_single_neware(c, data_dir)
        captured = {}
        elapsed_dh = test_single_donghua(c, data_dir, captured)
        print("  （单设备东华真实 A4 构建耗时 %.1fs）" % elapsed_dh)
        if "result" not in captured:
            c.ok(False, "未能捕获真实 A4 report_metrics 结果")
            return c.report()
        test_fusion(c, data_dir, captured)
        test_validator_negative(c, data_dir)
        test_failures(c, data_dir)
        return c.report()
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
