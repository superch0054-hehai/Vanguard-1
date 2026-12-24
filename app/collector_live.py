from __future__ import annotations

import time
from typing import Any

import grid_live
import guard

from collector_base import log


class LiveSnapshotMixin:
    @staticmethod
    def _snapshot_problem(rows: list[dict[str, Any]]) -> str:
        """整份快照“设备根本没回答”的判据 —— 返回原因，空串 = 这份快照有效。

        判据（与原来的布尔版完全一致，只是把原因说出来，好让状态日志一眼看出
        是哪一条命令没回来）：
        * 不是八行 → 状态查询没结果；
        * 八行连 `deviceStatus` 都是 unknown → 状态查询没结果；
        * 八行都没有 `updateAt` → 实时值查询没结果。
        只缺一两路（例如某通道真离线）仍是有效快照，照常写，页面会单独标警告。
        """
        if len(rows) != len(grid_live.LIVE_CHANNELS):
            return f"只拿到 {len(rows)} 路通道（应为 {len(grid_live.LIVE_CHANNELS)} 路）"
        if all(str(row.get("deviceStatus") or "unknown") == "unknown"
               for row in rows):
            return "8 路 deviceStatus 全 unknown（状态查询没结果）"
        if all(row.get("updateAt") is None for row in rows):
            return "8 路 updateAt 全空（实时值查询没结果）"
        return ""

    def _live_failed(self, message: str) -> bool:
        """快照异常：不写空白快照；连续两轮就断开重连（修长连接半死）。"""
        self._note_live_error(message)
        self._note_anomaly("live", message)
        return False

    def _publish_live(self, rows: list[dict[str, Any]]) -> None:
        """发布实时快照。聚合器可用就走聚合器，任何异常回退单设备写入。

        告警只打一次（`_agg_warned`）：聚合器长期不可用时不要每 5 秒刷一行，
        恢复后清掉标志，下次故障再提示。
        """
        try:
            import live_aggregator
            live_aggregator.publish_rows(self.root, rows)
            self._agg_warned = False
            return
        except Exception as exc:      # noqa: BLE001
            if not getattr(self, "_agg_warned", False):
                self._agg_warned = True
                log(f"聚合器发布失败，回退单设备快照：{type(exc).__name__}", "WARN")
        grid_live.write_snapshot(self.root, rows)

    def live_pass(self) -> bool:
        """写一份四通道实时快照。只读设备，不改变采集状态。

        ★ 它和 poll_once / 增量 / 结束补采在**同一个线程**里串行执行。
        这是“采集器是唯一 502 客户端”的实现方式 —— 不新开连接、不引入并发。
        ★ 2026-10-23：空响应**不写快照**。BTS 长连接超时后可能进入“每条命令
          都收到空包”的半死状态，写出去会变成一份“新鲜但全空”的快照，页面看
          起来像设备没数据；现在保留上一份好快照，并在连续两轮异常后主动重连。
        """
        if self.cfg.dry_run or self.cfg.live_interval <= 0:
            return False
        if self.client is None:
            # 连接正在恢复（重连由主循环负责）。这里既不写快照也不记异常 ——
            # 把“正在重连”再算成一次故障，会让连续异常计数失真。
            return False
        try:
            rows = grid_live.build_snapshot(self.client, self.root,
                                            on_status=self._write_status_snapshot)
        except Exception as exc:      # noqa: BLE001
            return self._live_failed(f"实时快照生成失败：{type(exc).__name__}")
        problem = self._snapshot_problem(rows)
        if problem:
            return self._live_failed(f"{problem}，保留上一份快照")
        self._attach_alerts(rows)
        try:
            self._publish_live(rows)
        except OSError as exc:
            # 写盘失败是磁盘的事，不是连接的 —— 只提示，不计异常轮。
            self._note_live_error(f"快照写入失败：{exc}")
            return False
        self._last_live_rows = rows
        self._last_live_at = time.monotonic()
        self._mark_healthy("live")
        problem = next((str(row.get("message")) for row in rows
                        if row.get("message")), "")
        self._note_live_error(problem)
        return True

    def _attach_alerts(self, rows: list[dict[str, Any]]) -> None:
        """给快照挂"建议人工暂停"的提示。只读本地桶，不发设备命令。"""
        for row in rows:
            row["alerts"] = []
            row["retention"] = None
            if row.get("deviceStatus") != "working":
                continue
            testid = row.get("testId")
            if not testid:
                continue
            try:
                ctx = guard.context_for(self.root, row["channel"], str(testid),
                                        finished_hint=False)
                state = self._guard_state.setdefault(row["channel"], {})
                row["retention"] = ctx.retention
                row["alerts"] = guard.evaluate(row, ctx, state)
            except Exception as exc:      # noqa: BLE001 —— 守卫不能影响采集
                log(f"守卫规则评估失败（{row.get('channel')}）：{exc}", "WARN")
        self._log_alerts(rows)

    def _log_alerts(self, rows: list[dict[str, Any]]) -> None:
        """告警出现/解除各写一行，不每 5 秒刷屏。"""
        for row in rows:
            key = row.get("channel")
            texts = tuple(str(a.get("text")) for a in (row.get("alerts") or []))
            prev = self._guard_last.get(key)
            if prev == texts:
                continue
            self._guard_last[key] = texts
            if texts:
                log(f"守卫提示 {key}：{'；'.join(texts)}", "WARN")
            elif prev:
                log(f"守卫提示 {key}：已解除")

    def _write_status_snapshot(self, partial: list[dict[str, Any]]) -> None:
        """状态段先落盘：保留上一份快照的数值，只更新状态字段。

        build_snapshot 一读完 getchlstatus 就回调这里；随后 inquire/inquiredf
        再慢（协议单条上限 30s）也拖不住"暂停/停止"这类状态变化。
        数值的新鲜度由 `valuesAt` 单独记，绝不用状态时间冒充。
        """
        prev = {row.get("channel"): row for row in self._last_live_rows}
        merged: list[dict[str, Any]] = []
        changed = False
        for row in partial:
            key = row["channel"]
            old = prev.get(key)
            base = dict(old or grid_live.empty_snapshot(key))
            new_dev = row.get("deviceStatus")
            # 只在**设备状态本身**变化时先写：设备状态没变就保留上一份
            # （含"缺实时值→warn"这类派生状态），避免把好快照改成假的 running。
            if old is None or old.get("deviceStatus") != new_dev:
                changed = True
                base["status"] = row.get("status")
                base["deviceStatus"] = new_dev
                base["statusAt"] = row.get("statusAt")
                base["reservepause"] = row.get("reservepause")
                if row.get("message"):
                    base["message"] = row["message"]
            merged.append(base)
        # 状态没变就不写：实时值全空这类"半死连接"轮次不能覆盖上一份好快照。
        if not changed:
            return
        try:
            self._publish_live(merged)
            # 记住这次状态：下一轮状态没再变就不重复写（数值仍是旧的，靠 valuesAt 区分）。
            self._last_live_rows = merged
        except OSError as exc:
            self._note_live_error(f"快照写入失败：{exc}")

    def _note_live_error(self, message: str) -> None:
        """只在状态变化时打日志：设备长时间断线时不要每 10 秒刷一行。"""
        if message == self._last_live_error:
            return
        if message:
            log(f"实时快照：{message}", "WARN")
        elif self._last_live_error:
            log("实时快照已恢复")
        self._last_live_error = message
