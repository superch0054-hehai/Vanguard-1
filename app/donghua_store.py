#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华实验只读查询层（W1，纯标准库，不联网、不修改原始/逐点文件）。

公开 API（00 §2.5）：
  * ``list_experiments(data_dir, state=None)``
  * ``get_experiment(data_dir, experiment_id)``
  * ``points(data_dir, experiment_id, stream=0)`` -> points 文档或 None
  * ``points_for_chart(data_dir, experiment_id, stream=0, max_points=4000)``
    -> ``{kind, series, meta}``（服务端 min/max 分桶抽稀，保极值）
  * ``validate_selection(data_dir, experiment_id, allow_unfinished=False)``
    -> ``(ok, reason, item)``；reason 取值：``ready`` / ``provisional_allowed`` /
       ``provisional_needs_confirm`` / ``incomplete`` / ``not_found`` /
       ``invalid_experiment_id``
  * ``sync_status(data_dir)``

``points`` 对缺失/损坏/非法 id 统一返回 ``None``（不抛异常，页面可直接降级）。
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

try:
    import donghua_parse as _parse
except ImportError:  # 以非标准路径加载时按同目录文件加载
    _spec = importlib.util.spec_from_file_location(
        "donghua_parse", str(Path(__file__).resolve().with_name("donghua_parse.py"))
    )
    _parse = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_parse)


def _donghua_root(data_dir) -> Path:
    return Path(data_dir) / "donghua"


def _safe_stream_index(stream):
    if isinstance(stream, bool):
        return None
    if isinstance(stream, int):
        return stream if stream >= 0 else None
    if isinstance(stream, str) and stream.isdigit():
        return int(stream)
    return None


def _safe_int(value: int, default: int = 4000) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 1 else 1


def _read_manifest(path: Path) -> list:
    rows = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows


def _read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    return data


def _summary_item(exp: dict) -> dict:
    streams = exp.get("data_streams")
    if not isinstance(streams, list):
        streams = []
    points = 0
    for stream in streams:
        if isinstance(stream, dict):
            try:
                points += int(stream.get("points") or 0)
            except (TypeError, ValueError):
                continue
    channel = exp.get("channel")
    if not isinstance(channel, dict):
        channel = {"source_channel_text": None}
    return {
        "experiment_id": exp.get("experiment_id"),
        "revision_id": exp.get("revision_id"),
        "label": exp.get("label"),
        "source_path": exp.get("source_path"),
        "types": exp.get("types") if isinstance(exp.get("types"), list) else [],
        "status": exp.get("status"),
        "points": points,
        "channel": channel,
        "synced_at": exp.get("synced_at"),
        "content_sha1": exp.get("content_sha1"),
        # 保留跨设备契约中的显式关联键；缺失时保持缺失，绝不从 label 推测。
        "sample_id": exp.get("sample_id"),
        "barcode": exp.get("barcode"),
        "batch_id": exp.get("batch_id"),
    }


def list_experiments(data_dir, state=None) -> list:
    """读 manifest.jsonl（缺失时由 parsed/ 重建）；state 过滤 ready/incomplete/provisional。"""
    data_dir = Path(data_dir)
    manifest = _donghua_root(data_dir) / "manifest.jsonl"
    rows = []
    if manifest.is_file():
        rows = _read_manifest(manifest)
        if not rows and (_donghua_root(data_dir) / "parsed").is_dir():
            rows = _parse.rebuild_manifest(data_dir)
    else:
        rows = _parse.rebuild_manifest(data_dir)
    rows = [dict(row) for row in rows]
    if state not in (None, "", "all"):
        rows = [row for row in rows if row.get("status") == state]
    rows.sort(key=lambda row: str(row.get("experiment_id") or ""))
    return rows


def get_experiment(data_dir, experiment_id):
    """读 current/<id>.json → 对应 revision 的 experiment.json；不存在/非法返回 None。"""
    return _parse.resolve_experiment(data_dir, experiment_id)


def _resolve_points_path(data_dir, exp: dict, stream_index: int):
    revision_id = exp.get("revision_id")
    experiment_id = exp.get("experiment_id")
    if not (_parse.is_safe_experiment_id(experiment_id) and _parse.is_safe_revision_id(revision_id)):
        return None
    streams = exp.get("data_streams")
    if not isinstance(streams, list):
        return None
    stream_meta = None
    for stream in streams:
        if isinstance(stream, dict) and stream.get("index") == stream_index:
            stream_meta = stream
            break
    if stream_meta is None:
        return None
    ref = stream_meta.get("points_ref") or ("points/%d.json" % stream_index)
    try:
        rel = _parse.normalize_rel_path(ref)
    except ValueError:
        return None
    base = _donghua_root(data_dir) / "parsed" / experiment_id / revision_id
    candidate = base / rel
    try:
        base_resolved = base.resolve()
        cand_resolved = candidate.resolve()
        if not cand_resolved.is_relative_to(base_resolved):
            return None
    except OSError:
        return None
    return candidate if candidate.is_file() else None


def points(data_dir, experiment_id, stream=0):
    """读取全量逐点文档（§2.3）；缺失/损坏/非法 id 返回 None。"""
    stream_index = _safe_stream_index(stream)
    if stream_index is None:
        return None
    exp = get_experiment(data_dir, experiment_id)
    if not isinstance(exp, dict):
        return None
    path = _resolve_points_path(data_dir, exp, stream_index)
    if path is None:
        return None
    doc = _read_json(path)
    if not isinstance(doc, dict):
        return None
    if not isinstance(doc.get("columns"), list) or not isinstance(doc.get("rows"), list):
        return None
    if not isinstance(doc.get("units"), dict):
        return None
    return doc


def _downsample_pairs(xs: list, ys: list, max_points: int) -> list:
    """按原始顺序做 min/max 分桶，返回 <= max_points 个 [x, y] 且保留全局极值。"""
    total = len(xs)
    if total <= max_points:
        return [[xs[i], ys[i]] for i in range(total)]
    if max_points >= 4:
        buckets = max(1, max_points // 4)
        size = (total + buckets - 1) // buckets
        selected = []
        last_index = -1
        for bucket in range(buckets):
            start = bucket * size
            if start >= total:
                break
            end = min(total, start + size)
            index_min_y = min(range(start, end), key=lambda i: ys[i])
            index_max_y = max(range(start, end), key=lambda i: ys[i])
            index_min_x = min(range(start, end), key=lambda i: xs[i])
            index_max_x = max(range(start, end), key=lambda i: xs[i])
            chosen = sorted({index_min_y, index_max_y, index_min_x, index_max_x})
            for index in chosen:
                if index != last_index:
                    selected.append(index)
                    last_index = index
        if len(selected) > max_points:
            selected = selected[:max_points]
        return [[xs[i], ys[i]] for i in selected]
    index_min_y = min(range(total), key=lambda i: ys[i])
    index_max_y = max(range(total), key=lambda i: ys[i])
    order = []
    for index in (index_min_y, index_max_y, 0, total - 1):
        if index not in order:
            order.append(index)
    order = order[:max_points]
    return [[xs[i], ys[i]] for i in sorted(order)]


def _series_defs(stream_kind: str, chart_kind: str) -> list:
    if stream_kind == "eis":
        return [
            ("nyquist", "Nyquist", "z_re_ohm", "z_im_ohm", "Z' (Ω)", "Z'' (Ω)"),
            ("bode_abs", "Bode |Z|", "freq_hz", "z_abs_ohm", "f (Hz)", "|Z| (Ω)"),
            ("bode_phase", "Bode phase", "freq_hz", "phase_deg", "f (Hz)", "phase (°)"),
        ]
    if stream_kind == "lsv":
        name = "CV" if chart_kind == "cv" else "LSV"
        return [("curve", name, "e_v", "i_a", "E (V)", "I (A)")]
    return []


def _chart_kind(exp: dict, stream_kind):
    types = exp.get("types") if isinstance(exp.get("types"), list) else []
    if stream_kind == "eis":
        return "eis"
    if stream_kind == "lsv":
        if "CV" in types:
            return "cv"
        if "LSV" in types:
            return "lsv"
        return "lsv"
    return "unknown"


def points_for_chart(data_dir, experiment_id, stream=0, max_points=4000) -> dict:
    """图数据序列：``{kind, series, meta}``；大文件服务端抽稀（保极值）。"""
    max_points = _safe_int(max_points, 4000)
    stream_index = _safe_stream_index(stream)
    base_meta = {
        "experiment_id": experiment_id,
        "stream": stream_index,
        "points_total": 0,
        "points_returned": 0,
        "truncated": False,
        "max_points": max_points,
    }
    if stream_index is None:
        return {"kind": None, "series": [], "meta": dict(base_meta, error="invalid_stream")}
    exp = get_experiment(data_dir, experiment_id)
    if not isinstance(exp, dict):
        return {"kind": None, "series": [], "meta": dict(base_meta, error="not_found")}
    doc = points(data_dir, experiment_id, stream_index)
    if not isinstance(doc, dict):
        meta = dict(base_meta)
        meta.update({
            "revision_id": exp.get("revision_id"),
            "experiment_types": exp.get("types") if isinstance(exp.get("types"), list) else [],
            "stream_kind": None,
            "error": "points_missing",
        })
        return {"kind": None, "series": [], "meta": meta}

    columns = doc.get("columns") if isinstance(doc.get("columns"), list) else []
    units = doc.get("units") if isinstance(doc.get("units"), dict) else {}
    rows = doc.get("rows") if isinstance(doc.get("rows"), list) else []
    stream_kind = doc.get("kind")
    chart_kind = _chart_kind(exp, stream_kind)
    column_index = {str(name): idx for idx, name in enumerate(columns)}

    series = []
    for series_id, name, x_col, y_col, x_label, y_label in _series_defs(stream_kind, chart_kind):
        if x_col not in column_index or y_col not in column_index:
            continue
        x_idx = column_index[x_col]
        y_idx = column_index[y_col]
        xs = []
        ys = []
        for row in rows:
            if not isinstance(row, list) or len(row) <= max(x_idx, y_idx):
                continue
            xv = row[x_idx]
            yv = row[y_idx]
            if isinstance(xv, bool) or isinstance(yv, bool):
                continue
            if isinstance(xv, (int, float)) and isinstance(yv, (int, float)):
                xs.append(float(xv))
                ys.append(float(yv))
        if not xs:
            continue
        pair_points = _downsample_pairs(xs, ys, max_points)
        series.append({
            "id": series_id,
            "name": name,
            "x": x_col,
            "y": y_col,
            "x_label": x_label,
            "y_label": y_label,
            "points": pair_points,
        })

    try:
        points_total = int(doc.get("points"))
    except (TypeError, ValueError):
        points_total = len(rows)
    series_counts = {item["id"]: len(item["points"]) for item in series}
    points_returned = max(series_counts.values()) if series_counts else 0
    truncated = bool(series_counts) and any(count < points_total for count in series_counts.values())
    meta = {
        "experiment_id": experiment_id,
        "revision_id": exp.get("revision_id"),
        "stream": stream_index,
        "kind": chart_kind,
        "stream_kind": stream_kind,
        "experiment_types": exp.get("types") if isinstance(exp.get("types"), list) else [],
        "points_total": points_total,
        "points_returned": points_returned,
        "truncated": truncated,
        "max_points": max_points,
        "downsample": "minmax" if truncated else "none",
        "series_points": series_counts,
        "columns": list(columns),
        "units": dict(units),
    }
    return {"kind": chart_kind, "series": series, "meta": meta}


def validate_selection(data_dir, experiment_id, allow_unfinished=False):
    """状态校验：返回 ``(ok, reason, item)``；状态分支见模块 docstring。"""
    if not _parse.is_safe_experiment_id(experiment_id):
        return False, "invalid_experiment_id", None
    exp = get_experiment(data_dir, experiment_id)
    if not isinstance(exp, dict):
        return False, "not_found", None
    item = _summary_item(exp)
    status = exp.get("status")
    if status == "ready":
        return True, "ready", item
    if status == "provisional":
        if allow_unfinished:
            return True, "provisional_allowed", item
        return False, "provisional_needs_confirm", item
    if status == "incomplete":
        return False, "incomplete", item
    return False, "invalid_status", item


def sync_status(data_dir) -> dict:
    """读 state/sync.json；缺失/损坏返回空结构（不抛）。"""
    path = _donghua_root(data_dir) / "state" / "sync.json"
    data = _read_json(path)
    if not isinstance(data, dict):
        data = {}
    errors = data.get("errors")
    if not isinstance(errors, list):
        errors = []
    files = data.get("files")
    if not isinstance(files, dict):
        files = {}
    return {
        "last_ok_at": data.get("last_ok_at"),
        "last_scan_at": data.get("last_scan_at"),
        "errors": errors,
        "remote_root": data.get("remote_root"),
        "files": files,
    }
