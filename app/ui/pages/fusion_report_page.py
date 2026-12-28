#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合 / 单设备分析报告页面：1–2 设备槽位构建器、进度页、融合报告库。

全部使用 ``layout.page`` + 现有组件/CSS，不新增 CSS 框架、无内联样式。
动态文本一律经 ``c.esc``；内嵌 JSON 做 ``<``/``>`` 转义，避免截断脚本标签。
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

import fusion_report

from .. import components as c
from .. import layout

NEWARE_ID = fusion_report.NEWARE_DEVICE_ID
DONGHUA_ID = fusion_report.DONGHUA_DEVICE_ID
DEVICE_214 = "neware_bts_214"
PREORDER = (NEWARE_ID, DONGHUA_ID)

FUSION_CSS = """
.fr-head-note{margin:0 0 16px;color:var(--mut);font-size:13px}
.fr-slot{margin:0 0 20px;padding:16px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
.fr-slot[hidden]{display:none}
.fr-slot-head{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin:0 0 12px}
.fr-slot-head h2{margin:0;font-size:16px;color:var(--ink)}
.fr-hint{font-size:12px;color:var(--mut)}
.fr-devices{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.fr-device{position:relative;display:flex;flex-direction:column;align-items:flex-start;gap:6px;min-height:108px;
  padding:14px;border:1.5px solid var(--line);border-radius:10px;background:var(--surface);color:var(--fg);
  text-align:left;cursor:pointer;font:inherit}
.fr-device:hover:not(:disabled){border-color:var(--brand)}
.fr-device.on{border-color:var(--brand);box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 16%,transparent)}
.fr-device:disabled{opacity:.55;cursor:not-allowed}
.fr-device-name{font-size:14px;font-weight:600;color:var(--ink)}
.fr-device-desc{font-size:12px;color:var(--mut)}
.fr-device-meta{font-size:12px;color:var(--mut);margin-top:auto}
.fr-device-reason{font-size:12px;color:var(--bad)}
.fr-device-same{font-size:12px;color:var(--warn)}
.fr-config{margin-top:14px;padding:12px;border:1px dashed var(--line);border-radius:10px}
.fr-config[hidden]{display:none}
.fr-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 10px}
.fr-row label{font-size:13px;color:var(--ink);font-weight:600}
.fr-row .select,.fr-row .input{max-width:520px}
.fr-roles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:0 0 10px}
.fr-role label{display:block;font-size:13px;color:var(--ink);font-weight:600;margin:0 0 6px}
.fr-role .select{width:100%}
.fr-msg{font-size:12.5px;color:var(--mut)}
.fr-msg.bad{color:var(--bad)}
.fr-draft{margin-top:12px;padding:12px;border:1px solid var(--line);border-radius:10px;background:var(--surface-2)}
.fr-draft[hidden]{display:none}
.fr-draft-head{font-size:13px;font-weight:600;color:var(--ink);margin-bottom:8px}
.fr-draft-role{margin:0 0 12px}
.fr-draft-role-h{font-size:13px;font-weight:600;color:var(--ink);margin-bottom:6px}
.fr-chk-list{display:flex;flex-direction:column;gap:4px;max-height:220px;overflow:auto;font-size:12.5px}
.fr-chk{display:flex;align-items:flex-start;gap:6px;cursor:pointer}
.fr-preview{margin-top:12px}
.fr-set-preview[hidden]{display:none}
.fr-preview-empty{font-size:12.5px;color:var(--mut)}
.fr-map-role{margin:0 0 10px}
.fr-map-role-h{font-size:13px;font-weight:600;color:var(--ink);margin-bottom:4px}
.fr-map-cols{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.fr-map-col{padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--surface)}
.fr-map-col-h{font-size:12px;font-weight:600;color:var(--mut);margin-bottom:6px}
.fr-members{margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:4px;font-size:12.5px}
.fr-members li{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.fr-m-name{color:var(--fg)}
.fr-warn{margin:8px 0 0;padding:8px 10px;border-radius:8px;background:var(--warn-tint);color:var(--warn);font-size:12.5px}
.fr-warn ul{margin:4px 0 0;padding-left:18px}
.fr-params{margin:0 0 20px;padding:12px 16px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
.fr-params summary{cursor:pointer;font-size:14px;font-weight:600;color:var(--ink)}
.fr-param-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:12px}
.fr-param label{display:block;font-size:12.5px;color:var(--ink);font-weight:600;margin:0 0 4px}
.fr-param-row{display:flex;align-items:center;gap:8px}
.fr-param-row .input{flex:1 1 auto;min-width:0}
.fr-src{flex:0 0 auto;font-size:11px;padding:2px 8px;border-radius:999px;
  border:1px solid var(--line);color:var(--mut);background:var(--surface-2);white-space:nowrap}
.fr-src[data-source="from_set"]{color:var(--brand-2);border-color:var(--line-2);background:var(--brand-tint)}
.fr-src[data-source="user"]{color:var(--lake-deep);border-color:var(--lake-200);background:var(--lake-tint)}
.fr-param-hint{margin-top:4px;font-size:11px;color:var(--mut)}
.fr-bar{position:sticky;bottom:12px;display:flex;align-items:center;justify-content:space-between;
  gap:14px;flex-wrap:wrap;margin-top:20px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;
  background:var(--surface);box-shadow:0 6px 20px rgba(11,45,69,.08)}
.fr-bar-info{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--ink)}
.fr-stages{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 14px;padding:0;list-style:none}
.fr-step{font-size:12px;padding:4px 10px;border-radius:999px;border:1px solid var(--line);
  color:var(--mut);background:var(--surface-2)}
.fr-step.active{border-color:var(--brand);color:var(--brand-2);background:var(--brand-tint);font-weight:600}
.fr-step.done{border-color:var(--ok);color:var(--ok);background:var(--ok-tint)}
.fr-step.failed{border-color:var(--bad);color:var(--bad);background:var(--bad-tint)}
.fr-log{margin:0;padding:12px;border:1px solid var(--line);border-radius:10px;background:var(--surface-2);
  max-height:360px;overflow:auto;font-family:var(--mono);font-size:12px;line-height:1.6;white-space:pre-wrap}
.fr-error{margin:10px 0;padding:10px 12px;border-radius:8px;background:var(--bad-tint);color:var(--bad);font-size:13px}
.fr-error[hidden]{display:none}
.fr-done[hidden]{display:none}
.fr-kv{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;color:var(--fg);margin:0 0 10px}
@media(max-width:760px){.fr-roles,.fr-map-cols{grid-template-columns:1fr}}
"""

JOB_STATE_TEXT = {
    "running": "进行中",
    "done": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}
JOB_STATE_TONE = {
    "running": "warn",
    "done": "run",
    "failed": "bad",
    "cancelled": "",
}
STAGE_ITEMS = [
    ("validate", "校验输入"),
    ("inputs", "输入快照"),
    ("compute", "程序算数"),
    ("figures", "图表生成"),
    ("sections", "块骨架/段落"),
    ("ai", "AI 判断段"),
    ("validate", "校验闸门"),
    ("render", "渲染报告"),
]
ROLE_CN = {"cv": "CV", "eis": "EIS", "lsv": "LSV"}
GROUP_CN = {"experimental": "实验组", "control": "对照组"}
STATUS_META = {
    "ready": ("已解析", "run"),
    "provisional": ("解析中", "warn"),
    "incomplete": ("数据不完整", "bad"),
}
_PARAM_HINTS = {
    "active_mass_mg": "默认假设：未在数据中实测时按 2 mg 计",
    "voltage_window_v": "JSON 数组，如 [0.01, 2.0]",
    "cv_scan": "JSON 对象：rates_mv_s 与 window_v",
    "eis_params": "JSON 对象：freq_hz 与 amplitude_mv",
    "lsv_params": "JSON 对象：rate_mv_s",
    "nominal_capacity_mah_g": "用于比容量换算与倍率定义",
    "c_rate_def": "如 1C=300 mA/g",
}


# ---------------------------------------------------------------------------
# 只读数据采集（失败一律降级，不 500）
# ---------------------------------------------------------------------------

def _safe_catalog(root: Path, device_id: str) -> list:
    try:
        import report_datasets
        items = report_datasets.catalog(root, device_id)
    except Exception:  # noqa: BLE001
        items = []
    return [item for item in items if isinstance(item, dict)]


def _safe_list_sets(root: Path, device_id: str) -> list:
    try:
        import report_sets
        sets = report_sets.list_sets(root, device_id)
    except Exception:  # noqa: BLE001
        sets = []
    return [item for item in sets if isinstance(item, dict)]


def _safe_list_experiments(root: Path) -> list:
    try:
        import donghua_store
        rows = donghua_store.list_experiments(root)
    except Exception:  # noqa: BLE001
        rows = []
    return [row for row in rows if isinstance(row, dict)]


def _status_text(value) -> str:
    return str(value or "")


def _script_json(obj) -> str:
    text = json.dumps(obj, ensure_ascii=False)
    return (text.replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


# ---------------------------------------------------------------------------
# 构建器：设备卡片与配置区
# ---------------------------------------------------------------------------

def _device_card(slot: int, device_id: str, label: str, desc: str, meta: str,
                 reason: str = "", selected: bool = False,
                 disabled: bool = False) -> str:
    cls = "fr-device" + (" on" if selected else "")
    attrs = (
        f"data-slot='{slot}' data-device='{c.esc(device_id)}' "
        f"aria-pressed='{'true' if selected else 'false'}'"
    )
    if disabled:
        attrs += " disabled aria-disabled='true'"
    reason_html = ""
    if reason:
        reason_html = f"<span class='fr-device-reason'>{c.esc(reason)}</span>"
    same_html = ("<span class='fr-device-same' hidden>已在槽 1 选择同一台设备</span>"
                 if slot == 2 and device_id != DEVICE_214 else "")
    return (
        f"<button type='button' class='{cls}' {attrs}>"
        f"<span class='fr-device-name'>{c.esc(label)}</span>"
        f"<span class='fr-device-desc'>{c.esc(desc)}</span>"
        f"{reason_html}{same_html}"
        f"<span class='fr-device-meta'>{c.esc(meta)}</span>"
        "</button>"
    )


def _device_cards(slot: int, counts: dict, preselect: str) -> str:
    cards = []
    neware_meta = f"{counts.get('neware', 0)} 份数据集"
    cards.append(_device_card(
        slot, NEWARE_ID, "新威 BTS 8 通道",
        "BTS85 采集数据 · 四角色报告组", neware_meta,
        selected=(preselect == NEWARE_ID)))
    dh_meta = f"{counts.get('donghua_ready', 0)} 个可用实验（共 {counts.get('donghua_total', 0)} 个）"
    cards.append(_device_card(
        slot, DONGHUA_ID, "东华 DH7006B",
        "电化学表征（CV / EIS / LSV）· 表征集报告", dh_meta,
        selected=(preselect == DONGHUA_ID)))
    cards.append(_device_card(
        slot, DEVICE_214, "新威 214（80 通道）",
        "80 通道设备归档数据", "本期无支持组合",
        reason="本期无支持组合（80 通道设备不支持统一报告生成）",
        disabled=True))
    return (
        f"<div class='fr-devices' role='group' aria-label='槽 {slot} 设备'>"
        + "".join(cards) + "</div>"
    )


def _neware_cfg(slot: int, items: list, saved_sets: list) -> str:
    options = []
    for payload in saved_sets:
        sid = str(payload.get("id") or "")
        name = str(payload.get("name") or sid)
        status = str(payload.get("status") or "")
        status_cn = "已确认" if status == "confirmed" else ("草稿" if status == "draft" else status)
        options.append(
            f"<option value='{c.esc(sid)}'>{c.esc(sid)} · {c.esc(name)} · {c.esc(status_cn)}</option>")
    set_select = (
        f"<div class='fr-row'><label for='fr{slot}_newareSet'>沿用已保存的新威组（可选）</label>"
        f"<select class='select' id='fr{slot}_newareSet'>"
        "<option value=''>（不沿用；按下方四角色选择，提交时自动保存为新威组）</option>"
        + "".join(options) + "</select></div>"
    )
    roles_html = []
    try:
        import report_datasets
        role_labels = dict(report_datasets.ROLE_LABELS)
        option_label = report_datasets.option_label
    except Exception:  # noqa: BLE001
        role_labels = {"a": "长循环 · 实验样", "b": "长循环 · 对比样",
                       "c": "倍率 · 实验样", "d": "倍率 · 对比样"}
        option_label = lambda item: str(item.get("dataset_id") or "")  # noqa: E731
    for role in ("a", "b", "c", "d"):
        opts = ["<option value=''>请选择数据集…</option>"]
        for item in items:
            cycles = item.get("cycles")
            label = option_label(item)
            disabled = isinstance(cycles, int) and cycles == 0
            if disabled:
                label += "（0 圈，不可选）"
            unfinished = "1" if item.get("unfinished") else "0"
            opts.append(
                f"<option value='{c.esc(item.get('dataset_id'))}' "
                f"data-unfinished='{unfinished}'"
                f"{' disabled' if disabled else ''}>{c.esc(label)}</option>")
        roles_html.append(
            f"<div class='fr-role'><label for='fr{slot}_role_{role}'>"
            f"{c.esc(role_labels.get(role, role))}</label>"
            f"<select class='select' id='fr{slot}_role_{role}' data-role='{role}'>"
            + "".join(opts) + "</select></div>")
    empty_note = ""
    if not items:
        empty_note = "<div class='fr-msg'>还没有新威 8 通道数据集；请先在数据集页确认采集数据。</div>"
    return (
        f"<div class='fr-config' id='fr{slot}_{NEWARE_ID}' data-slot='{slot}' hidden>"
        f"{set_select}"
        f"<div class='fr-roles'>{''.join(roles_html)}</div>"
        f"<div class='fr-row'><button type='button' class='btn ghost' "
        f"id='fr{slot}_newareSave'>保存为新威组</button>"
        f"<span class='fr-msg' id='fr{slot}_newareMsg' role='status'></span></div>"
        f"{empty_note}</div>"
    )


def _group_label(groups, group: str) -> str:
    if isinstance(groups, dict):
        obj = groups.get(group)
        if isinstance(obj, dict) and str(obj.get("label") or "").strip():
            return str(obj.get("label")).strip()
    return GROUP_CN.get(group, group)


def _missing_html(payload: dict) -> str:
    missing = payload.get("missing")
    missing = missing if isinstance(missing, list) else []
    if not missing:
        return ""
    items = []
    for entry in missing:
        if isinstance(entry, dict):
            role = ROLE_CN.get(str(entry.get("role") or ""), str(entry.get("role") or ""))
            group = GROUP_CN.get(str(entry.get("group") or ""), str(entry.get("group") or ""))
            exp = str(entry.get("experiment") or entry.get("experiment_id") or "—")
            reason = str(entry.get("reason") or "missing")
            items.append(f"<li>{c.esc(role)}/{c.esc(group)}：{c.esc(exp)}（{c.esc(reason)}）</li>")
        else:
            items.append(f"<li>{c.esc(entry)}</li>")
    return "<div class='fr-warn'><b>缺失项（未入组）</b><ul>" + "".join(items) + "</ul></div>"


def _dh_set_preview(payload: dict, exp_map: dict) -> str:
    roles = payload.get("roles") if isinstance(payload.get("roles"), dict) else {}
    groups = payload.get("groups") if isinstance(payload.get("groups"), dict) else {}
    role_blocks = []
    total = 0
    for role in ("cv", "eis", "lsv"):
        role_obj = roles.get(role) if isinstance(roles.get(role), dict) else {}
        role_total = 0
        cols = []
        for group in ("experimental", "control"):
            ids = role_obj.get(group) if isinstance(role_obj.get(group), list) else []
            role_total += len(ids)
            members = []
            for eid in ids:
                exp = exp_map.get(str(eid)) or {}
                label = str(exp.get("label") or eid)
                types = exp.get("types") if isinstance(exp.get("types"), list) else []
                types_text = "/".join(str(t) for t in types) or "—"
                try:
                    points = int(exp.get("points") or 0)
                except (TypeError, ValueError):
                    points = 0
                status = str(exp.get("status") or "")
                status_text, tone = STATUS_META.get(status, ("未知", ""))
                members.append(
                    "<li><span class='fr-m-name'>%s</span>"
                    "<span class='tag'>%s</span><span class='tag'>%s 点</span>%s</li>"
                    % (c.esc(label), c.esc(types_text), c.esc(points),
                       c.pill(status_text, tone)))
            if not members:
                members.append("<li class='muted'>无成员</li>")
            cols.append(
                "<div class='fr-map-col'><div class='fr-map-col-h'>%s（%d）</div>"
                "<ul class='fr-members'>%s</ul></div>"
                % (c.esc(_group_label(groups, group)), len(ids), "".join(members)))
        total += role_total
        role_blocks.append(
            "<div class='fr-map-role'><div class='fr-map-role-h'>%s 成员（%d）</div>"
            "<div class='fr-map-cols'>%s</div></div>"
            % (c.esc(ROLE_CN.get(role, role)), role_total, "".join(cols)))
    status = str(payload.get("status") or "")
    status_cn = "已确认" if status == "confirmed" else ("草稿" if status == "draft" else status)
    meta = (
        "<div class='muted meta-sm'>状态：%s · 成员共 %d 个 · 更新时间 %s</div>"
        % (c.esc(status_cn), total, c.esc(layout.human_ts(payload.get("updated_at"))))
    )
    warnings = payload.get("warnings") if isinstance(payload.get("warnings"), list) else []
    warn_html = ""
    if warnings:
        warn_html = (
            "<div class='fr-warn'><b>提示</b><ul>"
            + "".join("<li>%s</li>" % c.esc(str(w)) for w in warnings)
            + "</ul></div>"
        )
    return meta + "".join(role_blocks) + _missing_html(payload) + warn_html


def _dh_cfg(slot: int, dh_sets: list, exp_map: dict, initial_set_id: str) -> str:
    options = ["<option value=''>请选择东华报告组…</option>"]
    previews = []
    for payload in dh_sets:
        sid = str(payload.get("id") or "")
        name = str(payload.get("name") or sid)
        status = str(payload.get("status") or "")
        status_cn = "已确认" if status == "confirmed" else ("草稿（不可直接生成）" if status == "draft" else status)
        selected = " selected" if sid and sid == initial_set_id else ""
        options.append(
            f"<option value='{c.esc(sid)}'{selected}>{c.esc(sid)} · {c.esc(name)} · {c.esc(status_cn)}</option>")
        previews.append(
            f"<div class='fr-set-preview' data-set-id='{c.esc(sid)}' hidden>"
            f"{_dh_set_preview(payload, exp_map)}</div>")
    if not dh_sets:
        empty_text = "还没有东华报告组；点「生成草稿并预览」查看实验映射并保存为 confirmed。"
    else:
        empty_text = "请选择或生成东华报告组查看成员映射。"
    note = ""
    ready_n = sum(1 for e in exp_map.values() if e.get("status") == "ready")
    if ready_n == 0:
        note = "<div class='fr-msg'>还没有可用的东华数据（盒子上执行一次同步后出现）。</div>"
    return (
        f"<div class='fr-config' id='fr{slot}_{DONGHUA_ID}' data-slot='{slot}' hidden>"
        f"<div class='fr-row'><label for='fr{slot}_dhSet'>东华报告数据集组</label>"
        f"<select class='select' id='fr{slot}_dhSet'>{''.join(options)}</select>"
        f"<button type='button' class='btn ghost' id='fr{slot}_dhDraftBtn'>生成草稿并预览</button></div>"
        f"<div class='fr-msg' id='fr{slot}_dhMsg' role='status'></div>"
        f"{note}"
        f"<div class='fr-draft' id='fr{slot}_dhDraft' hidden></div>"
        f"<div class='fr-preview' id='fr{slot}_dhPreview'>"
        f"<div class='fr-preview-empty'>{c.esc(empty_text)}</div>"
        f"{''.join(previews)}</div></div>"
    )


# ---------------------------------------------------------------------------
# 构建器：参数表单
# ---------------------------------------------------------------------------

def _param_input(field: str, value, source: str) -> str:
    kind = fusion_report.PARAM_TYPES.get(field, "text")
    label = fusion_report.PARAM_FIELD_LABELS.get(field, field)
    src_text = fusion_report.PARAM_SOURCE_LABELS.get(source, source)
    input_id = "frp_" + field
    if kind == "json":
        text_value = json.dumps(value, ensure_ascii=False)
        input_html = (
            f"<input class='input mono' type='text' id='{input_id}' "
            f"data-field='{field}' data-type='json' value='{c.esc(text_value)}' "
            f"aria-label='{c.esc(label)}'>"
        )
    elif kind == "number":
        input_html = (
            f"<input class='input' type='number' step='any' id='{input_id}' "
            f"data-field='{field}' data-type='number' value='{c.esc(value)}' "
            f"aria-label='{c.esc(label)}'>"
        )
    elif kind == "int":
        input_html = (
            f"<input class='input' type='number' step='1' id='{input_id}' "
            f"data-field='{field}' data-type='int' value='{c.esc(value)}' "
            f"aria-label='{c.esc(label)}'>"
        )
    else:
        input_html = (
            f"<input class='input' type='text' id='{input_id}' "
            f"data-field='{field}' data-type='text' value='{c.esc(value)}' "
            f"aria-label='{c.esc(label)}'>"
        )
    hint = _PARAM_HINTS.get(field)
    hint_html = f"<div class='fr-param-hint'>{c.esc(hint)}</div>" if hint else ""
    return (
        f"<div class='fr-param'>"
        f"<label for='{input_id}'>{c.esc(label)}</label>"
        f"<div class='fr-param-row'>{input_html}"
        f"<span class='fr-src' id='frpsrc_{field}' data-source='{c.esc(source)}'>"
        f"{c.esc(src_text)}</span></div>{hint_html}</div>"
    )


def _params_form(initial_params: dict) -> str:
    fields_html = []
    for field in fusion_report.PARAM_DEFAULTS_KEYS:
        entry = initial_params.get(field) or {}
        value = entry.get("value", fusion_report.PARAM_DEFAULTS.get(field))
        source = entry.get("source", "default")
        fields_html.append(_param_input(field, value, source))
    return (
        "<details class='fr-params' id='frParams'>"
        "<summary>报告参数（预填自所选报告组与默认值，可改；来源按值自动标注）</summary>"
        f"<div class='fr-param-grid'>{''.join(fields_html)}</div>"
        "</details>"
    )


BUILDER_JS = r"""
(function(){
  var boot = {};
  try {
    var bootEl = document.getElementById('frBoot');
    boot = JSON.parse(bootEl ? bootEl.textContent : '{}') || {};
  } catch (err) { boot = {}; }
  var DEVICE_LABELS = {neware_bts_188: '新威 BTS 8 通道', donghua_dh7006b: '东华 DH7006B'};
  var ROLE_KEYS = ['a', 'b', 'c', 'd'];
  var DH_ROLES = ['cv', 'eis', 'lsv'];
  var DH_GROUPS = ['experimental', 'control'];
  var ROLE_CN = {cv: 'CV', eis: 'EIS', lsv: 'LSV'};
  var GROUP_CN = {experimental: '实验组', control: '对照组'};
  var SRC_LABELS = {from_set: '数据集配置', default: '默认假设', user: '用户提供'};
  var FIELD_LABELS = boot.fieldLabels || {};
  var FIELD_TYPES = boot.paramTypes || {};
  var FIELDS = boot.defaultsKeys || Object.keys(boot.defaults || {});
  var DEFAULTS = boot.defaults || {};
  var state = {
    slots: {1: {device: boot.preselect || ''}, 2: {device: ''}},
    slot2Open: false,
    drafts: {},
    touched: {}
  };
  var msgEl = document.getElementById('frMsg');
  var statusEl = document.getElementById('frStatus');
  var startBtn = document.getElementById('frStart');
  var addBtn = document.getElementById('frAddSlot2');
  var slot2El = document.getElementById('frSlot2');

  function showMsg(text, bad) {
    if (!msgEl) return;
    msgEl.textContent = text || '';
    msgEl.className = 'fr-msg' + (bad ? ' bad' : '');
  }
  function slotMsg(slot, text, bad) {
    var el = document.getElementById('fr' + slot + '_dhMsg');
    if (!el) return;
    el.textContent = text || '';
    el.className = 'fr-msg' + (bad ? ' bad' : '');
  }
  function newareMsg(slot, text, bad) {
    var el = document.getElementById('fr' + slot + '_newareMsg');
    if (!el) return;
    el.textContent = text || '';
    el.className = 'fr-msg' + (bad ? ' bad' : '');
  }
  function postJson(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {})
    }).then(function(resp){
      return resp.text().then(function(text){
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (err) { data = null; }
        if (!resp.ok) {
          if (data && (data.msg || data.error)) return data;
          throw new Error('HTTP ' + resp.status);
        }
        if (!data) throw new Error('服务返回空响应');
        return data;
      });
    });
  }
  function stable(value) {
    if (Array.isArray(value)) return '[' + value.map(stable).join(',') + ']';
    if (value && typeof value === 'object') {
      return '{' + Object.keys(value).sort().map(function(k){
        return JSON.stringify(k) + ':' + stable(value[k]);
      }).join(',') + '}';
    }
    return JSON.stringify(value);
  }
  function overlayForSet(payload) {
    var out = {};
    if (!payload || typeof payload !== 'object') return out;
    var params = (payload.params && typeof payload.params === 'object') ? payload.params : {};
    var groups = (payload.groups && typeof payload.groups === 'object') ? payload.groups : {};
    if (groups.experimental && groups.experimental.label) out.experimental_label = groups.experimental.label;
    if (groups.control && groups.control.label) out.control_label = groups.control.label;
    if ('active_mass_mg' in params) out.active_mass_mg = params.active_mass_mg;
    if ('area_cm2' in params) out.area_cm2 = params.area_cm2;
    if ('nominal_capacity_mah_g' in params) {
      out.nominal_capacity_mah_g = params.nominal_capacity_mah_g;
      var cap = parseFloat(params.nominal_capacity_mah_g);
      if (!isNaN(cap)) out.c_rate_def = '1C=' + (Math.round(cap * 1000) / 1000) + ' mA/g';
    }
    if ('cv_window_v' in params) out.voltage_window_v = params.cv_window_v;
    if (Array.isArray(params.cv_rates_mv_s) || Array.isArray(params.cv_window_v)) {
      var cv = {};
      if (Array.isArray(params.cv_rates_mv_s)) cv.rates_mv_s = params.cv_rates_mv_s;
      if (Array.isArray(params.cv_window_v)) cv.window_v = params.cv_window_v;
      out.cv_scan = cv;
    }
    var eis = {};
    if ('eis_freq_hz' in params) eis.freq_hz = params.eis_freq_hz;
    if ('eis_amplitude_mv' in params) eis.amplitude_mv = params.eis_amplitude_mv;
    if (Object.keys(eis).length) out.eis_params = eis;
    if ('lsv_rate_mv_s' in params) out.lsv_params = {rate_mv_s: params.lsv_rate_mv_s};
    FIELDS.forEach(function(f){
      if (!(f in out) && (f in params)) out[f] = params[f];
    });
    return out;
  }
  function currentSetPayload(slot) {
    var dev = state.slots[slot].device;
    if (!dev) return null;
    if (dev === 'donghua_dh7006b') {
      var sel = document.getElementById('fr' + slot + '_dhSet');
      var sid = sel ? sel.value : '';
      return sid && boot.dhSets ? boot.dhSets[sid] : null;
    }
    var nsel = document.getElementById('fr' + slot + '_newareSet');
    var nsid = nsel ? nsel.value : '';
    return nsid && boot.newareSets ? boot.newareSets[nsid] : null;
  }
  function mergedOverlay() {
    var out = {};
    [1, 2].forEach(function(slot){
      var ov = overlayForSet(currentSetPayload(slot));
      Object.keys(ov).forEach(function(k){ if (!(k in out)) out[k] = ov[k]; });
    });
    return out;
  }
  function readInputValue(el) {
    var type = el.getAttribute('data-type');
    var raw = el.value;
    if (type === 'number' || type === 'int') {
      if (String(raw).trim() === '') return raw;
      var num = Number(raw);
      if (isNaN(num)) return raw;
      return type === 'int' ? Math.trunc(num) : num;
    }
    if (type === 'json') {
      try { return JSON.parse(raw); } catch (err) { return raw; }
    }
    return raw;
  }
  function setInputValue(el, value) {
    if (value === null || value === undefined) { el.value = ''; return; }
    if (typeof value === 'object') el.value = JSON.stringify(value);
    else el.value = String(value);
  }
  function updateSourceLabel(field) {
    var el = document.getElementById('frp_' + field);
    var srcEl = document.getElementById('frpsrc_' + field);
    if (!el || !srcEl) return;
    var ov = mergedOverlay();
    var value = readInputValue(el);
    var src = 'user';
    if ((field in ov) && stable(value) === stable(ov[field])) src = 'from_set';
    else if (stable(value) === stable(DEFAULTS[field])) src = 'default';
    srcEl.textContent = SRC_LABELS[src];
    srcEl.setAttribute('data-source', src);
  }
  function syncParams() {
    var ov = mergedOverlay();
    FIELDS.forEach(function(field){
      var el = document.getElementById('frp_' + field);
      if (!el) return;
      if (!state.touched[field]) {
        setInputValue(el, (field in ov) ? ov[field] : DEFAULTS[field]);
      }
      updateSourceLabel(field);
    });
  }
  function slotComplete(slot) {
    var dev = state.slots[slot].device;
    if (!dev) return false;
    if (dev === 'donghua_dh7006b') {
      var sel = document.getElementById('fr' + slot + '_dhSet');
      return !!(sel && sel.value);
    }
    var nset = document.getElementById('fr' + slot + '_newareSet');
    if (nset && nset.value) return true;
    return ROLE_KEYS.every(function(role){
      var el = document.getElementById('fr' + slot + '_role_' + role);
      return !!(el && el.value);
    });
  }
  function refreshPreview(slot) {
    var dev = state.slots[slot].device;
    var box = document.getElementById('fr' + slot + '_dhPreview');
    if (!box) return;
    var sel = document.getElementById('fr' + slot + '_dhSet');
    var sid = (dev === 'donghua_dh7006b' && sel) ? sel.value : '';
    var matched = 0;
    var previews = box.querySelectorAll('.fr-set-preview');
    Array.prototype.forEach.call(previews, function(p){
      var on = p.getAttribute('data-set-id') === sid;
      p.hidden = !on;
      if (on) matched += 1;
    });
    var empty = box.querySelector('.fr-preview-empty');
    if (empty) {
      if (!sid) { empty.textContent = '请选择或生成东华报告组查看成员映射。'; empty.hidden = false; }
      else if (!matched) { empty.textContent = '已选择报告组 ' + sid + '（已确认）。'; empty.hidden = false; }
      else { empty.hidden = true; }
    }
  }
  function refreshUI() {
    var dev1 = state.slots[1].device;
    var dev2 = state.slots[2].device;
    if (dev1 && dev2 && dev1 === dev2) {
      state.slots[2].device = '';
      dev2 = '';
    }
    [1, 2].forEach(function(slot){
      var dev = state.slots[slot].device;
      var cards = document.querySelectorAll('.fr-device[data-slot="' + slot + '"]');
      Array.prototype.forEach.call(cards, function(card){
        var on = !!dev && card.getAttribute('data-device') === dev;
        card.classList.toggle('on', on);
        card.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      ['neware_bts_188', 'donghua_dh7006b'].forEach(function(cfgDev){
        var cfg = document.getElementById('fr' + slot + '_' + cfgDev);
        if (cfg) cfg.hidden = (dev !== cfgDev);
      });
      refreshPreview(slot);
    });
    var cards2 = document.querySelectorAll('.fr-device[data-slot="2"]');
    Array.prototype.forEach.call(cards2, function(card){
      if (card.getAttribute('data-device') === 'neware_bts_214') return;
      var same = !!dev1 && card.getAttribute('data-device') === dev1;
      card.disabled = same;
      card.classList.toggle('is-blocked', same);
      var reason = card.querySelector('.fr-device-same');
      if (reason) reason.hidden = !same;
    });
    if (slot2El) slot2El.hidden = !state.slot2Open;
    if (addBtn) {
      addBtn.hidden = state.slot2Open;
      addBtn.disabled = !dev1;
    }
    var parts = [];
    if (dev1) parts.push(DEVICE_LABELS[dev1] || dev1);
    if (dev2) parts.push(DEVICE_LABELS[dev2] || dev2);
    var typeText = '';
    if (dev1 && dev2) typeText = '将生成：融合报告';
    else if (dev1) typeText = '将生成：单设备分析报告（' + (dev1 === 'donghua_dh7006b' ? '东华' : '新威') + '）';
    if (statusEl) {
      statusEl.textContent = parts.length
        ? ('已选组合：' + parts.join(' × ') + (typeText ? ' · ' + typeText : ''))
        : '请选择设备与报告数据集';
    }
    var pick1 = document.getElementById('frSlot1Pick');
    if (pick1) {
      if (!dev1) pick1.textContent = '请选择一台设备';
      else if (slotComplete(1)) pick1.textContent = '已就绪';
      else pick1.textContent = '请完善槽 1 的报告数据集';
    }
    var pick2 = document.getElementById('frSlot2Pick');
    if (pick2) {
      if (!dev2) pick2.textContent = state.slot2Open ? '请选择与槽 1 不同的设备' : '';
      else if (slotComplete(2)) pick2.textContent = '已就绪';
      else pick2.textContent = '请完善槽 2 的报告数据集';
    }
    if (startBtn) startBtn.disabled = !(dev1 && slotComplete(1) && (!dev2 || slotComplete(2)));
    syncParams();
  }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function renderDraftEditor(slot, draft) {
    var box = document.getElementById('fr' + slot + '_dhDraft');
    if (!box) return;
    box.innerHTML = '';
    box.hidden = false;
    state.drafts[slot] = draft;
    box.appendChild(el('div', 'fr-draft-head', '草稿预览（仅列出 ready 实验，可调整后保存为 confirmed）'));
    var roles = draft.roles || {};
    var exps = boot.dhExperiments || {};
    DH_ROLES.forEach(function(role){
      var roleBox = el('div', 'fr-draft-role');
      roleBox.appendChild(el('div', 'fr-draft-role-h', ROLE_CN[role] + ' · 实验组 / 对照组'));
      var cols = el('div', 'fr-map-cols');
      DH_GROUPS.forEach(function(group){
        var col = el('div', 'fr-map-col');
        var groupLabel = (draft.groups && draft.groups[group] && draft.groups[group].label) || GROUP_CN[group];
        col.appendChild(el('div', 'fr-map-col-h', groupLabel + '（' + GROUP_CN[group] + '）'));
        var list = el('div', 'fr-chk-list');
        var roleObj = roles[role] || {};
        var selected = Array.isArray(roleObj[group]) ? roleObj[group] : [];
        var expected = ROLE_CN[role];
        var count = 0;
        Object.keys(exps).forEach(function(eid){
          var exp = exps[eid] || {};
          var types = Array.isArray(exp.types) ? exp.types : [];
          if (types.indexOf(expected) < 0 || exp.status !== 'ready') return;
          count += 1;
          var wrap = el('label', 'fr-chk');
          var input = document.createElement('input');
          input.type = 'checkbox';
          input.setAttribute('data-role', role);
          input.setAttribute('data-group', group);
          input.value = eid;
          input.checked = selected.indexOf(eid) >= 0;
          input.addEventListener('change', function(){
            if (input.checked) {
              var others = box.querySelectorAll('input[data-role="' + role + '"]');
              Array.prototype.forEach.call(others, function(other){
                if (other !== input && other.value === eid) other.checked = false;
              });
            }
          });
          wrap.appendChild(input);
          wrap.appendChild(document.createTextNode(' ' + (exp.label || eid) + ' · ' + (exp.points || 0) + ' 点'));
          list.appendChild(wrap);
        });
        if (!count) list.appendChild(el('div', 'muted', '当前没有可选的 ready 实验'));
        col.appendChild(list);
        cols.appendChild(col);
      });
      roleBox.appendChild(cols);
      box.appendChild(roleBox);
    });
    var missing = Array.isArray(draft.missing) ? draft.missing : [];
    var warnings = Array.isArray(draft.warnings) ? draft.warnings : [];
    if (missing.length || warnings.length) {
      var info = el('div', 'fr-warn');
      if (missing.length) {
        info.appendChild(el('b', '', '缺失项（未入组）'));
        var ul = el('ul');
        missing.forEach(function(m){
          var text = (m.role || '') + '/' + (m.group || '') + '：'
            + (m.experiment || m.experiment_id || '') + '（' + (m.reason || '') + '）';
          ul.appendChild(el('li', '', text));
        });
        info.appendChild(ul);
      }
      if (warnings.length) {
        info.appendChild(el('b', '', '提示'));
        var ul2 = el('ul');
        warnings.forEach(function(w){ ul2.appendChild(el('li', '', w)); });
        info.appendChild(ul2);
      }
      box.appendChild(info);
    }
    var saveRow = el('div', 'fr-row');
    var saveBtn = el('button', 'btn primary', '保存为 confirmed 组');
    saveBtn.type = 'button';
    saveBtn.id = 'fr' + slot + '_dhSaveBtn';
    saveBtn.addEventListener('click', function(){ saveDraft(slot); });
    saveRow.appendChild(saveBtn);
    box.appendChild(saveRow);
  }
  function loadDraft(slot) {
    slotMsg(slot, '正在生成草稿…', false);
    postJson('/report-sets/draft', {device_id: 'donghua_dh7006b'}).then(function(d){
      if (!d || !d.ok) { slotMsg(slot, (d && d.msg) || '生成草稿失败', true); return; }
      slotMsg(slot, '草稿已生成（未落盘）；请调整成员后点「保存为 confirmed 组」。', false);
      renderDraftEditor(slot, d.draft || {});
    }).catch(function(err){
      slotMsg(slot, '生成草稿失败：' + err, true);
    });
  }
  function saveDraft(slot) {
    var draft = state.drafts[slot];
    var box = document.getElementById('fr' + slot + '_dhDraft');
    if (!draft || !box) return;
    var rolesOut = {};
    DH_ROLES.forEach(function(role){ rolesOut[role] = {experimental: [], control: []}; });
    Array.prototype.forEach.call(box.querySelectorAll('input[type="checkbox"]'), function(input){
      if (!input.checked) return;
      var role = input.getAttribute('data-role');
      var group = input.getAttribute('data-group');
      if (rolesOut[role] && rolesOut[role][group]) rolesOut[role][group].push(input.value);
    });
    var payload = {
      schema_version: draft.schema_version || 'report-set/1.0',
      id: draft.id || 'dh_pbsf_compare',
      device_id: 'donghua_dh7006b',
      name: draft.name || 'PBSF vs STD 电化学表征集',
      status: 'confirmed',
      groups: draft.groups || {experimental: {label: '1 wt% PBSF'}, control: {label: 'STD'}},
      roles: rolesOut,
      params: draft.params || {},
      source_config: draft.source_config
    };
    slotMsg(slot, '正在保存东华报告组…', false);
    postJson('/report-sets/save', payload).then(function(d){
      if (!d || !d.ok) { slotMsg(slot, (d && d.msg) || '保存失败', true); return; }
      var sid = d.set_id || payload.id;
      if (!boot.dhSets) boot.dhSets = {};
      boot.dhSets[sid] = payload;
      var sel = document.getElementById('fr' + slot + '_dhSet');
      if (sel) {
        var exists = false;
        Array.prototype.forEach.call(sel.options, function(opt){ if (opt.value === sid) exists = true; });
        if (!exists) {
          var opt = document.createElement('option');
          opt.value = sid;
          opt.textContent = sid + ' · ' + payload.name + ' · 已确认';
          sel.appendChild(opt);
        }
        sel.value = sid;
      }
      box.hidden = true;
      box.innerHTML = '';
      state.drafts[slot] = null;
      slotMsg(slot, '已保存为 confirmed 报告组：' + sid, false);
      refreshUI();
    }).catch(function(err){
      slotMsg(slot, '保存失败：' + err, true);
    });
  }
  function saveNeware(slot) {
    if (state.slots[slot].device !== 'neware_bts_188') return;
    var roles = {};
    for (var i = 0; i < ROLE_KEYS.length; i++) {
      var role = ROLE_KEYS[i];
      var elr = document.getElementById('fr' + slot + '_role_' + role);
      var did = elr ? elr.value : '';
      if (!did) { newareMsg(slot, '请为四个角色都选择数据集后再保存。', true); return; }
      roles[role] = {dataset_id: did};
    }
    var groupLabels = boot.roleLabels || {};
    var newId = 'neware_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    var payload = {
      schema_version: 'report-set/1.0',
      id: newId,
      device_id: 'neware_bts_188',
      name: '新威四角色组（自选）',
      status: 'confirmed',
      groups: {},
      roles: roles,
      params: {}
    };
    ROLE_KEYS.forEach(function(role){
      payload.groups[role] = {label: groupLabels[role] || role};
    });
    newareMsg(slot, '正在保存新威组…', false);
    postJson('/report-sets/save', payload).then(function(d){
      if (!d || !d.ok) { newareMsg(slot, (d && d.msg) || '保存失败', true); return; }
      var sid = d.set_id || newId;
      if (!boot.newareSets) boot.newareSets = {};
      boot.newareSets[sid] = {roles: roles, status: 'confirmed', name: payload.name,
        groups: payload.groups, params: payload.params};
      var sel = document.getElementById('fr' + slot + '_newareSet');
      if (sel) {
        var exists = false;
        Array.prototype.forEach.call(sel.options, function(opt){ if (opt.value === sid) exists = true; });
        if (!exists) {
          var opt = document.createElement('option');
          opt.value = sid;
          opt.textContent = sid + ' · ' + payload.name + ' · 已确认';
          sel.appendChild(opt);
        }
        sel.value = sid;
      }
      newareMsg(slot, '已保存为新威组：' + sid, false);
      refreshUI();
    }).catch(function(err){
      newareMsg(slot, '保存失败：' + err, true);
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll('.fr-device[data-device]'), function(card){
    card.addEventListener('click', function(){
      if (card.disabled) return;
      var slot = parseInt(card.getAttribute('data-slot'), 10) || 1;
      var dev = card.getAttribute('data-device');
      if (dev === 'neware_bts_214') return;
      if (slot === 2 && state.slots[1].device === dev) {
        showMsg('槽 2 不能与槽 1 选择同一台设备（' + (DEVICE_LABELS[dev] || dev) + '），请更换设备。', true);
        return;
      }
      state.slots[slot].device = dev;
      showMsg('', false);
      refreshUI();
    });
  });
  if (addBtn) addBtn.addEventListener('click', function(){
    if (!state.slots[1].device) return;
    state.slot2Open = true;
    state.slots[2].device = '';
    refreshUI();
  });
  var rmBtn = document.getElementById('frRemoveSlot2');
  if (rmBtn) rmBtn.addEventListener('click', function(){
    state.slot2Open = false;
    state.slots[2].device = '';
    refreshUI();
  });
  [1, 2].forEach(function(slot){
    var dhSet = document.getElementById('fr' + slot + '_dhSet');
    if (dhSet) dhSet.addEventListener('change', refreshUI);
    var draftBtn = document.getElementById('fr' + slot + '_dhDraftBtn');
    if (draftBtn) draftBtn.addEventListener('click', function(){
      if (state.slots[slot].device !== 'donghua_dh7006b') {
        showMsg('请先在槽 ' + slot + ' 选择东华 DH7006B。', true);
        return;
      }
      loadDraft(slot);
    });
    var nset = document.getElementById('fr' + slot + '_newareSet');
    if (nset) nset.addEventListener('change', function(){
      var sid = nset.value;
      var meta = sid && boot.newareSets ? boot.newareSets[sid] : null;
      if (meta && meta.roles) {
        ROLE_KEYS.forEach(function(role){
          var elr = document.getElementById('fr' + slot + '_role_' + role);
          var valueObj = meta.roles[role];
          var did = '';
          if (typeof valueObj === 'string') did = valueObj;
          else if (valueObj && typeof valueObj === 'object') did = valueObj.dataset_id || '';
          if (elr) elr.value = did || '';
        });
      }
      refreshUI();
    });
    var saveBtn = document.getElementById('fr' + slot + '_newareSave');
    if (saveBtn) saveBtn.addEventListener('click', function(){ saveNeware(slot); });
    ROLE_KEYS.forEach(function(role){
      var elr = document.getElementById('fr' + slot + '_role_' + role);
      if (elr) elr.addEventListener('change', function(){
        if (nset && nset.value) nset.value = '';
        refreshUI();
      });
    });
  });
  FIELDS.forEach(function(field){
    var elp = document.getElementById('frp_' + field);
    if (!elp) return;
    elp.addEventListener('input', function(){
      state.touched[field] = true;
      updateSourceLabel(field);
    });
    elp.addEventListener('change', function(){
      state.touched[field] = true;
      updateSourceLabel(field);
    });
  });
  function collectParams() {
    var out = {};
    for (var i = 0; i < FIELDS.length; i++) {
      var field = FIELDS[i];
      var elp = document.getElementById('frp_' + field);
      if (!elp) continue;
      var type = FIELD_TYPES[field] || 'text';
      var raw = elp.value;
      if (type === 'number') {
        if (String(raw).trim() === '') { out[field] = 0; continue; }
        var num = Number(raw);
        if (isNaN(num)) throw new Error((FIELD_LABELS[field] || field) + ' 不是有效数字');
        out[field] = num;
      } else if (type === 'int') {
        var iv = parseInt(raw, 10);
        if (isNaN(iv)) throw new Error((FIELD_LABELS[field] || field) + ' 必须是整数');
        out[field] = iv;
      } else if (type === 'json') {
        try { out[field] = JSON.parse(raw); }
        catch (err) { throw new Error((FIELD_LABELS[field] || field) + ' 必须是合法 JSON'); }
      } else {
        out[field] = raw;
      }
    }
    return out;
  }
  function slotPayload(slot) {
    var dev = state.slots[slot].device;
    if (!dev) return null;
    if (dev === 'donghua_dh7006b') {
      var sel = document.getElementById('fr' + slot + '_dhSet');
      return {device_id: dev, set_id: (sel && sel.value) || ''};
    }
    var nsel = document.getElementById('fr' + slot + '_newareSet');
    if (nsel && nsel.value) return {device_id: dev, set_id: nsel.value};
    var roles = {};
    ROLE_KEYS.forEach(function(role){
      var elr = document.getElementById('fr' + slot + '_role_' + role);
      roles[role] = elr ? elr.value : '';
    });
    return {device_id: dev, roles: roles};
  }
  function doStart(confirmUnfinished) {
    var params;
    try { params = collectParams(); }
    catch (err) { showMsg(String(err.message || err), true); return; }
    var payload = {
      device_1: slotPayload(1),
      device_2: state.slots[2].device ? slotPayload(2) : null,
      params: params,
      confirm_unfinished: !!confirmUnfinished
    };
    showMsg('正在提交…', false);
    if (startBtn) startBtn.setAttribute('aria-busy', 'true');
    postJson('/report/fusion/start', payload).then(function(d){
      if (startBtn) startBtn.setAttribute('aria-busy', 'false');
      if (!d || !d.ok) {
        if (d && d.need_confirm && !confirmUnfinished) {
          var okay = window.confirm((d.msg || '所选数据包含未完成/未稳定项。') + '\n\n确认后将继续生成报告吗？');
          if (okay) { doStart(true); return; }
          showMsg('已取消：所选数据含未完成/未稳定项，未生成报告。', false);
          return;
        }
        showMsg((d && d.msg) || '没能在生成报告', true);
        return;
      }
      window.location.href = '/neware/reports/fusion/job?id=' + encodeURIComponent(d.job_id || '');
    }).catch(function(err){
      if (startBtn) startBtn.setAttribute('aria-busy', 'false');
      showMsg('请求失败：' + err, true);
    });
  }
  if (startBtn) startBtn.addEventListener('click', function(){
    if (!state.slots[1].device) { showMsg('请先选择第一台设备。', true); return; }
    if (state.slots[2].device && state.slots[2].device === state.slots[1].device) {
      showMsg('槽 2 不能与槽 1 选择同一台设备。', true);
      return;
    }
    showMsg('', false);
    doStart(false);
  });
  refreshUI();
})();
"""


def render_builder(root: Path, share_dir=None, query=None) -> bytes:
    root = Path(root)
    query = query if isinstance(query, dict) else {}
    try:
        import report_datasets
        role_labels = dict(report_datasets.ROLE_LABELS)
        option_label = report_datasets.option_label
    except Exception:  # noqa: BLE001
        role_labels = {"a": "长循环 · 实验样", "b": "长循环 · 对比样",
                       "c": "倍率 · 实验样", "d": "倍率 · 对比样"}
        option_label = lambda item: str(item.get("dataset_id") or "")  # noqa: E731

    neware_items = _safe_catalog(root, NEWARE_ID)
    neware_sets = _safe_list_sets(root, NEWARE_ID)
    dh_sets = _safe_list_sets(root, DONGHUA_ID)
    dh_exps = _safe_list_experiments(root)
    exp_map = {}
    for exp in dh_exps:
        eid = str(exp.get("experiment_id") or "")
        if not eid:
            continue
        exp_map[eid] = {
            "experiment_id": eid,
            "label": exp.get("label"),
            "types": exp.get("types") if isinstance(exp.get("types"), list) else [],
            "status": exp.get("status"),
            "points": exp.get("points"),
            "source_path": exp.get("source_path"),
        }
    dh_ready = sum(1 for e in exp_map.values() if e.get("status") == "ready")
    counts = {
        "neware": len(neware_items),
        "donghua_ready": dh_ready,
        "donghua_total": len(exp_map),
    }

    instrument = str(query.get("instrument") or "").strip()
    preselect = ""
    if instrument in (DONGHUA_ID, "donghua"):
        preselect = DONGHUA_ID
    elif instrument == NEWARE_ID:
        preselect = NEWARE_ID
    unknown_notice = ""
    if instrument and instrument not in (DONGHUA_ID, "donghua", NEWARE_ID, DEVICE_214):
        unknown_notice = (
            "<div class='fr-warn'>未识别的设备参数「%s」已忽略，请在下方重新选择设备。</div>"
            % c.esc(instrument)
        )

    initial_dh_set_id = ""
    for payload in dh_sets:
        if payload.get("status") == "confirmed":
            initial_dh_set_id = str(payload.get("id") or "")
            break
    initial_payloads = []
    if preselect == DONGHUA_ID and initial_dh_set_id:
        for payload in dh_sets:
            if str(payload.get("id") or "") == initial_dh_set_id:
                initial_payloads.append(payload)
                break
    initial_params = fusion_report.resolve_params(initial_payloads, None)

    dh_boot = {}
    dh_prefill = {}
    for payload in dh_sets:
        sid = str(payload.get("id") or "")
        if not sid:
            continue
        dh_boot[sid] = payload
        dh_prefill[sid] = fusion_report.set_param_overlay(payload)
    neware_boot = {}
    neware_prefill = {}
    for payload in neware_sets:
        sid = str(payload.get("id") or "")
        if not sid:
            continue
        neware_boot[sid] = {
            "roles": payload.get("roles"),
            "status": payload.get("status"),
            "name": payload.get("name"),
            "groups": payload.get("groups"),
            "params": payload.get("params"),
        }
        neware_prefill[sid] = fusion_report.set_param_overlay(payload)
    neware_items_boot = {}
    for item in neware_items:
        did = str(item.get("dataset_id") or "")
        if not did:
            continue
        neware_items_boot[did] = {
            "label": option_label(item),
            "unfinished": bool(item.get("unfinished")),
            "cycles": item.get("cycles"),
        }

    boot = {
        "preselect": preselect,
        "dhSetInitial": initial_dh_set_id,
        "newareItems": neware_items_boot,
        "dhExperiments": exp_map,
        "dhSets": dh_boot,
        "newareSets": neware_boot,
        "prefill": {
            DONGHUA_ID: dh_prefill,
            NEWARE_ID: neware_prefill,
        },
        "defaults": fusion_report.PARAM_DEFAULTS,
        "defaultsKeys": list(fusion_report.PARAM_DEFAULTS_KEYS),
        "fieldLabels": fusion_report.PARAM_FIELD_LABELS,
        "paramTypes": fusion_report.PARAM_TYPES,
        "roleLabels": role_labels,
    }

    slot1 = (
        "<section class='fr-slot' id='frSlot1' data-slot='1'>"
        "<div class='fr-slot-head'><h2>槽 1（必选）</h2>"
        "<span class='fr-hint' id='frSlot1Pick'>请选择一台设备</span></div>"
        + _device_cards(1, counts, preselect)
        + _neware_cfg(1, neware_items, neware_sets)
        + _dh_cfg(1, dh_sets, exp_map, initial_dh_set_id)
        + "</section>"
    )
    slot2 = (
        "<section class='fr-slot' id='frSlot2' data-slot='2' hidden>"
        "<div class='fr-slot-head'><h2>槽 2（可选）</h2>"
        "<button type='button' class='btn ghost' id='frRemoveSlot2'>移除第二台设备</button>"
        "<span class='fr-hint' id='frSlot2Pick'></span></div>"
        + _device_cards(2, counts, "")
        + _neware_cfg(2, neware_items, neware_sets)
        + _dh_cfg(2, dh_sets, exp_map, "")
        + "</section>"
    )
    add_row = (
        "<div class='fr-row'><button type='button' class='btn ghost' id='frAddSlot2' disabled>"
        "＋ 添加第二台设备</button>"
        "<span class='fr-hint'>两台只能选不同设备（新威 BTS 8 通道 × 东华 DH7006B）</span></div>"
    )
    head = c.page_head(
        "生成报告",
        "选择 1–2 台设备与各自的报告数据集组；一台生成单设备分析报告，两台（东华 × 新威）生成融合报告",
        c.btn("融合报告库", "/neware/reports/fusion", "ghost"))
    bar = (
        "<div class='fr-bar'>"
        "<div class='fr-bar-info'>"
        "<span id='frStatus'>请选择设备与报告数据集</span>"
        "<span class='fr-msg' id='frMsg' role='alert'></span>"
        "</div>"
        "<button type='button' class='btn primary' id='frStart' disabled>生成报告</button>"
        "</div>"
    )
    boot_script = (
        "<script type='application/json' id='frBoot'>" + _script_json(boot) + "</script>"
    )
    body = (
        f"{head}{unknown_notice}{slot1}{add_row}{slot2}"
        f"{_params_form(initial_params)}{bar}{boot_script}"
        f"<script>{BUILDER_JS}</script>"
    )
    return layout.page(root, "生成报告", body, "/neware/reports/new", extra_css=FUSION_CSS)


# ---------------------------------------------------------------------------
# 进度页
# ---------------------------------------------------------------------------

JOB_JS = r"""
(function(){
  var boot = {};
  try { boot = JSON.parse(document.getElementById('frJobBoot').textContent) || {}; } catch (err) { boot = {}; }
  var jobId = boot.jobId || '';
  var since = boot.since || 0;
  var stateName = boot.state || 'running';
  var stage = boot.stage || 'validate';
  var stages = boot.stages || [];
  var done = !!boot.done;
  var logEl = document.getElementById('frJobLog');
  var stateEl = document.getElementById('frJobState');
  var stageEl = document.getElementById('frJobStage');
  var errEl = document.getElementById('frJobError');
  var errText = document.getElementById('frJobErrorText');
  var cancelBtn = document.getElementById('frCancel');
  var openBox = document.getElementById('frDoneActions');
  var msgEl = document.getElementById('frJobMsg');
  var timer = null;
  var STATE_LABELS = {running: '进行中', done: '已完成', failed: '失败', cancelled: '已取消'};
  function postJson(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {})
    }).then(function(resp){
      return resp.text().then(function(text){
        var data = null;
        try { data = text ? JSON.parse(text) : null; } catch (err) { data = null; }
        if (!resp.ok) {
          if (data && (data.msg || data.error)) return data;
          throw new Error('HTTP ' + resp.status);
        }
        if (!data) throw new Error('服务返回空响应');
        return data;
      });
    });
  }
  function setState(name, errMsg) {
    stateName = name || stateName;
    if (stateEl) {
      stateEl.textContent = STATE_LABELS[stateName] || stateName;
      stateEl.className = 'pill ' + (stateName === 'done' ? 'run' : (stateName === 'failed' ? 'bad' : (stateName === 'running' ? 'warn' : '')));
    }
    if (errEl && errText) {
      if (errMsg) { errText.textContent = String(errMsg); errEl.hidden = false; }
      else if (stateName !== 'done') { errEl.hidden = true; errText.textContent = ''; }
    }
    if (cancelBtn) cancelBtn.hidden = (stateName !== 'running');
    if (openBox) openBox.hidden = (stateName !== 'done');
  }
  function setStage(name) {
    stage = name || stage;
    if (stageEl) stageEl.textContent = stage;
    var current = -1;
    for (var i = 0; i < stages.length; i++) {
      if (stages[i] === stage) { current = i; break; }
    }
    if (stateName === 'done') current = stages.length;
    var items = document.querySelectorAll('.fr-step');
    Array.prototype.forEach.call(items, function(item, idx){
      var cls = 'fr-step';
      if (idx < current) cls += ' done';
      else if (idx === current) cls += ' active';
      if (stateName === 'failed' && idx === current) cls += ' failed';
      if (stateName === 'cancelled' && idx === current) cls += ' failed';
      item.className = cls;
    });
  }
  function appendLines(lines) {
    if (!logEl || !Array.isArray(lines) || !lines.length) return;
    var prefix = (logEl.textContent && !logEl.textContent.endsWith('\n')) ? '\n' : '';
    logEl.textContent = logEl.textContent + prefix + lines.join('\n');
    logEl.scrollTop = logEl.scrollHeight;
  }
  function stop() { if (timer) { clearTimeout(timer); timer = null; } }
  function pollFail(msg) {
    if (msgEl) { msgEl.textContent = '状态查询失败：' + msg; msgEl.hidden = false; }
    timer = setTimeout(poll, 3000);
  }
  function poll() {
    fetch('/report/fusion/status?id=' + encodeURIComponent(jobId) + '&since=' + encodeURIComponent(String(since)))
      .then(function(r){
        return r.json().then(function(j){ return {ok: r.ok, data: j}; });
      })
      .then(function(res){
        var d = res.data || {};
        if (!d.ok) { pollFail(d.msg || ('HTTP ' + res.status)); return; }
        if (typeof d.next === 'number') since = d.next;
        appendLines(d.lines || []);
        setStage(d.stage || stage);
        setState(d.state || stateName, d.error || '');
        if (d.done) { setStage(d.stage || stage); stop(); return; }
        timer = setTimeout(poll, 1200);
      })
      .catch(function(err){ pollFail(String(err)); });
  }
  if (cancelBtn) cancelBtn.addEventListener('click', function(){
    if (!window.confirm('确定要取消这个报告任务吗？取消后已生成的中间产物会保留。')) return;
    postJson('/report/fusion/cancel', {id: jobId}).then(function(d){
      if (!d || !d.ok) {
        if (msgEl) { msgEl.textContent = (d && d.msg) || '取消失败'; msgEl.hidden = false; }
        return;
      }
      if (msgEl) { msgEl.textContent = d.msg || '已取消'; msgEl.hidden = false; }
      stop();
      poll();
    }).catch(function(err){
      if (msgEl) { msgEl.textContent = '取消失败：' + err; msgEl.hidden = false; }
    });
  });
  setStage(stage);
  setState(stateName, boot.error || '');
  if (!done) timer = setTimeout(poll, 300);
})();
"""


def _render_stages(active_stage: str, state_name: str) -> str:
    current = -1
    for idx, (stage, _label) in enumerate(STAGE_ITEMS):
        if stage == active_stage:
            current = idx
            break
    if state_name == "done":
        current = len(STAGE_ITEMS)
    items = []
    for idx, (stage, label) in enumerate(STAGE_ITEMS):
        cls = "fr-step"
        if idx < current:
            cls += " done"
        elif idx == current:
            cls += " active"
        if state_name == "failed" and idx == current:
            cls += " failed"
        if state_name == "cancelled" and idx == current:
            cls += " failed"
        items.append(
            f"<li class='{cls}' data-stage='{c.esc(stage)}'>{c.esc(label)}</li>")
    return "<ol class='fr-stages' id='frStages'>" + "".join(items) + "</ol>"


def render_job(root: Path, job_id: str) -> bytes:
    root = Path(root)
    job_id = str(job_id or "").strip()
    job = fusion_report.get_job(root, job_id)
    if job is None:
        body = (
            c.page_head("生成报告 · 进度", "找不到这个报告任务",
                        c.btn("返回报告库", "/neware/reports/fusion", "ghost")
                        + c.btn("生成报告", "/neware/reports/new", "primary"))
            + c.empty("任务不存在", "任务可能已被删除，或链接有误。",
                      c.btn("返回报告库", "/neware/reports/fusion"), "report")
        )
        return layout.page(root, "生成报告 · 进度", body, "/neware/reports/fusion",
                           extra_css=FUSION_CSS)
    status_doc = fusion_report.status(root, job_id, 0)
    status_doc = status_doc if isinstance(status_doc, dict) and status_doc.get("ok") else {}
    state_name = str(job.get("state") or "running")
    stage = str(job.get("stage") or "validate")
    lines = status_doc.get("lines") if isinstance(status_doc.get("lines"), list) else []
    since = int(status_doc.get("next") or 0)
    done = state_name in ("done", "failed", "cancelled")
    error = job.get("error") or ""
    if state_name == "done" and not job.get("has_report") and not error:
        error = "任务已完成，但报告文件不存在或已被删除。"
    state_text = JOB_STATE_TEXT.get(state_name, state_name)
    state_tone = JOB_STATE_TONE.get(state_name, "")
    dev_lines = []
    for dev in job.get("devices") or []:
        dev_lines.append(
            "<span><b>%s</b> <span class='mono mono-xs'>%s</span></span>"
            % (c.esc(dev.get("label") or dev.get("device_id")),
               c.esc(dev.get("report_set_id") or "—")))
    combos = "".join(dev_lines) or "<span class='muted'>—</span>"
    enc_id = quote(job_id, safe="")
    open_href = "/report/fusion/report?id=" + enc_id
    dl_href = open_href + "&dl=1"
    open_hidden = "" if state_name == "done" else " hidden"
    cancel_hidden = " hidden" if done else ""
    error_hidden = "" if error else " hidden"
    buttons = c.btn("返回报告库", "/neware/reports/fusion", "ghost")
    if state_name == "failed":
        buttons += c.btn("返回构建器", "/neware/reports/new", "primary")
    else:
        buttons += c.btn("返回构建器", "/neware/reports/new", "ghost")
    initial_log = "\n".join(str(line) for line in lines)
    boot = {
        "jobId": job_id,
        "since": since,
        "state": state_name,
        "stage": stage,
        "stages": list(fusion_report.STAGES),
        "done": done,
        "error": error,
        "hasReport": bool(job.get("has_report")),
    }
    type_label = job.get("report_type_label") or job.get("report_type") or "—"
    body = (
        c.page_head("生成报告 · 进度", "%s · %s" % (job.get("name"), job_id), buttons)
        + "<section class='fr-slot'>"
        + "<div class='fr-kv'>"
        + f"<span>任务 <b class='mono'>{c.esc(job_id)}</b></span>"
        + f"<span>设备 / 报告组：{combos}</span>"
        + f"<span>类型：{c.esc(type_label)}</span>"
        + f"<span>状态：<span class='pill {c.esc(state_tone)}' id='frJobState'>{c.esc(state_text)}</span></span>"
        + f"<span>当前阶段：<b class='mono' id='frJobStage'>{c.esc(stage)}</b></span>"
        + "</div>"
        + _render_stages(stage, state_name)
        + "<div class='fr-error' id='frJobError' role='alert'" + error_hidden + ">"
        + f"<b>失败原因：</b><span id='frJobErrorText'>{c.esc(error)}</span>"
        + ((" <a class='btn ghost' href='/neware/reports/new'>返回构建器</a>")
           if state_name == "failed" else "")
        + "</div>"
        + "<div class='fr-row' id='frDoneActions'" + open_hidden + ">"
        + f"<a class='btn primary' id='frOpenReport' href='{c.esc(open_href)}' "
          "target='_blank' rel='noopener'>打开报告</a>"
        + f"<a class='btn ghost' id='frDlReport' href='{c.esc(dl_href)}'>下载报告</a>"
        + "</div>"
        + f"<div class='fr-row'><button type='button' class='btn danger' id='frCancel'"
          + cancel_hidden + ">取消任务</button>"
          "<span class='fr-msg' id='frJobMsg' role='status'></span></div>"
        + "<div class='fr-row'><span class='muted'>阶段日志（build.log 增量）</span></div>"
        + f"<pre class='fr-log' id='frJobLog'>{c.esc(initial_log)}</pre>"
        + "</section>"
        + "<script type='application/json' id='frJobBoot'>" + _script_json(boot) + "</script>"
        + "<script>" + JOB_JS + "</script>"
    )
    return layout.page(root, "生成报告 · 进度", body, "/neware/reports/fusion",
                       extra_css=FUSION_CSS)


# ---------------------------------------------------------------------------
# 融合报告库
# ---------------------------------------------------------------------------

def render_library(root: Path, share_dir=None) -> bytes:
    root = Path(root)
    try:
        jobs = fusion_report.list_jobs(root)
    except Exception:  # noqa: BLE001
        jobs = []
    head = c.page_head(
        "报告 · 融合",
        "融合 / 单设备分析报告任务（本地数据目录，可打开或下载 HTML）",
        c.btn("生成报告", "/neware/reports/new", "primary"))
    if not jobs:
        body = head + c.empty(
            "还没有报告任务",
            "去「生成报告」选择设备与报告数据集后，这里会出现。",
            c.btn("生成报告", "/neware/reports/new", "primary"),
            "report")
        return layout.page(root, "报告 · 融合", body, "/neware/reports/fusion")
    rows = []
    for job in jobs:
        job_id = str(job.get("job_id") or "")
        enc = quote(job_id, safe="")
        job_href = "/neware/reports/fusion/job?id=" + enc
        state_name = str(job.get("state") or "unknown")
        state_text = JOB_STATE_TEXT.get(state_name, state_name)
        state_tone = JOB_STATE_TONE.get(state_name, "")
        dev_html = []
        for dev in job.get("devices") or []:
            dev_html.append(
                f"<div><b>{c.esc(dev.get('label') or dev.get('device_id'))}</b> "
                f"<span class='mono mono-xs'>{c.esc(dev.get('report_set_id') or '—')}</span></div>")
        ops = []
        if state_name == "done" and job.get("has_report"):
            open_href = "/report/fusion/report?id=" + enc
            ops.append(f"<a class='btn ghost' href='{c.esc(open_href)}' "
                       "target='_blank' rel='noopener'>打开</a>")
            ops.append(f"<a class='btn ghost' href='{c.esc(open_href + '&dl=1')}'>下载</a>")
        ops.append(f"<a class='btn ghost' href='{c.esc(job_href)}'>查看进度</a>")
        rows.append(
            f"<tr><td><a href='{c.esc(job_href)}'><b>{c.esc(job.get('name') or job_id)}</b></a><br>"
            f"<span class='muted mono mono-xs'>{c.esc(job_id)}</span></td>"
            f"<td>{''.join(dev_html) or '—'}<br>"
            f"<span class='muted'>{c.esc(job.get('report_type_label') or job.get('report_type') or '—')}</span></td>"
            f"<td class='mono'>{c.esc(layout.human_ts(job.get('created_at')))}</td>"
            f"<td>{c.pill(state_text, state_tone)}</td>"
            f"<td class='report-ops'>{''.join(ops)}</td></tr>")
    table = c.table(["报告", "设备 / 报告组", "生成时间", "状态", "操作"], "".join(rows))
    body = (
        head
        + f"<div class='section-head'><h2>全部任务</h2><span class='count'>{len(jobs)} 个</span></div>"
        + table
    )
    return layout.page(root, "报告 · 融合", body, "/neware/reports/fusion")
