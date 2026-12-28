#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告数据集组：读写 / 草稿 / 校验 / 哈希（00 §2.6，纯标准库）。

落盘位置固定为 ``<data_dir>/report_sets/<set_id>.json``；本模块只写该目录。
公开 API：
  * ``list_sets(data_dir, device_id=None) -> list[dict]``
  * ``get_set(data_dir, set_id) -> dict | None``（不存在/损坏/结构不合法返回 None）
  * ``save_set(data_dir, payload) -> dict``（结构校验 + 原子写；draft 保持 draft）
  * ``draft_donghua_set(data_dir, legacy_config_path) -> dict``
  * ``validate_set(data_dir, set_id_or_payload, device_id=None, *,
        allow_unfinished=False) -> (ok, msg, resolved)``
  * ``set_sha256(payload) -> str``

CLI::

    python app/report_sets.py draft --data-dir runtime/data \
        --source donghua/datasets/pbsf_compare.json [--save] [--force]
    python app/report_sets.py show <set_id> [--data-dir ...]
    python app/report_sets.py validate <set_id> [--data-dir ...] [--device-id ...] [--allow-unfinished]
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import donghua_store as _store
except ImportError:  # 以非标准路径加载时按同目录文件加载
    _spec = importlib.util.spec_from_file_location(
        "donghua_store", str(Path(__file__).resolve().with_name("donghua_store.py"))
    )
    _store = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_store)

LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = "report-set/1.0"
REPORT_SETS_DIRNAME = "report_sets"
DONGHUA_DEVICE_ID = "donghua_dh7006b"
DRAFT_DONGHUA_ID = "dh_pbsf_compare"
DRAFT_DONGHUA_NAME = "PBSF vs STD 电化学表征集"
SOURCE_CONFIG_REL = "donghua/datasets/pbsf_compare.json"

DONGHUA_ROLES = ("cv", "eis", "lsv")
DONGHUA_GROUPS = ("experimental", "control")
ROLE_EXPECTED_TYPE = {"cv": "CV", "eis": "EIS", "lsv": "LSV"}
DONGHUA_GROUPS_DEFAULT = {
    "experimental": {"label": "1 wt% PBSF"},
    "control": {"label": "STD"},
}

NEWARE_ROLES = ("a", "b", "c", "d")
NEWARE_ROLE_LABELS = {
    "a": "长循环 · 实验样",
    "b": "长循环 · 对比样",
    "c": "倍率 · 实验样",
    "d": "倍率 · 对比样",
}

ALLOWED_STATUSES = ("draft", "confirmed")

# 旧配置未提供的默认参数（00 §2.6 示例值；仅默认，不是计算结果）
DEFAULT_PARAMS = {
    "nominal_capacity_mah_g": 300.0,
    "cv_window_v": [0.01, 2.0],
    "cv_rates_mv_s": [0.1, 0.2, 0.4, 0.6, 0.8, 1.0],
    "eis_freq_hz": [0.01, 100000],
    "eis_amplitude_mv": 5,
    "lsv_rate_mv_s": 0.5,
}

_SAFE_SET_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,127}$")
_DONGHUA_EXP_RE = re.compile(r"^DH-[0-9a-f]{8}$")
_MG_RE = re.compile(r"(\d+(?:\.\d+)?)\s*mg", re.I)
_TZ_OFFSET = timezone(timedelta(hours=8))


# ------------------------------ 基础工具 ------------------------------

def _now_iso() -> str:
    return datetime.now(_TZ_OFFSET).isoformat(timespec="seconds")


def _canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def set_sha256(payload) -> str:
    """报告集内容哈希：canonical JSON（sort_keys/紧凑/ensure_ascii=False）的 sha256。"""
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _is_safe_set_id(value) -> bool:
    if not isinstance(value, str):
        return False
    if ".." in value:
        return False
    return bool(_SAFE_SET_ID.match(value))


def _is_donghua_exp_id(value) -> bool:
    return isinstance(value, str) and bool(_DONGHUA_EXP_RE.match(value))


def _reports_dir(data_dir) -> Path:
    return Path(data_dir) / REPORT_SETS_DIRNAME


def _set_path(data_dir, set_id):
    """校验 set_id 并给出 (report_sets 目录, 目标 json 路径)。"""
    if not _is_safe_set_id(set_id):
        raise ValueError("非法 set_id：%r" % (set_id,))
    base = _reports_dir(data_dir)
    target = base / (set_id + ".json")
    return base, target


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.tmp-%d-%s" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# ------------------------------ 结构校验 ------------------------------

def _top_level_error(payload):
    if not isinstance(payload, dict):
        return "报告集必须是 JSON 对象"
    if payload.get("schema_version") != SCHEMA_VERSION:
        return "schema_version 必须为 %s" % SCHEMA_VERSION
    if not _is_safe_set_id(payload.get("id")):
        return "id 缺失或非法：%r" % (payload.get("id"),)
    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        return "device_id 缺失或非法"
    status = payload.get("status")
    if status not in ALLOWED_STATUSES:
        return "status 非法：%r（只允许 draft/confirmed）" % (status,)
    if not isinstance(payload.get("roles"), dict):
        return "roles 缺失或不是对象"
    name = payload.get("name")
    if name is not None and not isinstance(name, str):
        return "name 必须是字符串"
    updated = payload.get("updated_at")
    if updated is not None and not isinstance(updated, str):
        return "updated_at 必须是字符串"
    return None


def _role_dataset_id(value):
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        did = value.get("dataset_id")
        if isinstance(did, str) and did.strip():
            return did.strip()
    return None


def _roles_error_for_save(payload):
    """save_set 的基本结构校验：形状/类型/未知键；角色是否齐全由 validate_set 把关。"""
    device_id = payload.get("device_id")
    roles = payload.get("roles")
    if device_id == DONGHUA_DEVICE_ID:
        for role, role_obj in roles.items():
            if role not in DONGHUA_ROLES:
                return "东华报告集 roles 含未知角色：%s" % role
            if not isinstance(role_obj, dict):
                return "角色 %s 必须是对象" % role
            for group, ids in role_obj.items():
                if group not in DONGHUA_GROUPS:
                    return "角色 %s 含未知组别：%s" % (role, group)
                if not isinstance(ids, list):
                    return "角色 %s/%s 必须是 experiment_id 列表" % (role, group)
                for eid in ids:
                    if not _is_donghua_exp_id(eid):
                        return "角色 %s/%s 含非法 experiment_id：%r" % (role, group, eid)
        return None
    if device_id.startswith("neware_"):
        for role, role_obj in roles.items():
            if role not in NEWARE_ROLES:
                return "新威报告集 roles 含未知角色：%s" % role
            if not _role_dataset_id(role_obj):
                return "角色 %s 缺少 dataset_id" % role
        return None
    return "不支持的 device_id：%s" % device_id


# ------------------------------ 读写 ------------------------------

def get_set(data_dir, set_id):
    """读取并做基本结构校验；不存在 / 损坏 / 结构不合法返回 None（并记日志）。"""
    if not _is_safe_set_id(set_id):
        return None
    base = _reports_dir(data_dir)
    path = base / (set_id + ".json")
    try:
        if not path.is_file():
            return None
        if path.resolve().parent != base.resolve():
            LOGGER.warning("拒绝读取越界的报告集路径：%s.json", set_id)
            return None
        text = path.read_text(encoding="utf-8")
        payload = json.loads(text)
    except (OSError, ValueError, TypeError) as exc:
        LOGGER.warning("跳过损坏的报告集文件 %s.json：%s", set_id, exc)
        return None
    error = _top_level_error(payload)
    if error:
        LOGGER.warning("报告集文件 %s.json 结构不合法：%s", set_id, error)
        return None
    if payload.get("id") != set_id:
        LOGGER.warning("报告集文件 %s.json 的 id 与文件名不一致", set_id)
        return None
    return payload


def list_sets(data_dir, device_id=None):
    """列出 report_sets/*.json；坏文件跳过并记日志；updated_at 降序 + id 升序。"""
    base = _reports_dir(data_dir)
    try:
        if not base.is_dir():
            return []
        paths = sorted(base.glob("*.json"), key=lambda p: p.name)
    except OSError as exc:
        LOGGER.warning("读取报告集目录失败：%s", exc)
        return []
    items = []
    for path in paths:
        payload = get_set(data_dir, path.stem)
        if payload is None:
            continue
        if device_id is not None and payload.get("device_id") != device_id:
            continue
        items.append(payload)
    # 稳定排序：先按 id 升序，再按 updated_at 降序
    items.sort(key=lambda item: str(item.get("id") or ""))
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return items


def save_set(data_dir, payload):
    """校验基本结构并原子写 ``report_sets/<id>.json``；返回写入的 payload。

    校验失败抛 ``ValueError``；写入失败抛 ``OSError``（旧文件保留、临时文件清理）。
    不修改传入 payload；``updated_at`` 缺失/为空时补当前时间（已有值原样保留，
    保证同内容重复保存字节幂等）。draft 保存后仍是 draft。
    """
    error = _top_level_error(payload)
    if error:
        raise ValueError(error)
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name 缺失或为空")
    error = _roles_error_for_save(payload)
    if error:
        raise ValueError(error)
    data = dict(payload)
    updated = data.get("updated_at")
    if not isinstance(updated, str) or not updated.strip():
        data["updated_at"] = _now_iso()
    base, target = _set_path(data_dir, data["id"])
    base.mkdir(parents=True, exist_ok=True)
    try:
        if target.resolve().parent != base.resolve():
            raise ValueError("拒绝写入 report_sets 目录之外：%s" % data["id"])
    except OSError as exc:
        raise ValueError("报告集目标路径校验失败：%s" % exc)
    text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write_text(target, text)
    return data


# ------------------------------ 东华草稿生成 ------------------------------

def _resolve_legacy_path(legacy_config_path) -> Path:
    path = Path(legacy_config_path)
    if not path.is_absolute() and not path.exists():
        alt = Path(__file__).resolve().parents[1] / path
        if alt.exists():
            return alt
    return path


def _clean_rel(value):
    if not isinstance(value, str):
        return None
    text = value.replace("\\", "/").strip()
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    parts = [part for part in text.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        return None
    return "/".join(parts)


def _group_from_label(label):
    """从实验目录名判定组别：STD → control；1%PBSF/PBSF → experimental；否则 None。"""
    text = str(label or "")
    is_std = "STD" in text
    is_pbsf = ("1%PBSF" in text) or ("PBSF" in text)
    if is_std and not is_pbsf:
        return "control"
    if is_pbsf and not is_std:
        return "experimental"
    return None


def _group_from_lsv_rel(rel: str):
    parts = rel.split("/")
    found = set()
    for part in parts:
        if part == "STD":
            found.add("control")
        elif part == "1%PBSF":
            found.add("experimental")
    if not found:
        return None
    if len(found) > 1:
        return "conflict"
    return next(iter(found))


def _cv_group_from_key(key) -> str | None:
    text = str(key or "").strip().upper()
    if text == "STD":
        return "control"
    if text in ("PBSF", "1%PBSF"):
        return "experimental"
    return None


def _expected_specs(legacy):
    """从旧配置推导 30 个成员期望（角色/组别/实验目录名/来源相对路径/方向）。"""
    specs = []
    missing = []
    warnings = []
    expected_counts = {}
    groups_cfg = legacy.get("groups")
    if isinstance(groups_cfg, list):
        for item in groups_cfg:
            if not isinstance(item, dict):
                continue
            gid = str(item.get("id") or "").lower()
            files_n = item.get("files")
            if gid in DONGHUA_ROLES and isinstance(files_n, int) and not isinstance(files_n, bool):
                expected_counts[gid] = files_n
    config = legacy.get("config") if isinstance(legacy.get("config"), dict) else {}
    files = legacy.get("files") if isinstance(legacy.get("files"), list) else []

    # CV：以 config.cv_files 的键（STD/PBSF）与文件路径的目录名为准
    cv_files = config.get("cv_files")
    if isinstance(cv_files, dict) and cv_files:
        for key in sorted(cv_files.keys(), key=lambda x: str(x)):
            rel_raw = cv_files.get(key)
            rel = _clean_rel(rel_raw)
            group = _cv_group_from_key(key)
            if rel is None:
                missing.append({
                    "role": "cv", "group": group, "experiment": None,
                    "rel": str(rel_raw), "reason": "invalid_rel",
                })
                warnings.append("config.cv_files.%s 路径非法：%r" % (key, rel_raw))
                continue
            parts = rel.split("/")
            exp_dir = parts[-2] if len(parts) >= 2 else ""
            if not exp_dir:
                missing.append({
                    "role": "cv", "group": group, "experiment": None,
                    "rel": rel, "reason": "invalid_rel",
                })
                warnings.append("config.cv_files.%s 无法取得实验目录名：%s" % (key, rel))
                continue
            if group is None:
                missing.append({
                    "role": "cv", "group": None, "experiment": exp_dir,
                    "rel": rel, "reason": "unknown_group_key",
                })
                warnings.append("config.cv_files 键 %r 无法映射到组别（STD/PBSF）" % (key,))
                continue
            label_group = _group_from_label(exp_dir)
            if label_group is not None and label_group != group:
                warnings.append(
                    "CV 组别不一致（config 键 %s=%s，实验名=%s）：%s"
                    % (key, group, label_group, exp_dir)
                )
            specs.append({
                "role": "cv", "group": group, "experiment": exp_dir, "rel": rel,
                "expected_type": "CV", "marker": None, "direction": None,
            })
    else:
        warnings.append("旧配置缺少 config.cv_files，尝试从 files[] 推导 CV 成员")
        for entry in files:
            if not isinstance(entry, dict) or str(entry.get("kind") or "").lower() != "cv":
                continue
            rel = _clean_rel(entry.get("rel"))
            parts = rel.split("/") if rel else []
            exp_dir = parts[-2] if len(parts) >= 2 else ""
            group = _group_from_label(exp_dir)
            if not exp_dir or group is None:
                missing.append({
                    "role": "cv", "group": group, "experiment": exp_dir or None,
                    "rel": rel or str(entry.get("rel")), "reason": "ambiguous_group",
                })
                warnings.append("files[] 中 CV 成员无法判定组别：%r" % (entry.get("rel"),))
                continue
            specs.append({
                "role": "cv", "group": group, "experiment": exp_dir, "rel": rel,
                "expected_type": "CV", "marker": None, "direction": None,
            })

    eis_dir = _clean_rel(config.get("eis_dir"))
    lsv_dir = _clean_rel(config.get("lsv_dir"))
    for entry in files:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "").lower()
        if kind not in ("eis", "lsv"):
            continue
        rel = _clean_rel(entry.get("rel"))
        if rel is None:
            missing.append({
                "role": kind, "group": None, "experiment": None,
                "rel": str(entry.get("rel")), "reason": "invalid_rel",
            })
            warnings.append("%s 成员路径非法：%r" % (kind.upper(), entry.get("rel")))
            continue
        prefix = eis_dir if kind == "eis" else lsv_dir
        if prefix and not (rel == prefix or rel.startswith(prefix + "/")):
            missing.append({
                "role": kind, "group": None, "experiment": None,
                "rel": rel, "reason": "outside_config_dir",
            })
            warnings.append("%s 成员不在配置目录 %s 下：%s" % (kind.upper(), prefix, rel))
            continue
        parts = rel.split("/")
        if len(parts) < 2:
            missing.append({
                "role": kind, "group": None, "experiment": None,
                "rel": rel, "reason": "invalid_rel",
            })
            warnings.append("%s 成员无法取得实验目录名：%s" % (kind.upper(), rel))
            continue
        exp_dir = parts[-2]
        marker = prefix.split("/")[-1] if prefix else None
        direction = None
        if kind == "eis":
            group = _group_from_label(exp_dir)
            if group is None:
                missing.append({
                    "role": "eis", "group": None, "experiment": exp_dir,
                    "rel": rel, "reason": "ambiguous_group",
                })
                warnings.append("EIS 实验名无法判定组别（STD/1%%PBSF）：%s" % exp_dir)
                continue
        else:
            label_group = _group_from_label(exp_dir)
            path_group = _group_from_lsv_rel(rel)
            if path_group == "conflict":
                missing.append({
                    "role": "lsv", "group": None, "experiment": exp_dir,
                    "rel": rel, "reason": "ambiguous_group",
                })
                warnings.append("LSV 路径含冲突组别目录：%s" % rel)
                continue
            if label_group and path_group and label_group != path_group:
                missing.append({
                    "role": "lsv", "group": None, "experiment": exp_dir,
                    "rel": rel, "reason": "group_conflict",
                })
                warnings.append(
                    "LSV 组别冲突（实验名=%s，路径=%s）：%s" % (label_group, path_group, exp_dir)
                )
                continue
            group = label_group or path_group
            if group is None:
                missing.append({
                    "role": "lsv", "group": None, "experiment": exp_dir,
                    "rel": rel, "reason": "ambiguous_group",
                })
                warnings.append("LSV 实验无法判定组别：%s" % exp_dir)
                continue
            has_red = "还原" in exp_dir
            has_ox = "氧化" in exp_dir
            if has_red == has_ox:
                missing.append({
                    "role": "lsv", "group": group, "experiment": exp_dir,
                    "rel": rel, "reason": "ambiguous_direction",
                })
                warnings.append("LSV 实验名无法判定还原/氧化方向：%s" % exp_dir)
                continue
            direction = "reduction" if has_red else "oxidation"
        specs.append({
            "role": kind, "group": group, "experiment": exp_dir, "rel": rel,
            "expected_type": ROLE_EXPECTED_TYPE[kind], "marker": marker,
            "direction": direction,
        })

    # 去重：同一 (role, group, experiment) 只保留一条
    seen = set()
    unique_specs = []
    for spec in specs:
        key = (spec["role"], spec["group"], spec["experiment"])
        if key in seen:
            warnings.append(
                "旧配置中重复成员：%s/%s %s" % (spec["role"], spec["group"], spec["experiment"])
            )
            continue
        seen.add(key)
        unique_specs.append(spec)

    # 同一实验在同一角色被映射到多个组别：不猜，全部列为待确认
    role_exp_groups = {}
    for spec in unique_specs:
        role_exp_groups.setdefault((spec["role"], spec["experiment"]), set()).add(spec["group"])
    conflicts = {key for key, groups in role_exp_groups.items() if len(groups) > 1}
    if conflicts:
        final_specs = []
        for spec in unique_specs:
            key = (spec["role"], spec["experiment"])
            if key in conflicts:
                missing.append({
                    "role": spec["role"], "group": None, "experiment": spec["experiment"],
                    "rel": spec["rel"], "reason": "ambiguous_group",
                })
                warnings.append(
                    "同一实验被映射到多个组别：%s/%s" % (spec["role"], spec["experiment"])
                )
            else:
                final_specs.append(spec)
        unique_specs = final_specs
    specs = unique_specs

    spec_counts = {role: 0 for role in DONGHUA_ROLES}
    expected_group_counts = {}
    for spec in specs:
        spec_counts[spec["role"]] += 1
        key = (spec["role"], spec["group"])
        expected_group_counts[key] = expected_group_counts.get(key, 0) + 1
    for role in DONGHUA_ROLES:
        want = expected_counts.get(role)
        if want is None:
            expected_counts[role] = spec_counts.get(role, 0)
        elif want != spec_counts.get(role, 0):
            warnings.append(
                "%s 规则成员数 %d 与 config.groups.files=%d 不一致"
                % (role.upper(), spec_counts.get(role, 0), want)
            )
    return specs, missing, warnings, expected_counts, expected_group_counts


def _detect_hc_mg(specs, rows):
    texts = []
    for spec in specs:
        if spec.get("role") == "cv" and spec.get("experiment"):
            texts.append(str(spec["experiment"]))
    for row in rows:
        if not isinstance(row, dict):
            continue
        types = row.get("types") if isinstance(row.get("types"), list) else []
        if "CV" in types:
            texts.append(str(row.get("label") or ""))
    values = set()
    for text in texts:
        for match in _MG_RE.finditer(text):
            try:
                values.add(float(match.group(1)))
            except ValueError:
                continue
    if len(values) == 1:
        return next(iter(values)), None
    if len(values) > 1:
        return None, "CV 实验名匹配到多个 hc_mg 值（%s），未填入 params" % sorted(values)
    return None, "未从 CV 实验名匹配到 hc_mg，已留空待页面参数表单填写"


def _build_params(legacy, specs, rows, warnings):
    params = {}
    config = legacy.get("config") if isinstance(legacy.get("config"), dict) else {}
    area = config.get("area_cm2")
    if isinstance(area, (int, float)) and not isinstance(area, bool):
        params["area_cm2"] = area
    else:
        warnings.append("旧配置缺少 config.area_cm2，params 未填面积")
    hc_mg, hc_warning = _detect_hc_mg(specs, rows)
    if hc_mg is not None:
        params["hc_mg"] = hc_mg
    if hc_warning:
        warnings.append(hc_warning)
    for key, value in DEFAULT_PARAMS.items():
        params[key] = copy.deepcopy(value)
    return params


def draft_donghua_set(data_dir, legacy_config_path):
    """按旧配置 + manifest 生成 ``dh_pbsf_compare`` 草稿（status=draft，不落盘）。

    - 成员唯一规则来源为旧配置的 ``config.cv_files`` 与 ``files[]``（kind/rel）；
      实验目录名按 ``label`` 与 manifest 精确匹配（旧配置相对路径前缀与样本目录名
      不同，不做路径前缀猜测）。
    - 空跑 / incomplete / 未知类型不入组；匹配不到的成员列入 ``missing``，
      组别/方向无法判定的同样列入 ``missing`` 并写 ``warnings``，不猜。
    - 同一实验重复出现只入组一次；列表按 ``label``/``source_path`` 稳定排序。
    """
    path = _resolve_legacy_path(legacy_config_path)
    try:
        legacy = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError("旧配置读取失败：%s" % exc)
    except ValueError as exc:
        raise ValueError("旧配置不是合法 JSON：%s" % exc)
    if not isinstance(legacy, dict):
        raise ValueError("旧配置顶层必须是 JSON 对象")

    specs, missing, warnings, expected_counts, expected_group_counts = _expected_specs(legacy)

    rows = _store.list_experiments(data_dir)
    rows = [row for row in rows if isinstance(row, dict)]
    unique_rows = {}
    for row in rows:
        eid = row.get("experiment_id")
        if isinstance(eid, str) and eid:
            unique_rows[eid] = row
    by_label = {}
    for row in unique_rows.values():
        by_label.setdefault(str(row.get("label") or ""), []).append(row)

    roles = {role: {group: [] for group in DONGHUA_GROUPS} for role in DONGHUA_ROLES}
    role_members = {role: {group: [] for group in DONGHUA_GROUPS} for role in DONGHUA_ROLES}
    assigned_ids = set()

    for spec in specs:
        role = spec["role"]
        group = spec["group"]
        exp_dir = spec["experiment"]
        cands = list(by_label.get(exp_dir, []))
        marker = spec.get("marker")
        if len(cands) > 1 and marker:
            marked = [
                row for row in cands
                if marker in str(row.get("source_path") or "").replace("\\", "/").split("/")
            ]
            if marked:
                cands = marked
        if not cands:
            missing.append({
                "role": role, "group": group, "experiment": exp_dir,
                "rel": spec["rel"], "reason": "not_found",
            })
            warnings.append(
                "%s/%s 规则成员未在 manifest 找到：%s" % (role.upper(), group, exp_dir)
            )
            continue
        if len(cands) != 1:
            missing.append({
                "role": role, "group": group, "experiment": exp_dir,
                "rel": spec["rel"], "reason": "ambiguous_label",
                "candidates": sorted(str(row.get("experiment_id") or "") for row in cands),
            })
            warnings.append(
                "%s/%s 成员在 manifest 中存在多条同标签记录，无法唯一定位：%s"
                % (role.upper(), group, exp_dir)
            )
            continue
        row = cands[0]
        eid = row.get("experiment_id")
        status = row.get("status")
        types = row.get("types") if isinstance(row.get("types"), list) else []
        if spec["expected_type"] not in types:
            missing.append({
                "role": role, "group": group, "experiment": exp_dir,
                "rel": spec["rel"], "reason": "type_mismatch",
                "experiment_id": eid, "types": types,
            })
            warnings.append(
                "%s/%s 成员类型不符（需要 %s，实际 %s）：%s"
                % (role.upper(), group, spec["expected_type"], types, eid)
            )
            continue
        if status == "incomplete":
            missing.append({
                "role": role, "group": group, "experiment": exp_dir,
                "rel": spec["rel"], "reason": "incomplete",
                "experiment_id": eid, "label": row.get("label"),
            })
            warnings.append(
                "%s/%s 成员数据不完整（incomplete），不入组：%s（%s）"
                % (role.upper(), group, eid, exp_dir)
            )
            continue
        if status not in ("ready", "provisional"):
            missing.append({
                "role": role, "group": group, "experiment": exp_dir,
                "rel": spec["rel"], "reason": "invalid_status",
                "experiment_id": eid, "status": status,
            })
            warnings.append(
                "%s/%s 成员状态异常（%s），不入组：%s"
                % (role.upper(), group, status, eid)
            )
            continue
        if status == "provisional":
            warnings.append(
                "%s/%s 成员为 provisional，生成报告前仍需确认：%s（%s）"
                % (role.upper(), group, eid, exp_dir)
            )
        if eid in assigned_ids:
            missing.append({
                "role": role, "group": group, "experiment": exp_dir,
                "rel": spec["rel"], "reason": "duplicate_assignment",
                "experiment_id": eid,
            })
            warnings.append(
                "成员被重复分配，已跳过：%s（%s/%s）" % (eid, role, group)
            )
            continue
        assigned_ids.add(eid)
        roles[role][group].append(eid)
        role_members[role][group].append({
            "id": eid,
            "label": str(row.get("label") or ""),
            "source_path": str(row.get("source_path") or ""),
        })

    total = 0
    for role in DONGHUA_ROLES:
        for group in DONGHUA_GROUPS:
            role_members[role][group].sort(
                key=lambda item: (item["label"], item["source_path"], item["id"])
            )
            roles[role][group] = [item["id"] for item in role_members[role][group]]
        found_total = len(roles[role]["experimental"]) + len(roles[role]["control"])
        total += found_total
        want = expected_counts.get(role)
        if isinstance(want, int) and found_total != want:
            warnings.append(
                "%s 成员数 %d 与配置期望 %d 不一致" % (role.upper(), found_total, want)
            )
        for group in DONGHUA_GROUPS:
            want_g = expected_group_counts.get((role, group))
            if isinstance(want_g, int) and len(roles[role][group]) != want_g:
                warnings.append(
                    "%s/%s 成员数 %d 与配置期望 %d 不一致"
                    % (role.upper(), group, len(roles[role][group]), want_g)
                )

    params = _build_params(legacy, specs, rows, warnings)

    return {
        "schema_version": SCHEMA_VERSION,
        "id": DRAFT_DONGHUA_ID,
        "device_id": DONGHUA_DEVICE_ID,
        "name": DRAFT_DONGHUA_NAME,
        "status": "draft",
        "groups": copy.deepcopy(DONGHUA_GROUPS_DEFAULT),
        "roles": roles,
        "params": params,
        "source_config": SOURCE_CONFIG_REL,
        "updated_at": _now_iso(),
        "missing": missing,
        "warnings": warnings,
    }


# ------------------------------ 校验 ------------------------------

def _validate_donghua(data_dir, payload, allow_unfinished):
    roles = payload.get("roles") or {}
    problems = []
    resolved_roles = {role: {group: [] for group in DONGHUA_GROUPS} for role in DONGHUA_ROLES}
    unfinished = set()
    counts = {role: 0 for role in DONGHUA_ROLES}

    for role in DONGHUA_ROLES:
        role_obj = roles.get(role)
        if not isinstance(role_obj, dict):
            problems.append("roles 缺少角色：%s" % role)
            continue
        seen_ids = set()
        expected_type = ROLE_EXPECTED_TYPE[role]
        for group in DONGHUA_GROUPS:
            ids = role_obj.get(group)
            if not isinstance(ids, list):
                problems.append("角色 %s 缺少组别：%s" % (role, group))
                continue
            if not ids:
                problems.append("角色 %s/%s 无成员" % (role, group))
                continue
            for eid in ids:
                if not _is_donghua_exp_id(eid):
                    problems.append("角色 %s/%s 成员 id 非法：%r" % (role, group, eid))
                    continue
                if eid in seen_ids:
                    problems.append("角色 %s 成员重复：%s" % (role, eid))
                    continue
                seen_ids.add(eid)
                ok, reason, item = _store.validate_selection(
                    data_dir, eid, allow_unfinished=allow_unfinished
                )
                item_dict = item if isinstance(item, dict) else {}
                if not ok:
                    label = item_dict.get("label")
                    name = "%s（%s）" % (eid, label) if label else eid
                    if reason == "provisional_needs_confirm":
                        problems.append(
                            "成员需确认（provisional）：%s，位置 %s/%s" % (name, role, group)
                        )
                    elif reason == "incomplete":
                        problems.append(
                            "成员数据不完整（incomplete）：%s，位置 %s/%s" % (name, role, group)
                        )
                    elif reason == "not_found":
                        problems.append(
                            "成员不存在：%s，位置 %s/%s" % (eid, role, group)
                        )
                    elif reason == "invalid_experiment_id":
                        problems.append(
                            "成员 id 非法：%s，位置 %s/%s" % (eid, role, group)
                        )
                    else:
                        problems.append(
                            "成员不可用（%s）：%s，位置 %s/%s" % (reason, name, role, group)
                        )
                    continue
                exp_types = item_dict.get("types") if isinstance(item_dict.get("types"), list) else []
                if expected_type not in exp_types:
                    problems.append(
                        "成员类型与角色不符（%s 需要 %s，实际 %s）：%s"
                        % (role, expected_type, exp_types, eid)
                    )
                    continue
                entry = dict(item_dict)
                entry["experiment_id"] = item_dict.get("experiment_id") or eid
                entry["role"] = role
                entry["group"] = group
                resolved_roles[role][group].append(entry)
                counts[role] += 1
                if reason == "provisional_allowed" or item_dict.get("status") == "provisional":
                    unfinished.add(eid)

    if problems:
        return False, "校验失败：" + "；".join(problems), None
    resolved = {
        "schema_version": SCHEMA_VERSION,
        "set_id": payload.get("id"),
        "device_id": payload.get("device_id"),
        "status": payload.get("status"),
        "sha256": set_sha256(payload),
        "groups": payload.get("groups") if isinstance(payload.get("groups"), dict) else {},
        "params": payload.get("params") if isinstance(payload.get("params"), dict) else {},
        "roles": resolved_roles,
        "unfinished": sorted(unfinished),
    }
    msg = "校验通过：CV %d / EIS %d / LSV %d（共 %d）" % (
        counts["cv"], counts["eis"], counts["lsv"], sum(counts.values())
    )
    if unfinished:
        msg += "；含 provisional 未完成确认 %d 项" % len(unfinished)
    return True, msg, resolved


def _load_report_datasets():
    """只读加载 A6 的 report_datasets（复用其 dataset_id/圈数解析）。"""
    try:
        import report_datasets
        return report_datasets
    except Exception:
        return None


def _resolve_neware_item(data_dir, dataset_id):
    """查新威数据集目录项（复用 report_datasets；缺失/失败返回 (None, err)）。"""
    rd = _load_report_datasets()
    if rd is None:
        return None, "module_error"
    root = Path(data_dir)
    try:
        items = rd.catalog(root, None)
    except Exception:
        items = []
    for item in items:
        if isinstance(item, dict) and item.get("dataset_id") == dataset_id:
            return item, None
    try:
        item = rd.find(root, dataset_id)
    except Exception:
        item = None
    if isinstance(item, dict):
        return item, None
    return None, "not_found"


def _validate_neware(data_dir, payload, allow_unfinished):
    roles = payload.get("roles") or {}
    problems = []
    resolved_roles = {}
    unfinished = []

    for role in NEWARE_ROLES:
        role_label = NEWARE_ROLE_LABELS.get(role, role)
        if role not in roles:
            problems.append("roles 缺少角色：%s（%s）" % (role, role_label))
            continue
        dataset_id = _role_dataset_id(roles.get(role))
        if not dataset_id:
            problems.append("角色 %s（%s）缺少 dataset_id" % (role, role_label))
            continue
        item, err = _resolve_neware_item(data_dir, dataset_id)
        if err == "module_error":
            problems.append(
                "无法加载数据集目录模块，不能校验新威数据集：%s" % dataset_id
            )
            continue
        if item is None:
            problems.append(
                "角色 %s（%s）数据集不存在：%s" % (role, role_label, dataset_id)
            )
            continue
        if item.get("dir_exists") is False:
            problems.append(
                "角色 %s（%s）数据集目录不存在：%s" % (role, role_label, dataset_id)
            )
            continue
        cycles = item.get("cycles")
        if cycles is None:
            problems.append(
                "角色 %s（%s）圈数未知：%s" % (role, role_label, dataset_id)
            )
            continue
        if isinstance(cycles, bool):
            problems.append(
                "角色 %s（%s）圈数非法：%s" % (role, role_label, dataset_id)
            )
            continue
        try:
            cycles_int = int(cycles)
        except (TypeError, ValueError):
            problems.append(
                "角色 %s（%s）圈数非法：%s" % (role, role_label, dataset_id)
            )
            continue
        if cycles_int <= 0:
            problems.append(
                "角色 %s（%s）圈数为 %d（必须 >0）：%s"
                % (role, role_label, cycles_int, dataset_id)
            )
            continue
        is_unfinished = bool(item.get("unfinished"))
        if is_unfinished and not allow_unfinished:
            problems.append(
                "角色 %s（%s）数据集未完成，需确认：%s"
                % (role, role_label, dataset_id)
            )
            continue
        entry = dict(item)
        entry["role"] = role
        resolved_roles[role] = entry
        if is_unfinished:
            unfinished.append(dataset_id)

    if problems:
        return False, "校验失败：" + "；".join(problems), None
    resolved = {
        "schema_version": SCHEMA_VERSION,
        "set_id": payload.get("id"),
        "device_id": payload.get("device_id"),
        "status": payload.get("status"),
        "sha256": set_sha256(payload),
        "groups": payload.get("groups") if isinstance(payload.get("groups"), dict) else {},
        "params": payload.get("params") if isinstance(payload.get("params"), dict) else {},
        "roles": resolved_roles,
        "unfinished": sorted(set(unfinished)),
    }
    msg = "校验通过：新威四角色齐全（a/b/c/d），圈数均 >0"
    if unfinished:
        msg += "；含未完成确认 %d 项" % len(set(unfinished))
    return True, msg, resolved


def validate_set(data_dir, set_id_or_payload, device_id=None, *, allow_unfinished=False):
    """校验报告集是否可用于生成报告，返回 ``(ok, msg, resolved)``。

    - ``set_id_or_payload`` 可为 set_id 或 report-set payload（便于页面/测试校验草稿）。
    - 东华：必须 confirmed；每角色×组别非空；成员必须存在、类型匹配角色、
      状态 ready（provisional 仅 allow_unfinished=True；incomplete 一律拒绝）。
    - 新威：必须 confirmed；roles 四角色 a/b/c/d 齐全且各 1 个 dataset_id、
      数据集存在、圈数 >0；未完成数据集仅 allow_unfinished=True。
    - 失败时 resolved 为 None；成功时返回展开后的成员详情（含 sha256）。
    """
    if isinstance(set_id_or_payload, dict):
        payload = set_id_or_payload
        error = _top_level_error(payload)
        if error:
            return False, "报告集结构不合法：" + error, None
    elif isinstance(set_id_or_payload, str):
        set_id = set_id_or_payload
        if not _is_safe_set_id(set_id):
            return False, "非法 set_id：%r" % (set_id,), None
        payload = get_set(data_dir, set_id)
        if payload is None:
            return False, "报告集不存在或损坏：%s" % set_id, None
    else:
        return False, "报告集参数必须是 set_id 或 payload 对象", None

    if device_id is not None and payload.get("device_id") != device_id:
        return False, "报告集 device_id 不匹配：期望 %s，实际 %s" % (
            device_id, payload.get("device_id")
        ), None

    status = payload.get("status")
    if status == "draft":
        return False, "报告集仍为草稿（draft），需先确认保存为 confirmed 后才能生成报告", None
    if status != "confirmed":
        return False, "报告集状态非法：%r（只允许 confirmed 用于报告）" % (status,), None

    dev = payload.get("device_id")
    if dev == DONGHUA_DEVICE_ID:
        return _validate_donghua(data_dir, payload, allow_unfinished)
    if isinstance(dev, str) and dev.startswith("neware_"):
        return _validate_neware(data_dir, payload, allow_unfinished)
    return False, "不支持的设备：%s" % dev, None


# ------------------------------ CLI ------------------------------

def _default_data_dir() -> str:
    try:
        import paths
        return str(paths.DATA_DIR)
    except Exception:
        return "runtime/data"


def _print_draft_preview(draft, data_dir) -> None:
    labels = {}
    try:
        for row in _store.list_experiments(data_dir):
            if isinstance(row, dict) and row.get("experiment_id"):
                labels[row["experiment_id"]] = str(row.get("label") or "")
    except Exception:
        labels = {}
    roles = draft.get("roles") if isinstance(draft.get("roles"), dict) else {}
    total = 0
    for role in DONGHUA_ROLES:
        role_obj = roles.get(role) if isinstance(roles.get(role), dict) else {}
        exp_ids = role_obj.get("experimental") if isinstance(role_obj.get("experimental"), list) else []
        ctl_ids = role_obj.get("control") if isinstance(role_obj.get("control"), list) else []
        count = len(exp_ids) + len(ctl_ids)
        total += count
        print("%s: %d（experimental %d / control %d）" % (
            role.upper(), count, len(exp_ids), len(ctl_ids)
        ))
        for group, ids in (("experimental", exp_ids), ("control", ctl_ids)):
            for eid in ids:
                print("  %s.%s  %s  %s" % (role, group, eid, labels.get(eid, "")))
    print("总计: %d" % total)
    missing = draft.get("missing") if isinstance(draft.get("missing"), list) else []
    warnings = draft.get("warnings") if isinstance(draft.get("warnings"), list) else []
    print("missing: %d" % len(missing))
    for item in missing:
        if isinstance(item, dict):
            print("  - %s/%s %s（%s）" % (
                item.get("role"), item.get("group"),
                item.get("experiment") or item.get("experiment_id"),
                item.get("reason"),
            ))
    print("warnings: %d" % len(warnings))
    for text in warnings:
        print("  - %s" % text)
    params = draft.get("params") if isinstance(draft.get("params"), dict) else {}
    print("params: " + json.dumps(params, ensure_ascii=False, sort_keys=True))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="report_sets.py",
        description="报告数据集组：草稿生成 / 查看 / 校验（只写 <data-dir>/report_sets）",
    )
    sub = parser.add_subparsers(dest="command")

    p_draft = sub.add_parser("draft", help="从旧配置生成 dh_pbsf_compare 草稿（默认仅预览）")
    p_draft.add_argument("--data-dir", default=None)
    p_draft.add_argument("--source", default=SOURCE_CONFIG_REL)
    p_draft.add_argument("--save", action="store_true", help="写入 report_sets/dh_pbsf_compare.json（仍为 draft）")
    p_draft.add_argument("--force", action="store_true", help="允许覆盖已存在的 confirmed 报告集")

    p_show = sub.add_parser("show", help="打印报告集 JSON")
    p_show.add_argument("set_id")
    p_show.add_argument("--data-dir", default=None)

    p_val = sub.add_parser("validate", help="校验报告集是否可用于报告")
    p_val.add_argument("set_id")
    p_val.add_argument("--data-dir", default=None)
    p_val.add_argument("--device-id", default=None)
    p_val.add_argument("--allow-unfinished", action="store_true")

    args = parser.parse_args(argv)
    data_dir = args.data_dir or _default_data_dir()

    if args.command == "draft":
        try:
            draft = draft_donghua_set(data_dir, args.source)
        except (OSError, ValueError) as exc:
            print("生成草稿失败：%s" % exc, file=sys.stderr)
            return 2
        _print_draft_preview(draft, data_dir)
        set_id = draft["id"]
        if args.save:
            existing = get_set(data_dir, set_id)
            if existing is not None and existing.get("status") == "confirmed" and not args.force:
                print(
                    "拒绝覆盖：%s 已存在且状态为 confirmed（如需覆盖请加 --force）" % set_id,
                    file=sys.stderr,
                )
                return 2
            try:
                saved = save_set(data_dir, draft)
            except (OSError, ValueError) as exc:
                print("保存失败：%s" % exc, file=sys.stderr)
                return 2
            target = Path(data_dir) / REPORT_SETS_DIRNAME / (set_id + ".json")
            print("已保存草稿：%s（sha256=%s）" % (target, set_sha256(saved)))
        else:
            print("（预览未落盘；加 --save 可保存为 draft）")
        return 0

    if args.command == "show":
        payload = get_set(data_dir, args.set_id)
        if payload is None:
            print("报告集不存在或损坏：%s" % args.set_id, file=sys.stderr)
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "validate":
        ok, msg, resolved = validate_set(
            data_dir, args.set_id, args.device_id, allow_unfinished=args.allow_unfinished
        )
        if ok:
            print("OK: " + msg)
            print(json.dumps(resolved, ensure_ascii=False, indent=2))
            return 0
        print("FAIL: " + msg)
        return 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
