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
import math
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


def _dg_dict(d, *keys):
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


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


def _table_text(html: str, bid: str) -> dict:
    """提取表格表头文本与各单元格文本（用于式样对照断言）。"""
    m = re.search(r'<table class="report-table" data-table="%s">(.*?)</table>'
                  % re.escape(bid), html, re.S)
    if not m:
        return {"headers": [], "rows": [], "first_col": []}
    seg = m.group(1)
    head = re.search(r"<thead>(.*?)</thead>", seg, re.S)
    headers = [re.sub(r"<[^>]+>", "", x) for x in re.findall(
        r"<th>.*?</th>", head.group(1) if head else "", re.S)]
    body = re.search(r"<tbody>(.*?)</tbody>", seg, re.S)
    rows = []
    for r in re.findall(r"<tr>(.*?)</tr>", body.group(1) if body else "",
                        re.S):
        cells = [re.sub(r"<[^>]+>", "", c) for c in re.findall(
            r"<td[^>]*>.*?</td>", r, re.S)]
        rows.append(cells)
    return {"headers": headers, "rows": rows,
            "first_col": [r[0] for r in rows if r]}


STYLE_HEADINGS_COMMON = [
    "报告摘要", "主要数据结论一览", "1实验目的", "1.1整体研究目标",
    "1.2联合验证目标", "2实验方法与数据匹配说明", "3测试结果与多源数据分析",
    "3.1初始界面反应与首圈效率", "3.2界面阻抗与循环性能",
    "3.3动力学参数与倍率性能",
    "3.4电压极化特征及氧化稳定性与电池性能", "4综合结论与机制判断",
    "4.1核心电化学性能结论", "4.2电化学特性结论", "4.4后续验证建议",
    "5总结与展望", "5.1电化学测试整体总结", "5.2应用判断",
    "附录数据来源与关键计算口径",
]
STYLE_HEADINGS_NEWARE = [
    "2.1新威电池测试体系",
]
STYLE_HEADINGS_DONGHUA = [
    "2.2东华电化学测试体系",
]
STYLE_HEADINGS_FUSION = [
    "2.3跨平台数据可比性边界", "3.5跨平台数据一致性汇总", "4.3联合机制判断",
]
SPACED_HEADINGS = [
    "1　实验目的", "1.1　整体研究目标", "1.2　联合验证目标",
    "2　实验方法与数据匹配说明", "2.1　新威电池测试体系",
    "2.2　东华电化学测试体系", "2.3　跨平台数据可比性边界",
    "3　测试结果与多源数据分析", "3.1　初始界面反应与首圈效率",
    "3.2　界面阻抗与循环性能", "3.3　动力学参数与倍率性能",
    "3.4　电压极化特征及氧化稳定性与电池性能",
    "3.5　跨平台数据一致性汇总", "4　综合结论与机制判断",
    "4.1　核心电化学性能结论", "4.2　电化学特性结论",
    "4.3　联合机制判断", "4.4　后续验证建议", "5　总结与展望",
    "5.1　电化学测试整体总结", "5.2　应用判断",
    "附录　数据来源与关键计算口径",
]


def _headings_ok(c: Checker, html: str, prefix: str, extra: list) -> None:
    need = list(STYLE_HEADINGS_COMMON) + list(extra)
    missing = [h for h in need if h not in html]
    c.ok(not missing, prefix + "章节/标题文字与式样 2.0 一致（编号与文字间无空格）",
         str(missing))
    spaced = [h for h in SPACED_HEADINGS if h in html]
    c.ok(not spaced, prefix + "标题不含全角空格分隔", str(spaced))


def _title_ok(c: Checker, html: str, sections: dict, prefix: str,
              sources=("默认假设", "用户提供")) -> None:
    title = sections.get("TITLE") or {}
    c.ok(title.get("title_lines") == ["PBSF电化学性能", "多源数据融合分析报告"],
         prefix + "TITLE 默认主标题折为式样 2 行", str(title.get("title_lines")))
    c.ok('<h1 class="doc-title">PBSF电化学性能<br>多源数据融合分析报告</h1>'
         in html, prefix + "HTML 主标题两行显示（16pt）")
    c.ok('<p class="doc-subtitle">新威电池测试数据×东华电化学测试数据</p>'
         in html, prefix + "TITLE 第 2 行为式样副标题")
    c.ok("研究对象：钠离子电池醚类电解液PBSF添加剂（1 wt%）" in html,
         prefix + "TITLE 第 3 行为式样研究对象句")
    c.ok("对照体系：STD基础电解液" in html,
         prefix + "TITLE 第 4 行为式样对照体系句")
    c.ok("报告类型：" not in html, prefix + "TITLE 不再内联「报告类型：…」")
    c.ok(len(title.get("param_sources") or []) == 19
         and "参数来源：" in html
         and all(s in html for s in sources),
         prefix + "参数来源脚注保留（19 项、来源文案可查）")


def _term_ok(c: Checker, html: str, sections: dict, prefix: str) -> None:
    wrong = "库" + "伦"
    texts = [html]
    for sec in sections.values():
        if isinstance(sec, dict):
            texts.append(json.dumps(sec, ensure_ascii=False))
    tpl = (ROOT / "scaffold" / "报告渲染模板_融合.html").read_text(
        encoding="utf-8")
    texts.append(tpl)
    prompt_dir = ROOT / "scaffold" / "提示词_fusion"
    for p in sorted(prompt_dir.glob("*")):
        if p.is_file():
            texts.append(p.read_text(encoding="utf-8"))
    bad = [i for i, t in enumerate(texts) if wrong in t]
    c.ok(not bad, prefix + "全文/模板/提示词无「%s」残留，统一为「库仑」" % wrong,
         str(bad[:3]))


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
    sections = {p.stem: _read_json(p)
                for p in sorted((job_dir / "sections").glob("*.json"))}
    c.ok(all(('data-block="%s"' % bid) in html
             for bid in B.REQUIRED_BLOCKS["single_neware"]),
         "HTML 含单设备新威全部必需块 ID")
    c.ok(all(('data-block="%s"' % bid) not in html
             for bid in ("2.2", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")),
         "单设备新威不含跨设备块/缺失设备块（2.2/TBL_2_3/TBL_3_5/4.3_*）")
    _headings_ok(c, html, "单设备新威：", STYLE_HEADINGS_NEWARE)
    _title_ok(c, html, sections, "单设备新威：")
    _term_ok(c, html, sections, "单设备新威：")
    c.ok('<div class="goal-list"><p>' in html and "<ol" not in html
         and len(re.findall(r"<p>", re.search(
             r'data-block="1\.2">(.*?)</div>', html, re.S).group(1))) == 4,
         "1.2 四条目标按式样无显式编号/无列表序号渲染")
    c.ok(all(not (sections.get("4.4_%d" % i) or {}).get("prefix")
             for i in range(1, 6))
         and sections["4.1_1"].get("prefix") == "（1）"
         and sections["4.2_1"].get("prefix") == "（1）",
         "4.1/4.2 保留（1）..（4）编号前缀；4.4 无编号前缀")
    bad_44 = []
    for i in range(1, 6):
        m = re.search(r'data-block="4\.4_%d">(.*?)</div>' % i, html, re.S)
        seg = m.group(1) if m else ""
        if not re.search(r"<p>", seg) or re.search(r"<p>\s*（", seg):
            bad_44.append(i)
    c.ok(not bad_44, "4.4 五条为无「（1）」前缀的独立段落", str(bad_44))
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
    sections = {p.stem: _read_json(p)
                for p in sorted((job_dir / "sections").glob("*.json"))}
    c.ok(all(('data-block="%s"' % bid) in html
             for bid in B.REQUIRED_BLOCKS["single_donghua"]),
         "HTML 含单设备东华全部必需块 ID")
    c.ok(all(('data-block="%s"' % bid) not in html
             for bid in ("2.1", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")),
         "单设备东华不含跨设备块/缺失设备块（2.1/TBL_2_3/TBL_3_5/4.3_*）")
    _headings_ok(c, html, "单设备东华：", STYLE_HEADINGS_DONGHUA)
    _title_ok(c, html, sections, "单设备东华：", sources=("默认假设", "数据集配置"))
    _term_ok(c, html, sections, "单设备东华：")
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
    sections = {p.stem: _read_json(p)
                for p in sorted((job_dir / "sections").glob("*.json"))}
    c.ok(all(('data-block="%s"' % bid) in html
             for bid in B.REQUIRED_BLOCKS["fusion"]),
         "融合 HTML 含 §2.10/§8.2 全部块 ID")
    for bid in ("2.1", "2.2", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"):
        c.ok(('data-block="%s"' % bid) in html, "融合 HTML 含块 %s" % bid)
    c.ok("4.3联合机制判断" in html, "融合 HTML 含 4.3联合机制判断 标题（无全角空格）")
    _headings_ok(c, html, "融合：", STYLE_HEADINGS_NEWARE +
                 STYLE_HEADINGS_DONGHUA + STYLE_HEADINGS_FUSION)
    _title_ok(c, html, sections, "融合：",
              sources=("默认假设", "数据集配置", "用户提供"))
    _term_ok(c, html, sections, "融合：")
    prompt_dir = ROOT / "scaffold" / "提示词_fusion"
    sysp = (prompt_dir / "_system_prompt.txt").read_text(encoding="utf-8")
    block_prompts = [p for p in sorted(prompt_dir.glob("*.txt"))
                     if p.name not in ("README.txt", "_system_prompt.txt")]
    c.ok("逐字复制" in sysp and "6.48×10⁻¹³" in sysp
         and "展示精度" in sysp and "有效数字不超过 6 位" in sysp,
         "系统提示词硬化：数值逐字复制/不改写 + 展示精度规则")
    c.ok("禁止推算新数" in sysp and "均接近 99.5%" in sysp
         and "求平均" in sysp,
         "系统提示词禁止求平均/折中/合并/推算新数值（含 99.43/99.68→99.5 反例）")
    c.ok(len(block_prompts) == 27
         and all("逐字复制" in p.read_text(encoding="utf-8")
                 and "展示精度" in p.read_text(encoding="utf-8")
                 and "求平均" in p.read_text(encoding="utf-8")
                 for p in block_prompts),
         "各块提示词含数值写法要求（展示精度/逐字复制/禁止推算）")
    c.ok("首圈库仑效率" in html and "库仑效率" in html,
         "融合 HTML 使用式样术语「首圈库仑效率」")
    c.ok("（1）" in html and "（3）" in html and "（4）" in html,
         "4.1/4.2 结论保留（1）..（4）编号前缀")
    c.ok(not re.search(r'data-block="4\.4_\d">\s*<p>（', html),
         "4.4 五条无「（1）」前缀")
    # 3.x 程序段顺序/分段（式样 2.0）
    for bid in ("3.1", "3.2", "3.3", "3.4"):
        paras = (sections.get(bid) or {}).get("program_paragraphs") or []
        c.ok(len(paras) == 3,
             "融合 %s 程序段按式样分 3 段（如 3.1 首圈→LSV还原→LSV氧化）" % bid,
             str(len(paras)))
    c.ok("mAh·g⁻¹" in html and "mA·cm⁻²" in html and "mV·s⁻¹" in html,
         "单位与式样一致（mAh·g⁻¹ / mA·cm⁻² / mV·s⁻¹）")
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
    # 4 张表表头/行名与式样 2.0 逐项对照
    t_main = _table_text(html, "TBL_MAIN")
    c.ok(t_main["headers"] == ["分析维度", "新威结果", "东华结果", "联合判断"]
         and t_main["first_col"] == ["初始界面反应", "界面阻抗",
                                     "动力学/倍率", "高电压稳定性"],
         "TBL_MAIN 表头/行名对齐式样", str(t_main))
    t_23 = _table_text(html, "TBL_2_3")
    c.ok(t_23["headers"] == ["数据组合", "匹配程度", "本报告采用的分析方式"]
         and t_23["first_col"] == [
             "新威首圈CE/不可逆容量↔东华LSV还原",
             "新威长循环↔东华EIS",
             "新威倍率↔东华CV/Dapp",
             "新威电池性能↔东华LSV氧化"],
         "TBL_2_3 表头第3列=「本报告采用的分析方式」、4 行名对齐式样",
         str(t_23))
    t_35 = _table_text(html, "TBL_3_5")
    c.ok(t_35["headers"] == ["关联维度", "新威证据", "东华证据",
                             "一致性判断", "当前结论"]
         and t_35["first_col"] == ["初始界面形成", "界面阻抗/循环",
                                   "动力学/倍率", "氧化稳定性"],
         "TBL_3_5 表头/行名对齐式样", str(t_35))
    t_appx = _table_text(html, "TBL_APPX")
    c.ok(t_appx["headers"] == ["数据模块", "来源数据",
                               "本报告采用的关键数值/口径"]
         and t_appx["first_col"] == [
             "新威长循环", "新威倍率", "新威首圈/dQdV",
             "东华 CV/Randles–Sevcik", "东华 EIS", "东华 LSV"],
         "TBL_APPX 表头/6 行模块名对齐式样", str(t_appx))
    # 附录 CV 行 K_a 与正文/TBL_MAIN/图 6 脚注统一为 mA 口径（避免 A 口径 0.217/0.209）
    cv_fit_e = _dg_dict(metrics, "donghua", "cv", "groups",
                        "experimental", "fit") or {}
    cv_fit_c = _dg_dict(metrics, "donghua", "cv", "groups",
                        "control", "fit") or {}
    k_e = B._cv_k_ma(cv_fit_e, "anodic")
    k_c = B._cv_k_ma(cv_fit_c, "anodic")
    appx_cv_row = next((r for r in t_appx["rows"]
                        if r and r[0] == "东华 CV/Randles–Sevcik"), [])
    appx_cv_text = appx_cv_row[2] if len(appx_cv_row) > 2 else ""
    expect_k = "K_a %s/%s" % (B._fmt(k_e, 1), B._fmt(k_c, 1))
    old_k = "K_a %s/%s" % (
        B._fmt((cv_fit_e.get("anodic") or {}).get("K"), 3),
        B._fmt((cv_fit_c.get("anodic") or {}).get("K"), 3))
    c.ok(k_e is not None and k_c is not None
         and expect_k in appx_cv_text and old_k not in appx_cv_text
         and expect_k in html,
         "TBL_APPX 东华 CV 行 K_a 与正文/TBL_MAIN 同为 mA 口径（%s）" % expect_k,
         "%s / old=%s" % (appx_cv_text[:160], old_k))
    # TITLE 自定义回退（标题换行 / 标签回退）
    pctx2, _ = B._normalize_params(inputs.get("params") or {})
    pctx2["experimental_label"] = {"value": "PBSF-X", "source": "user",
                                   "source_label": "用户提供"}
    pctx2["control_label"] = {"value": "CTL-Y", "source": "user",
                              "source_label": "用户提供"}
    pctx2["report_title"] = {"value": "自定义\n双行标题", "source": "user",
                             "source_label": "用户提供"}
    secs2 = B._build_sections(job_dir, "fusion", inputs, pctx2, metrics, chart)
    c.ok(secs2["TITLE"]["title_lines"] == ["自定义", "双行标题"]
         and secs2["TITLE"]["research"] == "研究对象：PBSF-X"
         and secs2["TITLE"]["control"] == "对照体系：CTL-Y",
         "TITLE 自定义标题按换行/标签回退（无匹配则单行/回退标签）",
         str(secs2["TITLE"]["title_lines"]))
    c.ok(B._title_lines("自定义单行标题") == ["自定义单行标题"],
         "TITLE 自定义无匹配标题保持单行")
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
    doc["text"] = "首圈库仑效率约为 %.2f%%，与程序指标一致。" % ce
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(errs == [], "正例：AI 段引用白名单内数字（%.2f%%）通过" % ce, str(errs))
    restore()

    # 3b) 术语错误（库+伦）→ 校验失败
    doc = json.loads(original)
    doc["text"] = "首圈库" + "伦效率与程序指标一致。"
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(any("术语" in e and "库仑" in e for e in errs),
         "负例：AI 段使用错误术语 → 校验失败", str(errs[:3]))
    restore()

    # 3c) 按显示精度舍入匹配（科学计数法/小数；真实 3.3 现场文本）
    cv_comp = ((metrics.get("donghua") or {}).get("cv") or {}).get(
        "comparison") or {}
    da_e = (cv_comp.get("Dapp_a") or {}).get("experimental")
    da_c = (cv_comp.get("Dapp_a") or {}).get("control")
    dc_e = (cv_comp.get("Dapp_c") or {}).get("experimental")
    dc_c = (cv_comp.get("Dapp_c") or {}).get("control")
    c.ok(all(isinstance(x, (int, float)) for x in (da_e, da_c, dc_e, dc_c)),
         "用于舍入白名单测试的 Dapp 数值存在于 metrics.json",
         str((da_e, da_c, dc_e, dc_c)))
    wl = B._build_whitelist(metrics, inputs.get("params") or {})
    c.ok(da_e is not None and any(
        abs(w - da_e) <= abs(da_e) * 1e-9 for w in wl),
        "白名单保留极小科学计数值（未被 round(...,12) 合并为 0）")
    sci_text = (
        "表观扩散系数 Dapp 在氧化与还原方向分别为 %s cm²·s⁻¹ 与 %s cm²·s⁻¹，"
        "略高于 STD 体系的 %s cm²·s⁻¹ 与 %s cm²·s⁻¹。" % (
            B._fmt_sci(da_e, 2), B._fmt_sci(dc_e, 2),
            B._fmt_sci(da_c, 2), B._fmt_sci(dc_c, 2)))
    sec33 = job_dir / "sections" / "3.3.json"
    orig33 = sec33.read_text(encoding="utf-8")
    doc = json.loads(orig33)
    doc["ai_text"] = sci_text
    sec33.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                     newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(errs == [], "正例：AI 段 3.3 科学计数法按显示精度舍入命中白名单",
         "%s | %s" % (errs[:3], sci_text))
    # 更低显示精度（2 位有效数字）同样通过：7.80×10⁻¹³ → 7.8×10⁻¹³
    doc = json.loads(orig33)
    doc["ai_text"] = sci_text.replace(
        B._fmt_sci(dc_e, 2), B._fmt_sci(dc_e, 1))
    sec33.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                     newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(errs == [], "正例：AI 段低显示精度（7.8×10⁻¹³）舍入匹配通过",
         str(errs[:3]))
    sec33.write_text(orig33, encoding="utf-8", newline="\n")

    # 3d) 舍入匹配不弱化闸门：无关数字与邻近错误值仍失败
    doc = json.loads(original)
    doc["text"] = "数值 123.456% 与 999.9×10⁻¹³ 不应通过白名单。"
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    joined = "；".join(errs)
    c.ok(any("白名单外数字" in e for e in errs)
         and "123.456" in joined and "9.999e-11" in joined,
         "负例：舍入白名单下 123.456% 与 999.9×10⁻¹³ 仍失败", str(errs[:3]))
    restore()
    doc = json.loads(original)
    doc["text"] = "表观扩散系数约为 7.81×10⁻¹³ cm²·s⁻¹。"
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(any("白名单外数字" in e for e in errs),
         "负例：邻近错误值 7.81×10⁻¹³（3 位）仍失败", str(errs[:3]))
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

    # 6) digest 展示精度归一（仅给 AI 的 digest；不改 metrics/程序段/表格/图）
    pctx, _ = B._normalize_params(inputs.get("params") or {})
    digest = B._metrics_digest(metrics, pctx, "fusion")
    digest_json = json.dumps(digest, ensure_ascii=False)
    dapp_dig = (digest.get("donghua") or {}).get("cv", {}).get(
        "comparison", {}).get("Dapp_a") or {}
    dapp_dig_c = (digest.get("donghua") or {}).get("cv", {}).get(
        "comparison", {}).get("Dapp_c") or {}
    c.ok(dapp_dig.get("experimental") == 6.48e-13
         and dapp_dig.get("control") == 6.05e-13
         and dapp_dig_c.get("experimental") == 7.8e-13
         and dapp_dig_c.get("control") == 7.02e-13,
         "digest 展示精度：Dapp 3 位有效数字（6.48e-13 / 6.05e-13 / 7.80e-13 / 7.02e-13）",
         str((dapp_dig, dapp_dig_c)))
    fit_e_dig = ((digest.get("donghua") or {}).get("cv", {}).get(
        "groups", {}).get("experimental", {}).get("fit") or {}).get("anodic") or {}
    fit_c_dig = ((digest.get("donghua") or {}).get("cv", {}).get(
        "groups", {}).get("control", {}).get("fit") or {}).get("anodic") or {}
    c.ok(fit_e_dig.get("K_ma") == 216.6 and fit_c_dig.get("K_ma") == 209.3,
         "digest 展示精度：K_ma 216.6 / 209.3",
         str((fit_e_dig.get("K_ma"), fit_c_dig.get("K_ma"))))
    rct_dig = (((digest.get("donghua") or {}).get("eis", {}).get(
        "groups", {}).get("experimental", {}).get("states", {}).get(
            "0.1C-1", {}).get("mean") or {}).get("Rct"))
    rmse_dig = ((digest.get("donghua") or {}).get("eis") or {}).get("max_rmse_rel")
    c.ok(rct_dig == 1858.2 and rmse_dig == 0.0384,
         "digest 展示精度：Rct 1858.2（1 位小数）/ max_rmse_rel 0.0384",
         str((rct_dig, rmse_dig)))
    c.ok(not re.search(r"\d+\.\d{7,}", digest_json)
         and "6.484391021610677" not in digest_json
         and "84.33285503176575" not in digest_json
         and "-0.01832949991027514" not in digest_json,
         "digest 不含 10+ 位原始长小数")
    neg0 = B._normalize_display_numbers({"i": 76, "f": -0.0, "x": 6.484391e-13})
    c.ok(neg0 == {"i": 76, "f": 0.0, "x": 6.48e-13}
         and isinstance(neg0.get("i"), int)
         and math.copysign(1.0, neg0.get("f")) > 0
         and B._normalize_display_numbers({"s": "6.484391021610677e-13"})
         == {"s": "6.484391021610677e-13"},
         "digest 归一：-0.0→0.0、int/字符串/结构保持不变")

    # 6b) AI 段展示精度：简洁数值通过；>6 位有效数字（即使数值在白名单内）失败
    ce_val = metrics["neware"]["first_cycle"]["experimental"]["ce"]
    display_text = (
        "表观扩散系数 Dapp,a 为 6.48×10⁻¹³ cm²·s⁻¹，Rct 约为 291.1 Ω，"
        "首圈库仑效率为 %.2f%%。" % ce_val)
    doc = json.loads(original)
    doc["text"] = display_text
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(errs == [], "正例：展示精度文本（2–4 位小数/3 位有效数字）通过校验",
         str(errs[:3]))
    restore()
    raw_dapp = repr(da_e)
    doc = json.loads(original)
    doc["text"] = "表观扩散系数 Dapp,a 为 %s cm²·s⁻¹。" % raw_dapp
    sum1.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8",
                    newline="\n")
    errs = B.validate_job(job_dir, inputs)
    c.ok(any("精度超过 6 位有效数字" in e for e in errs),
         "负例：10+ 位原始小数（即使命中白名单）因展示精度规则失败",
         str(errs[:3]))
    restore()


# ---------------------------------------------------------------------------
# ④b AI 输出包装层归一化（平铺 / blocks 包装）
# ---------------------------------------------------------------------------

def test_ai_payload_wrapper(c: Checker) -> None:
    print(BAR); print("④b AI 输出包装层（平铺 / blocks 包装）"); print(BAR)

    def parse_norm(raw: str, report_type: str = "fusion") -> dict:
        return B._normalize_ai_payload(B._parse_ai_json(raw), report_type)

    def validate_err(payload: dict, report_type: str = "fusion"):
        try:
            B._validate_ai_payload(payload, report_type)
        except B.BuildError as exc:
            return str(exc)
        return None

    flat = B._mock_aim_texts("fusion")
    norm = parse_norm(json.dumps(flat, ensure_ascii=False))
    c.ok(validate_err(norm) is None
         and set(norm) == set(flat) and norm.get("SUM1") == flat["SUM1"],
         "正例：平铺块映射通过（顶层键直接是块 ID）")

    wrapped = {"schema_version": "fusion-ai-schema/1.0",
               "report_type": "fusion", "blocks": flat}
    norm2 = parse_norm(json.dumps(wrapped, ensure_ascii=False))
    c.ok("blocks" not in norm2 and "schema_version" not in norm2
         and "report_type" not in norm2
         and set(norm2) == set(flat) and norm2.get("SUM1") == flat["SUM1"]
         and validate_err(norm2) is None,
         "正例：schema_version/report_type/blocks 包装解包后行为一致")

    mixed = dict(flat)
    mixed["schema_version"] = "x"
    mixed["notes"] = "ignored"
    norm3 = parse_norm(json.dumps(mixed, ensure_ascii=False))
    c.ok("schema_version" not in norm3 and "notes" not in norm3
         and validate_err(norm3) is None,
         "正例：平铺块映射携带元信息/未知键时被过滤")

    missing_blocks = dict(flat)
    missing_blocks.pop("4.4_5")
    err = validate_err(parse_norm(json.dumps(
        {"schema_version": "x", "blocks": missing_blocks}, ensure_ascii=False)))
    c.ok(err is not None and "缺少必需块" in err and "4.4_5" in err,
         "负例：包装内缺块仍失败", str(err))

    bad_type = dict(flat)
    bad_type["3.1"] = {"not": "string"}
    err = validate_err(parse_norm(json.dumps(
        {"blocks": bad_type}, ensure_ascii=False)))
    c.ok(err is not None and "格式非法" in err and "3.1" in err,
         "负例：包装内块类型不对仍失败", str(err))

    for label, raw in (
            ("空对象", "{}"),
            ("blocks 非 dict", json.dumps({"schema_version": "x", "blocks": "oops"},
                                          ensure_ascii=False)),
            ("blocks 空对象", json.dumps({"schema_version": "x", "blocks": {}},
                                         ensure_ascii=False))):
        err = validate_err(parse_norm(raw))
        c.ok(err is not None and "缺少必需块" in err,
             "负例：%s 仍失败" % label, str(err))

    prompt = B._build_ai_prompt("fusion", {"x": 1}, {})
    sysp = (ROOT / "scaffold" / "提示词_fusion" / "_system_prompt.txt").read_text(
        encoding="utf-8")
    c.ok("顶层键直接是块 ID" in prompt and "不要包裹在 blocks" in prompt
         and "顶层键直接是块 ID" in sysp and "不要包裹在 blocks" in sysp,
         "提示词明确：顶层键直接是块 ID，不得包裹 blocks/schema_version/report_type")


# ---------------------------------------------------------------------------
# ④c 真实模型调用 max_tokens 预算（思考模型共享 token，防止 JSON 截断）
# ---------------------------------------------------------------------------

def test_ai_max_tokens(c: Checker) -> None:
    print(BAR); print("④c 真实模型调用 max_tokens >= 40000"); print(BAR)
    import write_ai_sections as WAI
    call_args = []
    leased_seen = {"n": 0}
    orig_call = WAI.call_model
    had_leased = hasattr(WAI, "_leased_call")
    orig_leased = getattr(WAI, "_leased_call", None)

    def fake_call(prompt, max_tokens=None, **kwargs):
        call_args.append(max_tokens)
        return '{"SUM1": "ok"}'

    def fake_leased(fn, job=None):
        leased_seen["n"] += 1
        return fn()

    WAI.call_model = fake_call
    WAI._leased_call = fake_leased
    try:
        out = B.call_ai_model("测试提示词", job_id="selftest")
        out_leased = out == '{"SUM1": "ok"}' and leased_seen["n"] == 1
        # 无 _leased_call 时走直接调用分支
        delattr(WAI, "_leased_call")
        out2 = B.call_ai_model("测试提示词", job_id="selftest")
        out_direct = out2 == '{"SUM1": "ok"}' and len(call_args) == 2
    finally:
        WAI.call_model = orig_call
        if had_leased:
            WAI._leased_call = orig_leased
        elif hasattr(WAI, "_leased_call"):
            delattr(WAI, "_leased_call")
    c.ok(B.AI_MAX_TOKENS >= 40000,
         "AI_MAX_TOKENS 常量 >= 40000（实际 %s）" % B.AI_MAX_TOKENS)
    c.ok(out_leased and out_direct,
         "call_ai_model 经 _leased_call 与直接分支均正常返回",
         str((out, out_leased, leased_seen, call_args)))
    c.ok(len(call_args) == 2
         and all(isinstance(x, int) and x >= 40000 for x in call_args),
         "call_ai_model 传入 max_tokens >= 40000（实际 %s）" % call_args,
         str(call_args))


# ---------------------------------------------------------------------------
# ④d 真实 AI 输出校验失败自动重试（有界，不静默降级）
# ---------------------------------------------------------------------------

def test_ai_retry(c: Checker, data_dir: Path) -> None:
    print(BAR); print("④d 真实 AI 输出校验失败自动重试（有界）"); print(BAR)
    valid_payload = B._mock_aim_texts("single_neware")
    bad_payload = json.loads(json.dumps(valid_payload, ensure_ascii=False))
    bad_payload["4.1_2"] = "两组样品稳态库仑效率均接近99.5%。"
    orig_call = B.call_ai_model

    # 1) 第 1 次越界 99.5 → 第 2 次合法：成功、调用 2 次、日志有重试记录
    job1 = _start_job(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_selftest"},
    })
    calls1 = {"n": 0}

    def fake_retry(prompt, job_id="fusion-build"):
        calls1["n"] += 1
        if calls1["n"] == 1:
            return json.dumps(
                {"schema_version": "fusion-ai-schema/1.0",
                 "report_type": "single_neware",
                 "blocks": bad_payload}, ensure_ascii=False)
        return json.dumps(valid_payload, ensure_ascii=False)

    B.call_ai_model = fake_retry
    try:
        rc1 = B.main(["--job-dir", str(job1), "--data-dir", str(data_dir)])
    finally:
        B.call_ai_model = orig_call
    st1 = _read_json(job1 / "state.json")
    log1 = (job1 / "build.log").read_text(encoding="utf-8")
    c.ok(rc1 == 0 and st1.get("state") == "done" and calls1["n"] == 2,
         "重试正例：第 1 次含越界 99.5 → 第 2 次合法，构建成功且调用 2 次",
         "%s %s" % (rc1, calls1))
    c.ok("第 1 次输出校验失败" in log1 and "重试" in log1
         and "99.5" in log1 and "第 2 次输出校验通过" in log1,
         "重试日志记录失败原因/重试/第 2 次通过", log1[-500:])
    c.ok(B.validate_job(job1, _read_json(job1 / "inputs.json")) == [],
         "重试成功产物通过完整校验")

    # 2) 每次均非法 → 失败、调用 AI_MAX_ATTEMPTS 次、保留最后校验原因
    job2 = _start_job(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_selftest"},
    })
    calls2 = {"n": 0}

    def fake_bad(prompt, job_id="fusion-build"):
        calls2["n"] += 1
        return json.dumps(bad_payload, ensure_ascii=False)

    B.call_ai_model = fake_bad
    try:
        rc2 = B.main(["--job-dir", str(job2), "--data-dir", str(data_dir)])
    finally:
        B.call_ai_model = orig_call
    st2 = _read_json(job2 / "state.json")
    log2 = (job2 / "build.log").read_text(encoding="utf-8")
    c.ok(rc2 != 0 and st2.get("state") == "failed"
         and calls2["n"] == B.AI_MAX_ATTEMPTS,
         "重试耗尽：%d 次均非法 → state=failed、调用次数=%d"
         % (B.AI_MAX_ATTEMPTS, B.AI_MAX_ATTEMPTS),
         "%s %s %s" % (rc2, calls2, str(st2.get("error"))[:160]))
    c.ok("白名单外数字" in str(st2.get("error"))
         and "99.5" in str(st2.get("error")),
         "重试耗尽错误保留最后校验原因（含 99.5/白名单）", str(st2.get("error")))
    c.ok(not (job2 / "report.html").exists()
         and log2.count("第 ") >= B.AI_MAX_ATTEMPTS
         and "已达最大重试次数" in log2,
         "重试耗尽不产出 report.html 且日志记录各次失败")

    # 3) --mock-ai 不调用模型/不重试
    job3 = _start_job(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_selftest"},
    })
    calls3 = {"n": 0}

    def fake_mock(prompt, job_id="fusion-build"):
        calls3["n"] += 1
        raise AssertionError("mock 模式不应调用 call_ai_model")

    B.call_ai_model = fake_mock
    try:
        rc3 = B.main(["--job-dir", str(job3), "--data-dir", str(data_dir),
                      "--mock-ai"])
    finally:
        B.call_ai_model = orig_call
    c.ok(rc3 == 0 and calls3["n"] == 0,
         "mock 模式不调用模型/不触发重试", str((rc3, calls3)))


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
        test_ai_payload_wrapper(c)
        test_ai_max_tokens(c)
        test_ai_retry(c, data_dir)
        test_failures(c, data_dir)
        return c.report()
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
