#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合 / 单设备分析报告：选择校验、任务起停、状态、锁、取消与报告服务。

契约见 ``00_开发总方案.md`` §2.8 / §2.9（含 M3 落地澄清）。本模块**不做算数/图表/
模板渲染**（由 ``app/fusion_report_build.py`` 子进程负责），只负责：
  * 校验 1–2 设备槽位与报告数据集组（只读调用 ``report_sets``）并展开成员快照；
  * 写 ``<data_dir>/reports/fusion/<job_id>/inputs.json`` 与初始 ``state.json``；
  * 启动构建子进程（``--job-dir <dir> --data-dir <dir>``，可选 ``--mock-ai``）；
  * 读 ``state.json`` / ``build.log`` 增量（``status``）、摘要（``get_job``/``list_jobs``）；
  * 并发锁（``state.lock``）与旧四角色 SOH 运行互查（只读 ``reports_service``）；
  * 取消（按 pid 与命令行核对后仅终止该 pid，绝不按命令行模糊杀进程）；
  * 读取 ``report.html`` 供 console 打开/下载。

对外函数（00 §2.8 跨模块契约）：
  ``start_job(data_dir, payload, *, confirm_unfinished=False, spawn=None) -> dict``
  ``status(data_dir, job_id, since=0) -> dict``
  ``cancel(data_dir, job_id, ...) -> dict``
  ``get_job(data_dir, job_id) -> dict | None``
  ``serve_report(data_dir, job_id, download=False) -> dict``
  ``list_jobs(data_dir) -> list[dict]``
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import report_sets

SCHEMA_VERSION = "fusion-inputs/1.0"
NEWARE_DEVICE_ID = "neware_bts_188"
DONGHUA_DEVICE_ID = "donghua_dh7006b"
SUPPORTED_DEVICE_IDS = (NEWARE_DEVICE_ID, DONGHUA_DEVICE_ID)
DEVICE_LABELS = {
    NEWARE_DEVICE_ID: "新威 BTS 8 通道",
    DONGHUA_DEVICE_ID: "东华 DH7006B",
}
UNSUPPORTED_REASONS = {
    "neware_bts_214": "新威 214（80 通道）本期不支持统一报告生成（无支持组合），不能用于生成报告。",
}
STAGES = ["validate", "inputs", "compute", "figures", "sections", "ai", "validate", "render"]
REPORT_TYPES = {
    "fusion": "融合报告",
    "single_neware": "单设备分析报告（新威）",
    "single_donghua": "单设备分析报告（东华）",
}
TZ_OFFSET = timezone(timedelta(hours=8))
_JOB_ID_RE = re.compile(r"^fj-[0-9A-Za-z_-]{4,80}$")
BUILD_SCRIPT_NAME = "fusion_report_build.py"
BUILD_SCRIPT = Path(__file__).resolve().with_name(BUILD_SCRIPT_NAME)

# 报告参数冻结字段表（00 §2.8 M3 澄清；key 不改名，A7 模板/校验共用）
PARAM_DEFAULTS = {
    "report_title": "PBSF电化学性能 多源数据融合分析报告",
    "report_subtitle": "新威电池测试数据×东华电化学测试数据",
    "experimental_label": "1 wt% PBSF",
    "control_label": "STD",
    "active_mass_mg": 2.0,
    "area_cm2": 1.0,
    "nominal_capacity_mah_g": 300.0,
    "voltage_window_v": [0.01, 2.0],
    "c_rate_def": "1C=300 mA/g",
    "n_cv": 1,
    "n_eis": 2,
    "n_lsv": 3,
    "cv_scan": {
        "rates_mv_s": [0.1, 0.2, 0.4, 0.6, 0.8, 1.0],
        "window_v": [0.01, 2.0],
    },
    "eis_params": {"freq_hz": [0.01, 100000], "amplitude_mv": 5},
    "lsv_params": {"rate_mv_s": 0.5},
    "temperature": "25 ℃",
    "cell": "CR2032 扣式电池",
    "separator": "Celgard 2400 隔膜",
    "collector": "铜箔",
}
PARAM_TYPES = {
    "report_title": "text",
    "report_subtitle": "text",
    "experimental_label": "text",
    "control_label": "text",
    "active_mass_mg": "number",
    "area_cm2": "number",
    "nominal_capacity_mah_g": "number",
    "voltage_window_v": "json",
    "c_rate_def": "text",
    "n_cv": "int",
    "n_eis": "int",
    "n_lsv": "int",
    "cv_scan": "json",
    "eis_params": "json",
    "lsv_params": "json",
    "temperature": "text",
    "cell": "text",
    "separator": "text",
    "collector": "text",
}
PARAM_FIELD_LABELS = {
    "report_title": "报告主标题",
    "report_subtitle": "报告副标题",
    "experimental_label": "实验组标签",
    "control_label": "对照组标签",
    "active_mass_mg": "活性物质质量 (mg)",
    "area_cm2": "电极面积 (cm²)",
    "nominal_capacity_mah_g": "标称容量 (mAh/g)",
    "voltage_window_v": "电压窗口 (V)",
    "c_rate_def": "倍率定义",
    "n_cv": "CV 重复数 n",
    "n_eis": "EIS 重复数 n",
    "n_lsv": "LSV 重复数 n",
    "cv_scan": "CV 扫描参数 (JSON)",
    "eis_params": "EIS 参数 (JSON)",
    "lsv_params": "LSV 参数 (JSON)",
    "temperature": "温度",
    "cell": "电池类型",
    "separator": "隔膜",
    "collector": "集流体",
}
PARAM_SOURCE_LABELS = {
    "from_set": "数据集配置",
    "default": "默认假设",
    "user": "用户提供",
}
# 公开别名（页面/测试可用）
PARAM_DEFAULTS_KEYS = tuple(PARAM_DEFAULTS.keys())


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(TZ_OFFSET).isoformat(timespec="seconds")


def _fusion_root(data_dir) -> Path:
    return Path(data_dir) / "reports" / "fusion"


def _is_safe_job_id(job_id) -> bool:
    if not isinstance(job_id, str):
        return False
    if ".." in job_id:
        return False
    return bool(_JOB_ID_RE.match(job_id))


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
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


def _read_json_file(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, TypeError):
        return None


def _pid_alive(pid) -> bool:
    """只做探活、无副作用。Windows 用 GetExitCodeProcess 问内核。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return _pid_alive_win(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _pid_alive_win(pid: int) -> bool:
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:  # noqa: BLE001
        return False
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# 报告参数：from_set / default / user
# ---------------------------------------------------------------------------

def set_param_overlay(set_payload) -> dict:
    """从一个 report-set payload 提取报告参数表单的 from_set 覆盖值。"""
    out = {}
    if not isinstance(set_payload, dict):
        return out
    params = set_payload.get("params") if isinstance(set_payload.get("params"), dict) else {}
    groups = set_payload.get("groups") if isinstance(set_payload.get("groups"), dict) else {}
    for group_key, field in (("experimental", "experimental_label"),
                             ("control", "control_label")):
        group_obj = groups.get(group_key)
        if isinstance(group_obj, dict):
            label = group_obj.get("label")
            if isinstance(label, str) and label.strip():
                out[field] = label.strip()
    if "active_mass_mg" in params:
        out["active_mass_mg"] = params["active_mass_mg"]
    if "area_cm2" in params:
        out["area_cm2"] = params["area_cm2"]
    if "nominal_capacity_mah_g" in params:
        out["nominal_capacity_mah_g"] = params["nominal_capacity_mah_g"]
        try:
            out["c_rate_def"] = "1C=%g mA/g" % float(params["nominal_capacity_mah_g"])
        except (TypeError, ValueError):
            pass
    if "cv_window_v" in params:
        out["voltage_window_v"] = params["cv_window_v"]
    rates = params.get("cv_rates_mv_s")
    window = params.get("cv_window_v")
    if isinstance(rates, list) or isinstance(window, list):
        cv_scan = {}
        if isinstance(rates, list):
            cv_scan["rates_mv_s"] = rates
        if isinstance(window, list):
            cv_scan["window_v"] = window
        if cv_scan:
            out["cv_scan"] = cv_scan
    eis = {}
    if "eis_freq_hz" in params:
        eis["freq_hz"] = params["eis_freq_hz"]
    if "eis_amplitude_mv" in params:
        eis["amplitude_mv"] = params["eis_amplitude_mv"]
    if eis:
        out["eis_params"] = eis
    if "lsv_rate_mv_s" in params:
        out["lsv_params"] = {"rate_mv_s": params["lsv_rate_mv_s"]}
    for field in PARAM_DEFAULTS:
        if field not in out and field in params:
            out[field] = params[field]
    return copy.deepcopy(out)


def from_set_values(set_payloads) -> dict:
    """按设备顺序合并 from_set 覆盖值（先出现的优先）。"""
    merged = {}
    for payload in set_payloads or []:
        if not payload:
            continue
        for key, value in set_param_overlay(payload).items():
            if key not in merged:
                merged[key] = value
    return merged


def _coerce_param(field, value):
    kind = PARAM_TYPES.get(field)
    if kind == "float":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip():
            try:
                return float(value.strip())
            except ValueError:
                return value
        return value
    if kind == "int":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip():
            try:
                return int(float(value.strip()))
            except ValueError:
                return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value
    if kind == "json":
        if isinstance(value, str) and value.strip():
            try:
                return json.loads(value)
            except ValueError:
                return value
        return value
    return value


def resolve_params(set_payloads, user_params=None) -> dict:
    """生成 ``inputs.json.params``：每个冻结字段 ``{value, source}``。

    source 推断：未传且组有 → from_set；未传且组无 → default；
    用户传了值 → 等于组值 → from_set，等于默认值 → default，否则 user。
    """
    overlay = from_set_values(set_payloads)
    user = user_params if isinstance(user_params, dict) else {}
    out = {}
    for field, default in PARAM_DEFAULTS.items():
        default_val = copy.deepcopy(default)
        has_set = field in overlay
        set_val = copy.deepcopy(overlay.get(field)) if has_set else None
        has_user = field in user and user.get(field) is not None
        if has_user:
            raw = user.get(field)
            if isinstance(raw, dict) and "value" in raw:
                raw = raw.get("value")
            val = _coerce_param(field, copy.deepcopy(raw))
            if has_set and val == set_val:
                source = "from_set"
            elif val == default_val:
                source = "default"
            else:
                source = "user"
        elif has_set:
            val = set_val
            source = "from_set"
        else:
            val = default_val
            source = "default"
        out[field] = {"value": val, "source": source}
    return out


# ---------------------------------------------------------------------------
# 选择校验与展开
# ---------------------------------------------------------------------------

def _normalize_neware_roles(slot: dict):
    roles_raw = slot.get("roles") if isinstance(slot, dict) else None
    if roles_raw is None:
        return None
    if not isinstance(roles_raw, dict):
        return None
    out = {}
    for role in report_sets.NEWARE_ROLES:
        value = roles_raw.get(role)
        did = None
        if isinstance(value, str):
            did = value.strip() or None
        elif isinstance(value, dict):
            inner = value.get("dataset_id")
            if isinstance(inner, str) and inner.strip():
                did = inner.strip()
        if did:
            out[role] = {"dataset_id": did}
    return out


def _roles_equal(left, right) -> bool:
    def _norm(value):
        result = {}
        if not isinstance(value, dict):
            return result
        for role in report_sets.NEWARE_ROLES:
            item = value.get(role)
            did = None
            if isinstance(item, str):
                did = item.strip() or None
            elif isinstance(item, dict):
                inner = item.get("dataset_id")
                if isinstance(inner, str) and inner.strip():
                    did = inner.strip()
            if did:
                result[role] = did
        return result
    return _norm(left) == _norm(right)


def _neware_payload_for_roles(data_dir: Path, roles: dict):
    """为未保存的新威四角色选择派生稳定的 ``neware_<id>`` 组（不写盘）。

    返回 ``(payload, auto_save_payload_or_None)``：
      * 同 id 已存在且角色相同 → 复用已有组（auto_save=None，不覆盖）；
      * 同 id 已存在但角色不同（极小概率哈希撞车）→ 加后缀避免覆盖。
    """
    base_key = "|".join(
        "%s=%s" % (role, (roles.get(role) or {}).get("dataset_id") or "")
        for role in report_sets.NEWARE_ROLES
    )
    digest = hashlib.sha1(base_key.encode("utf-8")).hexdigest()[:10]
    base_id = "neware_" + digest

    def _build(set_id: str) -> dict:
        return {
            "schema_version": report_sets.SCHEMA_VERSION,
            "id": set_id,
            "device_id": NEWARE_DEVICE_ID,
            "name": "新威四角色组（自选 a/b/c/d）",
            "status": "confirmed",
            "groups": {
                role: {"label": report_sets.NEWARE_ROLE_LABELS.get(role, role)}
                for role in report_sets.NEWARE_ROLES
            },
            "roles": copy.deepcopy(roles),
            "params": {},
            "updated_at": _now_iso(),
        }

    existing = report_sets.get_set(data_dir, base_id)
    if existing is not None:
        if _roles_equal(existing.get("roles"), roles):
            return existing, None
        for i in range(1, 100):
            cand = "%s-%d" % (base_id, i)
            found = report_sets.get_set(data_dir, cand)
            if found is None:
                payload = _build(cand)
                return payload, payload
            if _roles_equal(found.get("roles"), roles):
                return found, None
        raise ValueError("无法为新威四角色组分配唯一的 set_id")
    payload = _build(base_id)
    return payload, payload


def _prepare_device(data_dir: Path, device_id: str, slot: dict, *,
                    confirm_unfinished: bool, label: str) -> dict:
    set_id = slot.get("set_id")
    set_id = set_id.strip() if isinstance(set_id, str) else ""
    auto_save = None
    if device_id == DONGHUA_DEVICE_ID:
        if not set_id:
            return {
                "ok": False,
                "msg": "%s：请选择一个东华报告数据集组（没有时可先生成草稿并预览，保存为 confirmed）。" % label,
            }
        payload = report_sets.get_set(data_dir, set_id)
        if payload is None:
            return {"ok": False, "msg": "%s：东华报告集不存在或损坏：%s" % (label, set_id)}
        if payload.get("device_id") != device_id:
            return {
                "ok": False,
                "msg": "%s：报告集 %s 属于设备 %s，不能用于 %s。"
                       % (label, set_id, payload.get("device_id"), device_id),
            }
    else:
        if set_id:
            payload = report_sets.get_set(data_dir, set_id)
            if payload is None:
                return {"ok": False, "msg": "%s：新威报告组不存在或损坏：%s" % (label, set_id)}
            if payload.get("device_id") != device_id:
                return {
                    "ok": False,
                    "msg": "%s：报告集 %s 属于设备 %s，不能用于 %s。"
                           % (label, set_id, payload.get("device_id"), device_id),
                }
        else:
            roles = _normalize_neware_roles(slot)
            if roles is None:
                return {
                    "ok": False,
                    "msg": "%s：请为新威四角色选择具体数据集，或沿用已保存的新威组。" % label,
                }
            try:
                payload, auto_save = _neware_payload_for_roles(data_dir, roles)
            except ValueError as exc:
                return {"ok": False, "msg": "%s：%s" % (label, exc)}

    ok, msg, resolved = report_sets.validate_set(
        data_dir, payload, device_id=device_id, allow_unfinished=confirm_unfinished)
    if not ok:
        if not confirm_unfinished:
            ok_loose, _msg_loose, _resolved_loose = report_sets.validate_set(
                data_dir, payload, device_id=device_id, allow_unfinished=True)
            if ok_loose:
                return {
                    "ok": False,
                    "need_confirm": True,
                    "msg": "%s：%s（确认后将继续生成）" % (label, msg),
                }
        return {"ok": False, "msg": "%s：%s" % (label, msg)}
    sha256 = report_sets.set_sha256(payload)
    if isinstance(resolved, dict) and isinstance(resolved.get("sha256"), str):
        sha256 = resolved["sha256"]
    return {
        "ok": True,
        "device_id": device_id,
        "set_id": payload.get("id"),
        "set_payload": payload,
        "resolved": resolved,
        "sha256": sha256,
        "auto_save": auto_save,
        "label": DEVICE_LABELS.get(device_id, device_id),
    }


def _slot_device_id(slot) -> str:
    if not isinstance(slot, dict):
        return ""
    return str(slot.get("device_id") or "").strip()


def prepare(data_dir, payload, *, confirm_unfinished=False) -> dict:
    """校验并展开槽位选择（**不写任何文件**）。

    返回 ``{ok, msg, need_confirm?, report_type?, devices?, params?, selection?}``。
    """
    data_dir = Path(data_dir)
    if not isinstance(payload, dict):
        return {"ok": False, "msg": "请求参数必须是 JSON 对象。"}
    slot1 = payload.get("device_1")
    slot2 = payload.get("device_2")
    if slot1 is not None and not isinstance(slot1, dict):
        return {"ok": False, "msg": "槽 1 设备格式不对。"}
    if slot2 is not None and not isinstance(slot2, dict):
        return {"ok": False, "msg": "槽 2 设备格式不对。"}
    dev1 = _slot_device_id(slot1)
    dev2 = _slot_device_id(slot2)
    if not dev1:
        return {"ok": False, "msg": "请先选择第一台设备（槽 1 必选）。"}
    if not dev2:
        slot2 = None
    for dev, label in ((dev1, "槽 1"), (dev2, "槽 2")):
        if not dev:
            continue
        if dev in UNSUPPORTED_REASONS:
            return {"ok": False, "msg": "%s：%s" % (label, UNSUPPORTED_REASONS[dev])}
        if dev not in SUPPORTED_DEVICE_IDS:
            return {
                "ok": False,
                "msg": "%s：不支持的报告设备 %s（仅支持 新威 BTS 8 通道 / 东华 DH7006B）。"
                       % (label, dev),
            }
    if dev2 and dev2 == dev1:
        return {
            "ok": False,
            "msg": "槽 1 与槽 2 不能选择同一台设备（%s），请更换第二台设备或只生成单设备报告。"
                   % DEVICE_LABELS.get(dev1, dev1),
        }
    if dev2:
        report_type = "fusion"
    elif dev1 == DONGHUA_DEVICE_ID:
        report_type = "single_donghua"
    else:
        report_type = "single_neware"
    devices = []
    for index, (dev, slot) in enumerate(((dev1, slot1), (dev2, slot2)), 1):
        if not dev:
            continue
        label = "槽 %d（%s）" % (index, DEVICE_LABELS.get(dev, dev))
        result = _prepare_device(
            data_dir, dev, slot, confirm_unfinished=bool(confirm_unfinished), label=label)
        if not result.get("ok"):
            out = {"ok": False, "msg": result.get("msg") or "校验失败"}
            if result.get("need_confirm"):
                out["need_confirm"] = True
            return out
        devices.append(result)
    if not devices:
        return {"ok": False, "msg": "请先选择第一台设备（槽 1 必选）。"}
    params = resolve_params([d["set_payload"] for d in devices], payload.get("params"))
    selection = {}
    for dev in devices:
        selection[dev["device_id"]] = dev["resolved"]
    return {
        "ok": True,
        "msg": "",
        "report_type": report_type,
        "devices": devices,
        "params": params,
        "selection": selection,
    }


def validate_selection(data_dir, payload, *, confirm_unfinished=False) -> dict:
    """校验入口（供页面/测试调用）；返回 ``{ok, msg, need_confirm?, ...}``。"""
    prep = prepare(data_dir, payload, confirm_unfinished=confirm_unfinished)
    if not prep.get("ok"):
        out = {"ok": False, "msg": prep.get("msg") or "校验失败"}
        if prep.get("need_confirm"):
            out["need_confirm"] = True
        return out
    return {
        "ok": True,
        "msg": "校验通过",
        "report_type": prep["report_type"],
        "devices": [
            {
                "device_id": d["device_id"],
                "report_set_id": d["set_id"],
                "report_set_sha256": d["sha256"],
            }
            for d in prep["devices"]
        ],
        "params": prep["params"],
        "selection": prep["selection"],
    }


# ---------------------------------------------------------------------------
# 旧 SOH 互查 / 并发锁 / 任务目录
# ---------------------------------------------------------------------------

def _old_soh_running_msg(data_dir: Path) -> str:
    try:
        import reports_service
        state = reports_service.report_state(Path(data_dir))
    except Exception:  # noqa: BLE001 - 旧流程读不到时不阻断新流程
        return ""
    if isinstance(state, dict) and state.get("state") == "running":
        return "旧四角色 SOH 报告任务正在运行，请稍后再试（等它结束后再生成）。"
    return ""


def _read_lock(lock_path: Path):
    data = _read_json_file(lock_path)
    return data if isinstance(data, dict) else None


def _acquire_lock(fusion_root: Path) -> dict:
    lock_path = fusion_root / "state.lock"
    for _attempt in (0, 1):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            info = _read_lock(lock_path)
            pid = None
            if isinstance(info, dict):
                try:
                    pid = int(info.get("pid"))
                except (TypeError, ValueError):
                    pid = None
            if pid is not None and not _pid_alive(pid):
                try:
                    lock_path.unlink()
                except OSError:
                    return {"ok": False, "msg": "已有报告任务在运行，请稍候。"}
                continue
            if pid is None:
                try:
                    age = time.time() - lock_path.stat().st_mtime
                except OSError:
                    age = 0.0
                if age > 10:
                    try:
                        lock_path.unlink()
                    except OSError:
                        return {"ok": False, "msg": "已有报告任务在运行，请稍候。"}
                    continue
            return {"ok": False, "msg": "已有报告任务在运行，请稍候。"}
        except OSError as exc:
            return {"ok": False, "msg": "无法获取任务锁：%s" % exc}
        try:
            body = json.dumps({"pid": os.getpid(), "created_at": _now_iso()},
                              ensure_ascii=False)
            os.write(fd, body.encode("utf-8"))
        except OSError:
            pass
        finally:
            os.close(fd)
        return {"ok": True, "path": lock_path}
    return {"ok": False, "msg": "已有报告任务在运行，请稍候。"}


def _release_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink()
    except OSError:
        pass


def _read_state_raw(job_dir: Path):
    data = _read_json_file(job_dir / "state.json")
    return data if isinstance(data, dict) else None


def _mark_failed(job_dir: Path, state: dict, error: str) -> dict:
    updated = dict(state)
    updated["state"] = "failed"
    updated["error"] = updated.get("error") or error
    updated["ended_at"] = updated.get("ended_at") or _now_iso()
    try:
        _write_json(job_dir / "state.json", updated)
    except OSError:
        pass
    return updated


def _reconcile_state(job_dir: Path, state: dict) -> dict:
    if state.get("state") != "running":
        return state
    pid = state.get("pid")
    if isinstance(pid, int) and pid > 0 and not _pid_alive(pid):
        return _mark_failed(job_dir, state, "构建进程已退出（未写入完成状态）")
    return state


def _find_running_job(fusion_root: Path):
    if not fusion_root.is_dir():
        return None
    try:
        entries = sorted(fusion_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return None
    for entry in entries:
        if not entry.is_dir() or not _is_safe_job_id(entry.name):
            continue
        state = _read_state_raw(entry)
        if not isinstance(state, dict) or state.get("state") != "running":
            continue
        state = _reconcile_state(entry, state)
        if state.get("state") == "running":
            return entry.name
    return None


def _new_job_id(fusion_root: Path) -> str:
    stamp = datetime.now(TZ_OFFSET).strftime("%Y%m%d-%H%M%S")
    for _ in range(20):
        candidate = "fj-%s-%s" % (stamp, uuid.uuid4().hex[:4])
        if not (fusion_root / candidate).exists():
            return candidate
    return "fj-%s-%s" % (stamp, uuid.uuid4().hex[:8])


def _device_entry(device: dict) -> dict:
    return {
        "device_id": device["device_id"],
        "report_set_id": device["set_id"],
        "report_set_sha256": device["sha256"],
    }


def _build_inputs(job_id: str, created_at: str, prep: dict) -> dict:
    devices = prep["devices"]
    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": job_id,
        "created_at": created_at,
        "report_type": prep["report_type"],
        "device_1": _device_entry(devices[0]),
        "device_2": _device_entry(devices[1]) if len(devices) > 1 else None,
        "params": prep["params"],
        "selection": prep["selection"],
    }


def _mock_ai_enabled(payload) -> bool:
    env = os.environ.get("BATTERYLAB_FUSION_MOCK_AI", "").strip().lower()
    if env in ("1", "true", "yes"):
        return True
    if isinstance(payload, dict):
        value = payload.get("mock_ai")
        if value is True or value == 1:
            return True
        if isinstance(value, str) and value.strip().lower() in ("1", "true", "yes"):
            return True
    return False


def _build_command(job_dir: Path, data_dir: Path, payload) -> list:
    cmd = [
        sys.executable,
        str(BUILD_SCRIPT),
        "--job-dir",
        str(job_dir),
        "--data-dir",
        str(data_dir),
    ]
    if _mock_ai_enabled(payload):
        cmd.append("--mock-ai")
    return cmd


def _spawn_default(cmd, cwd=None, log_path=None):
    """默认真实启动子进程：stdout/stderr 追加到 ``build.log``，不 wait。"""
    log_fh = None
    if log_path is not None:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = open(log_path, "ab")
    try:
        kwargs = {
            "cwd": cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": log_fh if log_fh is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
        }
        if os.name != "nt":
            kwargs["start_new_session"] = True
        return subprocess.Popen(cmd, **kwargs)
    finally:
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def start_job(data_dir, payload, *, confirm_unfinished=False, spawn=None) -> dict:
    """校验 → 锁 → 写 inputs/state → 启动构建子进程。"""
    data_dir = Path(data_dir)
    if not isinstance(payload, dict):
        return {"ok": False, "msg": "请求参数必须是 JSON 对象。"}
    if not confirm_unfinished:
        raw_flag = payload.get("confirm_unfinished")
        if raw_flag is True or raw_flag == 1:
            confirm_unfinished = True
        elif isinstance(raw_flag, str) and raw_flag.strip().lower() in ("1", "true", "yes"):
            confirm_unfinished = True
    prep = prepare(data_dir, payload, confirm_unfinished=bool(confirm_unfinished))
    if not prep.get("ok"):
        out = {"ok": False, "msg": prep.get("msg") or "校验失败"}
        if prep.get("need_confirm"):
            out["need_confirm"] = True
        return out

    old_msg = _old_soh_running_msg(data_dir)
    if old_msg:
        return {"ok": False, "msg": old_msg}

    fusion_root = _fusion_root(data_dir)
    active = _find_running_job(fusion_root)
    if active:
        return {
            "ok": False,
            "msg": "已有报告任务在运行（%s），请稍候或等待其完成。" % active,
        }
    try:
        fusion_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "msg": "无法创建任务目录：%s" % exc}
    lock = _acquire_lock(fusion_root)
    if not lock.get("ok"):
        return {"ok": False, "msg": lock.get("msg") or "已有报告任务在运行，请稍候。"}
    lock_path = lock["path"]
    try:
        active = _find_running_job(fusion_root)
        if active:
            return {
                "ok": False,
                "msg": "已有报告任务在运行（%s），请稍候或等待其完成。" % active,
            }
        for dev in prep["devices"]:
            if dev.get("auto_save") is not None:
                try:
                    report_sets.save_set(data_dir, dev["auto_save"])
                except (ValueError, OSError) as exc:
                    return {"ok": False, "msg": "保存新威报告组失败：%s" % exc}
        job_id = _new_job_id(fusion_root)
        job_dir = fusion_root / job_id
        try:
            job_dir.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            return {"ok": False, "msg": "创建任务目录失败：%s" % exc}
        created_at = _now_iso()
        inputs = _build_inputs(job_id, created_at, prep)
        state = {
            "job_id": job_id,
            "state": "running",
            "stage": STAGES[0],
            "stages": list(STAGES),
            "started_at": created_at,
            "ended_at": None,
            "pid": None,
            "error": None,
            "report_type": prep["report_type"],
        }
        log_path = job_dir / "build.log"
        try:
            _write_json(job_dir / "inputs.json", inputs)
            _write_json(job_dir / "state.json", state)
            if not log_path.exists():
                log_path.touch()
        except OSError as exc:
            msg = "写入任务文件失败：%s" % exc
            _mark_failed(job_dir, state, msg)
            return {"ok": False, "msg": msg}
        cmd = _build_command(job_dir, data_dir, payload)
        try:
            proc = (spawn or _spawn_default)(
                cmd, cwd=str(_repo_root()), log_path=log_path)
            pid = getattr(proc, "pid", None)
            if pid is None and isinstance(proc, dict):
                pid = proc.get("pid")
        except Exception as exc:  # noqa: BLE001
            msg = "启动构建进程失败：%s" % exc
            state["state"] = "failed"
            state["error"] = msg
            state["ended_at"] = _now_iso()
            _mark_failed(job_dir, state, msg)
            return {"ok": False, "msg": msg}
        state["pid"] = pid
        try:
            _write_json(job_dir / "state.json", state)
        except OSError as exc:
            msg = "写入任务状态失败：%s" % exc
            _mark_failed(job_dir, state, msg)
            return {"ok": False, "msg": msg}
        return {"ok": True, "job_id": job_id, "msg": "报告任务已开始（%s）。" % job_id}
    finally:
        _release_lock(lock_path)


# ---------------------------------------------------------------------------
# 状态 / 摘要 / 报告服务
# ---------------------------------------------------------------------------

def _read_log_lines(path: Path) -> list:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    text = raw.decode("utf-8", "replace")
    return text.splitlines()


def status(data_dir, job_id, since=0) -> dict:
    data_dir = Path(data_dir)
    job_id = str(job_id or "").strip()
    if not _is_safe_job_id(job_id):
        return {"ok": False, "msg": "任务不存在。"}
    job_dir = _fusion_root(data_dir) / job_id
    if not job_dir.is_dir():
        return {"ok": False, "msg": "任务不存在。"}
    state = _read_state_raw(job_dir)
    if not isinstance(state, dict):
        return {"ok": False, "msg": "任务状态文件缺失或损坏。"}
    state = _reconcile_state(job_dir, state)
    try:
        start = int(since)
    except (TypeError, ValueError):
        start = 0
    if start < 0:
        start = 0
    lines = _read_log_lines(job_dir / "build.log")
    if start > len(lines):
        start = len(lines)
    state_name = str(state.get("state") or "")
    return {
        "ok": True,
        "job_id": job_id,
        "state": state_name,
        "stage": state.get("stage"),
        "lines": lines[start:],
        "next": len(lines),
        "done": state_name in ("done", "failed", "cancelled"),
        "error": state.get("error"),
    }


def _proc_cmdline(pid, proc="/proc"):
    """读取进程命令行参数列表；读不到返回 None（Windows/无权限）。"""
    try:
        raw = Path(proc, str(int(pid)), "cmdline").read_bytes()
    except (OSError, ValueError, TypeError):
        return None
    return [part.decode("utf-8", "replace") for part in raw.split(b"\x00") if part]


def _cmdline_is_build(cmdline) -> bool:
    if not isinstance(cmdline, (list, tuple)) or not cmdline:
        return False
    return any(BUILD_SCRIPT_NAME in str(arg) for arg in cmdline)


def _pid_is_build(pid, cmdline=None, proc="/proc") -> bool:
    if cmdline is None:
        cmdline = _proc_cmdline(pid, proc)
    return _cmdline_is_build(cmdline)


def _kill_pid(pid) -> None:
    os.kill(int(pid), signal.SIGTERM)


def cancel(data_dir, job_id, *, _read_cmdline=None, _verify=None, _kill=None,
           _alive=None) -> dict:
    """取消正在运行的任务：核对 pid 与命令行后只终止该 pid。"""
    data_dir = Path(data_dir)
    job_id = str(job_id or "").strip()
    if not _is_safe_job_id(job_id):
        return {"ok": False, "msg": "任务不存在。"}
    job_dir = _fusion_root(data_dir) / job_id
    if not job_dir.is_dir():
        return {"ok": False, "msg": "任务不存在。"}
    state = _read_state_raw(job_dir)
    if not isinstance(state, dict):
        return {"ok": False, "msg": "任务状态文件缺失或损坏。"}
    state_name = str(state.get("state") or "")
    if state_name != "running":
        labels = {"done": "已完成", "failed": "已失败", "cancelled": "已取消"}
        return {
            "ok": False,
            "msg": "任务已结束（%s），无需取消。" % labels.get(state_name, state_name or "未知"),
        }
    try:
        pid = int(state.get("pid") or 0)
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "msg": "任务 pid 读不出来，为安全起见不取消。"}
    if pid <= 1:
        return {"ok": False, "msg": "任务 pid 无效，为安全起见不取消。"}
    alive_fn = _alive or _pid_alive
    try:
        alive = bool(alive_fn(pid))
    except Exception:  # noqa: BLE001
        alive = False
    if not alive:
        _mark_failed(job_dir, state, "构建进程已退出（未写入完成状态）")
        return {"ok": False, "msg": "任务进程已不在运行，无需取消（状态已标记为失败）。"}
    if _verify is not None:
        try:
            verified = bool(_verify(pid))
        except Exception:  # noqa: BLE001
            verified = False
    else:
        reader = _read_cmdline or _proc_cmdline
        try:
            cmdline = reader(pid)
        except Exception:  # noqa: BLE001
            cmdline = None
        if cmdline is None:
            return {
                "ok": False,
                "msg": "无法核对任务进程身份（当前环境读不到进程命令行），为安全起见不取消。",
            }
        verified = _cmdline_is_build(cmdline)
    if not verified:
        return {
            "ok": False,
            "msg": "这个 pid 不是本次融合报告任务（可能已结束或被复用），为安全起见不取消。",
        }
    try:
        (_kill or _kill_pid)(pid)
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "msg": "发送取消信号失败：%s" % exc}
    updated = dict(state)
    updated["state"] = "cancelled"
    updated["ended_at"] = _now_iso()
    updated["error"] = None
    try:
        _write_json(job_dir / "state.json", updated)
    except OSError as exc:
        return {"ok": False, "msg": "已发送取消信号，但写入任务状态失败：%s" % exc}
    try:
        with open(job_dir / "build.log", "a", encoding="utf-8", newline="\n") as fh:
            fh.write("\n[已取消] 任务被用户取消（pid %s）\n" % pid)
    except OSError:
        pass
    return {"ok": True, "msg": "已取消本次报告任务。"}


def get_job(data_dir, job_id):
    data_dir = Path(data_dir)
    job_id = str(job_id or "").strip()
    if not _is_safe_job_id(job_id):
        return None
    job_dir = _fusion_root(data_dir) / job_id
    if not job_dir.is_dir():
        return None
    inputs = _read_json_file(job_dir / "inputs.json")
    state = _read_state_raw(job_dir)
    if not isinstance(inputs, dict) and not isinstance(state, dict):
        return None
    if isinstance(state, dict):
        state = _reconcile_state(job_dir, state)
    else:
        state = {}
    inputs = inputs if isinstance(inputs, dict) else {}
    devices = []
    for key in ("device_1", "device_2"):
        dev = inputs.get(key)
        if not isinstance(dev, dict):
            continue
        did = str(dev.get("device_id") or "")
        devices.append({
            "device_id": did,
            "label": DEVICE_LABELS.get(did, did or "—"),
            "report_set_id": str(dev.get("report_set_id") or ""),
            "report_set_sha256": str(dev.get("report_set_sha256") or ""),
        })
    report_type = str(inputs.get("report_type") or state.get("report_type") or "")
    created_at = str(inputs.get("created_at") or state.get("started_at") or "")
    combo = " × ".join(d["label"] for d in devices)
    date_part = created_at[:10] if created_at else ""
    name = combo or "报告任务"
    if date_part:
        name = "%s · %s" % (name, date_part)
    return {
        "job_id": job_id,
        "name": name,
        "combo": combo,
        "devices": devices,
        "created_at": created_at,
        "started_at": state.get("started_at"),
        "ended_at": state.get("ended_at"),
        "state": str(state.get("state") or "unknown"),
        "stage": state.get("stage"),
        "report_type": report_type,
        "report_type_label": REPORT_TYPES.get(report_type, report_type),
        "error": state.get("error"),
        "has_report": (job_dir / "report.html").is_file(),
    }


def list_jobs(data_dir) -> list:
    root = _fusion_root(data_dir)
    if not root.is_dir():
        return []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    jobs = []
    for entry in entries:
        if not entry.is_dir() or not _is_safe_job_id(entry.name):
            continue
        try:
            job = get_job(data_dir, entry.name)
        except Exception:  # noqa: BLE001 - 坏目录跳过不崩
            job = None
        if job:
            jobs.append(job)
    jobs.sort(key=lambda j: (str(j.get("created_at") or ""), str(j.get("job_id") or "")),
              reverse=True)
    return jobs


def serve_report(data_dir, job_id, download=False) -> dict:
    """读 ``<job_dir>/report.html``；成功返回字节，失败返回 ``{ok:false, msg}``。"""
    data_dir = Path(data_dir)
    job_id = str(job_id or "").strip()
    if not _is_safe_job_id(job_id):
        return {"ok": False, "msg": "报告尚未生成或已删除。", "not_found": True}
    path = _fusion_root(data_dir) / job_id / "report.html"
    if not path.is_file():
        return {"ok": False, "msg": "报告尚未生成或已删除。", "not_found": True}
    try:
        data = path.read_bytes()
    except OSError:
        return {"ok": False, "msg": "报告尚未生成或已删除。", "not_found": True}
    filename = "融合报告_%s.html" % job_id if download else "report.html"
    return {
        "ok": True,
        "bytes": data,
        "content_type": "text/html; charset=utf-8",
        "filename": filename,
        "job_id": job_id,
    }


# ---------------------------------------------------------------------------
# HTTP 适配（console 在统一写认证之后调用；不自行读 body 以外做副作用）
# ---------------------------------------------------------------------------

def read_json_body(h, limit: int = 1024 * 1024):
    try:
        length = int(h.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return None, "请求体长度不合法。"
    if length < 0 or length > limit:
        return None, "请求体过大或长度不合法。"
    raw = h.rfile.read(length) if length > 0 else b""
    if not raw:
        return {}, None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "请求体不是合法的 JSON。"
    if not isinstance(obj, dict):
        return None, "请求体必须是 JSON 对象。"
    return obj, None


def _truthy(value) -> bool:
    if value is True or value == 1:
        return True
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes")


def http_start(h) -> None:
    payload, err = read_json_body(h)
    if err:
        h._json({"ok": False, "msg": err}, 400)
        return
    try:
        result = start_job(
            Path(h.data_dir), payload, confirm_unfinished=_truthy(payload.get("confirm_unfinished")))
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "msg": "启动报告任务失败：%s" % exc}
    h._json(result)


def http_cancel(h) -> None:
    payload, err = read_json_body(h)
    if err:
        h._json({"ok": False, "msg": err}, 400)
        return
    job_id = str(payload.get("id") or "").strip()
    try:
        result = cancel(Path(h.data_dir), job_id)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "msg": "取消任务失败：%s" % exc}
    h._json(result)


def _clean_set_payload(payload: dict) -> dict:
    """剔除草稿辅助键 ``missing``/``warnings``（00 §2.6 补充）。"""
    return {
        key: copy.deepcopy(value)
        for key, value in payload.items()
        if key not in ("missing", "warnings")
    }


def report_sets_save(data_dir, payload) -> dict:
    """``POST /report-sets/save`` 业务：剔除 missing/warnings → 校验 → 保存。"""
    data_dir = Path(data_dir)
    if not isinstance(payload, dict):
        return {"ok": False, "msg": "报告集必须是 JSON 对象。"}
    cleaned = _clean_set_payload(payload)
    if cleaned.get("status") == "confirmed":
        ok, msg, _resolved = report_sets.validate_set(
            data_dir, cleaned, device_id=cleaned.get("device_id"), allow_unfinished=True)
        if not ok:
            return {"ok": False, "msg": msg}
    try:
        saved = report_sets.save_set(data_dir, cleaned)
    except ValueError as exc:
        return {"ok": False, "msg": "报告集校验失败：%s" % exc}
    except OSError as exc:
        return {"ok": False, "msg": "保存报告集失败：%s" % exc}
    return {"ok": True, "set_id": saved.get("id"), "set": saved}


def report_sets_draft(data_dir, payload) -> dict:
    """``POST /report-sets/draft`` 业务：默认只返回草稿预览，不落盘。"""
    data_dir = Path(data_dir)
    payload = payload if isinstance(payload, dict) else {}
    device_id = str(payload.get("device_id") or DONGHUA_DEVICE_ID).strip() or DONGHUA_DEVICE_ID
    if device_id == "donghua":
        device_id = DONGHUA_DEVICE_ID
    if device_id != DONGHUA_DEVICE_ID:
        return {"ok": False, "msg": "只有东华支持生成报告集草稿（device_id=donghua_dh7006b）。"}
    source_rel = getattr(report_sets, "SOURCE_CONFIG_REL", "donghua/datasets/pbsf_compare.json")
    try:
        draft = report_sets.draft_donghua_set(data_dir, source_rel)
    except (ValueError, OSError) as exc:
        return {"ok": False, "msg": "生成草稿失败：%s" % exc}
    if not _truthy(payload.get("save")):
        return {"ok": True, "draft": draft}
    given = payload.get("payload")
    base = copy.deepcopy(given) if isinstance(given, dict) else copy.deepcopy(draft)
    for key in ("schema_version", "id", "device_id", "name", "groups", "params",
                "source_config"):
        if key not in base and key in draft:
            base[key] = copy.deepcopy(draft[key])
    if not base.get("device_id"):
        base["device_id"] = DONGHUA_DEVICE_ID
    base["status"] = "confirmed"
    result = report_sets_save(data_dir, base)
    if result.get("ok"):
        result["draft"] = draft
    return result


def http_report_sets_draft(h) -> None:
    payload, err = read_json_body(h)
    if err:
        h._json({"ok": False, "msg": err}, 400)
        return
    try:
        result = report_sets_draft(Path(h.data_dir), payload)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "msg": "草稿处理失败：%s" % exc}
    h._json(result)


def http_report_sets_save(h) -> None:
    payload, err = read_json_body(h)
    if err:
        h._json({"ok": False, "msg": err}, 400)
        return
    try:
        result = report_sets_save(Path(h.data_dir), payload)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "msg": "保存报告集失败：%s" % exc}
    h._json(result)
