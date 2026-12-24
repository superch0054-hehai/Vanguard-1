from __future__ import annotations

from datetime import datetime
from typing import Any

import control_queue
import startstop_queue
from neware_client import NewareClient, NewareError, parse_channel

from collector_base import log


class ControlMixin:
    def control_pass(self, max_items: int = 5) -> int:
        """执行控制队列。**只用 self.client**，不新开 BTS 连接。

        与实时快照/状态轮询/数据采集同一个线程串行执行。控制失败不影响采集：
        每条请求都会得到一个结果文件（done/refused/expired/failed）。
        """
        requests = control_queue.pending_requests(self.root)
        if not requests:
            return 0

        if self.cfg.dry_run:
            for req in requests:
                result = self._control_result(
                    req, "refused", ok=False, error="dry-run：控制请求不执行")
                self._control_finish(req, result)
                self._control_audit("refused", req, reason="dry-run")
            return len(requests)

        # 连接断了就让请求等下一轮重连；超过 60 秒会由过期分支作废。
        if self.client is None:
            return 0

        handled = 0
        for req in requests:
            if handled >= max_items:
                break

            if (req.get("_invalid")
                    or req.get("channel") not in control_queue.CONTROL_CHANNELS
                    or req.get("action") not in control_queue.CONTROL_ACTIONS):
                reason = str(req.get("_invalid") or "通道或动作不在白名单")
                result = self._control_result(req, "refused", ok=False,
                                              error=reason)
                self._control_finish(req, result)
                self._control_audit("refused", req, reason=reason)
                handled += 1
                continue

            if not control_queue.is_enabled():
                result = self._control_result(
                    req, "refused", ok=False, error="控制功能未使能")
                self._control_finish(req, result)
                self._control_audit("refused", req, reason="not enabled")
                handled += 1
                continue

            if control_queue.is_expired(req):
                result = self._control_result(req, "expired", ok=False,
                                              error="请求已超过 60 秒，作废")
                self._control_finish(req, result)
                self._control_audit("expired", req)
                handled += 1
                continue

            try:
                assert self.client is not None
                ch = parse_channel(str(req["channel"]))
                action = str(req["action"])
                if action == "light_on":
                    resp = self.client.light([ch], on=True)
                elif action == "light_off":
                    resp = self.client.light([ch], on=False)
                elif action == "clearflag":
                    resp = self.client.clearflag([ch])
                elif action == "resetalarm":
                    resp = self.client.resetalarm([ch])
                else:  # 白名单已挡住；这里防御式兜底
                    raise control_queue.ControlRequestError(f"未知动作 {action}")
                ack = NewareClient.parse_ack(resp)
                ok = bool(ack) and all(row.get("ok") for row in ack)
                result = self._control_result(
                    req, "done", ok=ok,
                    ack=[{"tag": row.get("tag"), "ack": row.get("ack"),
                          "ok": row.get("ok")} for row in ack],
                    error=None if ok else "设备回包为 false")
                self._control_audit("executed", req, ok=ok)
            except Exception as exc:  # noqa: BLE001
                result = self._control_result(
                    req, "failed", ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:300])
                self._control_audit("failed", req, error=result["error"])
                if isinstance(exc, NewareError):
                    # 只标状态、不计轮数：一条控制命令失败不等于连接坏了，
                    # 但它确实说明“这条连接现在不干净”，日志里不该是空白。
                    self._degrade(f"控制命令 {req.get('action')} 通讯失败")

            self._control_finish(req, result)
            handled += 1

        control_queue.prune_results(self.root)
        return handled

    def _control_finish(self, req: dict[str, Any],
                        result: dict[str, Any]) -> None:
        """结果写不进去也只能记日志，绝不让主循环崩、更不允许下一轮重发命令。"""
        try:
            control_queue.finish_request(self.root, req, result)
        except Exception as exc:      # noqa: BLE001
            log(f"控制结果写入失败（请求 {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _control_audit(event: str, req: dict[str, Any], **detail: Any) -> None:
        try:
            control_queue.audit(event, req, **detail)
        except Exception as exc:      # noqa: BLE001
            log(f"控制审计写入失败（{event} / {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _control_result(req: dict[str, Any], state: str, *, ok: bool,
                        ack: list[dict[str, Any]] | None = None,
                        error: str | None = None) -> dict[str, Any]:
        return {
            "id": req.get("id"),
            "channel": req.get("channel"),
            "action": req.get("action"),
            "state": state,
            "ok": ok,
            "ack": ack or [],
            "executed_at": datetime.now().isoformat(timespec="seconds"),
            "created_at": req.get("created_at"),
            "expires_after_s": (req.get("expires_after_s")
                                or control_queue.EXPIRES_AFTER_S),
            "source": req.get("source"),
            "client": req.get("client"),
            "error": error,
        }

    @staticmethod
    def _row_key(row: dict[str, Any]) -> str:
        return "-".join(str(row.get(k)) for k in
                        ("devtype", "devid", "subdevid", "chlid"))

    def startstop_pass(self, max_items: int = 1) -> int:
        """执行启动/停止队列。本地闸 + 设备闸，全程只用 self.client。

        与低风险 `control_pass` 分开：start/stop 会改变测试本身，
        过期时间、审计文件、结果目录都独立。
        """
        requests = startstop_queue.pending_requests(self.root)
        if not requests:
            return 0
        if self.cfg.dry_run:
            for req in requests:
                result = self._startstop_result(req, "refused", ok=False,
                                                error="dry-run：设备命令不执行")
                self._startstop_finish(req, result)
                self._startstop_audit("refused", req, reason="dry-run")
            return len(requests)
        if self.client is None:
            return 0

        handled = 0
        for req in requests:
            if handled >= max_items:
                break
            if (req.get("_invalid")
                    or req.get("channel") not in startstop_queue.CHANNELS
                    or req.get("action") not in startstop_queue.ACTIONS):
                reason = str(req.get("_invalid") or "通道或动作不在白名单")
                result = self._startstop_result(req, "refused", ok=False, error=reason)
                self._startstop_finish(req, result)
                self._startstop_audit("refused", req, reason=reason)
                handled += 1
                continue
            if not startstop_queue.is_enabled():
                result = self._startstop_result(
                    req, "refused", ok=False, error="启动/停止未使能")
                self._startstop_finish(req, result)
                self._startstop_audit("refused", req, reason="not enabled")
                handled += 1
                continue
            if startstop_queue.is_expired(req):
                result = self._startstop_result(
                    req, "expired", ok=False,
                    error=f"请求已超过 {startstop_queue.EXPIRES_AFTER_S} 秒，作废")
                self._startstop_finish(req, result)
                self._startstop_audit("expired", req)
                handled += 1
                continue

            self._startstop_audit("requested", req)
            try:
                assert self.client is not None
                ch = parse_channel(str(req["channel"]))
                if req["action"] == "start":
                    acks = self._startstop_start(ch, req)
                elif req["action"] == "stop":
                    acks = self._startstop_stop(ch, req)
                elif req["action"] == "continue":
                    acks = self._startstop_continue(ch, req)
                else:
                    acks = self._startstop_pause(ch, req)
                ok = bool(acks) and all(row.get("ok") for row in acks)
                result = self._startstop_result(
                    req, "done", ok=ok, ack=acks,
                    error=None if ok else "设备回包为 false")
                self._startstop_audit("executed", req, ok=ok)
            except startstop_queue.StartStopError as exc:
                result = self._startstop_result(
                    req, "refused", ok=False, error=str(exc)[:300])
                self._startstop_audit("refused", req, reason=result["error"])
            except NewareError as exc:
                # 协议层 assert_startable 的拒绝也是 refused；通讯错误才是 failed。
                state = "refused" if "拒绝启动" in str(exc) else "failed"
                result = self._startstop_result(
                    req, state, ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:300])
                self._startstop_audit(state, req, error=result["error"])
                if state == "failed":
                    self._degrade(f"设备命令 {req.get('action')} 通讯失败")
            except Exception as exc:  # noqa: BLE001
                result = self._startstop_result(
                    req, "failed", ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:300])
                self._startstop_audit("failed", req, error=result["error"])

            if req["action"] == "start" and result.get("ok"):
                try:
                    startstop_queue.record_start(self.root, req)
                except Exception as exc:      # noqa: BLE001
                    log(f"启动参数记录失败（{req.get('id')}）：{exc}", "ERROR")

            self._startstop_finish(req, result)
            handled += 1

        startstop_queue.prune_results(self.root)
        return handled

    def _startstop_start(self, ch: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝启动")
        status = str(rows[0].get("status") or "").lower()
        if status not in ("finish", "stop", "protect"):
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只允许在 finish/stop/protect 启动")
        backup = None
        if req.get("backupDir"):
            backup = {"backupdir": req["backupDir"],
                      "filetype": int(req.get("fileType") or 0)}
        response = self.client.start([(ch, req["stepFile"], req["barcode"])],
                                     backup=backup)
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "start" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 start 回执")
        return [{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                for r in acks]

    def _startstop_stop(self, ch: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝停止")
        status = str(rows[0].get("status") or "").lower()
        if status not in ("working", "pause"):
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只有 working/pause 允许停止")
        tests = [r for r in self.client.parse_inquiredf(self.client.inquiredf([ch]))
                 if self._row_key(r) == req["channel"]]
        expected = str(req.get("expectedTestId") or "")
        if len(tests) != 1 or not expected or \
                str(tests[0].get("testid") or "") != expected:
            raise startstop_queue.StartStopError("测试号已变化或无法确认，请刷新页面后重试")
        response = self.client.stop([ch])
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "stop" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 stop 回执")
        return [{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                for r in acks]

    def _startstop_continue(self, ch: Any,
                            req: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝接续")
        status = str(rows[0].get("status") or "").lower()
        if status != "pause":
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只有 pause 允许接续")
        tests = [r for r in self.client.parse_inquiredf(self.client.inquiredf([ch]))
                 if self._row_key(r) == req["channel"]]
        expected = str(req.get("expectedTestId") or "")
        if len(tests) != 1 or not expected or \
                str(tests[0].get("testid") or "") != expected:
            raise startstop_queue.StartStopError("测试号已变化或无法确认，请刷新页面后重试")
        response = self.client.continue_run([ch])
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "continue" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 continue 回执")
        return [{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                for r in acks]

    @staticmethod
    def _pause_reservations(ch: Any, resp: Any) -> int:
        """数 getpause 回包里该通道的预约条数（协议：<getpause count=N><data …/>）。"""
        total = 0
        for el in resp.root.iter("getpause"):
            key = "-".join(str(el.get(k)) for k in
                           ("devtype", "devid", "subdevid", "chlid"))
            if key != ch.key:
                continue
            try:
                count = int(el.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            total += max(count, len(list(el.iter("data"))))
        return total

    def _startstop_pause(self, ch: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
        """预约暂停：到当前工步/圈边界才生效，**不是立即断流**。

        BTS 没有 pause 命令，只有 setpause(cycleid/stepid)，-1 = 当前工步/圈。
        发完用 **getpause** 回读（`<getpause count=N><data …/>`）—— 协议里
        `getchlstatus.reservepause` 在这台设备上 8 路都返回 1，不能拿来当证据。
        """
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝预约暂停")
        status = str(rows[0].get("status") or "").lower()
        if status != "working":
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只有 working 允许预约暂停")
        tests = [r for r in self.client.parse_inquiredf(self.client.inquiredf([ch]))
                 if self._row_key(r) == req["channel"]]
        expected = str(req.get("expectedTestId") or "")
        if len(tests) != 1 or not expected or \
                str(tests[0].get("testid") or "") != expected:
            raise startstop_queue.StartStopError("测试号已变化或无法确认，请刷新页面后重试")
        response = self.client.setpause([ch], cycleid=-1, stepid=-1)
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "setpause" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 setpause 回执")
        count = self._pause_reservations(ch, self.client.getpause([ch]))
        if count <= 0:
            raise startstop_queue.StartStopError(
                "设备回执 ok，但 getpause 回读没有预约记录，请到 BTS 上核对")
        return ([{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                 for r in acks]
                + [{"tag": "readback", "ack": f"getpause count={count}", "ok": True}])

    def _startstop_finish(self, req: dict[str, Any],
                          result: dict[str, Any]) -> None:
        try:
            startstop_queue.finish_request(self.root, req, result)
        except Exception as exc:      # noqa: BLE001
            log(f"设备命令结果写入失败（请求 {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _startstop_audit(event: str, req: dict[str, Any], **detail: Any) -> None:
        try:
            startstop_queue.audit(event, req, **detail)
        except Exception as exc:      # noqa: BLE001
            log(f"设备命令审计写入失败（{event} / {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _startstop_result(req: dict[str, Any], state: str, *, ok: bool,
                          ack: list[dict[str, Any]] | None = None,
                          error: str | None = None) -> dict[str, Any]:
        return {
            "id": req.get("id"),
            "channel": req.get("channel"),
            "action": req.get("action"),
            "state": state,
            "ok": ok,
            "ack": ack or [],
            "executed_at": datetime.now().isoformat(timespec="seconds"),
            "created_at": req.get("created_at"),
            "expires_after_s": (req.get("expires_after_s")
                                or startstop_queue.EXPIRES_AFTER_S),
            "source": req.get("source"),
            "client": req.get("client"),
            "error": error,
        }
