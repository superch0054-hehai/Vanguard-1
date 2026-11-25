#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通道测试台账：一行一个 `(instrument_id, channel, testid)` 的最新观测。

为什么必须有（spec §7.2）：条码和测试号只在通道被下一次测试复用之前有效。
没有台账，白名单外那 70 多路的历史身份就永久丢了。

写入口径：

* 只在新 `testid`、状态变化、或距上次写满 24 小时时**追加**一行；
* 同一个键的旧行不删 —— `load()` 按 `(instrument_id, channel, testid)`
  去重，**后写覆盖**（与 `Manifest.load_all` 同规则）；
* 文件是 JSONL，崩溃可能留下末尾半行；`load()` 跳过坏行，不抛异常。

本模块不建立任何网络连接。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

REFRESH_AFTER = timedelta(hours=24)


def _coerce_now(now: datetime | str | None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    if isinstance(now, str):
        now = datetime.fromisoformat(now)
    if not isinstance(now, datetime):
        raise TypeError(f"now 必须是 datetime 或 ISO 字符串，收到 {now!r}")
    if now.tzinfo is None:
        now = now.astimezone()
    return now


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.astimezone()
    return value.isoformat(timespec="seconds")


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


class ChannelTestLedger:
    """`runtime/data/channel_tests.jsonl` 的读写。线程安全（进程内）。"""

    def __init__(self, path: str | Path, instrument_id: str) -> None:
        self.path = Path(path)
        self.instrument_id = str(instrument_id)
        self._lock = threading.Lock()
        self._state_loaded = False
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}
        self._written_at: dict[tuple[str, str], datetime | None] = {}

    # -- 写 ----------------------------------------------------------------

    def note(self, channel: str, testid: str, *, status: str,
             uploaded: int, complete: bool, barcode: str | None,
             now: datetime | str | None = None) -> bool:
        """记一次观测。真正追加了一行返回 True，否则 False。"""
        channel = str(channel)
        testid = str(testid)
        status = str(status)
        when = _coerce_now(now)

        with self._lock:
            self._ensure_state()
            key = (channel, testid)
            previous = self._rows.get(key)
            last_write = self._written_at.get(key)

            changed = previous is None
            if not changed and previous.get("status") != status:
                changed = True
            if not changed:
                if last_write is None or when - last_write >= REFRESH_AFTER:
                    changed = True

            if not changed:
                # 不刷盘，但内存里跟上最新观测，下一次写入时带上。
                observed = dict(previous)
                observed.update(last_seen_at=_iso(when), status=status,
                                uploaded=uploaded, complete=bool(complete),
                                barcode=barcode)
                self._rows[key] = observed
                return False

            row = {
                "instrument_id": self.instrument_id,
                "channel": channel,
                "testid": testid,
                "first_seen_at": (previous.get("first_seen_at")
                                  if previous else _iso(when)),
                "last_seen_at": _iso(when),
                "status": status,
                "uploaded": uploaded,
                "complete": bool(complete),
                "barcode": barcode,
            }
            self._append(row)
            self._rows[key] = row
            self._written_at[key] = when
            return True

    # -- 读 ----------------------------------------------------------------

    def load(self) -> list[dict[str, Any]]:
        """按 `(instrument_id, channel, testid)` 去重、后写覆盖。

        坏行（含崩溃留下的末尾半行）直接跳过，不抛异常。
        """
        with self._lock:
            return [dict(row) for row in self._read_rows()]

    def get(self, channel: str) -> dict[str, Any] | None:
        """本设备该通道最近一次写入的行；没有则 None。"""
        channel = str(channel)
        with self._lock:
            rows = [
                row for row in self._read_rows()
                if str(row.get("instrument_id", "")) == self.instrument_id
                and str(row.get("channel", "")) == channel
            ]
        return dict(rows[-1]) if rows else None

    # -- 内部 --------------------------------------------------------------

    def _read_rows(self) -> list[dict[str, Any]]:
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                lines = fh.readlines()
        except FileNotFoundError:
            return []

        deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # 末尾半行 / 崩溃残留
            if not isinstance(row, dict):
                continue
            channel = row.get("channel")
            testid = row.get("testid")
            if channel in (None, "") or testid in (None, ""):
                continue
            key = (str(row.get("instrument_id", "")), str(channel), str(testid))
            deduped.pop(key, None)  # 后写覆盖，同时把顺序挪到最后
            deduped[key] = row
        return list(deduped.values())

    def _ensure_state(self) -> None:
        if self._state_loaded:
            return
        for row in self._read_rows():
            if str(row.get("instrument_id", "")) != self.instrument_id:
                continue
            channel = str(row.get("channel", ""))
            testid = str(row.get("testid", ""))
            if not channel or not testid:
                continue
            key = (channel, testid)
            self._rows[key] = row
            self._written_at[key] = _parse_time(row.get("last_seen_at"))
        self._state_loaded = True

    def _append(self, row: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())
