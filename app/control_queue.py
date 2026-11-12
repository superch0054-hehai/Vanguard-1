#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""低风险控制的请求/结果队列。**这个模块不连接设备。**

为什么走文件队列：collector 是 BTS 502 的唯一所有者。console 只写请求，
collector 在自己的主循环里串行执行，避免网页控制新开一条设备连接。

安全边界（设计：docs/superpowers/specs/2026-10-24-低风险控制-design.md）：
* 只允许 10-1..10-8（2026-11-11 起 8 路全为实验室专属通道）；
* 只允许 light_on / light_off / clearflag / resetalarm；
* 没有 .control_enabled 时，提交与执行都拒绝；
* 请求 60 秒未执行就过期，不允许“很久以后突然执行”；
* 每次提交/执行/拒绝/过期都写 logs/control.log。
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
import paths
from typing import Any

HERE = paths.APP_DIR

CONTROL_CHANNELS = ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
                    "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8")
CONTROL_ACTIONS = {
    "light_on": "点灯",
    "light_off": "熄灭",
    "clearflag": "清标记",
    "resetalarm": "声光复位",
}
REQUEST_DIR = "control_queue"
RESULT_DIR = "control_results"
EXPIRES_AFTER_S = 60
MAX_QUEUE = 20
MAX_RESULTS = 100
ID_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")

# 默认是 ~/batterylab/.control_enabled；测试可指向一个确定不存在的路径，
# 避免“盒子上正好为演示打开了总闸”把未使能用例变成假失败。
ENABLE_FILE = Path(os.environ.get("CONTROL_ENABLE_FILE",
                                  str(paths.CONFIG_DIR / ".control_enabled")))
AUDIT_LOG = paths.LOGS_DIR / "control.log"


class ControlRequestError(ValueError):
    """安全闸拒绝（通道/动作/确认/使能文件不合规）。"""


class ControlBusy(RuntimeError):
    """队列已满，暂时不接受新请求。"""


def is_enabled(enable_file: Path | None = None) -> bool:
    return (enable_file or ENABLE_FILE).exists()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def make_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def audit(event: str, request: dict[str, Any], **detail: Any) -> None:
    """控制审计：一行 JSON。写不进去不能假装成功，异常向上抛。"""
    row = {
        "time": _now_iso(),
        "event": event,
        "id": request.get("id"),
        "source": request.get("source"),
        "client": request.get("client"),
        "channel": request.get("channel"),
        "action": request.get("action"),
        **detail,
    }
    AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def validate_request(payload: Any, client: str = "unknown") -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ControlRequestError("请求必须是 JSON 对象。")

    channel = str(payload.get("channel") or "").strip()
    action = str(payload.get("action") or "").strip()
    confirm_channel = str(payload.get("confirmChannel") or "").strip()

    if channel not in CONTROL_CHANNELS:
        raise ControlRequestError(
            f"通道 {channel or '（空）'} 不在控制白名单里；只允许 "
            + "、".join(CONTROL_CHANNELS))
    if action not in CONTROL_ACTIONS:
        raise ControlRequestError(
            f"动作 {action or '（空）'} 不允许；只允许 "
            + "、".join(f"{k}（{v}）" for k, v in CONTROL_ACTIONS.items()))
    if payload.get("confirm") is not True:
        raise ControlRequestError("缺少页面二次确认。")
    if confirm_channel != channel:
        raise ControlRequestError("确认通道与目标通道不一致。")

    return {
        "id": make_id(),
        "channel": channel,
        "action": action,
        "state": "queued",
        "created_at": _now_iso(),
        "expires_after_s": EXPIRES_AFTER_S,
        "source": "web",
        "client": str(client or "unknown"),
    }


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
        audit("refused", request, reason="控制功能未使能")
        raise ControlRequestError("控制功能未使能：缺少 .control_enabled。")

    request = validate_request(payload, client=client)
    queue = Path(data_dir) / REQUEST_DIR
    if len(list(queue.glob("*.json"))) >= MAX_QUEUE:
        audit("refused", request, reason=f"队列已满（>= {MAX_QUEUE}）")
        raise ControlBusy(f"控制队列已满（{MAX_QUEUE}），请稍后再试。")

    queue.mkdir(parents=True, exist_ok=True)
    tmp = queue / f"{request['id']}.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(request, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, queue / f"{request['id']}.json")
    audit("submitted", request)
    return request


def pending_requests(data_dir: Path) -> list[dict[str, Any]]:
    """按文件名序取出待执行请求；坏文件也返回，交给 collector 写 refused。"""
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
        raise ControlRequestError(f"结果 id 不合法：{rid!r}")
    tmp = folder / f"{rid}.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    path = folder / f"{rid}.json"
    os.replace(tmp, path)
    return path


def finish_request(data_dir: Path, request: dict[str, Any],
                   result: dict[str, Any]) -> None:
    """写结果并**保证**删掉请求；结果写失败也不能让设备命令下一轮重发。"""
    rid = str(request.get("id") or result.get("id") or "")
    p = Path(request.get("_path") or Path(data_dir) / REQUEST_DIR / f"{rid}.json")
    try:
        write_result(data_dir, result)
    finally:
        try:
            p.unlink()
        except FileNotFoundError:
            pass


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
