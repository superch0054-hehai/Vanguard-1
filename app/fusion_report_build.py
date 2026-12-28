#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合 / 单设备报告构建子进程（W3 报告层内容生产）。

职责（与 A6 `fusion_report.start_job` 契约一致）：
  --job-dir <runtime/data/reports/fusion/<job_id>>
  --data-dir <data_dir>
  [--mock-ai]

阶段：validate → inputs → compute → figures → sections → ai → validate → render。
产物：metrics.json、chart_data.json、figures/NN_*.png、sections/*.json、
      state.json、build.log、report.html。

四原则沿用旧报告链路：程序算数（数字只由程序产生）、AI 只写判断段、
校验器闸门（数字白名单/占位符/块位/图表对应）、确定性模板渲染。
"""
from __future__ import annotations

import argparse
import copy
import html as _html
import json
import math
import os
import re
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(HERE), str(ROOT), str(ROOT / "scaffold")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fusion_build_spec import (
    AI_BLOCKS_BY_TYPE, AI_BLOCKS_FUSION, AI_MAX_ATTEMPTS, AI_MAX_TOKENS,
    AI_TABLE_BLOCKS, AI_TEXT_BLOCKS, ALL_BLOCK_IDS, BASELINE_CYCLE, BUILD_VERSION,
    BuildError, CHART_SCHEMA_VERSION, CROSS_DEVICE_BLOCKS, DEFAULT_REPORT_TITLE,
    DEFAULT_TITLE_LINES, DONGHUA, DQDV_CYCLES, EIS_STATES, EIS_STATE_LABELS,
    EXPECTED_FIGURES, FIGURE_DEFS, HERE, LSV_OX_POTENTIALS, LSV_RED_PLATEAU_WINDOW,
    NEWARE, PARAM_DEFAULTS, PARAM_LABELS, PARAM_ORDER, PARAM_SOURCE_LABELS,
    RATE_PROGRAM_C, REPORT_TYPES, REPORT_TYPE_LABELS, REQUIRED_BLOCKS, ROOT,
    SCHEMA_VERSION, SECTION_FIGURES, STAGES, STYLE_CONTROL_SENTENCE,
    STYLE_RESEARCH_SENTENCE, TBL_2_3_ROW_LABELS, TBL_3_5_ROW_LABELS, TBL_MAIN_ROW_KEYS,
    TBL_MAIN_ROW_LABELS, TZ
)
from fusion_build_common import (
    _append_log, _atomic_write_json, _atomic_write_text, _clean_json, _cv_k_ma, _dg,
    _diff, _fmt, _fmt_sci, _int_or, _is_num, _now_iso, _read_json, _read_state, _round,
    _sanitize_text, _title_lines, _write_state
)
from fusion_build_inputs import (
    _a4_params, _dataset_meta, _donghua_member_ids, _donghua_members,
    _donghua_set_payload, _load_inputs, _neware_roles, _normalize_params,
    _report_devices, _validate_inputs
)
from fusion_build_metrics import (
    _build_donghua_chart_data, _clean_peaks, _compute_donghua, _compute_neware,
    _eis_model_curve, _mean_eis_spectra, _minmax_downsample,
    _neware_metrics_from_cells, _style_label
)
from fusion_build_figures import (
    _figure_meta, _format_param_value, _generate_figures, _import_plot_modules,
    _param_ref, _param_value_text, _render_chart_spec_png, _render_donghua_figures,
    _render_dqdv_two_panel_png, _render_neware_figures, _style_dh_ax, _unit_for
)
from fusion_build_sections import (
    _build_sections, _cv_group, _dh_ids, _dh_m, _eis_mean, _load_sections, _lsv_cmp,
    _lsv_disp, _lsv_feat, _nw_m, _role_meta_from_metrics, _stats_text, _write_sections
)
from fusion_build_ai import (
    _AI_WRAPPER_META_KEYS, _ai_schema, _apply_ai_payload, _build_ai_prompt,
    _display_float, _load_prompt_file, _metrics_digest, _mock_aim_texts,
    _normalize_ai_payload, _normalize_display_numbers, _parse_ai_json,
    _validate_ai_payload, call_ai_model
)
from fusion_build_validate import (
    MAX_AI_SIG_DIGITS, _ALLOWED_STRUCT_PATTERNS, _NUM_RE, _PLACEHOLDER_PATTERNS,
    _SUP_DIGITS, _SUP_MAP, _ai_section_errors, _build_whitelist,
    _extract_number_tokens, _extract_numbers_with_sci, _iter_ai_texts,
    _number_in_whitelist, _placeholder_hits, _round_sig, _sig_digits,
    _strip_structural_numbers, _unwrap_sci_exp, check_ai_text_numbers,
    check_ai_text_precision
)


# ---------------------------------------------------------------------------
# 校验 / 模板渲染 / 主流程
# ---------------------------------------------------------------------------

def validate_job(job_dir: Path, inputs: dict | None = None) -> list:
    """校验已完成 sections/figures/metrics 的构建产物；返回错误列表（空=通过）。"""
    job_dir = Path(job_dir)
    errors = []
    if inputs is None:
        inputs = _load_inputs(job_dir)
    report_type = inputs.get("report_type")
    if report_type not in REPORT_TYPES:
        return ["invalid: report_type 非法"]
    metrics = _read_json(job_dir / "metrics.json")
    if not isinstance(metrics, dict):
        return ["missing: metrics.json 缺失或无法解析"]
    sections = _load_sections(job_dir)
    pctx, _ = _normalize_params(inputs.get("params") if isinstance(
        inputs.get("params"), dict) else {})
    whitelist = _build_whitelist(metrics, inputs.get("params") or {})

    required = list(REQUIRED_BLOCKS[report_type])
    missing = [bid for bid in required if bid not in sections]
    for bid in missing:
        errors.append("missing: 必需块缺失 %s" % bid)
    unexpected = [bid for bid in sections
                  if bid in ALL_BLOCK_IDS and bid not in required]
    for bid in unexpected:
        errors.append("invalid: 单设备报告不应包含跨设备块 %s" % bid)
    if report_type != "fusion":
        for bid in CROSS_DEVICE_BLOCKS:
            if bid in sections:
                errors.append("invalid: 单设备报告不应包含跨设备块 %s" % bid)

    # 占位符与术语（全部块）
    def check_any_text(bid, where, text):
        for hit in _placeholder_hits(text):
            errors.append("invalid: %s.%s 含%s" % (bid, where, hit))
        if ("库" + "伦") in str(text or ""):
            errors.append("invalid: %s.%s 术语不规范，应统一写作「库仑」"
                          % (bid, where))

    for bid, sec in sections.items():
        if not isinstance(sec, dict):
            errors.append("invalid: %s 结构非法" % bid)
            continue
        if sec.get("id") != bid:
            errors.append("invalid: %s.id 不一致" % bid)
        kind = sec.get("kind")
        if kind == "title":
            for key in ("title", "subtitle", "research", "control"):
                if not str(sec.get(key) or "").strip():
                    errors.append("invalid: TITLE.%s 为空" % key)
                check_any_text(bid, key, sec.get(key))
            lines = sec.get("title_lines")
            if not isinstance(lines, list) or not lines:
                errors.append("invalid: TITLE.title_lines 缺失或为空")
            else:
                for i, line in enumerate(lines):
                    check_any_text(bid, "title_lines[%d]" % i, line)
            for item in sec.get("param_sources") or []:
                check_any_text(bid, "param_sources",
                               str(item.get("value_text") or ""))
        elif kind == "program":
            for key in ("title",):
                if not str(sec.get(key) or "").strip():
                    errors.append("invalid: %s.%s 为空" % (bid, key))
            if bid == "1.2":
                items = sec.get("items") or []
                if len(items) != 4:
                    errors.append("invalid: 1.2 应有 4 条目标（实际 %d）" % len(items))
                for i, t in enumerate(items):
                    check_any_text(bid, "items[%d]" % i, t)
                    if not str(t).strip():
                        errors.append("invalid: 1.2.items[%d] 为空" % i)
            else:
                paras = sec.get("paragraphs") or []
                if not paras:
                    errors.append("invalid: %s 缺少正文段落" % bid)
                for i, t in enumerate(paras):
                    check_any_text(bid, "paragraphs[%d]" % i, t)
                    if not str(t).strip():
                        errors.append("invalid: %s.paragraphs[%d] 为空" % (bid, i))
        elif kind == "program_section" or kind == "section":
            if not str(sec.get("title") or "").strip():
                errors.append("invalid: %s 标题为空" % bid)
            paras = sec.get("program_paragraphs") or []
            if not paras:
                errors.append("invalid: %s 缺少程序段" % bid)
            for i, t in enumerate(paras):
                check_any_text(bid, "program_paragraphs[%d]" % i, t)
            check_any_text(bid, "ai_text", sec.get("ai_text") or "")
            expected_figs = SECTION_FIGURES.get(bid, {}).get(report_type) or []
            got_figs = [f.get("id") for f in (sec.get("figures") or [])
                        if isinstance(f, dict)]
            for fid in expected_figs:
                if fid not in got_figs:
                    errors.append("invalid: %s 缺少图位 %s" % (bid, fid))
            for fid in got_figs:
                if fid not in expected_figs:
                    errors.append("invalid: %s 含多余图位 %s" % (bid, fid))
        elif kind == "ai":
            text = str(sec.get("text") or "")
            if not text.strip():
                errors.append("invalid: AI 段 %s 为空" % bid)
            check_any_text(bid, "text", text)
        elif kind == "table":
            headers = sec.get("headers") or []
            columns = sec.get("columns") or []
            rows = sec.get("rows") or []
            if not headers or len(headers) != len(columns):
                errors.append("invalid: %s 表头/列定义不匹配" % bid)
            for row in rows:
                if not isinstance(row, dict):
                    errors.append("invalid: %s 行结构非法" % bid)
                    continue
                for col in columns:
                    val = row.get(col)
                    if val is None or not str(val).strip():
                        errors.append("invalid: %s.%s.%s 为空" % (
                            bid, row.get("key", "row"), col))
                    check_any_text(bid, "%s.%s" % (row.get("key", "row"), col),
                                   str(val or ""))
            # 行列数规格
            if bid == "TBL_MAIN":
                want_cols = 4 if report_type == "fusion" else 3
                if len(headers) != want_cols:
                    errors.append("invalid: TBL_MAIN 列数应为 %d（实际 %d）"
                                  % (want_cols, len(headers)))
                if len(rows) != 4:
                    errors.append("invalid: TBL_MAIN 行数应为 4（实际 %d）" % len(rows))
                keys = [r.get("key") for r in rows]
                if keys != TBL_MAIN_ROW_KEYS:
                    errors.append("invalid: TBL_MAIN 行键不符合式样")
            elif bid == "TBL_2_3":
                if report_type != "fusion":
                    errors.append("invalid: 单设备报告不应包含 TBL_2_3")
                else:
                    if len(headers) != 3 or len(rows) != 4:
                        errors.append("invalid: TBL_2_3 应为 3 列 × 4 行")
            elif bid == "TBL_3_5":
                if report_type != "fusion":
                    errors.append("invalid: 单设备报告不应包含 TBL_3_5")
                else:
                    if len(headers) != 5 or len(rows) != 4:
                        errors.append("invalid: TBL_3_5 应为 5 列 × 4 行")
            elif bid == "TBL_APPX":
                want_rows = 6 if report_type == "fusion" else 3
                if len(headers) != 3:
                    errors.append("invalid: TBL_APPX 列数应为 3（实际 %d）"
                                  % len(headers))
                if len(rows) != want_rows:
                    errors.append("invalid: TBL_APPX 行数应为 %d（实际 %d）"
                                  % (want_rows, len(rows)))
        else:
            errors.append("invalid: %s 类型未知：%r" % (bid, kind))

    # AI 段专属校验（数字白名单/展示精度/占位符/术语）
    errors.extend(_ai_section_errors(sections, report_type, whitelist))

    # 图位与 figures/*.png 对应
    fig_dir = job_dir / "figures"
    expected_files = {FIGURE_DEFS[fid]["file"] for fid in EXPECTED_FIGURES[report_type]}
    actual_files = set()
    if fig_dir.is_dir():
        actual_files = {p.name for p in fig_dir.glob("*.png") if p.is_file()}
    missing_png = sorted(expected_files - actual_files)
    extra_png = sorted(actual_files - expected_files)
    for name in missing_png:
        errors.append("missing: 图文件缺失 figures/%s" % name)
    for name in extra_png:
        errors.append("invalid: 存在多余图文件 figures/%s" % name)
    for name in sorted(expected_files & actual_files):
        p = fig_dir / name
        try:
            if p.stat().st_size <= 0:
                errors.append("invalid: 图文件为空 figures/%s" % name)
            with open(p, "rb") as fh:
                if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                    errors.append("invalid: 图文件不是 PNG figures/%s" % name)
        except OSError:
            errors.append("invalid: 图文件无法读取 figures/%s" % name)
    # chart_data / metrics 顶层键
    for key in ("neware", "donghua", "meta"):
        if key not in metrics:
            errors.append("missing: metrics.json 缺少顶层键 %s" % key)
    nw = metrics.get("neware") or {}
    dh = metrics.get("donghua") or {}
    for key in ("first_cycle", "long_cycle", "rate", "voltage", "dqdv"):
        if key not in nw:
            errors.append("missing: metrics.json.neware 缺少 %s" % key)
    for key in ("cv", "eis", "lsv"):
        if key not in dh:
            errors.append("missing: metrics.json.donghua 缺少 %s" % key)
    if not isinstance(_read_json(job_dir / "chart_data.json"), dict):
        errors.append("missing: chart_data.json 缺失或无法解析")
    return errors


# ---------------------------------------------------------------------------
# 渲染（render）
# ---------------------------------------------------------------------------

def _esc(text) -> str:
    return _html.escape(str(text if text is not None else ""), quote=True)


def _paragraphs_html(text) -> str:
    parts = [p.strip() for p in re.split(r"\n+", str(text or "")) if p.strip()]
    return "".join("<p>%s</p>" % _esc(p) for p in parts)


def _render_title(sec: dict) -> str:
    lines = sec.get("title_lines")
    if not isinstance(lines, list) or not lines:
        lines = [sec.get("title")]
    title_html = "<br>".join(_esc(x) for x in lines)
    parts = [
        '<header class="block report-title-block" data-block="TITLE">',
        '<h1 class="doc-title">%s</h1>' % title_html,
        '<p class="doc-subtitle">%s</p>' % _esc(sec.get("subtitle")),
        '<p class="doc-line">%s</p>' % _esc(sec.get("research")),
        '<p class="doc-line">%s</p>' % _esc(sec.get("control")),
        '<div class="footnote param-sources"><b>参数来源：</b>',
    ]
    items = []
    for item in sec.get("param_sources") or []:
        items.append("%s：%s（%s）" % (
            _esc(item.get("label")), _esc(item.get("value_text")),
            _esc(item.get("source_label"))))
    parts.append("；".join(items))
    parts.append("</div></header>")
    return "\n".join(parts)


def _render_table(sec: dict, table_no: int | None) -> str:
    bid = sec.get("id")
    headers = sec.get("headers") or []
    columns = sec.get("columns") or []
    rows = sec.get("rows") or []
    parts = ['<div class="block table-block" data-block="%s">' % _esc(bid)]
    if sec.get("show_heading") and sec.get("heading"):
        parts.append('<h2 class="sec" id="sec-%s">%s</h2>'
                     % (_esc(str(bid).lower().replace("_", "-")),
                        _esc(sec.get("heading"))))
    if table_no is not None:
        parts.append('<p class="table-cap">表 %d　%s</p>'
                     % (table_no, _esc(sec.get("title") or "")))
    parts.append('<table class="report-table" data-table="%s">' % _esc(bid))
    parts.append("<thead><tr>" + "".join("<th>%s</th>" % _esc(h)
                                         for h in headers) + "</tr></thead>")
    body = []
    for row in rows:
        cells = []
        for i, col in enumerate(columns):
            cls = ' class="c-l"' if i == 0 else ""
            cells.append("<td%s>%s</td>" % (cls, _esc(row.get(col, ""))))
        body.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("<tbody>" + "".join(body) + "</tbody></table></div>")
    return "\n".join(parts)


def _render_section(sec: dict) -> str:
    bid = sec.get("id")
    parts = ['<section class="block report-section" data-block="%s">' % _esc(bid),
             '<h2 class="sec" id="sec-%s">%s</h2>'
             % (_esc(str(bid).replace(".", "-")), _esc(sec.get("title")))]
    for p in sec.get("program_paragraphs") or []:
        parts.append(_paragraphs_html(p))
    for fig in sec.get("figures") or []:
        fid = _esc(fig.get("id"))
        src = _esc(fig.get("src") or ("figures/" + str(fig.get("file") or "")))
        parts.append(
            '<figure class="report-figure" data-figure="%s">'
            '<img src="%s" alt="%s">'
            '<figcaption>%s</figcaption>'
            '<p class="fig-footnote">%s</p></figure>' % (
                fid, src, _esc(fig.get("caption")), _esc(fig.get("caption")),
                _esc(fig.get("footnote"))))
    if str(sec.get("ai_text") or "").strip():
        parts.append('<div class="ai-text">%s</div>'
                     % _paragraphs_html(sec.get("ai_text")))
    parts.append("</section>")
    return "\n".join(parts)


def _render_block(bid: str, sec: dict, table_no) -> str:
    kind = sec.get("kind")
    if bid == "TITLE" or kind == "title":
        return _render_title(sec)
    if kind == "table":
        return _render_table(sec, table_no)
    if kind == "section":
        return _render_section(sec)
    if kind == "program":
        parts = ['<div class="block program-block" data-block="%s">' % _esc(bid)]
        if sec.get("title"):
            parts.append('<h2 class="sec" id="sec-%s">%s</h2>'
                         % (_esc(str(bid).replace(".", "-")),
                            _esc(sec.get("title"))))
        if bid == "1.2":
            items = sec.get("items") or []
            parts.append('<div class="goal-list">' + "".join(
                _paragraphs_html(x) for x in items) + "</div>")
        else:
            for p in sec.get("paragraphs") or []:
                parts.append(_paragraphs_html(p))
        parts.append("</div>")
        return "\n".join(parts)
    if kind == "ai":
        parts = ['<div class="block ai-block" data-block="%s">' % _esc(bid)]
        if sec.get("heading"):
            parts.append('<h2 class="sec" id="sec-%s">%s</h2>'
                         % (_esc(str(bid).replace(".", "-").replace("_", "-")),
                            _esc(sec.get("heading"))))
        text = str(sec.get("text") or "").strip()
        prefix = str(sec.get("prefix") or "")
        paras = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
        for i, p in enumerate(paras):
            pre = prefix if i == 0 else ""
            parts.append("<p>%s%s</p>" % (_esc(pre), _esc(p)))
        parts.append("</div>")
        return "\n".join(parts)
    return '<div class="block" data-block="%s"></div>' % _esc(bid)


def _assert_render_output_ok(html_text: str, report_type: str,
                             sections: dict, job_dir: Path) -> None:
    errors = []
    if re.search(r"<!--\s*BLOCK:", html_text):
        errors.append("HTML 仍有未替换块占位")
    if "{{" in html_text or "}}" in html_text:
        errors.append("HTML 含未替换 {{ }}")
    for hit in _placeholder_hits(html_text):
        errors.append("HTML 含%s" % hit)
    if re.search(r"[A-Za-z]:[\\/]", html_text) or "/home/" in html_text \
            or "/Users/" in html_text or "file://" in html_text:
        errors.append("HTML 含本机绝对路径")
    required = REQUIRED_BLOCKS[report_type]
    for bid in required:
        if ('data-block="%s"' % bid) not in html_text:
            errors.append("HTML 缺少块标记 %s" % bid)
    for bid in ALL_BLOCK_IDS:
        if bid not in required and ('data-block="%s"' % bid) in html_text:
            errors.append("HTML 不应出现跨设备块 %s" % bid)
    expected_tables = [b for b in ("TBL_MAIN", "TBL_2_3", "TBL_3_5", "TBL_APPX")
                       if b in sections]
    for bid in expected_tables:
        if ('data-table="%s"' % bid) not in html_text:
            errors.append("HTML 缺少表格 %s" % bid)
    fig_files = {f["file"] for f in FIGURE_DEFS.values()}
    imgs = re.findall(r'<img[^>]+src="([^"]+)"', html_text)
    for src in imgs:
        if not src.startswith("figures/"):
            errors.append("图片路径必须为相对 figures/：%s" % src)
        elif src[len("figures/"):] not in fig_files:
            errors.append("图片路径未对应已知图号：%s" % src)
        if not (Path(job_dir) / src).is_file():
            errors.append("图片文件不存在：%s" % src)
    for fid in EXPECTED_FIGURES[report_type]:
        name = FIGURE_DEFS[fid]["file"]
        if ("figures/" + name) not in html_text:
            errors.append("HTML 缺少图位 figures/%s" % name)
    if errors:
        raise BuildError("渲染结果校验失败：" + "；".join(errors[:12]))


def _render_report(job_dir: Path, inputs: dict, report_type: str) -> str:
    template_path = ROOT / "scaffold" / "报告渲染模板_融合.html"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BuildError("报告渲染模板读取失败：%s" % type(exc).__name__)
    sections = _load_sections(job_dir)
    table_order = [b for b in ("TBL_MAIN", "TBL_2_3", "TBL_3_5", "TBL_APPX")
                   if b in sections]
    table_no = {bid: i + 1 for i, bid in enumerate(table_order)}
    out = template
    placeholders = re.findall(r"<!--BLOCK:([^>]+?)-->", template)
    for bid in placeholders:
        if bid in sections:
            frag = _render_block(bid, sections[bid], table_no.get(bid))
        elif bid in ALL_BLOCK_IDS:
            frag = ""
        else:
            raise BuildError("模板含未知块占位：%s" % bid)
        out = out.replace("<!--BLOCK:%s-->" % bid, frag)
    _assert_render_output_ok(out, report_type, sections, job_dir)
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _merge_state_defaults(state: dict, job_dir: Path, inputs: dict | None) -> dict:
    st = dict(state) if isinstance(state, dict) else {}
    if not st.get("job_id"):
        st["job_id"] = ((inputs or {}).get("job_id") or Path(job_dir).name)
    if "stages" not in st or not isinstance(st.get("stages"), list):
        st["stages"] = list(STAGES)
    if not st.get("started_at"):
        st["started_at"] = _now_iso()
    if "pid" not in st:
        st["pid"] = os.getpid()
    if "error" not in st:
        st["error"] = None
    if "ended_at" not in st:
        st["ended_at"] = None
    if inputs and isinstance(inputs, dict) and inputs.get("report_type"):
        st["report_type"] = inputs.get("report_type")
    st["state"] = "running"
    st.setdefault("stage", STAGES[0])
    return st


def build_job(job_dir, data_dir, *, mock_ai: bool = False) -> int:
    job_dir = Path(job_dir)
    data_dir = Path(data_dir)
    try:
        job_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("构建失败：无法创建任务目录（%s）" % type(exc).__name__,
              file=sys.stderr)
        return 1
    try:
        (job_dir / "report.html").unlink()
    except OSError:
        pass
    state = _read_state(job_dir)
    inputs = None
    current_stage = "validate"

    def enter(stage: str, message: str) -> None:
        nonlocal current_stage
        current_stage = stage
        state["stage"] = stage
        state["state"] = "running"
        _write_state(job_dir, state)
        _append_log(job_dir, stage, message, data_dir=data_dir)

    try:
        state = _merge_state_defaults(state, job_dir, None)
        state["stage"] = "validate"
        _write_state(job_dir, state)
        _append_log(job_dir, "validate", "进入阶段 validate（开始读取 inputs.json）",
                    data_dir=data_dir)
        inputs = _load_inputs(job_dir)
        _validate_inputs(inputs)
        report_type = inputs.get("report_type")
        state = _merge_state_defaults(state, job_dir, inputs)
        _write_state(job_dir, state)
        _append_log(job_dir, "validate",
                    "inputs.json 校验通过：report_type=%s" % inputs.get("report_type"),
                    data_dir=data_dir)

        # ---- inputs ----
        enter("inputs", "整理参数来源与设备快照")
        pctx, param_warnings = _normalize_params(inputs.get("params") or {})
        warnings = list(param_warnings)
        has_neware, has_donghua = _report_devices(inputs)
        meta = {
            "schema_version": SCHEMA_VERSION,
            "build_version": BUILD_VERSION,
            "generated_at": _now_iso(),
            "report_type": inputs.get("report_type"),
            "job_id": state.get("job_id") or inputs.get("job_id"),
            "device_1": copy.deepcopy(inputs.get("device_1")),
            "device_2": copy.deepcopy(inputs.get("device_2")),
            "devices": {},
            "decoder_versions": {
                "fusion_report_build": BUILD_VERSION,
                "neware_report_pack": "report-evidence-v1 (report_pack_cells.load_cell)",
                "neware_figures_spec": "1.0",
                "donghua_metrics": "donghua-metrics/1.0",
                "donghua_pipeline_analyze": "replicated by donghua_metrics (cross-checked)",
            },
            "params_sources": {
                f: {"value": copy.deepcopy(pctx[f]["value"]),
                    "source": pctx[f]["source"],
                    "source_label": pctx[f]["source_label"]}
                for f in PARAM_ORDER
            },
            "params": {f: copy.deepcopy(pctx[f]["value"]) for f in PARAM_ORDER},
            "report_constants": {
                "retention_baseline_cycle": BASELINE_CYCLE,
                "dqdv_cycles": list(DQDV_CYCLES),
                "rate_program_c": list(RATE_PROGRAM_C),
                "lsv_oxidation_potentials_v": list(LSV_OX_POTENTIALS),
                "lsv_reduction_plateau_window_v": list(LSV_RED_PLATEAU_WINDOW),
                "eis_states": list(EIS_STATES),
                "neware_n_parallel": 1,
            },
            "warnings": warnings,
        }
        metrics = {
            "neware": {k: {} for k in ("first_cycle", "long_cycle", "rate",
                                       "voltage", "dqdv")},
            "donghua": {"cv": {}, "eis": {}, "lsv": {}},
            "meta": meta,
        }
        chart_data = {
            "schema_version": CHART_SCHEMA_VERSION,
            "generated_at": meta["generated_at"],
            "report_type": inputs.get("report_type"),
            "job_id": meta["job_id"],
            "neware": {},
            "donghua": {},
        }

        # ---- compute ----
        enter("compute", "程序算数（新威四角色 + 东华指标）")
        if has_neware:
            sel_nw = inputs["selection"][NEWARE]
            nw_metrics, nw_chart, nw_role_meta = _compute_neware(
                data_dir, sel_nw, pctx, warnings)
            metrics["neware"] = nw_metrics
            chart_data["neware"] = nw_chart
            meta["devices"][NEWARE] = {
                "present": True,
                "roles": nw_role_meta,
                "set_id": inputs["device_1"].get("report_set_id")
                if inputs["device_1"].get("device_id") == NEWARE
                else (inputs.get("device_2") or {}).get("report_set_id"),
            }
            _append_log(job_dir, "compute", "新威四角色指标完成",
                        data_dir=data_dir)
        if has_donghua:
            dh_metrics, dh_chart, dh_meta = _compute_donghua(
                data_dir, inputs, pctx, warnings)
            metrics["donghua"] = dh_metrics
            chart_data["donghua"] = dh_chart
            meta["donghua"] = dh_meta
            meta["devices"][DONGHUA] = {
                "present": True,
                "set_id": (inputs["device_1"].get("report_set_id")
                           if inputs["device_1"].get("device_id") == DONGHUA
                           else (inputs.get("device_2") or {}).get("report_set_id")),
                "sha256": (inputs["device_1"].get("report_set_sha256")
                           if inputs["device_1"].get("device_id") == DONGHUA
                           else (inputs.get("device_2") or {}).get("report_set_sha256")),
                "groups": _dg(inputs["selection"][DONGHUA], "groups"),
                "counts": {
                    role: {g: len(_donghua_member_ids(
                        inputs["selection"][DONGHUA], role, g))
                        for g in ("experimental", "control")}
                    for role in ("cv", "eis", "lsv")
                },
            }
            _append_log(job_dir, "compute", "东华指标完成（CV/EIS/LSV）",
                        data_dir=data_dir)
        metrics["meta"] = meta
        metrics = _clean_json(metrics, warnings)
        meta = metrics["meta"]
        chart_clean = _clean_json(chart_data, warnings)
        meta["warnings"] = warnings
        _atomic_write_json(job_dir / "metrics.json", metrics)
        _atomic_write_json(job_dir / "chart_data.json", chart_clean,
                           compact=True)

        # ---- figures ----
        enter("figures", "生成 %d 张报告图（%s）" % (
            len(EXPECTED_FIGURES[report_type]), report_type))
        _generate_figures(job_dir, report_type, inputs, pctx, metrics,
                          chart_data, warnings)
        chart_data["figures"] = _clean_json(chart_data.get("figures") or [],
                                            warnings)
        # 图表数据已清洗过一次，图元信息更新后再写一次
        _atomic_write_json(job_dir / "chart_data.json",
                           _clean_json(chart_data, warnings), compact=True)
        _append_log(job_dir, "figures", "图生成完成：%s"
                    % "、".join(EXPECTED_FIGURES[report_type]),
                    data_dir=data_dir)

        # ---- sections ----
        enter("sections", "生成块骨架 sections/*.json")
        sections = _build_sections(job_dir, report_type, inputs, pctx,
                                   metrics, chart_data)
        _write_sections(job_dir, sections)
        # chart_data 保留表数据的轻量副本（供渲染/校验/QA 追溯）
        chart_data["tables"] = {
            bid: {
                "headers": list(sec.get("headers") or []),
                "columns": list(sec.get("columns") or []),
                "rows": [dict(r) for r in (sec.get("rows") or [])],
            }
            for bid, sec in sections.items()
            if isinstance(sec, dict) and sec.get("kind") == "table"
        }
        _atomic_write_json(job_dir / "chart_data.json",
                           _clean_json(chart_data, warnings), compact=True)
        _append_log(job_dir, "sections", "块骨架生成完成：%d 个块" % len(sections),
                    data_dir=data_dir)

        # ---- ai ----
        enter("ai", "AI 判断段（%s）" % ("mock" if mock_ai else "local-model"))
        if mock_ai:
            payload = _mock_aim_texts(report_type)
            if report_type != "fusion":
                for bid in ("TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"):
                    payload.pop(bid, None)
            _validate_ai_payload(payload, report_type)
            _apply_ai_payload(sections, payload, report_type)
        else:
            digest = _metrics_digest(metrics, pctx, report_type)
            prompt = _build_ai_prompt(report_type, digest, pctx)
            _append_log(job_dir, "ai",
                        "提示词长度 %d 字符，调用本地模型（max_tokens=%d）"
                        % (len(prompt), AI_MAX_TOKENS), data_dir=data_dir)
            whitelist = _build_whitelist(metrics, inputs.get("params") or {})
            payload = None
            last_err = None
            for attempt in range(1, AI_MAX_ATTEMPTS + 1):
                attempt_prompt = prompt
                if attempt > 1 and last_err:
                    attempt_prompt = (
                        prompt + "\n\n【上次输出未通过校验】\n"
                        + last_err[:1200]
                        + "\n请严格按白名单与展示精度重写：只引用 digest 中原值，"
                          "不得自行计算、平均或折中任何数值（如不得由两个值写出"
                          "「均接近 99.5%」）；只输出一个 JSON 对象，顶层键直接是块 ID，"
                          "不要包裹在 blocks / schema_version / report_type 等外层对象中。")
                try:
                    raw = call_ai_model(
                        attempt_prompt,
                        job_id=str(state.get("job_id") or "fusion"))
                    candidate = _parse_ai_json(raw)
                    candidate = _normalize_ai_payload(candidate, report_type)
                    if report_type != "fusion":
                        for bid in ("TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"):
                            candidate.pop(bid, None)
                    _validate_ai_payload(candidate, report_type)
                    trial = copy.deepcopy(sections)
                    _apply_ai_payload(trial, candidate, report_type)
                    ai_errs = _ai_section_errors(trial, report_type, whitelist)
                    if ai_errs:
                        raise BuildError(
                            "AI 段校验失败：%s" % "；".join(ai_errs[:8]))
                except BuildError as exc:
                    last_err = str(exc)
                    if attempt >= AI_MAX_ATTEMPTS:
                        _append_log(
                            job_dir, "ai",
                            "第 %d 次输出校验失败：%s（已达最大重试次数）"
                            % (attempt, last_err[:500]), data_dir=data_dir)
                        raise
                    _append_log(
                        job_dir, "ai",
                        "第 %d 次输出校验失败：%s，重试"
                        % (attempt, last_err[:500]), data_dir=data_dir)
                    continue
                payload = candidate
                if attempt > 1:
                    _append_log(job_dir, "ai",
                                "第 %d 次输出校验通过" % attempt,
                                data_dir=data_dir)
                break
            if payload is None:
                raise BuildError("AI 输出校验失败：%s"
                                 % (last_err or "未知错误"))
            _validate_ai_payload(payload, report_type)
            _apply_ai_payload(sections, payload, report_type)
        _write_sections(job_dir, sections)
        # 重新读取写入后的 sections 与图元信息（以落盘文件为准）
        sections = _load_sections(job_dir)
        _append_log(job_dir, "ai", "AI 判断段写入完成",
                    data_dir=data_dir)

        # ---- validate ----
        enter("validate", "校验块位/数字白名单/占位符/图表对应")
        errors = validate_job(job_dir, inputs)
        if errors:
            summary = "；".join(errors[:16])
            if len(errors) > 16:
                summary += "；…共 %d 项" % len(errors)
            raise BuildError("报告校验失败：%s" % summary)
        _append_log(job_dir, "validate", "校验通过", data_dir=data_dir)

        # ---- render ----
        enter("render", "确定性渲染 report.html")
        html_out = _render_report(job_dir, inputs, report_type)
        _atomic_write_text(job_dir / "report.html", html_out)
        state["state"] = "done"
        state["stage"] = "render"
        state["ended_at"] = _now_iso()
        state["error"] = None
        _write_state(job_dir, state)
        _append_log(job_dir, "render", "构建完成：report.html（%d 字节）"
                    % len(html_out.encode("utf-8")), data_dir=data_dir)
        return 0
    except Exception as exc:  # noqa: BLE001 - 顶层兜底：失败也必须写 state
        if isinstance(exc, BuildError):
            err = str(exc)
        else:
            err = "%s: %s" % (type(exc).__name__, exc)
        err = _sanitize_text(err, data_dir=data_dir, job_dir=job_dir)
        if len(err) > 2000:
            err = err[:1997] + "..."
        try:
            state = _merge_state_defaults(state, job_dir, inputs)
            state["state"] = "failed"
            state["stage"] = current_stage
            state["ended_at"] = _now_iso()
            state["error"] = err
            _write_state(job_dir, state)
        except OSError:
            pass
        try:
            (job_dir / "report.html").unlink()
        except OSError:
            pass
        _append_log(job_dir, current_stage, "失败：%s" % err, data_dir=data_dir)
        print("构建失败：%s" % err, file=sys.stderr)
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="融合/单设备报告构建子进程（读 inputs.json → 产物）")
    ap.add_argument("--job-dir", required=True)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--mock-ai", action="store_true",
                    help="不调用真实模型，使用确定性占位判断段")
    args = ap.parse_args(argv)
    try:
        return build_job(args.job_dir, args.data_dir, mock_ai=bool(args.mock_ai))
    except Exception as exc:  # pragma: no cover - 极端兜底
        print("构建失败：%s: %s" % (type(exc).__name__, str(exc)[:300]),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
