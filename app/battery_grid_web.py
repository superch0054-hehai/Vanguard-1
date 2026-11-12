#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""八通道实时看板的**独立源**（保留单测）。只读默认可用；控制须显式配置令牌和使能文件。

★ 平台集成**不要用这个模块连接设备**：生产路径是 `collector.py` 每 10 秒写
  `data/grid_live.json`，`console.py` 只读快照。这里保留 `GridService` 只为独立运行/回归测试。
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import math
import os
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from neware_client import NewareClient, NewareError, TcpTransport, parse_channel, parse_dev_field

import paths

ROOT = paths.ROOT
CHANNEL_LIST = ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
                "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8")
CHANNELS = tuple(parse_channel(key) for key in CHANNEL_LIST)
CONTROL_ENABLE = paths.CONFIG_DIR / ".grid_control_enabled"
AUDIT_LOG = paths.LOGS_DIR / "grid_control.jsonl"
HTML = paths.ASSETS_DIR / "battery_grid_web.html"
MAX_BODY = 4096


class Rejected(ValueError):
    pass


def channel_key(row):
    return "-".join(str(row.get(k, 0)) for k in ("devtype", "devid", "subdevid", "chlid"))


def numeric(value):
    if value is None or value == "":
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def status_view(raw):
    raw = (raw or "").lower()
    if raw == "working":
        return "running"
    if raw in ("pause", "waitstart", "synctrl", "ligth", "finish", "stop"):
        return "warn"
    return "error" if raw in ("protect", "waittimeout") else "offline"


def empty_snapshot(key, message=""):
    return dict(channel=key, testId=None, status="offline", deviceStatus="unknown",
                volt=None, curr=None, cap=None, eng=None, soh=None, stepType=None,
                stepTimeS=None, cycleId=None, updateAt=None, barcode=None,
                message=message)


def current_soh(data_dir, channel, test_id):
    """SOH 只使用同一测试号的历史摘要；并非设备的实时测量值。"""
    if not test_id:
        return None
    path = data_dir / "manifest.jsonl"
    if not path.is_file():
        return None
    result = None
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("channel") == channel and str(record.get("testid")) == str(test_id):
                    soh = record.get("soh")
                    result = numeric(soh.get("capacity_retention_pct")) if isinstance(soh, dict) and soh.get("available") else None
    except OSError:
        return None
    return result


class GridService:
    def __init__(self, host, port, data_dir, token, enable_file=CONTROL_ENABLE,
                 audit_log=AUDIT_LOG, transport_factory=TcpTransport):
        self.host, self.port, self.data_dir = host, port, Path(data_dir)
        self.token, self.enable_file, self.audit_log = token, Path(enable_file), Path(audit_log)
        self.transport_factory = transport_factory
        self.lock = threading.RLock()
        self.cache = None
        self.cache_at = 0.0

    @property
    def control_enabled(self):
        return bool(self.token and len(self.token) >= 24 and self.enable_file.is_file())

    def _connect(self):
        transport = self.transport_factory(self.host, self.port, 8.0)
        transport.connect()
        return NewareClient(transport, 8.0), transport

    def snapshots(self):
        with self.lock:
            if self.cache is not None and time.monotonic() - self.cache_at < 3:
                return self.cache
            result = {key: empty_snapshot(key) for key in CHANNEL_LIST}
            try:
                client, transport = self._connect()
            except Exception as exc:
                logging.exception("failed to connect to BTS %s:%s", self.host, self.port)
                message = ("连接采集端超时，请检查 BTS_HOST、端口与网络"
                           if "timed out" in str(exc).lower() or "超时" in str(exc)
                           else f"无法连接采集端：{type(exc).__name__}")
                result = {key: empty_snapshot(key, message) for key in CHANNEL_LIST}
            else:
                try:
                    statuses = {channel_key(row): row for row in client.parse_status(
                        client.getchlstatus(CHANNELS)) if channel_key(row) in result}
                    for key, state in statuses.items():
                        raw = state.get("status") or ""
                        result[key].update(deviceStatus=raw, status=status_view(raw))
                    # Real-time values come from inquire, not download_all(max_rows=1),
                    # which returns the FIRST stored row rather than the newest.
                    live = {}
                    realtime_failed = False
                    try:
                        for row in client.parse_inquire(client.inquire(CHANNELS)):
                            try:
                                channel, aux = parse_dev_field(str(row.get("dev", "")))
                                if channel.key in result and aux == 0:
                                    live[channel.key] = row
                            except ValueError:
                                continue
                    except (NewareError, ValueError):
                        logging.exception("real-time inquire failed; keeping device statuses")
                        realtime_failed = True
                    try:
                        tests = {channel_key(row): row for row in client.parse_inquiredf(
                            client.inquiredf(CHANNELS, 0))}
                    except NewareError:
                        logging.exception("inquiredf failed; leaving testId unknown")
                        tests = {}
                    for key in CHANNEL_LIST:
                        state = statuses.get(key)
                        if state is None:
                            result[key]["message"] = "设备未返回此通道状态"
                            continue
                        raw = state.get("status") or ""
                        row = live.get(key)
                        test_id = tests.get(key, {}).get("testid")
                        item = result[key]
                        item.update(testId=test_id, soh=current_soh(self.data_dir, key, test_id))
                        if row is None:
                            item["message"] = ("实时查询失败；通道状态仍来自设备"
                                               if realtime_failed else "实时数据暂不可读")
                            if item["status"] == "running":
                                item["status"] = "warn"
                            continue
                        item.update(volt=numeric(row.get("voltage")), curr=numeric(row.get("current")),
                                    cap=numeric(row.get("capacity")), eng=numeric(row.get("energy")),
                                    stepType=row.get("step_type"),
                                    stepTimeS=numeric(row.get("relativetime")),
                                    cycleId=row.get("cycle_id"),
                                    barcode=row.get("barcode") or None,
                                    updateAt=datetime.now().astimezone().isoformat(timespec="seconds"))
                        if item["status"] == "running" and item["volt"] is None:
                            item["status"] = "warn"
                            item["message"] = "电压数据不可读"
                except Exception as exc:
                    logging.exception("failed to read BTS status")
                    result = {key: empty_snapshot(key, f"设备状态读取失败：{type(exc).__name__}")
                              for key in CHANNEL_LIST}
                finally:
                    transport.close()
            self.cache = [result[key] for key in CHANNEL_LIST]
            self.cache_at = time.monotonic()
            return self.cache

    def _audit(self, command, channel, outcome, detail, operator):
        # Fail closed: if we cannot log the intent we must not send a device command.
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        record = dict(time=datetime.now().astimezone().isoformat(timespec="seconds"),
                      operator=operator, command=command, channel=channel,
                      outcome=outcome, detail=detail)
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()

    def control(self, action, key, body, supplied_token, operator="web"):
        if not self.control_enabled:
            raise Rejected("网页控制尚未使能")
        if not supplied_token or not hmac.compare_digest(self.token, supplied_token):
            raise PermissionError("控制令牌无效")
        if key not in CHANNEL_LIST:
            raise Rejected("通道不在看板白名单内")
        if body.get("confirmChannel") != key:
            raise Rejected("确认的通道与操作目标不一致")
        if action not in ("start", "stop"):
            raise Rejected("只允许启动或停止单通道")
        if body.get("confirm") is not True:
            raise Rejected("需要显式确认")
        if action == "start":
            step_file = body.get("stepFile", "").strip()
            barcode = body.get("barcode", "").strip()
            if not re.fullmatch(r"[A-Za-z]:\\[^\r\n<>&]{1,500}\.(?:xml|dhsln)", step_file, re.I):
                raise Rejected("工步路径必须是采集 PC 可访问的 Windows 绝对路径（.xml/.dhsln）")
            if not barcode or len(barcode) > 128 or any(ord(c) < 32 for c in barcode):
                raise Rejected("电池条码不能为空且不得超过 128 字符")
        with self.lock:
            client, transport = self._connect()
            try:
                ch = parse_channel(key)
                states = [r for r in client.parse_status(client.getchlstatus([ch]))
                          if channel_key(r) == key]
                if len(states) != 1:
                    raise Rejected("无法确认目标通道的状态，拒绝控制")
                if action == "stop":
                    if states[0].get("status") not in ("working", "pause"):
                        raise Rejected("只有明确处于测试中或暂停的通道允许停止")
                    tests = [r for r in client.parse_inquiredf(client.inquiredf([ch]))
                             if channel_key(r) == key]
                    expected = str(body.get("expectedTestId") or "")
                    if len(tests) != 1 or not expected or expected != str(tests[0].get("testid") or ""):
                        raise Rejected("测试号已变化或无法确认，请刷新页面后重试")
                elif states[0].get("status") not in ("finish", "stop", "protect"):
                    raise Rejected("只有明确已结束、已停止或保护状态的通道允许启动")
                self._audit(action, key, "requested",
                            {"barcode": barcode, "stepFile": step_file} if action == "start"
                            else {"expectedTestId": expected}, operator)
                try:
                    response = client.start([(ch, step_file, barcode)]) if action == "start" else client.stop([ch])
                    acks = [r for r in NewareClient.parse_ack(response)
                            if r.get("tag") == action and channel_key(r) == key]
                    ok = len(acks) == 1 and acks[0].get("ok") is True
                    self._audit(action, key, "ack_ok" if ok else "ack_failed",
                                {"ack": acks[0].get("ack") if acks else "missing"}, operator)
                    if not ok:
                        raise Rejected("设备未确认操作成功；请检查设备状态")
                    self.cache = None
                    return dict(ok=True, channel=key, action=action, message="设备已确认命令，状态稍后刷新")
                except (NewareError, OSError) as exc:
                    self._audit(action, key, "command_error", {"error": str(exc)[:240]}, operator)
                    raise
            finally:
                transport.close()


def handler_for(service):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, payload, content_type="application/json; charset=utf-8"):
            data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            route = urlsplit(self.path).path
            if route == "/":
                self._send(200, HTML.read_bytes(), "text/html; charset=utf-8")
            elif route == "/api/battery-list":
                self._send(200, service.snapshots())
            elif route == "/api/config":
                self._send(200, {"channels": CHANNEL_LIST, "controlEnabled": service.control_enabled,
                                 "refreshMs": 5000})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            match = re.fullmatch(r"/api/channels/([^/]+)/(start|stop)", urlsplit(self.path).path)
            if not match:
                return self._send(404, {"error": "not found"})
            # Prevent cross-site form submission and same-browser cross-origin writes.
            if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
                return self._send(403, {"error": "请求来源不匹配"})
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                return self._send(415, {"error": "只接受 JSON"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_BODY:
                    return self._send(413, {"error": "请求体无效或过大"})
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise Rejected("请求应是对象")
                result = service.control(match.group(2), match.group(1), body,
                                         self.headers.get("X-Control-Token", ""),
                                         self.client_address[0])
                self._send(200, result)
            except PermissionError as exc:
                self._send(401, {"error": str(exc)})
            except (Rejected, ValueError, json.JSONDecodeError) as exc:
                self._send(400, {"error": str(exc)})
            except (NewareError, OSError):
                logging.exception("device control failed")
                self._send(503, {"error": "设备或审计日志不可用；命令结果请核对设备"})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="八通道 Neware 实时看板")
    parser.add_argument("--listen", default="127.0.0.1", help="默认仅本机可访问")
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    token = os.environ.get("GRID_CONTROL_TOKEN", "")
    service = GridService(os.environ.get("BTS_HOST", "10.201.47.169"),
                          int(os.environ.get("BTS_PORT", "502")),
                          os.environ.get("DATA_DIR", str(paths.DATA_DIR)), token)
    if args.listen not in ("127.0.0.1", "::1") and not service.control_enabled:
        parser.error("向局域网开放前须配置 GRID_CONTROL_TOKEN（至少 24 字符）及 .grid_control_enabled")
    logging.basicConfig(level=logging.INFO)
    server = ThreadingHTTPServer((args.listen, args.port), handler_for(service))
    print(f"看板 http://{args.listen}:{args.port}/；控制{'已使能' if service.control_enabled else '未使能'}")
    server.serve_forever()


if __name__ == "__main__":
    main()
