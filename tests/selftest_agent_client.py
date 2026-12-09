#!/usr/bin/env python3
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402
# -*- coding: utf-8 -*-
"""agent_client.frames() 的离线测试：假 QwenPaw（本地 http.server），**不连真机、不碰盒子**。

★ 为什么单独一套：`frames()` 里的三件事都属于"只有真跑才看得见、坏了从页面上看不出来"
  的那一类 ——
    ① 请求体带不带 `channel`、`session_id` 是不是空的（空 = 落到 QwenPaw 共享的
       "default" 会话：上下文串味，上一轮没收尾时下一轮直接 409）；
    ② 409 之后有没有**先 stop 再重试**（不停就对着一个还在跑的会话重试，必然又 409）；
    ③ 客户端中途走开 / 流超时时有没有把 agent 那一轮停掉（不停它会在服务端一直跑到
       结束，用户下一次追问就报"上一轮还在收尾"）。
  这些错的表现只是"追问不好使"，靠翻日志很难定位 —— 所以这里用**真的 HTTP** 钉住。

覆盖：正常流 / 工具返回两帧（in_progress + completed）与 state / 首次 409 后重试成功 /
      两次 409 / 客户端 gen.close() / 流超时 / 退化输出 / agent 自己 failed /
      其它 HTTP 错误码 / 空 session_id 的唯一性。

用法：python selftest_agent_client.py      （rc=0 全过）
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import agent_client as A

BAR = "=" * 72


class Checker:
    """与其它 selftest 同款：逐条 PASS/FAIL，最后给计数与 rc。"""

    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def eq(self, got, want, label: str) -> None:
        self.ok(got == want, label, f"得到 {got!r}，期望 {want!r}")

    def ok(self, cond: bool, label: str, extra: str = "") -> None:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


def _question(body: dict) -> str:
    """从请求体里取"这次发出去的问题正文"（开场白 + 问题）。取不到回空串。"""
    try:
        return str(body["input"][0]["content"][0]["text"])
    except (KeyError, IndexError, TypeError):
        return ""


class FakeQwenPaw:
    """假 QwenPaw 的"行为剧本" + 收到过的请求（处理线程共享，用锁护住）。

    剧本字段（每次测试前 `reset()`）：
        frames      这一轮要发的 SSE 帧（dict 列表）
        busy_left   还要回几次 409（模拟"同一 chat 上一轮还没收尾"）
        hold_after  发到第 N 帧就停住等 `release`（模拟"流卡住 / 客户端中途走开"）
        fail_status 非 0 时直接回这个 HTTP 错误码（测"其它错误码照旧分类"）
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.release = threading.Event()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.chats: list[tuple[str, dict]] = []   # [(path, body)]，POST /api/console/chat
            self.stops: list[str] = []                # stop 请求的完整 path（含 query）
            self.frames: list[dict] = []
            self.busy_left = 0
            self.hold_after = None
            self.fail_status = 0
        # ★ 每次都换一个新的 Event：上一个测试里还在 wait 的处理线程拿的是旧对象，
        #   不会被下一次 reset 的 clear() 又卡住。
        self.release = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    """假的 QwenPaw 端点：`/api/console/chat`（SSE）与 `/api/console/chat/stop`。"""

    protocol_version = "HTTP/1.0"     # 不写 Content-Length = "读到连接关闭"，SSE 正合适

    def log_message(self, *args):     # 测试里不要访问日志噪音
        pass

    def _json(self, code: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            pass                      # 客户端已经走开（超时测试里就是这样）

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n > 0 else b""
        fake = self.server.fake       # type: ignore[attr-defined]

        if self.path.startswith("/api/console/chat/stop"):
            with fake.lock:
                fake.stops.append(self.path)
            self._json(200, {"ok": True})
            return

        if not self.path.startswith("/api/console/chat"):
            self._json(404, {"detail": "not found"})
            return

        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}

        with fake.lock:
            fake.chats.append((self.path, body))
            busy = fake.busy_left > 0
            if busy:
                fake.busy_left -= 1
            frames = list(fake.frames)
            hold_after = fake.hold_after
            fail_status = fake.fail_status
            release = fake.release

        if busy:
            self._json(409, {"detail": "A task is already running for this chat"})
            return
        if fail_status:
            self._json(fail_status, {"detail": "fake error"})
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        held = False
        try:
            for i, f in enumerate(frames):
                self.wfile.write(("data: " + json.dumps(f, ensure_ascii=False)
                                  + "\n\n").encode("utf-8"))
                self.wfile.flush()
                if hold_after is not None and (i + 1) >= hold_after and not held:
                    held = True
                    release.wait(5)   # "卡住"：等测试把客户端关掉/超时，再继续写
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# 各个场景
# ---------------------------------------------------------------------------
def test_normal(c: Checker, fake: FakeQwenPaw) -> None:
    """正常流：delta… + done；请求体必须带 channel=console、session_id 非空。"""
    fake.reset()
    fake.frames = [
        {"object": "response", "status": "created"},
        {"object": "content", "type": "text", "delta": True, "text": "你好"},
        {"object": "content", "type": "text", "delta": True, "text": "，我是助手"},
        {"object": "response", "status": "completed"},
    ]
    ev = list(A.frames("你好吗"))
    c.ok([x[0] for x in ev] == ["delta", "delta", "done"]
         and ev[-1] == ("done", "你好，我是助手"),
         "★ 正常流：逐字 delta + 最后 done（事件契约没变）", str(ev))
    c.eq(len(fake.chats), 1, "正常流只发一次请求")
    if not fake.chats:
        return
    path, body = fake.chats[0]
    c.eq(path, "/api/console/chat", "请求路径是 /api/console/chat")
    c.ok(body.get("channel") == "console",
         "★★ 请求体显式带 channel=console（不写就按服务端默认通道走）",
         repr(body.get("channel")))
    sid = body.get("session_id")
    c.ok(isinstance(sid, str) and bool(sid.strip()),
         "★★ 空 session_id 被补成非空（不落到共享的 default 会话）", repr(sid))
    c.ok("你好吗" in _question(body), "问题是这一次真发出去的（开场白 + 问题）",
         _question(body)[-30:])
    c.eq(len(fake.stops), 0, "正常完成 → 不 stop")


def test_tool_call_events(c: Checker, fake: FakeQwenPaw) -> None:
    """工具调用：既有 `tool` 话术不变；有/无返回各一条 `tool_call`（后者在 done 前）。

    ★ 这是批 1 的事件契约：参数与返回只进 `tool_call`（旁路/trace 用），**不改**界面
      看到的 `("tool", 话术)`；没等到 `plugin_call_output` 的调用必须在收尾（done/error）
      之前补一条 `ok=False`，否则"调了但没返回"会被静默吞掉。
    """
    fake.reset()
    fake.frames = [
        {"object": "message", "type": "plugin_call", "role": "assistant",
         "status": "in_progress", "content": []},
        # 没有对应调用的返回帧：无法归属 → 不发事件（宁可不发，不乱认）
        {"object": "message", "type": "plugin_call_output", "role": "tool",
         "status": "completed",
         "content": [{"type": "data", "data": {"name": "lab-actions__orphan",
                                               "output": "孤儿输出"}}]},
        {"object": "message", "type": "plugin_call", "role": "assistant",
         "status": "completed",
         "content": [{"type": "data",
                      "data": {"name": "lab-actions__lab_cell_summary",
                               "arguments": "{\"channel\": \"10-2\"}"}}]},
        {"object": "message", "type": "plugin_call_output", "role": "tool",
         "status": "completed",
         "content": [{"type": "data",
                      "data": {"name": "lab-actions__lab_cell_summary",
                               "output": "容量保持率 83.32% dataset_id=ds-1"}}]},
        {"object": "message", "type": "plugin_call", "role": "assistant",
         "status": "completed",
         "content": [{"type": "data",
                      "data": {"name": "lab-actions__lab_list_datasets",
                               "arguments": "{坏掉的"}}]},
        {"object": "content", "type": "text", "delta": True, "text": "保持率 "},
        {"object": "content", "type": "text", "delta": True, "text": "83.32%"},
        {"object": "response", "status": "completed"},
    ]
    ev = list(A.frames("问题", "s-toolcall"))
    c.eq([x[0] for x in ev],
         ["tool", "tool", "tool_call", "tool", "delta", "delta", "tool_call", "done"],
         "★ 事件种类与顺序：有返回的立刻发；没返回的收尾补在 done 前（孤儿返回不发）")
    c.eq([x for x in ev if x[0] == "tool"],
         [("tool", A.TOOL_SAY_FALLBACK), ("tool", "正在查这颗电芯的数据…"),
          ("tool", "正在查已采集的数据集…")],
         "★★ 既有 tool 话术与顺序一个字不变（in_progress 仍只说通用那句）")
    calls = [x[1] for x in ev if x[0] == "tool_call"]
    c.eq(len(calls), 2, "两次 completed 调用 → 恰好两条 tool_call", )
    if len(calls) == 2:
        c.eq(calls[0], {"tool": "lab_cell_summary", "args": {"channel": "10-2"},
                        "args_raw": "{\"channel\": \"10-2\"}",
                        "output": "容量保持率 83.32% dataset_id=ds-1", "ok": True},
             "★ 有返回：args 是 dict、output 原文、ok=True")
        c.eq(calls[1], {"tool": "lab_list_datasets", "args": None,
                        "args_raw": "{坏掉的", "output": "", "ok": False},
             "★ 没等到返回：收尾补 ok=False、output 空串（args 非法 → None）")
    c.eq([x for x in ev if x[0] in ("delta", "done")],
         [("delta", "保持率 "), ("delta", "83.32%"), ("done", "保持率 83.32%")],
         "★ delta/done 的顺序与内容不变")
    idx_false = next((i for i, x in enumerate(ev)
                      if x[0] == "tool_call" and x[1].get("ok") is False), -1)
    idx_done = next((i for i, x in enumerate(ev) if x[0] == "done"), -1)
    c.ok(0 <= idx_false < idx_done,
         "★★ 未返回的 tool_call 在 done **之前**补发", f"{idx_false} vs {idx_done}")

    # ★ 所有"提前收尾"的路径也必须在 done/error 之前补 ok=False（不许静默丢调用）。
    base_call = {"object": "message", "type": "plugin_call", "role": "assistant",
                 "status": "completed",
                 "content": [{"type": "data",
                              "data": {"name": "lab-actions__lab_cell_summary",
                                       "arguments": "{\"channel\": \"10-2\"}"}}]}
    scenarios = [
        ("completed-empty", [base_call, {"object": "response", "status": "completed"}],
         "AGENT_EMPTY"),
        ("failed", [base_call, {"object": "response", "status": "failed",
                                "error": {"code": "MODEL_EXECUTION_ERROR",
                                          "message": "x"}}],
         "MODEL_EXECUTION_ERROR"),
        ("degenerate", [base_call] + [{"object": "content", "type": "text",
                                       "delta": True, "text": "！！！！"}] * 4,
         "AGENT_DEGENERATED"),
        ("truncated", [base_call], "AGENT_EMPTY"),
    ]
    for label, frames, code in scenarios:
        fake.reset()
        fake.frames = frames
        got = list(A.frames("问题", "s-" + label))
        tail_calls = [x[1] for x in got if x[0] == "tool_call"]
        c.ok(len(tail_calls) == 1 and tail_calls[0]["ok"] is False
             and tail_calls[0]["output"] == "",
             f"★ {label}：未返回的调用补成 ok=False", str(got))
        c.ok(bool(got) and got[-1][0] == "error" and got[-1][1] == code
             and any(x[0] == "tool_call" for x in got[:-1]),
             f"★★ {label}：tool_call 在 error 之前（收尾不吞调用）", str(got))


def test_output_in_progress_and_state(c: Checker, fake: FakeQwenPaw) -> None:
    """真机两帧 output（in_progress 空帧 + completed 带 state）：只认 completed、ok 看 state。

    ★ 2026-12-09 真机 bug：旧实现拿 in_progress 帧配对（output=""、ok=True），把 pending
      消耗掉；随后真正带结果的 completed 帧因 pending 已空被丢掉 → 旁路 output_chars=0，
      Guard 拿不到工具结果，把正确的 88.44% 标成 unverified_number。
    """
    call = {"object": "message", "type": "plugin_call", "role": "assistant",
            "status": "completed",
            "content": [{"type": "data",
                         "data": {"name": "lab-actions__lab_cell_summary",
                                  "arguments": "{\"channel\": \"10-1\"}"}}]}
    # 真机第一帧：调用刚开始、还没有结果
    empty_out = {"object": "message", "type": "plugin_call_output", "role": "tool",
                 "status": "in_progress", "content": []}
    # 真机第二帧：completed 才带 output 与 state
    ok_out = {"object": "message", "type": "plugin_call_output", "role": "tool",
              "status": "completed",
              "content": [{"type": "data",
                           "data": {"call_id": "call-1",
                                    "name": "lab-actions__lab_cell_summary",
                                    "output": "通道 10-1 容量保持率 88.44%",
                                    "state": "success"}}]}
    fake.reset()
    fake.frames = [call, empty_out, ok_out,
                   {"object": "content", "type": "text", "delta": True,
                    "text": "容量保持率 88.44%"},
                   {"object": "response", "status": "completed"}]
    ev = list(A.frames("10-1 保持率", "s-out-two-frames"))
    calls = [x[1] for x in ev if x[0] == "tool_call"]
    c.eq(len(calls), 1,
         "★★ 两帧 output（in_progress + completed）→ 只发 1 个 tool_call（不重复、不丢）")
    if calls:
        c.eq(calls[0]["output"], "通道 10-1 容量保持率 88.44%",
             "★★ completed 帧的 output 被保留（in_progress 空帧不配对）")
        c.ok(calls[0]["ok"] is True, "★★ state=success → ok=True", str(calls[0]))

    # state=error：completed 帧照样配对，output 里的错误文本必须保留、ok=False
    err_out = {"object": "message", "type": "plugin_call_output", "role": "tool",
               "status": "completed",
               "content": [{"type": "data",
                            "data": {"call_id": "call-2",
                                     "name": "lab-actions__lab_cell_summary",
                                     "output": "ToolNotFoundError: 没有这个工具",
                                     "state": "error"}}]}
    fake.reset()
    fake.frames = [call, err_out,
                   {"object": "content", "type": "text", "delta": True, "text": "查不到"},
                   {"object": "response", "status": "completed"}]
    ev = list(A.frames("问题", "s-out-error"))
    calls = [x[1] for x in ev if x[0] == "tool_call"]
    c.eq(len(calls), 1, "error 态 completed 帧照样配对")
    if calls:
        c.eq(calls[0]["output"], "ToolNotFoundError: 没有这个工具",
             "★★ state=error → output 保留错误文本（不吞证据）")
        c.ok(calls[0]["ok"] is False, "★★ state=error → ok=False", str(calls[0]))

    # in_progress 帧不消耗 pending：两次调用 + 中间夹一个空帧，completed 仍按先进先出配对
    call2 = {"object": "message", "type": "plugin_call", "role": "assistant",
             "status": "completed",
             "content": [{"type": "data",
                          "data": {"name": "lab-actions__lab_list_datasets",
                                   "arguments": "{}"}}]}
    ok_out2 = {"object": "message", "type": "plugin_call_output", "role": "tool",
               "status": "completed",
               "content": [{"type": "data",
                            "data": {"call_id": "call-3",
                                     "name": "lab-actions__lab_list_datasets",
                                     "output": "找到 2 个数据集",
                                     "state": "success"}}]}
    fake.reset()
    fake.frames = [call, empty_out, call2, ok_out, ok_out2,
                   {"object": "content", "type": "text", "delta": True, "text": "好了"},
                   {"object": "response", "status": "completed"}]
    ev = list(A.frames("问题", "s-fifo"))
    calls = [x[1] for x in ev if x[0] == "tool_call"]
    c.eq([(x["tool"], x["output"], x["ok"]) for x in calls],
         [("lab_cell_summary", "通道 10-1 容量保持率 88.44%", True),
          ("lab_list_datasets", "找到 2 个数据集", True)],
         "★★ in_progress 空帧不消耗 pending：两次调用仍按先进先出配对")


def test_409_retry(c: Checker, fake: FakeQwenPaw) -> None:
    """首次 409：先 stop，再用**同一个会话、同一个问题**重试一次 → done。"""
    fake.reset()
    fake.busy_left = 1
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "重试后的回答"},
        {"object": "response", "status": "completed"},
    ]
    ev = list(A.frames("同一个问题", "s-409"))
    c.ok(bool(ev) and ev[-1] == ("done", "重试后的回答")
         and not any(x[0] == "error" for x in ev),
         "★★ 首次 409 → stop 后重试一次 → 最终拿到 done", str(ev))
    c.eq(len(fake.chats), 2, "409 之后**重试了一次**（共 2 次请求）")
    c.eq(len(fake.stops), 1, "首次 409 后调用了 stop（就一次）")
    stop_path = fake.stops[0] if fake.stops else ""
    c.ok("/api/console/chat/stop" in stop_path and "chat_id=s-409" in stop_path,
         "★★ stop 打的正是这次用的会话号（chat_id=<sid>）", stop_path)
    if len(fake.chats) == 2:
        c.ok("同一个问题" in _question(fake.chats[1][1]),
             "重试发的是同一个问题", _question(fake.chats[1][1])[-30:])
    c.ok(len(fake.chats) >= 1
         and all(b.get("session_id") == "s-409" for _, b in fake.chats),
         "★ 重试用**同一个 session_id**（不是偷偷换个新会话）",
         str([b.get("session_id") for _, b in fake.chats]))


def test_409_twice(c: Checker, fake: FakeQwenPaw) -> None:
    """两次 409：重试只做一次，最后如实报 AGENT_BUSY。"""
    fake.reset()
    fake.busy_left = 2
    ev = list(A.frames("问题", "s-busy"))
    c.ok([x[0] for x in ev] == ["error"] and ev[0][1] == "AGENT_BUSY"
         and "开始新对话" in ev[0][2],
         "★★ 两次 409 → AGENT_BUSY（提示点「开始新对话」），不无限重试", str(ev))
    c.eq(len(fake.chats), 2, "总共只请求 2 次（首发 + 重试一次）")
    c.eq(len(fake.stops), 1, "stop 只做一次（首次 409 后）")


def test_client_close(c: Checker, fake: FakeQwenPaw) -> None:
    """客户端读了一段就 gen.close()：必须 stop（否则它在后台继续跑，下次追问 409）。"""
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "第一段"},
        {"object": "content", "type": "text", "delta": True, "text": "第二段"},
        {"object": "response", "status": "completed"},
    ]
    fake.hold_after = 1
    g = A.frames("会被中途关掉的问题", "s-close")
    try:
        first = next(g)
        c.eq(first, ("delta", "第一段"), "客户端先收到第一段（流还没结束）")
    finally:
        g.close()
        fake.release.set()
    c.eq(len(fake.stops), 1,
         "★★ gen.close() → agent 那一轮被 stop（不然它会在后台一直跑到结束）")
    stop_path = fake.stops[0] if fake.stops else ""
    c.ok("chat_id=s-close" in stop_path, "stop 用的是这一次调用的会话号", stop_path)


def test_timeout(c: Checker, fake: FakeQwenPaw) -> None:
    """流卡住超时：照旧报 AGENT_UNREACHABLE，但要 best-effort 把那一轮停掉。"""
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "开头"},
        {"object": "content", "type": "text", "delta": True, "text": "后面"},
        {"object": "response", "status": "completed"},
    ]
    fake.hold_after = 1
    old = A.ASK_TIMEOUT
    A.ASK_TIMEOUT = 0.4            # 压短：这里要测"超时这条路径"，不是测耐心
    try:
        ev = list(A.frames("会超时的问题", "s-timeout"))
    finally:
        A.ASK_TIMEOUT = old
        fake.release.set()
    c.ok(ev and ev[-1][0] == "error" and ev[-1][1] == "AGENT_UNREACHABLE",
         "★ 流卡住超过超时 → AGENT_UNREACHABLE（不无限等）", str(ev))
    c.ok(len(fake.stops) == 1
         and "chat_id=s-timeout" in (fake.stops[0] if fake.stops else ""),
         "★★ 超时后 best-effort stop（连接已建、那一轮在服务端还在跑）", str(fake.stops))


def test_truncated_stream(c: Checker, fake: FakeQwenPaw) -> None:
    """流没等到 completed/failed 就断了：正文照给（done），同时尽力 stop。"""
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "半句话"},
    ]
    ev = list(A.frames("问题", "s-trunc"))
    c.ok(ev == [("delta", "半句话"), ("done", "半句话")],
         "★ 流断在半路 → 已拿到的正文照常给出（不丢）", str(ev))
    c.ok(len(fake.stops) == 1
         and "chat_id=s-trunc" in (fake.stops[0] if fake.stops else ""),
         "★ 那一轮没正常收尾（对端提前关流）→ best-effort stop", str(fake.stops))


def test_degenerate(c: Checker, fake: FakeQwenPaw) -> None:
    """退化输出（重复「！」）：一个 delta 都不外发，只报 AGENT_DEGENERATED。"""
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "！！！"},
        {"object": "content", "type": "text", "delta": True, "text": "！！！"},
        {"object": "content", "type": "text", "delta": True, "text": "！！！"},
        {"object": "content", "type": "text", "delta": True, "text": "！！！"},
        {"object": "response", "status": "completed"},
    ]
    ev = list(A.frames("问题", "s-degen"))
    c.ok(len(ev) == 1 and ev[0][0] == "error" and ev[0][1] == "AGENT_DEGENERATED",
         "★★ 退化流（重复「！」）→ 只有 AGENT_DEGENERATED", str(ev))
    c.ok(not any(x[0] == "delta" for x in ev), "退化时一个 delta 都没发", str(ev))
    c.eq(len(fake.stops), 0, "退化是模型自己跑完的（不是中途断）→ 不 stop")


def test_agent_failed(c: Checker, fake: FakeQwenPaw) -> None:
    """agent 自己 failed：原因照旧原样带出来，且**不 stop**（这一轮已经结束）。"""
    fake.reset()
    fake.frames = [
        {"object": "response", "status": "failed",
         "error": {"code": "MODEL_EXECUTION_ERROR", "message": "模型炸了"}},
    ]
    ev = list(A.frames("问题", "s-fail"))
    c.ok(ev == [("error", "MODEL_EXECUTION_ERROR", "模型炸了")],
         "★ agent 自己失败 → error（原因原样带出来）", str(ev))
    c.eq(len(fake.stops), 0, "agent 自己 failed = 这一轮已结束 → 不 stop")


def test_http_500(c: Checker, fake: FakeQwenPaw) -> None:
    """其它 HTTP 错误码照旧分类（新增的 409 逻辑不许把它吃掉）。"""
    fake.reset()
    fake.fail_status = 500
    ev = list(A.frames("问题", "s-500"))
    c.ok(len(ev) == 1 and ev[0][0] == "error" and ev[0][1] == "AGENT_HTTP_500",
         "★ 其它 HTTP 错误照旧带真实状态码（AGENT_HTTP_500）", str(ev))
    c.eq(len(fake.stops), 0, "HTTP 500 没有可停的那一轮 → 不 stop")


def test_unique_sid(c: Checker, fake: FakeQwenPaw) -> None:
    """空 session_id：每次调用生成不同的 web-<uuid>，不挤进共享会话。"""
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "好"},
        {"object": "response", "status": "completed"},
    ]
    list(A.frames("一", ""))
    list(A.frames("二", ""))
    sids = [b.get("session_id") for _, b in fake.chats]
    c.eq(len(sids), 2, "两次调用各发一次请求")
    c.ok(all(isinstance(s, str) and bool(s) for s in sids),
         "★★ 空 session_id → 每次都有非空 id", str(sids))
    c.ok(len(set(sids)) == 2,
         "★★ 两次生成的 session_id 不同（不会挤进同一个共享会话）", str(sids))
    c.ok(all(str(s).startswith("web-") for s in sids),
         "生成的会话号一眼看得出是网页端（web- 前缀）", str(sids))


def main() -> int:
    c = Checker()
    fake = FakeQwenPaw()
    srv = _Server(("127.0.0.1", 0), _Handler)
    srv.fake = fake                       # type: ignore[attr-defined]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = (A.AGENT_BASE, A.ASK_TIMEOUT, A.STOP_TIMEOUT)
    A.AGENT_BASE = "http://127.0.0.1:%d" % srv.server_address[1]
    A.STOP_TIMEOUT = 3.0                  # stop 也别把测试拖长
    print(BAR)
    print("agent_client.frames（假 QwenPaw：会话 / 409 / stop / 退化）")
    print("假服务端：%s" % A.AGENT_BASE)
    print(BAR)
    try:
        test_normal(c, fake)
        test_tool_call_events(c, fake)
        test_output_in_progress_and_state(c, fake)
        test_409_retry(c, fake)
        test_409_twice(c, fake)
        test_client_close(c, fake)
        test_timeout(c, fake)
        test_truncated_stream(c, fake)
        test_degenerate(c, fake)
        test_agent_failed(c, fake)
        test_http_500(c, fake)
        test_unique_sid(c, fake)
    finally:
        A.AGENT_BASE, A.ASK_TIMEOUT, A.STOP_TIMEOUT = old
        fake.release.set()
        srv.shutdown()
        srv.server_close()
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
