"""看板快照与设备控制/启动接口（从 console.py 原样抽出，2026-12-05）。

只读写队列与快照，逻辑未改；函数第一个参数为 HTTP handler。
"""
from __future__ import annotations

import json
from pathlib import Path

import control_queue
import grid_live
import startstop_queue
import ui_start
from dataset_info import load_status


def grid_snapshots(h, instrument: str | None = None):
    """看板快照：**只读采集器写的快照**，平台进程不连接任何 BTS。

    采集器是 502 的唯一所有者；这里连读文件都不做缓存 —— 文件很小，
    而且缓存会让“采集器已经停了”更难看出来。

    `instrument` 为 None 时行为与 v1.8 完全一致（老 8 路）；
    传 `neware_bts_214` 时只返回那 80 路（grid_live v2 的按设备过滤）。
    """
    return grid_live.read_snapshots(Path(h.data_dir),
                                    instrument_id=instrument or None)

def serve_control_config(h):
    statuses = load_status(h.data_dir).get("statuses") or {}
    h._json({
        "enabled": control_queue.is_enabled(),
        "channels": list(control_queue.CONTROL_CHANNELS),
        "actions": list(control_queue.CONTROL_ACTIONS),
        "channel_status": {ch: statuses.get(ch, "unknown")
                           for ch in control_queue.CONTROL_CHANNELS},
        "queue_dir": f"data/{control_queue.REQUEST_DIR}",
        "expires_after_s": control_queue.EXPIRES_AFTER_S,
    })

def serve_control_result(h, rid: str):
    result = control_queue.status(Path(h.data_dir), rid)
    if result is None:
        h._json({"ok": False, "error": "没有这个控制请求"}, 404)
        return
    h._json(result)

def serve_control_submit(h):
    """只写控制队列；这个进程不连接 BTS。"""
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0
    if n <= 0 or n > 4096:
        h._json({"ok": False, "error": "请求体必须是 4KB 以内的 JSON"}, 400)
        return
    try:
        payload = json.loads(h.rfile.read(n).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        h._json({"ok": False, "error": "请求不是合法 JSON"}, 400)
        return
    client = h.client_address[0] if h.client_address else "unknown"
    try:
        req = control_queue.submit(Path(h.data_dir), payload, client=client)
    except control_queue.ControlBusy as exc:
        h._json({"ok": False, "error": str(exc)}, 429)
        return
    except control_queue.ControlRequestError as exc:
        h._json({"ok": False, "error": str(exc)}, 403)
        return
    h._json({"ok": True, "id": req["id"], "msg": "已提交，等待采集器执行"})

def serve_startstop_config(h):
    h._json({
        "enabled": startstop_queue.is_enabled(),
        "channels": list(startstop_queue.CHANNELS),
        "actions": list(startstop_queue.ACTIONS),
        "expires_after_s": startstop_queue.EXPIRES_AFTER_S,
        "defaultRoot": ui_start.DEFAULT_TEMPLATE_DIR,
    })

def serve_startstop_result(h, rid: str):
    result = startstop_queue.status(Path(h.data_dir), rid)
    if result is None:
        h._json({"ok": False, "error": "没有这个设备命令请求"}, 404)
        return
    h._json(result)

def serve_startparams(h, channel: str):
    ch = str(channel or "").strip()
    if ch not in startstop_queue.CHANNELS:
        h._json({"ok": False, "error": "通道无效"}, 400)
        return
    record = startstop_queue.read_start(Path(h.data_dir), ch)
    if record is None:
        h._json({"ok": False, "error": "没有通过平台启动的记录"}, 404)
        return
    h._json({"ok": True, "record": record})

def serve_startstop_submit(h):
    """只写设备命令队列；这个进程不连接 BTS。"""
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0
    if n <= 0 or n > 8192:
        h._json({"ok": False, "error": "请求体必须是 8KB 以内的 JSON"}, 400)
        return
    try:
        payload = json.loads(h.rfile.read(n).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        h._json({"ok": False, "error": "请求不是合法 JSON"}, 400)
        return
    client = h.client_address[0] if h.client_address else "unknown"
    try:
        req = startstop_queue.submit(Path(h.data_dir), payload, client=client)
    except startstop_queue.StartStopBusy as exc:
        h._json({"ok": False, "error": str(exc)}, 429)
        return
    except startstop_queue.StartStopError as exc:
        h._json({"ok": False, "error": str(exc)}, 403)
        return
    h._json({"ok": True, "id": req["id"], "msg": "已提交，等待采集器执行"})


