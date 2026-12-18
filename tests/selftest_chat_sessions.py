#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""智能问答 P1：会话存储（chat_sessions）与 /ai/ask 落盘的离线测试。

为什么单独一套：这些是"坏了页面上看不出来"的东西 ——
  ① sid 必须是**服务端发**的 `chat-<hex>`，不能拿浏览器传来的字符串拼路径（路径穿越）；
  ② 改名只重写第一行，**消息一条不能少**；坏行不能把整个会话打不开；
  ③ 两个线程同时追问，消息不能交错、不能丢；
  ④ /ai/ask 不靠浏览器 POST 消息：user / assistant 必须由服务端落盘，
     新会话的第一个 SSE 事件必须是 `session`（P2 靠它拿 sid）。
全程离线：agent_client.frames 打桩，HTTP 只绑 127.0.0.1 的临时端口。

用法：python selftest_chat_sessions.py      （rc=0 全过）
"""
import json
import os
import re
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from _bootstrap import ROOT, TEST_DIR, TMP  # noqa: E402

# ★ 批次 7：写接口认证需要独立临时 token 文件（必须在 import console 之前定型）。
_WRITE_TOKEN_DIR = Path(tempfile.mkdtemp(prefix="chat_sessions_write_token_", dir=TMP))
WRITE_TOKEN_PATH = _WRITE_TOKEN_DIR / ".console_write_token"
WRITE_TOKEN = "chat-sessions-test-token-0123456789"
WRITE_TOKEN_PATH.write_text(WRITE_TOKEN + "\n", encoding="utf-8")
os.environ["WRITE_TOKEN_FILE"] = str(WRITE_TOKEN_PATH)

import agent_trace      # noqa: E402
import chat_routes      # noqa: E402
import chat_sessions  # noqa: E402
import console          # noqa: E402

BAR = "=" * 72
BASE = TMP / "chat_sessions"
SID_RE = re.compile(r"^chat-[0-9a-f]{8,}$")


class Checker:
    """与其它 selftest 同款：逐条 PASS/FAIL，最后给计数与 rc。"""

    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def eq(self, got, want, label: str, extra: str = "") -> None:
        self.ok(got == want, label,
                extra or f"得到 {got!r}，期望 {want!r}")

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


class TickClock:
    """每次取时间 +1 微秒：让连续操作也有确定的先后（列表排序要它）。"""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 8, 0, 0)

    def __call__(self) -> datetime:
        self.now += timedelta(microseconds=1)
        return self.now


def fresh(name: str) -> Path:
    d = BASE / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    return d


def first_line(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.loads(f.readline())


# ---------------------------------------------------------------------------
# 存储层
# ---------------------------------------------------------------------------

def test_create(c: Checker) -> None:
    root = fresh("create")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    q80 = "长" * 80
    meta = store.create("  " + q80 + "  ", "neware_bts_214")
    path = root / (meta["sid"] + ".jsonl")

    c.ok(bool(SID_RE.match(meta["sid"])) and meta["sid"].startswith("chat-"),
         "★ sid 由服务端发：chat-<uuid hex>（不是 web- 前缀）", meta["sid"])
    c.ok(path.is_file(), "create 后文件存在", str(path))
    line = first_line(path)
    c.eq(line.get("type"), "meta", "第一行是 meta")
    c.eq(line.get("sid"), meta["sid"], "meta.sid 与文件名一致")
    c.eq(line.get("device"), "neware_bts_214", "设备标签原样存下")
    c.eq(line.get("created_at"), line.get("updated_at"), "刚建时 created_at == updated_at")
    c.eq(line.get("title"), q80[:60] + "…", "★ 80 字首问 → 截 60 字 + …")
    c.eq(len(line.get("title")), 61, "标题长度 = 60 + 省略号")
    c.eq(store.messages(meta["sid"]), [], "create 只写 meta，不产生空消息")
    c.eq(len(path.read_bytes().splitlines()), 1, "新建文件只有一行 meta")


def test_append(c: Checker) -> None:
    root = fresh("append")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    meta = store.create("首问")
    before = meta["updated_at"]

    store.append(meta["sid"], "user", "第一个问题")
    last = store.append(meta["sid"], "assistant", "第一个回答")
    c.ok(isinstance(last, dict) and last["updated_at"] != before,
         "★ append 更新 updated_at", f"{before} -> {(last or {}).get('updated_at')}")

    msgs = store.messages(meta["sid"])
    c.eq([m["role"] for m in msgs], ["user", "assistant"], "messages 顺序 = 写入顺序")
    c.eq([m["text"] for m in msgs], ["第一个问题", "第一个回答"], "正文原样")
    c.ok(all(m.get("type") == "msg" for m in msgs), "messages() 只返回 msg 行")

    store.append(meta["sid"], "user", "x" * 25000)
    c.eq(len(store.messages(meta["sid"])[-1]["text"]), 20000,
         "★ 单条消息正文截断 20000 字")

    ghost = "chat-" + "0" * 32
    c.eq(store.append(ghost, "user", "没有这个会话"), None,
         "往不存在的会话追加 → None（不偷偷建文件）")
    made = False
    try:
        store.append(meta["sid"], "system", "角色不对")
    except ValueError:
        made = True
    c.ok(made, "非法角色被拒绝（不是 user/assistant）")


def test_list(c: Checker) -> None:
    root = fresh("list")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    a = store.create("A")
    b = store.create("B")
    cmeta = store.create("C")
    store.append(a["sid"], "user", "把 A 顶到最前")

    c.eq([m["sid"] for m in store.list()], [a["sid"], cmeta["sid"], b["sid"]],
         "★ list 按 updated_at 倒序", str([m["title"] for m in store.list()]))
    c.eq(len(store.list(limit=2)), 2, "limit 生效（最多 500）")
    c.eq(chat_sessions.ChatStore(root / "不存在").list(), [],
         "目录不存在 → 空列表（不抛）")

    # 列表只读第一行：后面塞坏 UTF-8 + 坏 JSON，照样列得出来
    p = root / (b["sid"] + ".jsonl")
    with open(p, "ab") as f:
        f.write(b"\xff\xfe not json\n")
    c.ok(b["sid"] in {m["sid"] for m in store.list()},
         "★ 列表只读第一行（消息区的坏字节不影响）")
    (root / "notes.txt").write_text("不是会话", encoding="utf-8")
    (root / "chat-ZZZZ.jsonl").write_text("{}", encoding="utf-8")
    c.eq(len(store.list()), 3, "非会话文件 / 非法 sid 不进列表")


def test_search(c: Checker) -> None:
    """list(q=...)：title / sid 大小写不敏感子串；limit 截断；排序不变。"""
    root = fresh("search")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    a = store.create("正极数据汇总")
    b = store.create("负极数据汇总")
    en = store.create("Alpha Report")
    store.append(a["sid"], "user", "把 A 顶到最前")
    all_sids = [a["sid"], en["sid"], b["sid"]]

    c.eq([m["sid"] for m in store.list(q="正")], [a["sid"]],
         "q=正 只命中标题含「正」的会话")
    c.eq([m["sid"] for m in store.list(q="汇总")], [a["sid"], b["sid"]],
         "多命中保持 updated_at 倒序")
    c.eq([m["sid"] for m in store.list(q="   ")], all_sids,
         "空白 q 视为 None（返回全量）")
    c.eq([m["sid"] for m in store.list(q="alpha")], [en["sid"]],
         "英文标题小写查询命中")
    c.eq([m["sid"] for m in store.list(q="REPORT")], [en["sid"]],
         "英文标题大写查询同样命中（大小写不敏感）")
    c.eq([m["sid"] for m in store.list(q=a["sid"])], [a["sid"]],
         "sid 子串也能搜到")
    c.eq(store.list(q="不存在"), [], "没有命中 → 空列表")
    c.eq([m["sid"] for m in store.list(q="汇总", limit=1)], [a["sid"]],
         "limit 在过滤结果上截断")
    c.eq(store.list(q="汇总", limit=0), [], "limit=0 → 空列表")
    c.eq(len(store.list(q="汇总", limit="abc")), 2,
         "非法 limit 回退 500（不抛）")
    c.eq([m["sid"] for m in store.list(q=None)], all_sids,
         "q=None 行为与旧版一致")


def test_rename(c: Checker) -> None:
    root = fresh("rename")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    meta = store.create("旧标题")
    store.append(meta["sid"], "user", "问")
    store.append(meta["sid"], "assistant", "答")
    before = store.messages(meta["sid"])

    got = store.rename(meta["sid"], "  新标题  ")
    c.ok(isinstance(got, dict) and got["title"] == "新标题",
         "rename 改标题（去首尾空白）", str((got or {}).get("title")))
    after = store.messages(meta["sid"])
    c.eq(len(after), len(before), "★ 改名后消息一条不少")
    c.eq([(m["role"], m["text"]) for m in after],
         [(m["role"], m["text"]) for m in before], "消息内容与顺序都没变")
    c.eq(first_line(root / (meta["sid"] + ".jsonl"))["title"], "新标题",
         "磁盘上第一行确实改了")

    c.eq(store.rename("chat-" + "0" * 32, "没有这个会话"), None,
         "改不存在的会话 → None")
    long_title = "题" * 80
    got2 = store.rename(meta["sid"], long_title)
    c.eq(got2["title"], long_title[:60] + "…", "rename 标题同样截 60 字")


def test_tool_sidecar(c: Checker) -> None:
    """批 2：工具旁路（`<sid>.tools.jsonl`）—— 只追加、主会话一字不动、删除跟着走。"""
    root = fresh("tools")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    meta = store.create("工具留痕")
    sid = meta["sid"]
    store.append(sid, "user", "问")
    store.append(sid, "assistant", "答")
    main_path = root / (sid + ".jsonl")
    before = main_path.read_bytes()

    rec1 = {"type": "tool", "ts": "t1", "tool": "lab_cell_summary",
            "args": {"channel": "10-2"}, "ok": True,
            "output_excerpt": "容量保持率 83.32%"}
    rec2 = {"type": "tool", "ts": "t2", "tool": "lab_list_datasets",
            "args": {}, "ok": False, "output_excerpt": ""}
    c.ok(store.append_tool(sid, rec1) is True, "append_tool 写入成功")
    store.append_tool(sid, rec2)
    sidecar = root / (sid + ".tools.jsonl")
    c.ok(sidecar.is_file(), "★ 旁路文件 <sid>.tools.jsonl 已生成")
    c.eq(store.tools(sid), [rec1, rec2], "tools() 按写入顺序读回两条")
    c.eq([(m["role"], m["text"]) for m in store.messages(sid)],
         [("user", "问"), ("assistant", "答")],
         "★ 主会话 messages 仍只有 user/assistant")
    c.eq(main_path.read_bytes(), before, "★ 写旁路不改主 JSONL 一个字节")
    c.ok(all(json.loads(line).get("type") in ("meta", "msg")
             for line in main_path.read_text(encoding="utf-8").splitlines()
             if line.strip()),
         "主 JSONL 里没有混进 tool 记录")

    # 坏行（不是 JSON / 不是对象）跳过，正常记录顺序不变
    with open(sidecar, "ab") as f:
        f.write(b"not json\n[1,2]\n")
    c.eq([r.get("tool") for r in store.tools(sid)],
         ["lab_cell_summary", "lab_list_datasets"],
         "★ 坏行 / 非对象行跳过，正常记录顺序不变")

    # 非法 sid（路径穿越 / 平台号形态不对 / 旧号）一律拒绝，绝不拼路径
    for bad_sid in ("../../etc/passwd", "chat-../../x", "web-abc123", "chat-ABCDEF12"):
        rejected = False
        try:
            store.append_tool(bad_sid, rec1)
        except ValueError:
            rejected = True
        c.ok(rejected, f"★ append_tool 拒绝非法 sid：{bad_sid}")
        rejected = False
        try:
            store.tools(bad_sid)
        except ValueError:
            rejected = True
        c.ok(rejected, f"★ tools 拒绝非法 sid：{bad_sid}")
    non_dict = False
    try:
        store.append_tool(sid, ["不是对象"])
    except ValueError:
        non_dict = True
    c.ok(non_dict, "append_tool 拒绝非对象记录（不猜）")

    c.eq(store.tools("chat-" + "0" * 32), [],
         "不存在的会话旁路 → 空列表（不抛）")

    c.ok(store.delete(sid) is True, "delete 返回 True")
    c.ok(not main_path.exists(), "主文件已删")
    c.ok(not sidecar.exists(), "★ 旁路随会话一起删")
    c.ok(store.delete(sid) is False, "重复删除 → False（不抛）")

    # 主文件不在了、旁路是孤儿：delete 仍清掉它（不报错），返回值照旧是 False
    ghost = "chat-" + "a" * 32
    ghost_tools = root / (ghost + ".tools.jsonl")
    ghost_tools.write_text("{}\n", encoding="utf-8")
    c.ok(store.delete(ghost) is False, "主文件不存在 → False")
    c.ok(not ghost_tools.exists(), "★ 孤儿旁路也一并清掉")


def test_delete(c: Checker) -> None:
    root = fresh("delete")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    meta = store.create("要删的")
    store.append(meta["sid"], "user", "问")
    p = root / (meta["sid"] + ".jsonl")
    c.ok(p.is_file(), "删除前文件在")
    c.ok(store.delete(meta["sid"]) is True, "delete 返回 True")
    c.ok(not p.exists(), "★ 删除后文件没了")
    c.ok(meta["sid"] not in {m["sid"] for m in store.list()},
         "★ list() 不再包含它")
    c.ok(store.delete(meta["sid"]) is False, "重复删除 → False（不抛）")


def test_bad_lines(c: Checker) -> None:
    root = fresh("badlines")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    meta = store.create("坏行")
    store.append(meta["sid"], "user", "一")
    store.append(meta["sid"], "assistant", "二")
    p = root / (meta["sid"] + ".jsonl")

    lines = p.read_text(encoding="utf-8").splitlines()
    lines.insert(1, "not json")
    lines.insert(3, '{"type":"msg","role":"user",')
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    msgs = store.messages(meta["sid"])
    c.eq([m["text"] for m in msgs], ["一", "二"],
         "★ 坏行跳过，正常消息顺序不变")
    c.eq(len(store.list()), 1, "第一行没坏 → 列表照常")

    # 第一行也坏掉：列表跳过该文件（不抛），消息仍可读
    p.write_text("not json\n" + "\n".join(lines[1:]) + "\n", encoding="utf-8")
    c.eq(store.list(), [], "第一行坏了 → 列表跳过，不抛异常")
    c.eq([m["text"] for m in store.messages(meta["sid"])], ["一", "二"],
         "meta 坏了也不影响读消息")


def test_concurrent(c: Checker) -> None:
    root = fresh("concurrent")
    store = chat_sessions.ChatStore(root)      # 用真实时钟
    meta = store.create("并发")
    errors: list[tuple[str, Exception]] = []

    def worker(tag: str) -> None:
        try:
            for i in range(50):
                store.append(meta["sid"], "user", f"{tag}-{i}")
        except Exception as exc:                 # noqa: BLE001 —— 测试要把异常记下来
            errors.append((tag, exc))

    threads = [threading.Thread(target=worker, args=(tag,)) for tag in ("甲", "乙")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    c.eq(errors, [], "两个线程各自 append 50 条：都没有异常")
    msgs = store.messages(meta["sid"])
    c.eq(len(msgs), 100, "★ 总数 100（没丢）")
    c.eq(len({m["text"] for m in msgs}), 100, "没有重复 / 没有覆盖")
    for tag in ("甲", "乙"):
        mine = [m["text"] for m in msgs if m["text"].startswith(tag + "-")]
        c.eq(mine, [f"{tag}-{i}" for i in range(50)], f"{tag} 线程内部顺序不乱")

    bad = 0
    with open(root / (meta["sid"] + ".jsonl"), "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                json.loads(line)
            except ValueError:
                bad += 1
    c.eq(bad, 0, "★ 没有交错出来的坏行（O_APPEND 一次写一行）")


def test_ensure(c: Checker) -> None:
    root = fresh("ensure")
    store = chat_sessions.ChatStore(root, clock=TickClock())

    meta = store.ensure("", "第一问", "dev-a")
    c.ok(bool(SID_RE.match(meta["sid"])), "空 sid → 服务端新建会话", meta.get("sid"))
    c.eq(meta["title"], "第一问", "标题来自首问")
    c.eq(meta["device"], "dev-a", "设备标签来自这次提问")
    c.eq([(m["role"], m["text"]) for m in store.messages(meta["sid"])],
         [("user", "第一问")], "首问已作为 user 消息落盘")
    c.eq(len(store.list()), 1, "只建了一个会话")

    same = store.ensure(meta["sid"], "追问一句")
    c.eq(same["sid"], meta["sid"], "★ 已有 sid → 不新建（原号返回）")
    c.eq(len(store.list()), 1, "★ 列表里仍然只有一个会话")
    c.eq([m["text"] for m in store.messages(meta["sid"])],
         ["第一问", "追问一句"], "★ 已有 sid → 首问/追问追加到同一会话")

    ghost = "chat-" + "a" * 32
    healed = store.ensure(ghost, "断线后的新问题", "dev-b")
    c.ok(healed["sid"] != ghost, "不存在的 sid → 换成服务端新发的号")
    c.eq([m["text"] for m in store.messages(healed["sid"])],
         ["断线后的新问题"], "自愈路径也会把这一问落盘")

    for bad_sid in ("../../etc/passwd", "chat-../../x", "chat-ABCDEF12", "web-12345678"):
        rejected = False
        try:
            store.ensure(bad_sid, "恶意")
        except ValueError:
            rejected = True
        c.ok(rejected, f"★ 拒绝非法 sid：{bad_sid}")
    c.eq(len(store.list()), 2, "非法 sid 没有建出任何会话文件")


# ---------------------------------------------------------------------------
# /ai/ask 落盘
# ---------------------------------------------------------------------------

def test_ai_ask_persist(c: Checker) -> None:
    root = fresh("aiask")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    calls: list[tuple[str, str]] = []

    def fake_frames(text, sid=""):
        calls.append((text, sid))
        yield ("delta", "你好")
        yield ("done", "你好，我是助手")

    with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames):
        evs = list(console.ai_ask_events("你好", "", store=store, device="dev-1"))

    c.eq([e[0] for e in evs], ["session", "delta", "done"],
         "★ 新建会话时第一个事件是 session（再 delta/done）")
    payload = evs[0][1]
    sid = payload.get("sid", "")
    c.ok(bool(SID_RE.match(sid)), "session 事件带服务端发的 sid", sid)
    c.eq(payload.get("title"), "你好", "session 事件带标题")
    c.eq(payload.get("device"), "dev-1", "session 事件带设备标签")
    c.eq(evs[-1][1].get("text"), "你好，我是助手", "done 事件原样转发")

    msgs = store.messages(sid)
    c.eq([(m["role"], m["text"]) for m in msgs],
         [("user", "你好"), ("assistant", "你好，我是助手")],
         "★ messages() 里 user / assistant 各一条")
    c.eq(calls, [("你好", sid)], "★ agent 用的是平台新发的 sid（下一轮上下文才接得上）")

    def fake_frames2(text, sid=""):
        yield ("done", "第二答")

    with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames2):
        evs2 = list(console.ai_ask_events("再问", sid, store=store))
    c.eq([e[0] for e in evs2], ["done"], "已有会话：不再发 session 事件")
    c.eq([m["text"] for m in store.messages(sid)],
         ["你好", "你好，我是助手", "再问", "第二答"], "追问继续追加到同一会话")

    def fake_err(text, sid=""):
        yield ("error", "busy", "上一轮还在收尾")

    with mock.patch.object(console.agent_client, "frames", side_effect=fake_err):
        evs3 = list(console.ai_ask_events("第三问", sid, store=store))
    c.ok(bool(evs3) and evs3[-1][0] == "error", "error 帧照常转发")
    last = store.messages(sid)[-1]
    c.eq((last["role"], last["text"]),
         ("assistant", "[回答失败] busy: 上一轮还在收尾"),
         "★ 失败也留痕：[回答失败] code: message")

    # 非法 sid：明确报错，不建会话、不请求 agent
    with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames) as frames:
        evs4 = list(console.ai_ask_events("x", "../../etc/passwd", store=store))
    c.ok(bool(evs4) and evs4[0][0] == "error" and evs4[0][1].get("code") == "bad_session",
         "★ /ai/ask 收到非法 sid → error 事件")
    c.ok(not frames.called, "非法 sid 根本不发给 agent")
    c.eq(len(store.list()), 1, "非法 sid 没有落出任何会话")

    evs_dots = list(console.ai_ask_events("x", "web-..", store=store))
    c.ok(bool(evs_dots) and evs_dots[0][1].get("code") == "bad_session",
         "旧号里夹 .. 也拒绝（不只拦 chat- 前缀）")

    # 旧前端的 web-… sid：不落盘、原样透传（P1 先上后端，旧页面必须照常能用）
    legacy_calls: list[tuple[str, str]] = []

    def fake_frames_legacy(text, sid=""):
        legacy_calls.append((text, sid))
        yield ("delta", "旧页面回答")
        yield ("done", "旧页面回答")

    with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames_legacy):
        evs6 = list(console.ai_ask_events("旧问题", "web-abc123", store=store))
    c.eq([e[0] for e in evs6], ["delta", "done"],
         "旧版 web-… sid：不建会话、不发 session 事件")
    c.eq(legacy_calls, [("旧问题", "web-abc123")],
         "旧版 sid 原样交给 agent（多轮上下文行为不变）")
    c.eq(len(store.list()), 1, "旧版 sid 不落盘（平台历史里不出现）")

    # 不传 store：行为与旧版一致（不 yield session、不落盘）
    with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames):
        evs5 = list(console.ai_ask_events("旧调用", ""))
    c.eq([e[0] for e in evs5], ["delta", "done"], "store=None 保持旧契约")


def test_ai_ask_receipt(c: Checker) -> None:
    """数据回执（B 方案）：工具字段由平台拼，模型正文之后追加，并随回答落盘。"""
    root = fresh("aireceipt")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    digest = ("通道 10-1（测试编号 385）：共 109 圈；"
              "首圈放电容量 0.1 mAh，末圈 0.1 mAh；"
              "容量保持率 89.41%（基线：第 4 圈）；"
              "首次库伦效率 99.0%；内阻 DCIR 首→末 1 → 2 mΩ。")
    answer = "10-1 当前 109 圈，容量保持率 89.41%。下一步可以看逐圈曲线或生成 SOH 报告。"

    def fake_frames(text, sid=""):
        yield ("tool", "正在查这颗电芯的数据…")
        yield ("tool_call", {"tool": "lab_cell_summary", "args": {"channel": "10-1"},
                             "output": digest, "ok": True})
        yield ("delta", answer)
        yield ("done", answer)

    with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames):
        evs = list(console.ai_ask_events("10-1 保持率多少", "", store=store))

    c.eq([e[0] for e in evs], ["session", "status", "delta", "delta", "done"],
         "★ 回执作为第二段 delta 追加在模型正文之后")
    receipt = evs[3][1].get("text", "")
    c.ok("—— 数据回执 ——" in receipt and "109 圈" in receipt and "第 4 圈" in receipt,
         "★ 回执含依据与口径（数字来自工具返回）", receipt[:80])
    c.ok("89.41%" in receipt and "仅 10-1" in receipt, "回执含保持率与范围")
    done = evs[-1][1]
    c.ok("—— 数据回执 ——" in done.get("text", ""), "done.text 含回执（CLI/测试也拿得到）")
    c.eq(done.get("tools_used"), 1, "工具计数仍为 1")
    c.ok(all("回执" not in (a.get("title") or "") for a in done.get("actions", [])),
         "指路按钮不受回执文字影响")

    sid = evs[0][1].get("sid", "")
    assistant = [m for m in store.messages(sid) if m["role"] == "assistant"][-1]
    c.ok("—— 数据回执 ——" in assistant["text"] and answer in assistant["text"],
         "★ 回执随回答一起落盘（刷新历史还在）")

    # 工具失败：没有回执，正文照常落盘
    def fake_fail(text, sid=""):
        yield ("tool_call", {"tool": "lab_cell_summary", "args": {"channel": "10-1"},
                             "output": "", "ok": False})
        yield ("delta", "这个我查不到。")
        yield ("done", "这个我查不到。")

    with mock.patch.object(console.agent_client, "frames", side_effect=fake_fail):
        evs2 = list(console.ai_ask_events("10-9 呢", sid, store=store))
    c.eq([e[0] for e in evs2], ["delta", "done"], "工具失败：不追加回执")
    c.ok("数据回执" not in evs2[-1][1].get("text", ""), "失败调用不编回执")


# ---------------------------------------------------------------------------
# HTTP 路由（同进程起一个 127.0.0.1 临时端口，不碰盒子）
# ---------------------------------------------------------------------------

class ApiServer:
    """把 console.Handler 绑到 127.0.0.1 的临时端口，data_dir 指到临时目录。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.srv = None
        self.thread = None
        self.base = ""
        self._old = (getattr(console.Handler, "data_dir", None),
                     getattr(console.Handler, "share_dir", None),
                     getattr(console.Handler, "log_message", None))

    def __enter__(self):
        console.Handler.data_dir = self.data_dir
        console.Handler.share_dir = None
        console.Handler.log_message = lambda *a, **k: None   # 测试别刷屏
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"
        return self

    def __exit__(self, *exc):
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        (console.Handler.data_dir, console.Handler.share_dir,
         console.Handler.log_message) = self._old
        return False


def _req(base: str, method: str, path: str, body=None):
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json",
                 "X-Lab-Write-Token": WRITE_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _req_declared(base: str, method: str, path: str, length: int):
    """只发请求头、不发 body：用于「声明超长 Content-Length」的断言。

    ★ Windows 上服务端按声明长度直接回 400、不读 body 时，关闭带未读数据的连接
      可能发 RST，urllib 会偶发 ConnectionAbortedError。只发 headers 就没有未读数据，
      而服务端本来就是按 `Content-Length` 先拒绝（一个字节都不读）。
    """
    import http.client
    u = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    try:
        conn.putrequest(method, path)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("X-Lab-Write-Token", WRITE_TOKEN)
        conn.putheader("Content-Length", str(length))
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _sse_events(raw: bytes) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    name = None
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("event: "):
            name = line[len("event: "):].strip()
        elif line.startswith("data: ") and name:
            out.append((name, json.loads(line[len("data: "):])))
            name = None
    return out


def test_http_routes(c: Checker) -> None:
    base = fresh("http")
    data_dir = base / "data"
    data_dir.mkdir()
    with ApiServer(data_dir) as api:
        # 建会话
        code, raw = _req(api.base, "POST", "/ai/sessions",
                         {"device": "dev-9", "question": "首问 HTTP"})
        obj = json.loads(raw)
        sid_a = obj.get("sid", "")
        c.eq(code, 200, "POST /ai/sessions → 200")
        c.ok(obj.get("ok") is True and bool(SID_RE.match(sid_a)),
             "POST /ai/sessions 返回 ok + 服务端 sid", raw[:120])
        c.eq(obj.get("title"), "首问 HTTP", "返回首问截断后的标题")
        c.eq(obj.get("device"), "dev-9", "返回设备标签")
        c.ok((base / "chat_sessions" / (sid_a + ".jsonl")).is_file(),
             "★ 落在 data_dir 同级的 chat_sessions/（runtime/chat_sessions）")

        # 列表
        code, raw = _req(api.base, "GET", "/ai/sessions")
        lst = json.loads(raw)
        c.ok(code == 200 and lst.get("ok") is True
             and [s["sid"] for s in lst.get("sessions", [])] == [sid_a],
             "GET /ai/sessions 列出刚建的会话")

        # 消息（create 只建会话，还没消息）
        code, raw = _req(api.base, "GET",
                         "/ai/sessions/messages?sid=" + urllib.parse.quote(sid_a))
        c.ok(code == 200 and json.loads(raw).get("messages") == [],
             "GET /ai/sessions/messages 返回空列表（还没提问）")

        # 改名
        code, raw = _req(api.base, "POST", "/ai/sessions/rename",
                         {"sid": sid_a, "title": "改过的标题"})
        renamed = json.loads(raw)
        c.ok(code == 200 and renamed.get("ok") is True
             and renamed.get("session", {}).get("title") == "改过的标题",
             "POST /ai/sessions/rename 改标题", raw[:120])

        # /ai/ask：新建会话 + 落盘（agent 打桩）
        def fake_frames(text, agent_sid=""):
            yield ("delta", "回答正文")
            yield ("done", "回答正文")

        with mock.patch.object(console.agent_client, "frames", side_effect=fake_frames):
            code, raw = _req(api.base, "GET",
                             "/ai/ask?q=" + urllib.parse.quote("HTTP 新问题")
                             + "&device=dev-9")
        events = _sse_events(raw)
        c.eq(code, 200, "GET /ai/ask → 200")
        c.ok(bool(events) and events[0][0] == "session",
             "★ /ai/ask 第一个事件是 session（P2 靠它拿 sid）", str(events[:1]))
        sid_b = events[0][1].get("sid", "") if events else ""
        c.ok(bool(SID_RE.match(sid_b)) and sid_b != sid_a,
             "新建的会话有独立 sid", sid_b)
        code, raw = _req(api.base, "GET",
                         "/ai/sessions/messages?sid=" + urllib.parse.quote(sid_b))
        msgs = json.loads(raw).get("messages", [])
        c.eq([(m["role"], m["text"]) for m in msgs],
             [("user", "HTTP 新问题"), ("assistant", "回答正文")],
             "★ /ai/ask 路由此前也由服务端把 user/assistant 落盘")
        c.eq(events[0][1].get("device"), "dev-9", "路由把 ?device= 传给会话")

        # 删除
        code, raw = _req(api.base, "POST", "/ai/sessions/delete", {"sid": sid_a})
        c.ok(code == 200 and json.loads(raw).get("ok") is True, "POST /ai/sessions/delete → ok")
        code, raw = _req(api.base, "GET", "/ai/sessions")
        c.eq([s["sid"] for s in json.loads(raw).get("sessions", [])], [sid_b],
             "删除后列表只剩另一个会话")

        # 坏 JSON / 超大 body / 非法 sid
        code, raw = _req(api.base, "POST", "/ai/sessions", b"{not json")
        c.ok(code == 400 and "error" in json.loads(raw),
             "坏 JSON → 400 + 人话 error", raw[:120])
        big_len = len(b'{"question":"' + b"x" * (70 * 1024) + b'"}')
        code, raw = _req_declared(api.base, "POST", "/ai/sessions", big_len)
        c.ok(code == 400 and "64KB" in json.loads(raw).get("error", ""),
             "★ POST body 超过 64KB → 400", raw[:120])
        code, raw = _req(api.base, "GET",
                         "/ai/sessions/messages?sid="
                         + urllib.parse.quote("../../etc/passwd"))
        c.ok(code == 400, "★ 非法 sid（路径穿越）→ 400", raw[:120])
        code, raw = _req(api.base, "POST", "/ai/sessions/rename",
                         {"sid": sid_a, "title": "已经删了"})
        c.ok(code == 404 and json.loads(raw).get("ok") is False,
             "改一个不存在的会话 → 404 + ok:false", raw[:120])


def test_http_search(c: Checker) -> None:
    """GET /ai/sessions?q=&limit=：路由层把搜索/截断透传给 ChatStore。"""
    base = fresh("http_search")
    data_dir = base / "data"
    data_dir.mkdir()
    with ApiServer(data_dir) as api:
        sids: dict[str, str] = {}
        for title in ("正极数据汇总", "负极数据汇总", "Alpha Report"):
            code, raw = _req(api.base, "POST", "/ai/sessions", {"question": title})
            c.eq(code, 200, f"POST /ai/sessions 准备数据：{title}")
            sids[title] = json.loads(raw).get("sid", "")

        code, raw = _req(api.base, "GET", "/ai/sessions?q=" + urllib.parse.quote("正"))
        got = json.loads(raw)
        c.ok(code == 200 and got.get("ok") is True
             and [s["sid"] for s in got.get("sessions", [])] == [sids["正极数据汇总"]],
             "★ /ai/sessions?q= 返回过滤后的会话", raw[:160])

        code, raw = _req(api.base, "GET", "/ai/sessions?q=" + urllib.parse.quote("汇总"))
        c.eq([s["sid"] for s in json.loads(raw).get("sessions", [])],
             [sids["负极数据汇总"], sids["正极数据汇总"]],
             "★ 搜索多命中保持 updated_at 倒序")

        code, raw = _req(api.base, "GET", "/ai/sessions?q=alpha")
        c.eq([s["sid"] for s in json.loads(raw).get("sessions", [])],
             [sids["Alpha Report"]], "路由层大小写不敏感")

        code, raw = _req(api.base, "GET", "/ai/sessions?q=")
        c.eq(len(json.loads(raw).get("sessions", [])), 3, "空 q → 全量")

        code, raw = _req(api.base, "GET",
                         "/ai/sessions?q=" + urllib.parse.quote("汇总") + "&limit=1")
        c.eq([s["sid"] for s in json.loads(raw).get("sessions", [])],
             [sids["负极数据汇总"]], "limit 截断过滤结果")

        code, raw = _req(api.base, "GET", "/ai/sessions?limit=abc")
        c.ok(code == 200 and len(json.loads(raw).get("sessions", [])) == 3,
             "★ 非法 limit → 200 + 全量（clamp 回退 500，不 500）", raw[:160])

        code, raw = _req(api.base, "GET", "/ai/sessions?limit=0")
        c.ok(code == 200 and json.loads(raw).get("sessions") == [],
             "limit=0 → 200 + 空列表")


# ---------------------------------------------------------------------------

def test_session_context_text(c: Checker) -> None:
    """上下文记账：同一会话累计（消息 + 工具摘要），不是只算最后一轮。"""
    root = fresh("ctx_text")
    store = chat_sessions.ChatStore(root, clock=TickClock())
    meta = store.create("第一问")
    sid = meta["sid"]
    store.append(sid, "user", "第一问")
    store.append(sid, "assistant", "第一答")
    store.append_tool(sid, {"type": "tool", "output_excerpt": "工具结果甲"})
    text = chat_routes._session_context_text(store, sid, "第二问", "第二答", [])
    c.ok("第一问" in text and "第一答" in text and "工具结果甲" in text,
         "★ 累计文本含会话历史与工具摘要")
    c.ok("第二问" not in text, "当前问题尚未落盘时不在历史里（由 ensure 保证）")
    c.ok(len(text) > len(chat_routes._context_text("第二问", "第二答", [])),
         "★ 累计长度大于单轮")
    c.eq(chat_routes._session_context_text(None, "", "问", "答", ["工具乙"]),
         "问\n答\n工具乙", "★ 无平台存储时退回单轮（如实降级）")


def main() -> int:
    if BASE.exists():
        shutil.rmtree(BASE, ignore_errors=True)
    BASE.mkdir(parents=True, exist_ok=True)
    trace_dir = TMP / "chat_sessions_trace"
    shutil.rmtree(trace_dir, ignore_errors=True)

    c = Checker()
    # ★ trace 的默认目录指向 tmp：这套测试里 /ai/ask 会写 trace，别污染 runtime/logs/agent。
    with mock.patch.object(agent_trace, "_default_log_dir", lambda: trace_dir):
        for title, fn in [
            ("create：sid / 第一行 / 标题截断", test_create),
            ("append：顺序 / updated_at / 正文截断", test_append),
            ("list：倒序 / 只读第一行", test_list),
            ("list 搜索：q / limit / 大小写", test_search),
            ("rename：标题变、消息一条不少", test_rename),
            ("delete：文件没了、列表不含", test_delete),
            ("工具旁路：写入 / 坏行 / 删除", test_tool_sidecar),
            ("坏行容忍", test_bad_lines),
            ("并发追加 2×50", test_concurrent),
            ("ensure：新建 / 沿用 / 非法 sid", test_ensure),
            ("上下文累计记账", test_session_context_text),
            ("/ai/ask 落盘", test_ai_ask_persist),
            ("/ai/ask 数据回执", test_ai_ask_receipt),
            ("HTTP 五个接口", test_http_routes),
            ("HTTP 会话搜索", test_http_search),
        ]:
            print(BAR)
            print(title)
            fn(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
