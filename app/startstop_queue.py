#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动/停止的设备命令队列（高风险，独立于低风险四动作）。

为什么单独一条队列：
* start/stop 会改变测试本身；低风险四动作的 60 秒队列不能复用。
* 默认**不使能**：`config/.startstop_enabled` 不存在时，提交和执行都拒绝。
* 真正执行只由 collector（BTS 502 唯一客户端）在主循环里串行做；
  console 只写请求文件，永远不连设备。
* 审计单独写 `runtime/logs/startstop.log`，和低风险 `control.log` 分开。

安全门（提交端 + 执行端各验一次，fail-closed）：
* 通道只认 10-1..10-8；
* start：工步路径必须是 Windows 绝对 `.xml`；条码必填；可带备份目录 + NDA/EXCEL；
* stop/continue/pause：必须带 expectedTestId，执行时与设备当前测试号逐字核对；
* 请求 300 秒未执行即过期，不补执行。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import paths

CHANNELS = ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
            "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8")
ACTIONS = {
    "start": "启动",
    "stop": "停止",
    "continue": "接续",
    "pause": "预约暂停",
}
REQUEST_DIR = "startstop_queue"
RESULT_DIR = "startstop_results"
PARAMS_REL = "start_params.json"
EXPIRES_AFTER_S = 300
MAX_QUEUE = 10
MAX_RESULTS = 50
ID_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
STEP_FILE_RE = re.compile(r"[A-Za-z]:\\[^\r\n<>&]{1,500}\.xml", re.I)
WIN_DIR_RE = re.compile(r"[A-Za-z]:\\[^\r\n<>&]{1,500}")
_DOTDOT_SPLIT_RE = re.compile(r"[\\/]+")


def _has_dotdot_segment(path: str) -> bool:
    """路径里是否含 `..` 段（拒绝 `a\\..\\b`；不误杀 `v1..2` 这类文件名）。"""
    return any(seg == ".." for seg in _DOTDOT_SPLIT_RE.split(path))

ENABLE_FILE = Path(os.environ.get("STARTSTOP_ENABLE_FILE",
                                  str(paths.CONFIG_DIR / ".startstop_enabled")))
AUDIT_LOG = paths.LOGS_DIR / "startstop.log"


class StartStopError(ValueError):
    """安全闸拒绝（通道/动作/参数/使能文件不合规）。"""


class StartStopBusy(RuntimeError):
    """队列已满。"""


def is_enabled(enable_file: Path | None = None) -> bool:
    return (enable_file or ENABLE_FILE).exists()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def make_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def _params(request: dict[str, Any]) -> dict[str, Any]:
    return {key: request[key] for key in
            ("stepFile", "barcode", "backupDir", "fileType", "expectedTestId",
             "batch", "creator", "note", "mass", "capacity", "rateMode")
            if key in request}


def audit(event: str, request: dict[str, Any], **detail: Any) -> None:
    row = {
        "time": _now_iso(),
        "event": event,
        "id": request.get("id"),
        "source": request.get("source"),
        "client": request.get("client"),
        "channel": request.get("channel"),
        "action": request.get("action"),
        "params": _params(request),
        **detail,
    }
    AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _file_type(value: Any) -> int:
    key = str(value if value is not None else "nda").strip().lower()
    if key in ("nda", "0"):
        return 0
    if key in ("excel", "1"):
        return 1
    raise StartStopError("备份格式只支持 NDA 或 EXCEL")


def _text(payload: dict[str, Any], key: str, limit: int,
          allow_newline: bool = False) -> str:
    value = str(payload.get(key) or "").strip()
    if len(value) > limit:
        raise StartStopError(f"{key} 超过 {limit} 字符")
    for ch in value:
        if ord(ch) < 32 and not (allow_newline and ch in "\n\t"):
            raise StartStopError(f"{key} 含控制字符")
    return value


def validate_request(payload: Any, client: str = "unknown") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise StartStopError("请求必须是 JSON 对象。")
    channel = str(payload.get("channel") or "").strip()
    action = str(payload.get("action") or "").strip()
    confirm_channel = str(payload.get("confirmChannel") or "").strip()

    if channel not in CHANNELS:
        raise StartStopError(
            f"通道 {channel or '（空）'} 不在设备命令白名单里；只允许 "
            + "、".join(CHANNELS))
    if action not in ACTIONS:
        raise StartStopError(
            f"动作 {action or '（空）'} 不允许；只允许 start（启动）/ stop（停止）"
            "/ continue（接续）/ pause（预约暂停）")
    if payload.get("confirm") is not True:
        raise StartStopError("缺少页面二次确认。")
    if confirm_channel != channel:
        raise StartStopError("确认通道与目标通道不一致。")

    request: dict[str, Any] = {
        "id": make_id(),
        "channel": channel,
        "action": action,
        "state": "queued",
        "created_at": _now_iso(),
        "expires_after_s": EXPIRES_AFTER_S,
        "source": "web",
        "client": str(client or "unknown"),
    }

    if action == "start":
        step_file = str(payload.get("stepFile") or "").strip()
        if not STEP_FILE_RE.fullmatch(step_file):
            raise StartStopError(
                "工步路径必须是采集 PC 可访问的 Windows 绝对路径（.xml），"
                "例如 D:\\Program Files\\NEWARE\\BTSClient80\\StepManager\\Template\\x.xml")
        if _has_dotdot_segment(step_file):
            raise StartStopError("工步路径不能包含 .. 路径段。")
        barcode = str(payload.get("barcode") or "").strip()
        if not barcode or len(barcode) > 128 or any(ord(c) < 32 for c in barcode):
            raise StartStopError("电池条码不能为空且不得超过 128 字符。")
        backup_dir = str(payload.get("backupDir") or "").strip()
        if backup_dir and not WIN_DIR_RE.fullmatch(backup_dir):
            raise StartStopError("备份目录必须是采集 PC 上的 Windows 绝对路径。")
        if backup_dir and _has_dotdot_segment(backup_dir):
            raise StartStopError("备份目录不能包含 .. 路径段。")
        request.update(stepFile=step_file, barcode=barcode,
                       backupDir=backup_dir or None,
                       fileType=_file_type(payload.get("fileType")),
                       batch=_text(payload, "batch", 128),
                       creator=_text(payload, "creator", 64),
                       note=_text(payload, "note", 500, allow_newline=True),
                       mass=_text(payload, "mass", 32),
                       capacity=_text(payload, "capacity", 32),
                       rateMode=bool(payload.get("rateMode")))
    else:
        expected = str(payload.get("expectedTestId") or "").strip()
        if not expected or len(expected) > 64 or any(ord(c) < 32 for c in expected):
            raise StartStopError("停止/接续/预约暂停必须带当前测试号（expectedTestId），执行时会逐字核对。")
        request["expectedTestId"] = expected
    return request


def submit(data_dir: Path, payload: Any, client: str = "unknown",
           enable_file: Path | None = None) -> dict[str, Any]:
    """console 的提交入口：校验、限流、原子写请求、审计。不连设备。"""
    if not is_enabled(enable_file):
        request = {
            "id": None,
            "channel": payload.get("channel") if isinstance(payload, dict) else None,
            "action": payload.get("action") if isinstance(payload, dict) else None,
            "source": "web",
            "client": client,
        }
        audit("refused", request, reason="启动/停止未使能")
        raise StartStopError("启动/停止未使能：缺少 .startstop_enabled。")

    request = validate_request(payload, client=client)
    queue = Path(data_dir) / REQUEST_DIR
    if len(list(queue.glob("*.json"))) >= MAX_QUEUE:
        audit("refused", request, reason=f"队列已满（>= {MAX_QUEUE}）")
        raise StartStopBusy(f"设备命令队列已满（{MAX_QUEUE}），请稍后再试。")

    queue.mkdir(parents=True, exist_ok=True)
    tmp = queue / f"{request['id']}.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(request, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, queue / f"{request['id']}.json")
    audit("submitted", request)
    return request


def pending_requests(data_dir: Path) -> list[dict[str, Any]]:
    queue = Path(data_dir) / REQUEST_DIR
    if not queue.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(queue.glob("*.json")):
        try:
            req = json.loads(p.read_text(encoding="utf-8-sig"))
            if not isinstance(req, dict) or not ID_RE.fullmatch(str(req.get("id") or p.stem)):
                raise ValueError("id 不合法")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            req = {"id": p.stem, "channel": None, "action": None,
                   "created_at": None, "source": None, "client": None,
                   "_invalid": f"请求文件损坏：{exc}"}
        req["_path"] = str(p)
        out.append(req)
    return out


def is_expired(request: dict[str, Any], now: datetime | None = None) -> bool:
    created = str(request.get("created_at") or "")
    try:
        moment = datetime.fromisoformat(created)
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.astimezone()
    now_dt = now or datetime.now().astimezone()
    if now_dt.tzinfo is None:
        now_dt = now_dt.astimezone()
    return (now_dt - moment).total_seconds() > \
        int(request.get("expires_after_s") or EXPIRES_AFTER_S)


def write_result(data_dir: Path, result: dict[str, Any]) -> Path:
    folder = Path(data_dir) / RESULT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    rid = str(result.get("id") or "")
    if not ID_RE.fullmatch(rid):
        raise StartStopError(f"结果 id 不合法：{rid!r}")
    tmp = folder / f"{rid}.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    path = folder / f"{rid}.json"
    os.replace(tmp, path)
    return path


def finish_request(data_dir: Path, request: dict[str, Any],
                   result: dict[str, Any]) -> None:
    rid = str(request.get("id") or result.get("id") or "")
    p = Path(request.get("_path") or Path(data_dir) / REQUEST_DIR / f"{rid}.json")
    try:
        write_result(data_dir, result)
    finally:
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, path)


def record_start(data_dir: Path, request: dict[str, Any],
                 test_id: str | None = None) -> dict[str, Any]:
    """设备确认启动后，按通道记住这次选择（只用于回看，不改设备）。"""
    path = Path(data_dir) / PARAMS_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    record = {
        "channel": request.get("channel"),
        "started_at": _now_iso(),
        "request_id": request.get("id"),
        "stepFile": request.get("stepFile"),
        "barcode": request.get("barcode"),
        "backupDir": request.get("backupDir"),
        "fileType": request.get("fileType"),
        "batch": request.get("batch") or "",
        "creator": request.get("creator") or "",
        "note": request.get("note") or "",
        "mass": request.get("mass") or "",
        "capacity": request.get("capacity") or "",
        "rateMode": bool(request.get("rateMode")),
        "testId": test_id or None,
        "source": request.get("source"),
        "client": request.get("client"),
    }
    data[record["channel"]] = record
    _atomic_json(path, data)
    return record


def _record_from_audit(channel: str) -> dict[str, Any] | None:
    """旧启动没有 params 文件时，从 startstop.log 的最后一条成功 start 还原。"""
    try:
        lines = AUDIT_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if (row.get("event") != "executed" or row.get("action") != "start"
                or row.get("channel") != channel or row.get("ok") is False):
            continue
        params = row.get("params") or {}
        return {
            "channel": channel,
            "started_at": row.get("time"),
            "request_id": row.get("id"),
            "stepFile": params.get("stepFile"),
            "barcode": params.get("barcode"),
            "backupDir": params.get("backupDir"),
            "fileType": params.get("fileType"),
            "batch": params.get("batch") or "",
            "creator": params.get("creator") or "",
            "note": params.get("note") or "",
            "mass": params.get("mass") or "",
            "capacity": params.get("capacity") or "",
            "rateMode": bool(params.get("rateMode")),
            "testId": None,
            "source": row.get("source"),
            "client": row.get("client"),
            "from_audit": True,
        }
    return None


def read_start(data_dir: Path, channel: str) -> dict[str, Any] | None:
    path = Path(data_dir) / PARAMS_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        record = data.get(channel) if isinstance(data, dict) else None
        if isinstance(record, dict):
            return record
    except (OSError, ValueError):
        pass
    return _record_from_audit(channel)


def read_result(data_dir: Path, rid: str) -> dict[str, Any] | None:
    if not ID_RE.fullmatch(str(rid or "")):
        return None
    p = Path(data_dir) / RESULT_DIR / f"{rid}.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def status(data_dir: Path, rid: str) -> dict[str, Any] | None:
    if not ID_RE.fullmatch(str(rid or "")):
        return None
    result = read_result(data_dir, rid)
    if result is not None:
        return result
    for req in pending_requests(data_dir):
        if req.get("id") == rid:
            public = {k: v for k, v in req.items() if k != "_path"}
            if is_expired(req):
                return dict(public, state="expired")
            return public
    return None


def prune_results(data_dir: Path, keep: int = MAX_RESULTS) -> None:
    folder = Path(data_dir) / RESULT_DIR
    if not folder.exists():
        return
    files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime,
                   reverse=True)
    for p in files[keep:]:
        try:
            p.unlink()
        except OSError:
            pass
