#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新威 214 流式只读适配器（spec §7）：状态 + 实时值每 tick 发一次，
testid 走“事件驱动 + 带时间预算的慢速补查”，绝不为了测试号拖爆 tick。

一次 tick（默认 5 秒）的固定顺序：

1. `getchlstatus(全部通道)` → 状态，与上一轮比对找跳变；
   空回应 / 一条本项目通道都没有 → 判本轮异常（半死连接）；
2. 跳变进入 `working` 的通道 → 加入 testid 待查队列（最高优先级）；
3. `inquire(全部通道)` → 电压/电流/容量/能量/工步/圈号（**没有条码**）；
4. 组行 → `sink.publish(instrument_id, rows)`（先发布，再补 testid）；
5. testid 补查：burst/ probe 两个上限，外加 `testid_budget_s` 时间预算；
6. 新 `(通道, testid)` → `ledger.note(...)`（在聚合器锁外调用）；
7. 连续 2 轮异常 → 关闭 transport，按 5→10→30→60 秒退避重连。

为什么 testid 要预算：实测 `inquiredf` ≈ 265 ms/路，16 路 ≈ 4.2 秒，
在 5 秒 tick 里太紧。所以“最多查几路”之外还有“最多花几秒”，至少查 1 路。

只读约束：`client_factory` 必须产出 `ReadOnlyClient`，构造函数里断言。
本模块不建立任何连接；连接由 `start()` 或重连在适配器线程里建立。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import grid_live
import instruments
from adapters.readonly import ReadOnlyClient
from neware_client import (DEFAULT_TIMEOUT, NewareClient, TcpTransport,
                           parse_channel, parse_dev_field)

# 连续异常轮数阈值与退避序列（spec §7.4）。
ANOMALY_LIMIT = 2
BACKOFF_SECONDS = (5.0, 10.0, 30.0, 60.0)


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _log(message: str, level: str = "INFO") -> None:
    """日志走 stdout，与 collector.log 同形状（不 import collector，避免重依赖）。"""
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {level:<5} {message}", flush=True)


class NewareStreamAdapter:
    """214 的只读流式适配器。一个实例只管一条连接、一个线程。"""

    def __init__(self, spec: Any, sink: Any, ledger: Any, data_dir: str | Path,
                 *,
                 client_factory: Callable[[], ReadOnlyClient] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.spec = spec
        self.sink = sink
        self.ledger = ledger
        self.data_dir = Path(data_dir)
        self._client_factory = client_factory
        self._clock = clock
        self._sleep = sleep

        self._lock = threading.RLock()
        self._channels = tuple(str(ch) for ch in (spec.channels or ()))
        self._channel_set = frozenset(self._channels)
        self._channel_objs = tuple(parse_channel(ch) for ch in self._channels)

        # testid 缓存与补查节奏。
        self._testid_cache: dict[str, str] = {}
        self._last_probe: dict[str, float] = {}
        self._jump_pending: dict[str, None] = {}
        self._ledger_seen: set[tuple[str, str]] = set()
        self._last_statuses: dict[str, str] = {}
        # ★ inquiredf 的成本模型（2026-11-25 T4a 实测）：
        #   单路 0.62s、批量 4 路 1.23s → 每次调用有约 0.42s 固定开销，
        #   每路再加约 0.20s。所以**逐路调用等于每次都白付固定开销**，
        #   必须一个 tick 一次批量问完；下面两个数是估计值，每批实测后修正。
        self._fixed_s: float = 0.42
        self._per_channel_s: float = 0.20

        self._rows: list[dict[str, Any]] = []
        self._client: Any = None
        self._transport: Any = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

        self._connected = False
        self._anomaly_streak = 0
        self._backoff_index = 0
        self._ticks = 0
        self._errors = 0
        self._last_error: str | None = None
        self._last_tick_at: str | None = None
        self._last_status_at: str | None = None
        self._last_values_at: str | None = None

        # 构造时就产出客户端并校验只读闸 —— 注入错的 client 立即失败，
        # 不要等到线程跑起来才发现。
        client = self._make_client()
        self._client = client
        self._transport = self._transport_of(client)

    # -- 生命周期 ----------------------------------------------------------

    def start(self) -> None:
        """**同步**建连并核对通道，通过后才起线程（spec §8）。

        通道与 `getdevinfo` 不一致直接抛（`RegistryError`）——Runtime 记 ERROR
        并跳过这台设备。核对失败时关掉连接，不留下半开的 transport。
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            client = self._client
        if client is None:
            client = self._make_client()
            with self._lock:
                self._client = client
                self._transport = self._transport_of(client)

        try:
            self._connect_and_verify(client)
        except Exception:
            with self._lock:
                transport = self._transport
                self._client = None
                self._transport = None
                self._connected = False
            self._close_transport(transport or self._transport_of(client))
            raise

        with self._lock:
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run,
                name=f"neware_stream_{self.spec.instrument_id}",
                daemon=True,
            )
            self._thread = thread
        thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        with self._lock:
            client = self._client
            transport = self._transport
            self._client = None
            self._transport = None
            self._connected = False
        self._close_transport(transport or self._transport_of(client))
        self._thread = None

    def _run(self) -> None:
        interval = float(self.spec.live_interval or 5.0)
        while not self._stop_event.is_set():
            started = self._clock()
            try:
                self.tick()
            except Exception as exc:      # noqa: BLE001 —— 线程不能因单轮异常退出
                self._record_error(f"tick 异常：{type(exc).__name__}: {exc}",
                                   level="WARN")
            # ★ 按**截止时刻**睡，而不是"干完活再睡一个周期"：冲量期一个 tick 要 3 秒，
            #   干完再睡 5 秒会让节奏变成 8 秒（2026-11-25 T4a 实测 7.5s）。
            #   这里保证"两次 tick 起点之间 ≈ interval"，只要单轮成本 < interval。
            elapsed = max(0.0, self._clock() - started)
            self._stop_event.wait(self._next_wait(elapsed, interval))

    @staticmethod
    def _next_wait(elapsed: float, interval: float) -> float:
        """距离下一个 tick 起点还该睡多久（成本超过周期就不睡）。"""
        return max(0.0, float(interval) - float(elapsed))

    # -- 状态 --------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "instrument_id": self.spec.instrument_id,
                "connected": bool(self._connected),
                "thread_alive": bool(self._thread is not None
                                     and self._thread.is_alive()),
                "ticks": self._ticks,
                "errors": self._errors,
                "anomaly_streak": self._anomaly_streak,
                "backoff_index": self._backoff_index,
                "last_tick_at": self._last_tick_at,
                "last_status_at": self._last_status_at,
                "last_values_at": self._last_values_at,
                "last_error": self._last_error,
                "rows": len(self._rows),
                "cached_testids": len(self._testid_cache),
                "testid_pending": len(self._jump_pending),
            }

    def rows(self) -> list[dict[str, Any]]:
        """最近一次发布的快照**副本**（调用方改返回值不影响内部状态）。"""
        with self._lock:
            return [dict(row) for row in self._rows]

    # -- tick --------------------------------------------------------------

    def tick(self) -> dict[str, Any]:
        started = self._clock()
        client = self._get_client()
        if client is None:
            self._note_anomaly("客户端未就绪")
            return self._finish_tick(started, status_n=0, inquiredf=0, published=0)

        # 1. 状态（一次调用问全部通道）
        try:
            status_rows = NewareClient.parse_status(client.getchlstatus(self._channel_objs))
        except Exception as exc:      # noqa: BLE001
            self._note_anomaly(f"状态查询失败：{type(exc).__name__}")
            return self._finish_tick(started, status_n=0, inquiredf=0, published=0)

        statuses: dict[str, dict[str, Any]] = {}
        for row in status_rows:
            key = grid_live.channel_key(row)
            if key in self._channel_set:
                statuses[key] = row
        if not statuses:
            # 空回应 / 一条本项目通道都没有：半死连接的典型症状。
            self._note_anomaly("状态回应为空或没有本项目通道")
            return self._finish_tick(started, status_n=0, inquiredf=0, published=0)

        self._mark_status_ok()

        # 2. 跳变进入 working → 最高优先级待查队列
        self._queue_working_jumps(statuses)

        # 3. 实时值（一次调用问全部通道）
        live: dict[str, dict[str, Any]] = {}
        live_failed = False
        try:
            for item in NewareClient.parse_inquire(client.inquire(self._channel_objs)):
                try:
                    channel, aux = parse_dev_field(str(item.get("dev", "")))
                except (TypeError, ValueError):
                    continue
                if aux == 0 and channel.key in self._channel_set:
                    live[channel.key] = item
        except Exception as exc:      # noqa: BLE001
            live_failed = True
            self._note_anomaly(f"实时值查询失败：{type(exc).__name__}")
        if not live and not live_failed:
            # 80 路一条实时值都没回来，按空响应处理（行仍按状态发，不冒充有值）。
            live_failed = True
            self._note_anomaly("实时值回应为空")
        if live:
            with self._lock:
                self._last_values_at = _iso_now()
        if live and not live_failed:
            self._mark_tick_ok()

        # 4. 组行 → 发布（先发布，testid 补查在后面，绝不阻塞快照）
        rows = self._build_rows(statuses, live, live_failed)
        with self._lock:
            self._rows = rows
        published = 0
        try:
            self.sink.publish(self.spec.instrument_id, rows)
            published = len(rows)
        except Exception as exc:      # noqa: BLE001
            self._record_error(f"快照发布失败：{type(exc).__name__}: {exc}",
                               level="WARN")

        # 5/6. testid 补查 + 台账（台账在聚合器锁外调用）
        # 异常轮可能已经触发重连并换了客户端，这里用当前那个。
        inquiredf = self._lookup_testids(self._get_client() or client, live)

        return self._finish_tick(started, status_n=len(statuses),
                                 inquiredf=inquiredf, published=published)

    # -- tick 内部 ---------------------------------------------------------

    def _get_client(self) -> Any:
        with self._lock:
            return self._client

    def _finish_tick(self, started: float, *, status_n: int, inquiredf: int,
                     published: int) -> dict[str, Any]:
        with self._lock:
            self._ticks += 1
            self._last_tick_at = _iso_now()
        return {
            "status_n": int(status_n),
            "inquiredf": int(inquiredf),
            "published": int(published),
            "cost_s": max(0.0, float(self._clock() - started)),
        }

    def _mark_status_ok(self) -> None:
        with self._lock:
            self._connected = True
            self._last_status_at = _iso_now()

    def _mark_tick_ok(self) -> None:
        """状态有效且实时值非空、无失败时，才清异常与退避计数。"""
        with self._lock:
            self._anomaly_streak = 0
            self._backoff_index = 0

    def _queue_working_jumps(self, statuses: dict[str, dict[str, Any]]) -> None:
        with self._lock:
            previous = self._last_statuses
            for key, row in statuses.items():
                raw = str(row.get("status") or "").lower()
                # 首次观测不算跳变；只有上一轮明确不是 working 才算。
                if raw == "working" and key in previous and previous[key] != "working":
                    self._jump_pending.setdefault(key, None)
            self._last_statuses = {
                key: str(row.get("status") or "").lower()
                for key, row in statuses.items()
            }

    def _build_rows(self, statuses: dict[str, dict[str, Any]],
                    live: dict[str, dict[str, Any]],
                    live_failed: bool) -> list[dict[str, Any]]:
        now = _iso_now()
        rows: list[dict[str, Any]] = []
        with self._lock:
            cached = dict(self._testid_cache)
        # 与 grid_live.build_snapshot 用**同一个** manifest 索引：214 本期
        # collect=none，没有桶 → hasDataset 全 False，页面不会给“分析 →”。
        dataset_keys = grid_live._manifest_index(self.data_dir)["keys"]
        for key in self._channels:
            row = grid_live.empty_snapshot(key)
            row["instrument_id"] = self.spec.instrument_id
            parts = key.split("-")
            row["slot"] = f"{parts[2]}-{parts[3]}" if len(parts) == 4 else None

            state = statuses.get(key)
            if state is None:
                row["message"] = "设备未返回此通道状态"
            else:
                raw = str(state.get("status") or "")
                row.update(deviceStatus=raw, status=grid_live.status_view(raw),
                           statusAt=now, reservepause=state.get("reservepause"))

            testid = cached.get(key)
            row["testId"] = testid
            row["hasDataset"] = bool(
                testid is not None and str(testid) != ""
                and (str(key), str(testid)) in dataset_keys)
            row["soh"] = grid_live.current_soh(self.data_dir, key, testid)

            item = live.get(key)
            if item is None:
                if row["deviceStatus"] != "unknown":
                    row["message"] = ("实时查询失败；通道状态仍来自设备"
                                      if live_failed else "实时数据暂不可读")
                    if row["status"] == "running":
                        row["status"] = "warn"
            else:
                row.update(
                    volt=grid_live.numeric(item.get("voltage")),
                    curr=grid_live.numeric(item.get("current")),
                    cap=grid_live.numeric(item.get("capacity")),
                    eng=grid_live.numeric(item.get("energy")),
                    stepType=item.get("step_type"),
                    # relativetime = 当前工步已进行秒数（totaltime 是整场测试）
                    stepTimeS=grid_live.numeric(item.get("relativetime")),
                    cycleId=item.get("cycle_id"),
                    stepId=item.get("step_id"),
                    # 214 的 inquire 回应里没有 barcode：缺失即 None，不许下标取值。
                    barcode=item.get("barcode") or None,
                    updateAt=now,
                    valuesAt=now,
                )
                if row["status"] == "running" and row["volt"] is None:
                    row["status"] = "warn"
                    row["message"] = "电压数据不可读"

            row["snapshotAt"] = now
            row["alerts"] = []
            row["retention"] = None
            rows.append(row)
        return rows

    def _lookup_testids(self, client: Any,
                        live: dict[str, dict[str, Any]]) -> int:
        """带时间预算的 testid 补查。返回本 tick **问过几路**（不是成功几路）。

        2026-11-25 T4a 实测换来的一条规矩：`inquiredf` 每次调用有约 0.42s 固定开销，
        单路 0.62s、批量 4 路 1.23s。逐路调用 = 每次都白付一次固定开销，还多几次
        往返让 BTS 长连接更容易进“半死”状态。所以这里**一个 tick 只发一次批量请求**，
        批量大小由剩余预算反推（预算 3 秒 → 约 12 路；稳态 cap 4 路 → 1.2 秒）。
        """
        budget = float(self.spec.testid_budget_s)
        with self._lock:
            unknown = any(ch not in self._testid_cache for ch in self._channels)
        cap = int(self.spec.testid_burst_per_tick if unknown
                  else self.spec.testid_probe_per_tick)
        cap = max(1, cap)

        candidates = self._lookup_candidates()[:cap]
        if not candidates:
            return 0
        # 用上一批实测的成本估计反推本批最多问几路（至少 1 路）。
        room = (budget - self._fixed_s) / max(self._per_channel_s, 1e-3)
        k = max(1, min(len(candidates), int(room) or 1))
        batch = candidates[:k]

        started = self._clock()
        try:
            resp = client.inquiredf([parse_channel(ch) for ch in batch], 0)
        except Exception as exc:      # noqa: BLE001
            self._record_error(
                f"testid 查询失败（{len(batch)} 路）：{type(exc).__name__}",
                level="WARN")
            return 0
        elapsed = max(0.0, self._clock() - started)
        if k:
            # 保守更新：把固定开销摊进来的 per-channel 会略偏高，下一批自动缩小。
            per = elapsed / k
            self._per_channel_s = 0.7 * self._per_channel_s + 0.3 * per

        rows = NewareClient.parse_inquiredf(resp)
        by_channel = {grid_live.channel_key(item): item for item in rows}
        now = self._clock()
        for channel in batch:
            with self._lock:
                self._last_probe[channel] = now
                self._jump_pending.pop(channel, None)
            row = by_channel.get(channel)
            if row is None or row.get("testid") in (None, ""):
                continue
            testid = str(row["testid"])
            with self._lock:
                self._testid_cache[channel] = testid
            self._note_ledger(channel, testid, row, live)
        return len(batch)

    def _lookup_candidates(self) -> list[str]:
        """待查通道顺序：① 跳变进 working ② 从未查过 ③ 最久没查过。"""
        ordered: list[str] = []
        seen: set[str] = set()

        def add(channel: str) -> None:
            if channel in self._channel_set and channel not in seen:
                seen.add(channel)
                ordered.append(channel)

        with self._lock:
            for channel in list(self._jump_pending):
                add(channel)
            for channel in self._channels:
                if channel not in self._last_probe:
                    add(channel)
            for channel in sorted(self._channels,
                                  key=lambda ch: self._last_probe.get(ch, -1e18)):
                add(channel)
        return ordered

    def _note_ledger(self, channel: str, testid: str,
                     row: dict[str, Any], live: dict[str, dict[str, Any]]) -> None:
        """新出现的 (channel, testid) 才写台账；此刻不在任何聚合器锁内。"""
        key = (channel, testid)
        with self._lock:
            if key in self._ledger_seen:
                return
            self._ledger_seen.add(key)
            status = self._last_statuses.get(channel, "unknown")
        barcode = (live.get(channel) or {}).get("barcode") or None
        try:
            self.ledger.note(
                channel, testid,
                status=status,
                uploaded=int(row.get("uploaded") or 0),
                complete=bool(row.get("complete")),
                barcode=barcode,
            )
        except Exception as exc:      # noqa: BLE001 —— 台账不能影响实时快照
            self._record_error(f"台账写入失败（{channel}）：{type(exc).__name__}",
                               level="WARN")

    # -- 异常 / 重连 -------------------------------------------------------

    def _note_anomaly(self, message: str) -> None:
        """记一轮异常；连续 2 轮就关连接、按退避序列重连。"""
        with self._lock:
            self._connected = False
            self._anomaly_streak += 1
            streak = self._anomaly_streak
        _log(f"{self.spec.instrument_id} 第 {streak} 轮异常：{message}", "WARN")
        if streak >= ANOMALY_LIMIT:
            self._reconnect()

    def _reconnect(self) -> None:
        delay = BACKOFF_SECONDS[min(self._backoff_index, len(BACKOFF_SECONDS) - 1)]
        self._backoff_index += 1
        _log(f"{self.spec.instrument_id} 关闭连接，{delay:g} 秒后重连", "WARN")

        with self._lock:
            client = self._client
            transport = self._transport
            self._client = None
            self._transport = None
            self._anomaly_streak = 0
        self._close_transport(transport or self._transport_of(client))

        self._sleep(delay)
        try:
            client = self._make_client()
        except Exception as exc:      # noqa: BLE001
            self._record_error(f"重连创建客户端失败：{type(exc).__name__}: {exc}",
                               level="WARN")
            return
        with self._lock:
            self._client = client
            self._transport = self._transport_of(client)
        try:
            # 重连也要重新核对通道：设备换了 / 线插错了要能发现。
            self._connect_and_verify(client)
            _log(f"{self.spec.instrument_id} 已重连，等待下一轮状态确认")
        except Exception as exc:      # noqa: BLE001 —— 重连失败不能让线程死掉
            with self._lock:
                self._client = None
                self._transport = None
                self._connected = False
            self._close_transport(self._transport_of(client))
            self._record_error(
                f"重连核对失败：{type(exc).__name__}: {exc}", level="WARN")

    def _record_error(self, message: str, level: str = "WARN") -> None:
        with self._lock:
            self._errors += 1
            self._last_error = message
        _log(message, level)

    # -- 客户端 / transport ------------------------------------------------

    def _make_client(self) -> ReadOnlyClient:
        if self._client_factory is not None:
            client = self._client_factory()
        else:
            transport = TcpTransport(self.spec.host,
                                     int(self.spec.port or 502),
                                     timeout=DEFAULT_TIMEOUT)
            client = ReadOnlyClient(NewareClient(transport, DEFAULT_TIMEOUT))
        assert isinstance(client, ReadOnlyClient), (
            "NewareStreamAdapter 只接受 ReadOnlyClient，"
            f"收到 {type(client).__name__}")
        return client

    @staticmethod
    def _transport_of(client: Any) -> Any:
        inner = getattr(client, "_inner", None)
        return getattr(inner, "transport", None)

    def _connect_and_verify(self, client: Any) -> None:
        """建连并核对 `getdevinfo`；通道不一致抛 `RegistryError`（spec §8）。"""
        transport = self._transport_of(client)
        connect = getattr(transport, "connect", None)
        if callable(connect):
            connect()
        info = NewareClient.parse_devinfo(client.getdevinfo())
        instruments.verify_channels(self.spec, info)

    @staticmethod
    def _close_transport(transport: Any) -> None:
        if transport is None:
            return
        close = getattr(transport, "close", None)
        if callable(close):
            try:
                close()
            except Exception:      # noqa: BLE001 —— 关闭失败不阻断重连
                pass
