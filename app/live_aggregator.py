#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实时快照聚合器：**唯一**写 `grid_live.json` 的组件（spec §6）。

职责边界：

* 只做合并、补空行与原子写；不碰设备、不碰桶、不建立任何网络连接；
* 每个生产者（老 8 路采集线程、214 适配器线程）只调 `publish()`，
  `publish()` 持锁**同步**写完才返回 —— 返回即落盘；
* 文件只存事实：每行带 `snapshotAt`（设备侧发布时刻），`stale` / `offline` /
  过期文案由读取方 `grid_live.read_snapshots()` 按行现算（spec §5.3）。

为什么不设后台线程：生产者本来就每 5 秒推一次，多一个线程只多一个会静默死掉
的东西，还会破坏“`publish()` 返回即落盘”的时序。单写者由“进程内只有这一个
对象 + 一把 `RLock`”保证，不靠线程数。`start()` / `stop()` 保留为空实现，
只为了让调用方代码形状不变。

为什么只有 `activate()` 过的设备才补空行：没启 214 的进程，文件必须仍是 8 行，
否则会打坏老页面与现有断言。进程重启时从已有 v2 文件热启动（只加载**注册表内**
设备的行），避免 5 秒内某台设备的几十行凭空消失。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import grid_live
import paths
from instruments import InstrumentSpec, legacy_spec, load_registry

LIVE_REL = grid_live.LIVE_REL
LEGACY_INSTRUMENT_ID = grid_live.LEGACY_INSTRUMENT_ID
SCHEMA_VERSION_V2 = grid_live.SCHEMA_VERSION_V2
STALE_AFTER_S = grid_live.STALE_AFTER_S

# Windows 上读者正打开目标文件时 os.replace 可能 PermissionError（读者没开
# FILE_SHARE_DELETE）。重试几次即可；Linux 上第一次就成功。
_REPLACE_ATTEMPTS = 20
_REPLACE_DELAY_S = 0.005


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _replace(tmp: Path, dest: Path) -> None:
    """`os.replace` + Windows 读者竞争重试；换完读者要么看到旧文件、要么看到新文件。"""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_DELAY_S)


class LiveAggregator:
    """多设备实时行的合并者与单写者。线程安全（进程内一把 `RLock`）。"""

    def __init__(self, data_dir: Path,
                 instruments: list[InstrumentSpec] | None = None) -> None:
        self.data_dir = Path(data_dir)
        self._lock = threading.RLock()
        self._specs: dict[str, InstrumentSpec] = {
            spec.instrument_id: spec for spec in (instruments or [])}
        # 老 8 路永远认得：即使调用方只给了 214 的描述，热启动也要能读回 188 的行。
        self._specs.setdefault(LEGACY_INSTRUMENT_ID,
                               legacy_spec(grid_live.LIVE_CHANNELS))
        self._activated: dict[str, tuple[str, ...]] = {}
        self._rows: dict[str, list[dict[str, Any]]] = {}
        self._published_at: dict[str, str | None] = {}
        self._connected: dict[str, bool] = {}
        self._errors: dict[str, str] = {}
        self._order: list[str] = []
        self._loaded = False
        self._last_text: str | None = None
        self._writes = 0
        self._skips = 0
        self._last_write_at: str | None = None
        self._last_error: str | None = None

    # -- 兼容接口（没有后台线程可起/可停） --------------------------------

    def start(self) -> None:
        """兼容空实现：本聚合器没有后台线程。"""

    def stop(self, timeout: float = 5.0) -> None:
        """兼容空实现：没有线程可 join（`timeout` 仅为签名兼容）。"""

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "data_dir": str(self.data_dir),
                "writes": self._writes,
                "skips": self._skips,
                "last_write_at": self._last_write_at,
                "last_error": self._last_error,
                "instruments": {
                    instrument_id: {
                        "rows": len(self._rows.get(instrument_id) or []),
                        "published_at": self._published_at.get(instrument_id),
                        "connected": bool(self._connected.get(instrument_id, False)),
                        "error": self._errors.get(instrument_id, ""),
                        "activated": instrument_id in self._activated,
                    }
                    for instrument_id in self._order
                },
            }

    # -- 写 -----------------------------------------------------------------

    def activate(self, instrument_id: str, channels: list[str]) -> None:
        """登记该设备应有哪些通道；之后发布时缺的通道补空行（只对登记者补）。"""
        instrument_id = str(instrument_id)
        with self._lock:
            self._ensure_loaded_locked()
            self._activated[instrument_id] = tuple(str(ch) for ch in channels)
            self._remember_locked(instrument_id)

    def publish(self, instrument_id: str, rows: list[dict[str, Any]]) -> None:
        """用这份 rows 替换该设备的行，合并后原子写盘；**返回即落盘**。"""
        instrument_id = str(instrument_id)
        with self._lock:
            self._ensure_loaded_locked()
            stamp = _iso_now()
            stored: list[dict[str, Any]] = []
            for row in rows or []:
                copy = dict(row)
                copy["instrument_id"] = instrument_id
                copy.setdefault("slot", None)
                copy["snapshotAt"] = stamp
                stored.append(copy)
            self._rows[instrument_id] = stored
            self._published_at[instrument_id] = stamp
            self._connected[instrument_id] = True
            self._errors.pop(instrument_id, None)
            self._remember_locked(instrument_id)
            self._write_locked()

    def mark_disconnected(self, instrument_id: str, error: str = "") -> None:
        """设备连不上时只改状态：保留最后一份行，标 `connected=false` + 原因。

        ★ 不能删行/删 published_at：页面要能显示“最后一份是多少、什么时候”。
        ★ 与 `publish()` 一样持锁同步写盘，返回即落盘。
        """
        instrument_id = str(instrument_id)
        with self._lock:
            self._ensure_loaded_locked()
            self._remember_locked(instrument_id)
            self._connected[instrument_id] = False
            self._errors[instrument_id] = str(error or "")[:500]
            self._write_locked()

    # -- 内部 ---------------------------------------------------------------

    def _remember_locked(self, instrument_id: str) -> None:
        if instrument_id not in self._order:
            self._order.append(instrument_id)

    def _ensure_loaded_locked(self) -> None:
        """首次使用时从已有 v2 文件热启动（只加载注册表内设备的行）。"""
        if self._loaded:
            return
        self._loaded = True
        path = self.data_dir / LIVE_REL
        try:
            text = path.read_text(encoding="utf-8")
            payload = json.loads(text)
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(payload, dict):
            return
        version = payload.get("schema_version")
        if not (isinstance(version, int) and version >= SCHEMA_VERSION_V2):
            return

        for row in payload.get("channels") or []:
            if not isinstance(row, dict):
                continue
            instrument_id = str(row.get("instrument_id") or LEGACY_INSTRUMENT_ID)
            if instrument_id not in self._specs:
                continue      # 注册表里没有的设备不加载
            self._rows.setdefault(instrument_id, []).append(dict(row))
            self._remember_locked(instrument_id)

        for block in payload.get("instruments") or []:
            if not isinstance(block, dict):
                continue
            instrument_id = str(block.get("instrument_id") or "")
            if instrument_id not in self._specs:
                continue
            self._remember_locked(instrument_id)
            published_at = block.get("published_at")
            if isinstance(published_at, str) and published_at:
                self._published_at[instrument_id] = published_at
            self._connected[instrument_id] = bool(block.get("connected", False))
            error = block.get("error")
            if isinstance(error, str) and error:
                self._errors[instrument_id] = error[:500]

        # 记住原文：同样的内容再发布一次时不必重写（字节相等才跳过）。
        self._last_text = text

    def _ordered_ids_locked(self) -> list[str]:
        present = set(self._rows) | set(self._activated)
        # 老 8 路永远在前（顺序不变）；其余按登记/发布先后。
        order = ([LEGACY_INSTRUMENT_ID] if LEGACY_INSTRUMENT_ID in present else [])
        order.extend(item for item in self._order
                     if item != LEGACY_INSTRUMENT_ID and item in present)
        return order

    def _rows_for_locked(self, instrument_id: str) -> list[dict[str, Any]]:
        rows = [dict(row) for row in self._rows.get(instrument_id) or []]
        expected = self._activated.get(instrument_id)
        if not expected:
            return rows
        by_key = {str(row.get("channel")): row for row in rows}
        stamp = self._published_at.get(instrument_id)
        result: list[dict[str, Any]] = []
        for channel in expected:
            row = by_key.get(str(channel))
            if row is None:
                row = grid_live.empty_snapshot(str(channel))
                row["instrument_id"] = instrument_id
                row["snapshotAt"] = stamp
            result.append(row)
        return result

    def _compose_locked(self) -> dict[str, Any]:
        channels: list[dict[str, Any]] = []
        blocks: list[dict[str, Any]] = []
        for instrument_id in self._ordered_ids_locked():
            rows = self._rows_for_locked(instrument_id)
            channels.extend(rows)
            spec = self._specs.get(instrument_id)
            blocks.append({
                "instrument_id": instrument_id,
                "label": spec.label if spec else instrument_id,
                "host": spec.host if spec else "",
                "rows": len(rows),
                "published_at": self._published_at.get(instrument_id),
                "connected": bool(self._connected.get(instrument_id, False)),
                "error": self._errors.get(instrument_id, ""),
            })
        return {
            "schema_version": SCHEMA_VERSION_V2,
            "source": "collector",
            "updated_at": _iso_now(),
            "stale_after_s": STALE_AFTER_S,
            "instruments": blocks,
            "channels": channels,
        }

    def _write_locked(self) -> None:
        payload = self._compose_locked()
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if text == self._last_text:
            self._skips += 1
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.data_dir / (f"{LIVE_REL}.{os.getpid()}."
                               f"{threading.get_ident()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            _replace(tmp, self.data_dir / LIVE_REL)
        except (OSError, TypeError, ValueError) as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        self._last_text = text
        self._writes += 1
        self._last_write_at = payload["updated_at"]


_AGGREGATORS: dict[str, LiveAggregator] = {}
_AGGREGATORS_LOCK = threading.Lock()


def get_aggregator(data_dir: Path) -> LiveAggregator:
    """按 `data_dir` 返回进程内单例（单写者的实现方式之一）。"""
    key = str(Path(data_dir).expanduser().resolve())
    with _AGGREGATORS_LOCK:
        aggregator = _AGGREGATORS.get(key)
        if aggregator is None:
            aggregator = LiveAggregator(
                Path(data_dir),
                instruments=load_registry(paths.CONFIG_DIR / "devices.json"))
            _AGGREGATORS[key] = aggregator
        return aggregator


def publish_rows(data_dir: Path, rows: list[dict[str, Any]]) -> None:
    """以老 8 路（legacy）身份发布；补足八行，保持 v1 页面的形状不变。"""
    aggregator = get_aggregator(data_dir)
    aggregator.activate(LEGACY_INSTRUMENT_ID, list(grid_live.LIVE_CHANNELS))
    aggregator.publish(LEGACY_INSTRUMENT_ID, rows)
