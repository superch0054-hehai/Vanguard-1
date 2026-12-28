#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""参数归一与 inputs 校验、设备/角色/成员解析。

从 ``app/fusion_report_build.py`` 拆出的纯搬移模块；接口与行为不变。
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

from fusion_build_spec import (
    BuildError, DONGHUA, NEWARE, PARAM_DEFAULTS, PARAM_ORDER, PARAM_SOURCE_LABELS,
    REPORT_TYPES
)
from fusion_build_common import _dg

def _normalize_params(raw) -> tuple[dict, list]:
    """返回 ({field: {value, source, source_label}}, warnings)。"""
    warnings = []
    out = {}
    raw = raw if isinstance(raw, dict) else {}
    for field in PARAM_ORDER:
        default_val = copy.deepcopy(PARAM_DEFAULTS[field])
        item = raw.get(field)
        val = None
        source = None
        if isinstance(item, dict) and "value" in item:
            val = item.get("value")
            source = item.get("source")
        elif item is not None and not isinstance(item, dict):
            val = item
            source = "user"
        if val is None:
            val = default_val
            source = "default" if field not in raw else source
            if field not in raw:
                warnings.append("params 缺少字段 %s，按默认值回退" % field)
        if source not in PARAM_SOURCE_LABELS:
            warnings.append("params.%s 来源标记非法，按默认假设计" % field)
            source = "default"
        out[field] = {
            "value": copy.deepcopy(val),
            "source": source,
            "source_label": PARAM_SOURCE_LABELS[source],
        }
    return out, warnings


def _a4_params(pctx: dict) -> dict:
    vals = {k: copy.deepcopy(v["value"]) for k, v in pctx.items()}
    out = dict(vals)
    cv = vals.get("cv_scan")
    if isinstance(cv, dict):
        if isinstance(cv.get("rates_mv_s"), list):
            out["cv_rates_mv_s"] = cv["rates_mv_s"]
        if isinstance(cv.get("window_v"), list):
            out["cv_window_v"] = cv["window_v"]
    if isinstance(vals.get("voltage_window_v"), list):
        out.setdefault("cv_window_v", vals["voltage_window_v"])
    eis = vals.get("eis_params")
    if isinstance(eis, dict):
        if "freq_hz" in eis:
            out["eis_freq_hz"] = eis["freq_hz"]
        if "amplitude_mv" in eis:
            out["eis_amplitude_mv"] = eis["amplitude_mv"]
    lsv = vals.get("lsv_params")
    if isinstance(lsv, dict) and "rate_mv_s" in lsv:
        out["lsv_rate_mv_s"] = lsv["rate_mv_s"]
    return out


def _load_inputs(job_dir: Path) -> dict:
    path = Path(job_dir) / "inputs.json"
    if not path.is_file():
        raise BuildError("inputs.json 不存在，无法开始构建")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError("inputs.json 读取失败或 JSON 损坏：%s" % type(exc).__name__)
    if not isinstance(doc, dict):
        raise BuildError("inputs.json 顶层必须是 JSON 对象")
    return doc


def _validate_inputs(inputs: dict) -> None:
    report_type = inputs.get("report_type")
    if report_type not in REPORT_TYPES:
        raise BuildError("inputs.json.report_type 非法：%r" % (report_type,))
    d1 = inputs.get("device_1")
    d2 = inputs.get("device_2")
    if not isinstance(d1, dict) or d1.get("device_id") not in (NEWARE, DONGHUA):
        raise BuildError("inputs.json.device_1 缺失或设备不支持")
    if d2 is not None and (not isinstance(d2, dict)
                           or d2.get("device_id") not in (NEWARE, DONGHUA)):
        raise BuildError("inputs.json.device_2 非法")
    ids = [d1.get("device_id")]
    if d2 is not None:
        ids.append(d2.get("device_id"))
    if len(set(ids)) != len(ids):
        raise BuildError("inputs.json 中两台设备相同")
    if report_type == "fusion":
        if set(ids) != {NEWARE, DONGHUA}:
            raise BuildError("fusion 报告需要且仅需要新威与东华两台设备")
    elif report_type == "single_neware":
        if ids != [NEWARE]:
            raise BuildError("single_neware 报告的 device_1 必须是新威且 device_2 为空")
    else:
        if ids != [DONGHUA]:
            raise BuildError("single_donghua 报告的 device_1 必须是东华且 device_2 为空")
    selection = inputs.get("selection")
    if not isinstance(selection, dict):
        raise BuildError("inputs.json.selection 缺失或不是对象")
    for dev_id in ids:
        if not isinstance(selection.get(dev_id), dict):
            raise BuildError("inputs.json.selection 缺少设备 %s 的快照" % dev_id)
    params = inputs.get("params")
    if not isinstance(params, dict):
        raise BuildError("inputs.json.params 缺失或不是对象")


def _report_devices(inputs: dict) -> tuple[bool, bool]:
    ids = [inputs["device_1"].get("device_id")]
    d2 = inputs.get("device_2")
    if isinstance(d2, dict):
        ids.append(d2.get("device_id"))
    return NEWARE in ids, DONGHUA in ids


def _donghua_set_payload(sel: dict) -> dict:
    raw_roles = sel.get("roles") if isinstance(sel.get("roles"), dict) else {}
    roles = {}
    for role in ("cv", "eis", "lsv"):
        roles[role] = {}
        for group in ("experimental", "control"):
            members = _dg(raw_roles, role, group, default=[]) or []
            ids = []
            if isinstance(members, list):
                for m in members:
                    if isinstance(m, str) and m:
                        ids.append(m)
                    elif isinstance(m, dict):
                        eid = m.get("experiment_id")
                        if isinstance(eid, str) and eid:
                            ids.append(eid)
            roles[role][group] = ids
    return {
        "id": sel.get("set_id"),
        "device_id": sel.get("device_id") or DONGHUA,
        "groups": copy.deepcopy(sel.get("groups") or {}),
        "params": copy.deepcopy(sel.get("params") or {}),
        "roles": roles,
    }


def _neware_roles(sel: dict) -> dict:
    raw_roles = sel.get("roles") if isinstance(sel.get("roles"), dict) else {}
    out = {}
    for role in ("a", "b", "c", "d"):
        item = raw_roles.get(role)
        if isinstance(item, dict):
            out[role] = {"dataset_id": item.get("dataset_id"), "entry": item}
        elif isinstance(item, str):
            out[role] = {"dataset_id": item, "entry": {}}
        else:
            out[role] = {"dataset_id": None, "entry": {}}
    return out


def _dataset_meta(dataset_id, entry) -> dict:
    parsed = {}
    try:
        import data_contract
        parsed = data_contract.parse_dataset_id(dataset_id) or {}
    except Exception:
        parsed = {}
    entry = entry if isinstance(entry, dict) else {}
    channel = entry.get("channel") or parsed.get("channel")
    testid = entry.get("testid") or parsed.get("testid")
    short = entry.get("short_channel") or ""
    if not short and channel:
        parts = str(channel).split("-")
        short = "-".join(parts[2:]) if len(parts) == 4 else str(channel)
    return {
        "dataset_id": dataset_id,
        "channel": channel,
        "short_channel": short or None,
        "testid": testid,
        "label": entry.get("name") or (("%s / %s" % (short, testid))
                                       if short and testid else dataset_id),
        "finished": entry.get("finished"),
        "unfinished": entry.get("unfinished"),
        "status": entry.get("status"),
        "cycles": entry.get("cycles"),
    }


def _donghua_member_ids(sel: dict, role: str, group: str) -> list:
    raw = _dg(sel, "roles", role, group, default=[]) or []
    out = []
    if isinstance(raw, list):
        for m in raw:
            if isinstance(m, str) and m:
                out.append(m)
            elif isinstance(m, dict) and m.get("experiment_id"):
                out.append(m["experiment_id"])
    return out


def _donghua_members(sel: dict, role: str, group: str) -> list:
    raw = _dg(sel, "roles", role, group, default=[]) or []
    out = []
    if isinstance(raw, list):
        for m in raw:
            if isinstance(m, dict):
                out.append(m)
            elif isinstance(m, str):
                out.append({"experiment_id": m})
    return out
