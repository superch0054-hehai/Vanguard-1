"""东华分析页（`/neware/analysis/donghua?exp=<id>`）与数据接口。

页面组成：页头（数据集名/类型/状态/点数/同步时间 + 返回东华数据集）
→ 指标摘要卡（A4 摘要函数，服务端换算显示单位）
→ 图卡（EIS: Nyquist + Bode；CV/LSV: E–I 曲线，PNG 下载）
→ 数据接口 `chart_data()` 生成 JSON（大文件抽稀 ≤ 4000 点/系列）。

只读：不写数据、不碰测试机；所有降级都在本模块转成友好页面/结构化 JSON，不抛 500。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import donghua_metrics as metrics_mod
import donghua_store as store
from ui import components as c
from ui import layout as ui_layout
from ui.css import ANALYSIS_CSS

MAX_CHART_POINTS = 4000

_EXPERIMENT_ID_RE = re.compile(r"^DH-[0-9a-f]{8}$")
_KNOWN_TYPES = ("EIS", "CV", "LSV")
_STATUS_META = {
    "ready": ("已解析", "run"),
    "provisional": ("解析中", "warn"),
    "incomplete": ("数据不完整", "bad"),
}
_KIND_LABEL = {"eis": "EIS", "cv": "CV", "lsv": "LSV"}

_ERROR_TITLES = {
    "missing_exp": "未指定实验",
    "invalid_id": "实验编号不合法",
    "not_found": "没有这份实验",
    "corrupt": "实验数据缺失或损坏",
    "incomplete": "数据不完整",
    "provisional": "文件仍在变化",
    "unknown_type": "实验类型未知",
}
_ERROR_HINTS = {
    "missing_exp": "请从东华数据集页选择一份实验后再打开分析页。",
    "invalid_id": "实验编号格式不正确，请从数据集页的「分析 →」进入。",
    "not_found": "请求的实验不在当前数据目录里，可能尚未同步或已被删除。",
    "corrupt": "实验数据缺失或已损坏，暂时无法生成图表。",
    "incomplete": "空跑/解码 0 点，暂无可分析的曲线。",
    "provisional": "文件仍在变化，暂不提供解析。",
    "unknown_type": "无法识别为 EIS / CV / LSV，暂不提供图表。",
}


def _safe_exp_id(value) -> bool:
    return isinstance(value, str) and bool(_EXPERIMENT_ID_RE.match(value))


def _types_list(exp_doc: dict) -> list:
    types = exp_doc.get("types")
    if not isinstance(types, list):
        return []
    return [str(item) for item in types if str(item or "").strip()]


def _types_text(types: list) -> str:
    labels = []
    for item in types:
        text = str(item or "").strip()
        if not text:
            continue
        label = "未知" if text.lower() == "unknown" else text
        if label not in labels:
            labels.append(label)
    return " / ".join(labels) if labels else "—"


def _quality_reasons(exp_doc: dict) -> list:
    quality = exp_doc.get("quality")
    if not isinstance(quality, dict):
        return []
    reasons = quality.get("reasons")
    if not isinstance(reasons, list):
        return []
    out = []
    for item in reasons:
        text = str(item or "").strip()
        if text:
            out.append(text)
    return out


def _sum_stream_points(exp_doc: dict) -> int:
    streams = exp_doc.get("data_streams")
    if not isinstance(streams, list):
        return 0
    total = 0
    for stream in streams:
        if isinstance(stream, dict):
            try:
                total += int(stream.get("points") or 0)
            except (TypeError, ValueError):
                continue
    return total


def _experiment_info(exp_doc: dict, summary: dict | None = None) -> dict:
    types = _types_list(exp_doc)
    points = None
    if isinstance(summary, dict):
        raw_points = summary.get("points")
        if isinstance(raw_points, int) and not isinstance(raw_points, bool) and raw_points >= 0:
            points = raw_points
    if points is None:
        points = _sum_stream_points(exp_doc)
    channel = exp_doc.get("channel")
    channel_text = "—"
    if isinstance(channel, dict):
        text = str(channel.get("source_channel_text") or "").strip()
        if text:
            channel_text = text

    data_names = []
    recipe_names = []
    files = exp_doc.get("files")
    if isinstance(files, list):
        for item in files:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            role = str(item.get("role") or "").strip()
            if not name:
                continue
            if role == "data" and name not in data_names:
                data_names.append(name)
            elif role == "recipe" and name not in recipe_names:
                recipe_names.append(name)

    content_sha1 = str(exp_doc.get("content_sha1") or "").strip()
    return {
        "experiment_id": str(exp_doc.get("experiment_id") or ""),
        "revision_id": str(exp_doc.get("revision_id") or ""),
        "label": str(exp_doc.get("label") or "—"),
        "types": types,
        "status": str(exp_doc.get("status") or ""),
        "points": points,
        "synced_at": exp_doc.get("synced_at"),
        "channel": channel_text,
        "source_file": "、".join(data_names) if data_names else "—",
        "recipe_file": "、".join(recipe_names) if recipe_names else "",
        "sha1_prefix": content_sha1[:12],
        "reasons": _quality_reasons(exp_doc),
    }


def _pick_stream(exp_doc: dict, kind: str) -> int:
    streams = exp_doc.get("data_streams")
    if not isinstance(streams, list):
        return 0
    wanted_stream_kind = "eis" if kind == "eis" else "lsv"
    candidates = [item for item in streams if isinstance(item, dict)]
    for item in candidates:
        try:
            count = int(item.get("points") or 0)
        except (TypeError, ValueError):
            count = 0
        if count > 0 and str(item.get("kind") or "") == wanted_stream_kind:
            try:
                return int(item.get("index") or 0)
            except (TypeError, ValueError):
                return 0
    for item in candidates:
        try:
            count = int(item.get("points") or 0)
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            try:
                return int(item.get("index") or 0)
            except (TypeError, ValueError):
                return 0
    if candidates:
        try:
            return int(candidates[0].get("index") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def _error_payload(experiment_id, error: str, message: str, *, state: str | None = None,
                   detail: str | None = None, info: dict | None = None) -> dict:
    payload = {
        "ok": False,
        "experiment_id": experiment_id if experiment_id else None,
        "kind": None,
        "state": state,
        "error": error,
        "message": message,
        "meta": {},
        "metrics": {},
        "charts": [],
        "experiment": info if isinstance(info, dict) else {},
    }
    if detail:
        payload["detail"] = str(detail)
    return payload


def _build_charts(kind: str, series_list: list) -> list:
    by_id = {}
    ordered = []
    for item in series_list if isinstance(series_list, list) else []:
        if not isinstance(item, dict):
            continue
        points = item.get("points")
        if not isinstance(points, list) or not points:
            continue
        rec = {
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or ""),
            "x_label": str(item.get("x_label") or ""),
            "y_label": str(item.get("y_label") or ""),
            "points": points,
        }
        if rec["id"]:
            by_id[rec["id"]] = rec
        ordered.append(rec)

    charts = []
    if kind == "eis":
        nyquist = by_id.get("nyquist")
        if nyquist:
            charts.append({
                "id": "nyquist",
                "title": "Nyquist 图",
                "x_label": nyquist["x_label"] or "Z' (Ω)",
                "y_label": nyquist["y_label"] or "Z'' (Ω)",
                "series": [{
                    "name": nyquist["name"] or "Nyquist",
                    "points": nyquist["points"],
                }],
            })
        bode_items = [by_id[key] for key in ("bode_abs", "bode_phase") if by_id.get(key)]
        if bode_items:
            y_labels = [item["y_label"] for item in bode_items]
            joined = " / ".join([label for label in y_labels if label])
            charts.append({
                "id": "bode",
                "title": "Bode 图",
                "x_label": bode_items[0]["x_label"] or "f (Hz)",
                "y_label": joined or "|Z| (Ω) / phase (°)",
                "y_labels": y_labels,
                "series": [{
                    "name": item["name"] or item["id"],
                    "points": item["points"],
                } for item in bode_items],
            })
        return charts

    if kind in ("cv", "lsv"):
        curve = by_id.get("curve") or (ordered[0] if ordered else None)
        if curve:
            charts.append({
                "id": kind,
                "title": "CV 曲线" if kind == "cv" else "LSV 曲线",
                "x_label": curve["x_label"] or "E (V)",
                "y_label": curve["y_label"] or "I (A)",
                "series": [{
                    "name": curve["name"] or ("CV" if kind == "cv" else "LSV"),
                    "points": curve["points"],
                }],
            })
    return charts


def chart_data(data_dir, exp: str = "") -> tuple:
    """生成 `/neware/analysis/donghua/data?exp=` 的 JSON 载荷与 HTTP 状态码。

    约定（00 §2.9）：成功时返回 ``{ok:true, experiment_id, kind, meta, metrics,
    charts:[...]}``；降级时返回结构稳定的 ``{ok:false, error, message, ...}``。
    状态码：参数缺失/非法 400，不存在 404；incomplete/provisional/未知类型/损坏
    属于可展示降级，均返回 200 JSON（绝不抛 HTML 500）。
    """
    root = Path(data_dir)
    exp_id = str(exp or "").strip()
    if not exp_id:
        return _error_payload(None, "missing_exp", _ERROR_HINTS["missing_exp"]), 400
    if not _safe_exp_id(exp_id):
        return _error_payload(exp_id, "invalid_id", _ERROR_HINTS["invalid_id"]), 400

    try:
        exp_doc = store.get_experiment(root, exp_id)
    except Exception:  # noqa: BLE001 - 任何读取异常都转结构化错误
        exp_doc = None
    if not isinstance(exp_doc, dict):
        try:
            summaries = store.list_experiments(root)
        except Exception:  # noqa: BLE001
            summaries = []
        known = any(
            isinstance(row, dict) and str(row.get("experiment_id") or "") == exp_id
            for row in summaries
        )
        if known:
            return _error_payload(exp_id, "corrupt", _ERROR_HINTS["corrupt"]), 200
        return _error_payload(exp_id, "not_found", _ERROR_HINTS["not_found"]), 404

    info = _experiment_info(exp_doc)
    status = str(exp_doc.get("status") or "")
    if status == "incomplete":
        return _error_payload(
            exp_id, "incomplete", _ERROR_HINTS["incomplete"],
            state="incomplete", info=info,
        ), 200
    if status == "provisional":
        return _error_payload(
            exp_id, "provisional", _ERROR_HINTS["provisional"],
            state="provisional", info=info,
        ), 200

    types = _types_list(exp_doc)
    known_types = [item for item in types if item in _KNOWN_TYPES]
    if not known_types:
        return _error_payload(
            exp_id, "unknown_type", _ERROR_HINTS["unknown_type"],
            state=status or None, info=info,
        ), 200

    if "EIS" in known_types:
        kind = "eis"
    elif "CV" in known_types:
        kind = "cv"
    else:
        kind = "lsv"

    stream_index = _pick_stream(exp_doc, kind)
    try:
        chart = store.points_for_chart(
            root, exp_id, stream_index, max_points=MAX_CHART_POINTS)
    except Exception:  # noqa: BLE001
        chart = None
    if not isinstance(chart, dict) or not chart.get("series"):
        detail = None
        if isinstance(chart, dict) and isinstance(chart.get("meta"), dict):
            detail = chart["meta"].get("error")
        return _error_payload(
            exp_id, "corrupt", _ERROR_HINTS["corrupt"],
            state=status or None, detail=detail, info=info,
        ), 200

    try:
        points_doc = store.points(root, exp_id, stream_index)
    except Exception:  # noqa: BLE001
        points_doc = None
    if not isinstance(points_doc, dict):
        return _error_payload(
            exp_id, "corrupt", _ERROR_HINTS["corrupt"],
            state=status or None, info=info,
        ), 200

    chart_kind = chart.get("kind")
    if chart_kind in ("eis", "cv", "lsv"):
        kind = chart_kind
    summary_fn = {
        "eis": metrics_mod.eis_summary,
        "cv": metrics_mod.cv_summary,
        "lsv": metrics_mod.lsv_summary,
    }.get(kind)
    summary = {}
    if summary_fn is not None:
        try:
            summary = summary_fn(points_doc)
        except Exception:  # noqa: BLE001
            summary = {}
    if not isinstance(summary, dict):
        summary = {}

    info = _experiment_info(exp_doc, summary)
    charts = _build_charts(kind, chart.get("series") or [])
    if not charts:
        return _error_payload(
            exp_id, "corrupt", _ERROR_HINTS["corrupt"],
            state=status or None, detail="no_chartable_series", info=info,
        ), 200

    meta = chart.get("meta")
    payload = {
        "ok": True,
        "experiment_id": exp_id,
        "kind": kind,
        "state": status or "ready",
        "meta": meta if isinstance(meta, dict) else {},
        "metrics": summary,
        "charts": charts,
        "experiment": info,
        "message": None,
    }
    return payload, 200


# ---------------------------------------------------------------------------
# 页面片段
# ---------------------------------------------------------------------------

def _status_meta(status_value: str) -> tuple:
    return _STATUS_META.get(status_value, (status_value or "—", ""))


def _num_text(value) -> str:
    if value is None or isinstance(value, bool):
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    if number == 0:
        return "0"
    if abs(number) >= 1e5:
        return f"{number:.0f}"
    return f"{number:.4g}"


def _range_text(low, high) -> str:
    if low is None and high is None:
        return "—"
    return f"{_num_text(low)}–{_num_text(high)}"


def _range_ma_text(low, high) -> str:
    def _to_ma(value):
        if value is None or isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number * 1000.0
    return _range_text(_to_ma(low), _to_ma(high))


def _kpi(label: str, value: str, unit: str = "", sub: str = "", cls: str = "") -> str:
    unit_html = f"<span>{c.esc(unit)}</span>" if unit else ""
    klass = "an-kpi" + ((" " + cls) if cls else "")
    return (
        f'<div class="{klass}"><div class="an-kpi-k">{c.esc(label)}</div>'
        f'<div class="an-kpi-v">{c.esc(value)}{unit_html}</div>'
        f'<div class="an-kpi-s">{c.esc(sub)}</div></div>'
    )


def _kpis(kind: str, info: dict, summary: dict) -> str:
    points_value = summary.get("points")
    if points_value is None:
        points_value = info.get("points")
    points_text = "—" if points_value is None else str(points_value)
    if kind == "eis":
        cards = [
            _kpi("点数", points_text, "点", "EIS 逐点数据"),
            _kpi("频率范围", _range_text(summary.get("freq_min"), summary.get("freq_max")),
                 "Hz", "freq_hz（min–max）"),
            _kpi("Zre 范围", _range_text(summary.get("zre_min"), summary.get("zre_max")),
                 "Ω", "z_re_ohm（min–max）"),
            _kpi("Zim 范围", _range_text(summary.get("zim_min"), summary.get("zim_max")),
                 "Ω", "z_im_ohm（原始符号）"),
        ]
    else:
        cards = [
            _kpi("点数", points_text, "点", "逐点数据"),
            _kpi("电位窗口", _range_text(summary.get("e_min"), summary.get("e_max")),
                 "V", "e_v（min–max）"),
            _kpi("电流极值", _range_ma_text(summary.get("i_min"), summary.get("i_max")),
                 "mA", "i_a 换算（基值 SI：A）"),
            _kpi("时间范围", _range_text(summary.get("t_min"), summary.get("t_max")),
                 "s", "time_s（min–max）"),
        ]
    return '<section class="an-kpis" aria-label="指标摘要">' + "".join(cards) + "</section>"


def _head_html(info: dict, payload: dict) -> str:
    status_text, _tone = _status_meta(str(info.get("status") or payload.get("state") or ""))
    kind_label = _KIND_LABEL.get(str(payload.get("kind") or ""), "电化学")
    sync_text = ui_layout.human_ts(info.get("synced_at")) if info.get("synced_at") else "—"
    points = info.get("points")
    label = str(info.get("label") or "—")
    sub = (f'当前数据集 <b>{c.esc(label)}</b> ｜ {c.esc(kind_label)} · {c.esc(status_text)} · '
           f'{c.esc(str(points if points is not None else "—"))} 点 · 同步 {c.esc(sync_text)}')
    return (
        '<header class="an-head"><div class="an-head-row"><div>'
        "<h1>电化学分析</h1>"
        f'<p class="an-sub">{sub}</p>'
        '</div><div class="an-head-side">'
        f'<span class="an-chip">{c.esc(_types_text(info.get("types") or []))}</span>'
        + c.btn("返回东华数据集", "/neware/datasets/donghua", "ghost")
        + "</div></div></header>"
    )


def _source_card(info: dict) -> str:
    source_text = str(info.get("source_file") or "—")
    recipe_text = str(info.get("recipe_file") or "")
    if recipe_text:
        source_text = f"{source_text} · {recipe_text}（配方）"
    sha_prefix = str(info.get("sha1_prefix") or "")
    sha_text = (sha_prefix + "…") if sha_prefix else "—"
    sync_text = ui_layout.human_ts(info.get("synced_at")) if info.get("synced_at") else "—"
    definition = (
        "<dl>"
        f'<dt>实验编号</dt><dd class="mono">{c.esc(info.get("experiment_id") or "—")}</dd>'
        f'<dt>类型</dt><dd>{c.esc(_types_text(info.get("types") or []))}</dd>'
        f'<dt>通道</dt><dd>{c.esc(info.get("channel") or "—")}</dd>'
        f'<dt>来源文件</dt><dd>{c.esc(source_text)}</dd>'
        f'<dt>sha1 前缀</dt><dd class="mono">{c.esc(sha_text)}</dd>'
        f'<dt>同步时间</dt><dd>{c.esc(sync_text)}</dd>'
        "</dl>"
    )
    reasons = info.get("reasons") if isinstance(info.get("reasons"), list) else []
    note = ""
    if reasons:
        note = f'<p class="an-card-note">质量提示：{c.esc("；".join(str(r) for r in reasons))}</p>'
    return (
        '<section class="an-card" aria-labelledby="dh-source-title">'
        '<div class="an-card-head"><div><h2 id="dh-source-title">数据来源</h2>'
        "<p>指标由服务端按东华摘要口径计算；逐点数据以 SI 单位存储，仅在显示层换算。</p>"
        "</div></div>"
        f'<div class="an-tool-meta"><div class="an-meta-title">来源与校验</div>{definition}</div>'
        f"{note}</section>"
    )


def _chart_card(idx: int, chart: dict) -> str:
    title = str(chart.get("title") or "图表")
    subtitle_parts = []
    if chart.get("x_label"):
        subtitle_parts.append("横轴 " + str(chart.get("x_label")))
    if chart.get("y_label"):
        subtitle_parts.append("纵轴 " + str(chart.get("y_label")))
    subtitle = " · ".join(subtitle_parts) or "按实验类型自动匹配"
    counts = [len(item.get("points") or []) for item in chart.get("series") or []
              if isinstance(item, dict)]
    badge = f"{max(counts)} 点" if counts else "暂无数据"
    return (
        f'<section class="an-card" id="dh-card-{idx}" aria-labelledby="dh-t-{idx}">'
        f'<div class="an-card-head"><div><h2 id="dh-t-{idx}">{c.esc(title)}</h2>'
        f"<p>{c.esc(subtitle)}</p></div><div class=\"an-tools\">"
        f'<span class="an-badge">{c.esc(badge)}</span>'
        f'<button type="button" class="an-mini" data-dl="{idx}" title="下载当前图 PNG">PNG</button>'
        "</div></div>"
        f'<div class="an-canvas" id="dh-ch-{idx}" role="img" aria-label="{c.esc(title)}"></div>'
        f'<div class="an-empty" id="dh-empty-{idx}" hidden>暂无可画的数据。</div>'
        "</section>"
    )


def _safe_payload_json(payload: dict) -> str:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def _analysis_page(root: Path, payload: dict) -> bytes:
    info = payload.get("experiment") if isinstance(payload.get("experiment"), dict) else {}
    kind = str(payload.get("kind") or "")
    summary = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    charts = payload.get("charts") if isinstance(payload.get("charts"), list) else []
    cards = "".join(_chart_card(idx, chart) for idx, chart in enumerate(charts)
                    if isinstance(chart, dict))
    body = (
        '<div class="analysis-page">'
        + _head_html(info, payload)
        + _kpis(kind, info, summary)
        + _source_card(info)
        + cards
        + '<div class="an-foot">数据来自东华实验逐点序列（SI 单位）；'
          "大文件按 min/max 分桶抽稀（每系列 ≤4000 点，保留极值）；本页只读，不生成报告。</div>"
        + "</div>"
        + '<script src="/assets/echarts.min.js"></script>'
        + f'<script type="application/json" id="dh-data">{_safe_payload_json(payload)}</script>'
        + f"<script>{_JS}</script>"
    )
    return ui_layout.page(root, "电化学分析", body, "/neware/datasets/donghua",
                          extra_css=ANALYSIS_CSS)


def _degraded_page(root: Path, payload: dict, requested: str) -> bytes:
    error = str(payload.get("error") or "unknown_type")
    title = _ERROR_TITLES.get(error, "分析暂不可用")
    hint = str(payload.get("message") or _ERROR_HINTS.get(error, "暂时无法分析这份实验。"))
    info = payload.get("experiment") if isinstance(payload.get("experiment"), dict) else {}
    head = _head_html(info, payload) if info.get("label") else (
        '<header class="an-head"><div class="an-head-row"><div>'
        "<h1>电化学分析</h1>"
        '<p class="an-sub">东华电化学表征实验</p>'
        '</div><div class="an-head-side">'
        + c.btn("返回东华数据集", "/neware/datasets/donghua", "ghost")
        + "</div></div></header>"
    )
    extra_lines = []
    if requested and error in ("not_found", "corrupt", "invalid_id"):
        extra_lines.append(f"<p>实验编号 <code>{c.esc(requested)}</code></p>")
    reasons = info.get("reasons") if isinstance(info.get("reasons"), list) else []
    if reasons:
        extra_lines.append(
            "<p>原因：" + c.esc("；".join(str(item) for item in reasons)) + "</p>")
    extra_html = "".join(extra_lines)
    body = (
        '<div class="analysis-page">'
        + head
        + '<section class="an-empty-box">'
        + f"<h1>{c.esc(title)}</h1>"
        + f"<p>{c.esc(hint)}</p>"
        + extra_html
        + '<p><a class="an-btn" href="/neware/datasets/donghua">返回东华数据集</a></p>'
        + "</section></div>"
    )
    return ui_layout.page(root, "电化学分析", body, "/neware/datasets/donghua",
                          extra_css=ANALYSIS_CSS)


def render(data_dir: Path, exp: str = "") -> bytes:
    """渲染东华分析页；任何输入/损坏都返回友好页面（HTTP 200），不抛 500。"""
    root = Path(data_dir)
    requested = str(exp or "").strip()
    try:
        payload, _code = chart_data(root, requested)
    except Exception:  # noqa: BLE001 - 页面层兜底，绝不把 traceback 抛给 console
        payload = _error_payload(
            requested or None, "corrupt", _ERROR_HINTS["corrupt"])
    if not isinstance(payload, dict) or not payload.get("ok"):
        return _degraded_page(root, payload if isinstance(payload, dict) else {}, requested)
    return _analysis_page(root, payload)


_JS = r"""
(function(){
  "use strict";
  var node = document.getElementById("dh-data");
  var DATA = null;
  try { DATA = JSON.parse(node ? node.textContent : "{}"); } catch (e) { DATA = null; }
  var $ = function(id){ return document.getElementById(id); };
  var charts = [];
  var defs = (DATA && DATA.charts) || [];
  function color(i){
    var palette = ["#2563eb", "#d97706", "#0f9d76", "#7c3aed"];
    return palette[i % palette.length];
  }
  function axisY(name){
    return {
      type: "value", name: name || "", nameLocation: "middle", nameGap: 54,
      axisLabel: {color: "#64748b", fontSize: 11},
      nameTextStyle: {color: "#64748b", fontSize: 11},
      splitLine: {lineStyle: {color: "#eef3f9"}},
      axisLine: {show: false}, axisTick: {show: false}
    };
  }
  function buildOption(ch){
    var list = ch.series || [];
    var series = [];
    for (var i = 0; i < list.length; i++) {
      var s = list[i] || {};
      series.push({
        name: s.name || ("曲线 " + (i + 1)),
        type: "line",
        data: s.points || [],
        showSymbol: false, animation: false, connectNulls: false,
        lineStyle: {width: 2.2, color: color(i)},
        itemStyle: {color: color(i)},
        emphasis: {focus: "series"},
        yAxisIndex: (ch.id === "bode" && i === 1) ? 1 : 0
      });
    }
    var yAxis;
    var yLabels = ch.y_labels || [];
    if (ch.id === "bode" && list.length > 1) {
      yAxis = [
        axisY(yLabels[0] || (list[0] && list[0].y_label) || ch.y_label || ""),
        axisY(yLabels[1] || (list[1] && list[1].y_label) || "")
      ];
    } else {
      yAxis = [axisY(ch.y_label || "")];
    }
    var isLog = ch.id === "bode";
    var xAxis = {
      type: isLog ? "log" : "value",
      name: ch.x_label || "", nameLocation: "middle", nameGap: 30,
      min: isLog ? null : "dataMin",
      max: isLog ? null : "dataMax",
      axisLine: {lineStyle: {color: "#cbd5e1"}},
      axisLabel: {color: "#64748b", fontSize: 11, hideOverlap: true},
      splitLine: {show: false}, axisTick: {show: false}
    };
    return {
      animation: false,
      textStyle: {fontFamily: "-apple-system,BlinkMacSystemFont,Segoe UI,Microsoft YaHei,sans-serif"},
      grid: {left: 68, right: 66, top: 56, bottom: 48},
      tooltip: {trigger: "axis", confine: true, axisPointer: {type: "line"}},
      legend: {top: 0, left: 0, itemWidth: 14, itemHeight: 8,
               textStyle: {fontSize: 11, color: "#475569"}},
      xAxis: xAxis,
      yAxis: yAxis,
      series: series
    };
  }
  function init(){
    if (!defs.length) return;
    if (!window.echarts) {
      Array.prototype.forEach.call(document.querySelectorAll(".an-canvas"), function(n){
        n.textContent = "图表资源未加载，请刷新页面。";
      });
      return;
    }
    charts = defs.map(function(ch, i){
      var el = $("dh-ch-" + i);
      if (!el) return null;
      var chart = echarts.init(el, null, {renderer: "canvas"});
      var opt = buildOption(ch);
      var any = false;
      for (var k = 0; k < opt.series.length; k++) {
        if (opt.series[k].data && opt.series[k].data.length) { any = true; break; }
      }
      chart.setOption(opt, true);
      var empty = $("dh-empty-" + i);
      if (empty) empty.hidden = any;
      el.hidden = !any;
      return chart;
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll("[data-dl]"), function(btn){
    btn.addEventListener("click", function(){
      var i = parseInt(btn.getAttribute("data-dl"), 10);
      if (!charts[i]) return;
      var a = document.createElement("a");
      a.href = charts[i].getDataURL({type: "png", pixelRatio: 2, backgroundColor: "#fff"});
      var eid = (DATA && DATA.experiment_id) || "donghua";
      a.download = "donghua-" + eid + "-" + (i + 1) + ".png";
      a.click();
    });
  });
  var timer = null;
  window.addEventListener("resize", function(){
    clearTimeout(timer);
    timer = setTimeout(function(){
      charts.forEach(function(chart){ if (chart) chart.resize(); });
    }, 120);
  });
  init();
})();
"""
