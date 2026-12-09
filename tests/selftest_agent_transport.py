#!/usr/bin/env python3
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402
# -*- coding: utf-8 -*-
"""`agent_transport`（SSE 纯解析）与 `agent_client` 分层的离线测试。

★ 为什么单独一套：把解析拆成纯函数以后，**能离线钉死的部分就不该再靠真机去发现**。
  这里的错法都是"从界面上看不出来"的那一类：
    · 帧形状变了没人认出来 → 正文一个字不显示，却只报"助手没有返回内容"；
    · 工具名没剥客户端前缀 → 界面永远只说通用那句"正在查平台上的数据…"；
    · 官方 `response.output` 帧的正文被丢掉 → 明明答了却报 AGENT_EMPTY；
    · 分层时把 `_tool_name` / `_stop_chat` 搬走 → 既有测试的补丁打空，**照旧全绿**。
★ 端到端那几条用**真的 HTTP**（假 QwenPaw），因为 `frames()` 的事件契约是生成器 +
  连接行为一起决定的，光测纯函数证不了"它真的会这么说"。

覆盖：
    ① `parse_sse_line`：正常 data / 非 data / 坏 JSON / 非 dict / bytes 与 str
    ② `tool_name_from_frame` / `strip_prefix_name`：真机形状、顶层 data.name、无名字
    ③ `output_text_from_frame`：assistant 多段、混入非 text/非 assistant、空
    ④ `tool_call_from_frame`：completed/in_progress/输出帧、参数合法与非法
    ⑤ `tool_output_from_frame`：str/dict/list 三形态、取不到回空串
    ⑤-b `tool_output_state_from_frame`：success / error / 缺失三态
    ⑥ `agent_trace`：canonical 指纹 16 位、trace 字段齐全、不落完整 args/output
    ⑦ `agent_client` 门面：重新导出的名字都还在、且与源模块**同一个对象**
    ⑧ `response.output` 端到端：只有汇总 / 汇总+增量不重复 / 汇总为空 / 汇总退化
    ⑨ `agent_guard` 领域 Guard：命中/编造/零调用/标识屏蔽/百分数容差（只观察）
用法：python selftest_agent_transport.py      （rc=0 全过）
"""
import json
import tempfile
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent_client as A
import agent_guard
import agent_prompt
import agent_trace as TR
import agent_transport as T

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


def _d(obj) -> str:
    """把一帧写成 SSE 行（与真机同形：`data: ` + JSON）。"""
    return "data: " + json.dumps(obj, ensure_ascii=False)


# ---------------------------------------------------------------------------
# ① parse_sse_line
# ---------------------------------------------------------------------------
def test_parse_sse_line(c: Checker) -> None:
    print("\n① parse_sse_line（一行 SSE 原文 → 帧 dict）")
    frame = {"object": "content", "type": "text", "delta": True, "text": "好"}
    c.eq(T.parse_sse_line(_d(frame)), frame, "正常 data 行 → 解出同一帧")
    c.eq(T.parse_sse_line((_d(frame) + "\r\n").encode("utf-8")), frame,
         "bytes 输入 + 行尾 CRLF 也认（真机 for raw in response 拿到的就是 bytes）")
    c.eq(T.parse_sse_line("  " + _d(frame) + "  "), frame, "前后空白先 strip 掉")
    c.ok(T.parse_sse_line("") is None and T.parse_sse_line("   ") is None,
         "空行/空白行 → None（心跳就长这样，别当帧）")
    c.ok(T.parse_sse_line("event: message") is None
         and T.parse_sse_line(": keep-alive") is None,
         "非 data: 前缀的行 → None（注释/事件名都跳过）")
    c.ok(T.parse_sse_line("data: {坏掉的 json") is None, "坏 JSON → None（不抛异常）")
    c.ok(T.parse_sse_line('data: [1, 2, 3]') is None,
         "JSON 但不是对象（数组）→ None（原实现也是 continue）")
    c.ok(T.parse_sse_line('data: "字符串"') is None, "JSON 字符串 → None")
    c.ok(T.parse_sse_line("data:") is None,
         "只有 `data:` 没有冒号后空格 → None（与真机/原实现同口径，不放宽前缀）")
    c.ok(T.parse_sse_line(b"\xff\xfe") is None,
         "非 UTF-8 字节按替换字符解码后不是 data 行 → None（不炸）")


# ---------------------------------------------------------------------------
# ② 工具名
# ---------------------------------------------------------------------------
def test_tool_name(c: Checker) -> None:
    print("\n② tool_name_from_frame / strip_prefix_name")
    real = {"object": "message", "type": "plugin_call", "role": "assistant",
            "status": "completed",
            "content": [{"type": "data",
                         "data": {"name": "lab-actions__lab_cell_summary",
                                  "arguments": "{\"channel\": \"10-2\"}"}}]}
    c.eq(T.tool_name_from_frame(real), "lab_cell_summary",
         "★ 真机形状（content[0].data.name + lab-actions__ 前缀）→ 剥成裸工具名")
    c.eq(T.tool_name_from_frame({"object": "message", "type": "plugin_call",
                                 "content": []}), "",
         "只有「开始了」那一帧（content 空、没有 data）→ 空串（调用方走通用措辞）")
    c.eq(T.tool_name_from_frame({"data": {"name": "lab_list_datasets"}}),
         "lab_list_datasets", "顶层 data.name 的老形状也认")
    c.eq(T.tool_name_from_frame({"data": {"name": "lab-actions__lab_list_datasets"}}),
         "lab_list_datasets", "顶层形状也剥前缀")
    both = {"data": {"name": "lab-actions__top"},
            "content": [{"type": "data", "data": {"name": "lab-actions__inner"}}]}
    c.eq(T.tool_name_from_frame(both), "top",
         "两种形状同时出现时**顶层优先**（保持原实现顺序，不悄悄改口径）")
    c.eq(T.tool_name_from_frame({"object": "message", "type": "plugin_call",
                                 "status": "completed"}), "", "没有名字 → 空串")
    c.eq(T.tool_name_from_frame({"content": ["不是字典", 3, None]}), "",
         "content 里塞了非字典项 → 跳过，不炸")
    c.eq(T.tool_name_from_frame({}), "", "空帧 → 空串")
    c.eq(T.strip_prefix_name("lab-actions__lab_request_report"), "lab_request_report",
         "strip_prefix_name：client_key__工具名 → 工具名")
    c.eq(T.strip_prefix_name("lab_cell_summary"), "lab_cell_summary",
         "strip_prefix_name：没有前缀的原样返回")
    c.eq(T.strip_prefix_name(""), "", "strip_prefix_name：空串还是空串")


# ---------------------------------------------------------------------------
# ③ response.output 的正文提取
# ---------------------------------------------------------------------------
def test_output_text(c: Checker) -> None:
    print("\n③ output_text_from_frame（官方 response 帧里的 output[]）")

    def seg(t, **kw):
        d = {"type": t}
        if t == "text":
            d["text"] = kw.get("text", "")
        return d

    def item(role, segs):
        return {"role": role, "content": segs}

    multi = {"object": "response", "status": "completed",
             "output": [item("assistant", [seg("text", text="第一段"),
                                           seg("text", text="第二段")])]}
    c.eq(T.output_text_from_frame(multi), "第一段第二段",
         "★ 多段 assistant text → 按顺序拼起来")
    two_items = {"output": [item("assistant", [seg("text", text="甲")]),
                            item("assistant", [seg("text", text="乙")])]}
    c.eq(T.output_text_from_frame(two_items), "甲乙",
         "多个 assistant 条目也按顺序拼")
    mixed = {"output": [item("assistant", [seg("text", text="要的"),
                                           seg("image"),
                                           seg("tool_call")]),
                        item("user", [seg("text", text="不要的")]),
                        item("tool", [seg("text", text="也不要的")]),
                        item("assistant", [seg("text", text="也要")])]}
    c.eq(T.output_text_from_frame(mixed), "要的也要",
         "★ 只取 assistant/text：非 text 段、user/tool 条目都忽略")
    c.eq(T.output_text_from_frame({"object": "response", "status": "completed",
                                   "output": []}), "", "output 是空列表 → 空串")
    c.eq(T.output_text_from_frame({"object": "response", "status": "completed"}),
         "", "没有 output 字段 → 空串（老服务端就是这样）")
    c.eq(T.output_text_from_frame({"output": "不是列表"}), "",
         "output 不是列表 → 空串（不抛异常）")
    c.eq(T.output_text_from_frame({"output": [item("assistant", [
        {"type": "text", "text": 123},        # text 不是字符串
        {"type": "text", "text": ""},         # 空串
    ])]}), "", "text 不是字符串 / 空串 → 忽略")
    c.eq(T.output_text_from_frame({"output": [{"role": "assistant",
                                               "content": "不是列表"},
                                              "不是字典"]}), "",
         "条目形状乱 → 空串（健壮，不炸）")


# ---------------------------------------------------------------------------
# ④ plugin_call 帧 → 一次工具调用
# ---------------------------------------------------------------------------
def test_tool_call_frame(c: Checker) -> None:
    print("\n④ tool_call_from_frame（plugin_call 帧 → {tool, args, args_raw}）")
    real = {"object": "message", "type": "plugin_call", "role": "assistant",
            "status": "completed",
            "content": [{"type": "data",
                         "data": {"name": "lab-actions__lab_cell_summary",
                                  "arguments": "{\"channel\": \"10-2\"}"}}]}
    c.eq(T.tool_call_from_frame(real),
         {"tool": "lab_cell_summary", "args": {"channel": "10-2"},
          "args_raw": "{\"channel\": \"10-2\"}"},
         "★ 真机 completed 帧 → 剥前缀的工具名 + 解析后的 dict + 原始字符串")
    c.eq(T.tool_call_from_frame({"object": "message", "type": "plugin_call",
                                 "status": "in_progress", "content": []}), None,
         "★★ in_progress（content=[]）→ None（只发「开始了」那句话，不产生调用）")
    c.eq(T.tool_call_from_frame({"object": "message", "type": "plugin_call_output",
                                 "content": [{"type": "data",
                                              "data": {"output": "x"}}]}), None,
         "plugin_call_output 帧 → None（返回不是调用）")
    c.eq(T.tool_call_from_frame({"object": "message", "type": "plugin_call",
                                 "status": "completed", "content": []}), None,
         "completed 但没有名字 → None（没法归属，不猜）")
    bad = {"type": "plugin_call", "status": "completed",
           "content": [{"type": "data",
                        "data": {"name": "lab-actions__x", "arguments": "{坏掉的"}}]}
    c.eq(T.tool_call_from_frame(bad),
         {"tool": "x", "args": None, "args_raw": "{坏掉的"},
         "★ arguments 不是合法 JSON → args=None，args_raw 原样保留（不丢证据）")
    arr = {"type": "plugin_call", "status": "completed",
           "content": [{"type": "data",
                        "data": {"name": "lab__y", "arguments": "[1, 2]"}}]}
    c.eq(T.tool_call_from_frame(arr),
         {"tool": "y", "args": None, "args_raw": "[1, 2]"},
         "★ JSON 合法但不是对象（数组）→ args=None（调用参数必须是对象）")
    for raw, label in (("", "空字符串"), ("   ", "只有空白")):
        frame = {"type": "plugin_call", "status": "completed",
                 "content": [{"type": "data",
                              "data": {"name": "z", "arguments": raw}}]}
        c.eq(T.tool_call_from_frame(frame),
             {"tool": "z", "args": None, "args_raw": raw},
             f"arguments 是{label} → args=None，原文照留")
    noargs = {"type": "plugin_call", "status": "completed",
              "content": [{"type": "data", "data": {"name": "z"}}]}
    c.eq(T.tool_call_from_frame(noargs),
         {"tool": "z", "args": None, "args_raw": ""},
         "没有 arguments 字段 → args=None、args_raw 空串")
    top = {"type": "plugin_call", "status": "completed",
           "data": {"name": "lab-actions__top_tool", "arguments": "{\"a\": 1}"}}
    c.eq(T.tool_call_from_frame(top),
         {"tool": "top_tool", "args": {"a": 1}, "args_raw": "{\"a\": 1}"},
         "顶层 data.name/arguments 的老形状也认（名字和参数同源）")
    c.eq(T.tool_call_from_frame(None), None, "None 帧 → None（不炸）")
    c.eq(T.tool_call_from_frame({"type": "plugin_call", "status": "completed"}),
         None, "没有 content/data → None")


# ---------------------------------------------------------------------------
# ⑤ plugin_call_output 帧 → 文本
# ---------------------------------------------------------------------------
def test_tool_output_frame(c: Checker) -> None:
    print("\n⑤ tool_output_from_frame（plugin_call_output → 文本）")

    def out_frame(output, *, with_output=True):
        data = {"name": "lab-actions__x"}
        if with_output:
            data["output"] = output
        return {"object": "message", "type": "plugin_call_output", "role": "tool",
                "status": "completed", "content": [{"type": "data", "data": data}]}

    c.eq(T.tool_output_from_frame(out_frame("容量保持率 83.32%")),
         "容量保持率 83.32%", "★ str：原样返回")
    d = {"dataset_version": "v3", "note": "中文"}
    got = T.tool_output_from_frame(out_frame(d))
    c.eq(json.loads(got), d, "★ dict → JSON 字符串（可还原）")
    c.ok("中文" in got, "dict 序列化保留中文（ensure_ascii=False）", got)
    lst = [{"a": 1}, "中文", 2]
    got_l = T.tool_output_from_frame(out_frame(lst))
    c.eq(json.loads(got_l), lst, "★ list → JSON 字符串（可还原）")
    c.eq(T.tool_output_from_frame(out_frame(12)), "12", "数字 → str")
    c.eq(T.tool_output_from_frame(out_frame(None)), "",
         "output=None → 空串（由调用方记 ok）")
    c.eq(T.tool_output_from_frame(out_frame("", with_output=False)), "",
         "没有 output 字段 → 空串")
    c.eq(T.tool_output_from_frame({"content": []}), "", "content 空 → 空串")
    c.eq(T.tool_output_from_frame({"content": "不是列表"}), "", "content 不是列表 → 空串")
    c.eq(T.tool_output_from_frame({"content": ["不是字典"]}), "", "content[0] 不是字典 → 空串")
    c.eq(T.tool_output_from_frame({"content": [{"data": "不是字典"}]}), "",
         "data 不是字典 → 空串")
    c.eq(T.tool_output_from_frame({"type": "plugin_call", "status": "completed",
                                   "content": [{"data": {"name": "x"}}]}), "",
         "调用帧没有 output → 空串")
    c.eq(T.tool_output_from_frame(None), "", "None 帧 → 空串")


# ---------------------------------------------------------------------------
# ⑤-b plugin_call_output 帧 → 执行状态（ok 的唯一依据）
# ---------------------------------------------------------------------------
def test_tool_output_state(c: Checker) -> None:
    print("\n⑤-b tool_output_state_from_frame（plugin_call_output → state）")

    def state_frame(state, *, with_state=True):
        data = {"name": "lab-actions__x", "output": "通道 10-1 保持率 88.44%"}
        if with_state:
            data["state"] = state
        return {"object": "message", "type": "plugin_call_output", "role": "tool",
                "status": "completed", "content": [{"type": "data", "data": data}]}

    c.eq(T.tool_output_state_from_frame(state_frame("success")), "success",
         "★ completed 成功帧 → state=success（调用方据此记 ok=True）")
    c.eq(T.tool_output_state_from_frame(state_frame("error")), "error",
         "★ completed 失败帧 → state=error（调用方据此记 ok=False）")
    c.eq(T.tool_output_state_from_frame(state_frame(None, with_state=False)), "",
         "★ 没有 state 字段 → 空串（由调用方回退到 output 文本判断，不在这里猜）")
    c.eq(T.tool_output_state_from_frame({"content": []}), "", "content 空 → 空串")
    c.eq(T.tool_output_state_from_frame({"content": [{"data": {"state": 1}}]}), "",
         "state 不是字符串 → 空串（不把数字硬转成状态）")
    c.eq(T.tool_output_state_from_frame(None), "", "None 帧 → 空串")


# ---------------------------------------------------------------------------
# ⑥ trace：指纹与脱敏落盘
# ---------------------------------------------------------------------------
def test_trace(c: Checker) -> None:
    print("\n⑥ agent_trace（canonical 指纹 + 按天 JSONL + 不存原文）")
    c.eq(TR.digest_args({"b": 1, "a": "中"}), TR.digest_args({"a": "中", "b": 1}),
         "★ 键顺序不同、语义相同 → 同一个指纹（canonical JSON）")
    c.eq(len(TR.digest_args({"b": 1, "a": "中"})), 16,
         "★ args_digest 固定 16 位")
    c.ok(TR.digest_args({"a": 1}) != TR.digest_args({"a": 2}),
         "参数不同 → 指纹不同")
    c.eq(len(TR.digest_args(None)), 16, "args=None 也有稳定指纹（不抛）")

    c.eq(TR.dataset_ids_from_output("（dataset_id=test_ds）"), ["test_ds"],
         "★ 括号里的 dataset_id 不把右括号带进 ID（正则 + rstrip）")
    c.eq(TR.dataset_ids_from_output("dataset_id=ds-a，dataset_id=ds-b。"),
         ["ds-a", "ds-b"], "中文标点同样剥掉；去重保序照旧")

    # ★★ 真机（2026-12-09）：QwenPaw 2.2.1 会把 structuredContent 拼在正文尾部。
    _tail = json.dumps({"meta": {"dataset_ids": ["ds-json-a", "ds-json-a", "ds-json-b"],
                                 "dataset_version": "v9",
                                 "data_fingerprint": "fp-json"}},
                       ensure_ascii=False)
    c.eq(TR.meta_from_output("通道 10-1 摘要（正文没有 dataset_id=）。" + _tail),
         {"dataset_ids": ["ds-json-a", "ds-json-b"],
          "dataset_version": "v9", "data_fingerprint": "fp-json"},
         "★★ 尾部 structuredContent → 从 meta 取 id/版本/指纹（去重保序）")
    c.eq(TR.meta_from_output("dataset_id=ds-regex 正文 {坏 JSON"),
         {"dataset_ids": ["ds-regex"], "dataset_version": None,
          "data_fingerprint": None},
         "★ 尾部 JSON 坏掉 → 回退 dataset_id= 正则，版本/指纹 null")
    c.eq(TR.meta_from_output("只有正文，没有任何标识"),
         {"dataset_ids": [], "dataset_version": None, "data_fingerprint": None},
         "★ 尾部无 JSON、正文无 dataset_id= → 空列表 / null")

    with tempfile.TemporaryDirectory(prefix="agent_trace_") as tmp:
        info = {"tool": "lab_cell_summary",
                "args": {"channel": "SECRET-CH-10-2"},
                "args_raw": "{\"channel\": \"SECRET-CH-10-2\"}",
                "output": "容量保持率 83.32% dataset_id=ds-2026 "
                          "dataset_id=ds-2026 dataset_id=ds-b"
                          + json.dumps({"meta": {
                              "dataset_ids": ["ds-2026", "ds-b"],
                              "dataset_version": "v7",
                              "data_fingerprint": "fp-123"}},
                              ensure_ascii=False),
                "ok": True}
        TR.write_tool(tmp, "sess-1", "turn-9", info)
        files = sorted(Path(tmp).glob("*.jsonl"))
        c.eq(len(files), 1, "写出了一个按天 JSONL 文件")
        if not files:
            return
        c.eq(files[0].name, datetime.now().strftime("%Y-%m-%d") + ".jsonl",
             "文件名是 YYYY-MM-DD.jsonl（按天）")
        raw = files[0].read_text(encoding="utf-8")
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        c.eq(len(rows), 1, "一次调用恰好一行")
        row = rows[0]
        c.eq(set(row), {"ts", "session_id", "turn_id", "kind", "tool", "args_digest",
                        "ok", "dataset_ids", "dataset_version", "data_fingerprint"},
             "★ 字段齐全且没有多余字段")
        c.eq((row["session_id"], row["turn_id"], row["kind"], row["tool"], row["ok"]),
             ("sess-1", "turn-9", "tool", "lab_cell_summary", True),
             "身份/种类/工具/结果正确")
        c.eq(row["args_digest"], TR.digest_args(info["args"]),
             "args_digest 就是参数 dict 的 canonical 指纹")
        c.eq(row["dataset_ids"], ["ds-2026", "ds-b"],
             "★ dataset_ids 从 output 文本提取（去重保序）")
        c.eq(row["dataset_version"], "v7", "dataset_version 有就原样记")
        c.eq(row["data_fingerprint"], "fp-123", "data_fingerprint 有就原样记")
        c.ok("SECRET-CH-10-2" not in raw and "容量保持率" not in raw
             and "dataset_id=" not in raw,
             "★★ 文件里没有完整 args/output（只有指纹与 dataset_ids）", raw[:160])

        TR.write_tool(tmp, "sess-2", "turn-10",
                      {"tool": "lab_list_datasets", "args": {}, "args_raw": "{}",
                       "output": "没有数据集", "ok": False})
        TR.write_turn(tmp, "sess-1", "turn-9", tools_used=2,
                      guard_result={"checked": True, "violations": []})
        rows = [json.loads(line) for line in
                files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
        c.eq(len(rows), 3, "追加写：工具行 + 工具行 + 回答行")
        miss = rows[1]
        c.ok(miss["dataset_ids"] == [] and miss["dataset_version"] is None
             and miss["data_fingerprint"] is None,
             "★ 取不到 dataset_* → [] / null（不编）", str(miss))
        turn = rows[2]
        c.eq((turn["kind"], turn["tools_used"]), ("answer", 2),
             "write_turn：kind=answer + tools_used")
        c.eq(turn["guard_result"], {"checked": True, "violations": []},
             "write_turn：guard_result 原样落盘（批 3 接 Guard）")

        # best-effort：log_dir 指向一个普通文件 → 建目录失败，但绝不外抛。
        blocker = Path(tmp) / "blocked"
        blocker.write_text("x", encoding="utf-8")
        TR.write_tool(blocker, "s", "t", {"tool": "x"})
        c.ok(True, "★ 目录创建/写入失败被吞掉（best-effort，不打断回答）")


# ---------------------------------------------------------------------------
# ⑦ 门面：重新导出的名字与源模块是同一个对象
# ---------------------------------------------------------------------------
def test_reexport(c: Checker, fake: "FakeQwenPaw") -> None:
    print("\n⑦ agent_client 门面（重新导出的名字都还在）")
    c.ok(A.PREAMBLE is agent_prompt.PREAMBLE,
         "★ agent_client.PREAMBLE 就是 agent_prompt.PREAMBLE（同一个对象，不是副本）")
    c.ok(A.TOOL_SAY is agent_prompt.TOOL_SAY
         and A.TOOL_SAY_FALLBACK == agent_prompt.TOOL_SAY_FALLBACK,
         "TOOL_SAY / TOOL_SAY_FALLBACK 同样重新导出")
    c.ok(A._DEGEN_PREFIX_CHARS == agent_guard._DEGEN_PREFIX_CHARS == 12,
         "退化阈值仍是 12（口径没动）")
    c.ok(A._degenerate_prefix("!" * 12) is True
         and A._degenerate_prefix("好的，我在。") is False,
         "★ agent_client._degenerate_prefix 照旧可用（selftest_ui_ai 直接用它）")
    c.ok(A._is_punct("！") is True and A._is_punct("中") is False,
         "agent_client._is_punct 照旧可用")
    frame = {"content": [{"type": "data", "data": {"name": "lab-actions__x"}}]}
    c.eq(A._tool_name(frame), T.tool_name_from_frame(frame),
         "★ agent_client._tool_name 仍是对外那个名字，且与纯函数同口径")
    c.ok(A.tool_call_from_frame is T.tool_call_from_frame
         and A.tool_output_from_frame is T.tool_output_from_frame,
         "★ tool_call_from_frame / tool_output_from_frame 也是同一对象（事件层用的就是它们）")
    c.ok(all(callable(getattr(A, n, None))
             for n in ("frames", "_frames_once", "_stop_chat", "_new_session_id")),
         "★ frames / _frames_once / _stop_chat / _new_session_id 都还在 agent_client"
         "（搬走会让既有测试的补丁打空）")
    c.ok(A.AGENT_BASE.startswith("http"), "AGENT_BASE 仍是 agent_client 的模块级常量",
         A.AGENT_BASE)
    # ★ 真正要钉的是"它还在本模块、并且是**调用时**读的" —— 既有测试正是靠替换它
    #   把请求指到假服务端；如果哪天把它搬进别的模块当默认参数，补丁会静默打空。
    fake.reset()
    stopped = A._stop_chat("probe-sid", timeout=1.0)
    c.ok(stopped and bool(fake.stops) and "chat_id=probe-sid" in fake.stops[0],
         "★ _stop_chat 仍在**本模块**读 AGENT_BASE（替换它就能打到假服务端）",
         str(fake.stops))
    fake.reset()


# ---------------------------------------------------------------------------
# ⑧ 端到端：走真的 HTTP，验证 response.output 路径
# ---------------------------------------------------------------------------
class FakeQwenPaw:
    """假 QwenPaw 的剧本：这一轮发哪些帧、收到过哪些请求。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.frames: list[dict] = []
            self.bodies: list[dict] = []
            self.stops: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"     # 不写 Content-Length = "读到连接关闭"，SSE 正合适

    def log_message(self, *args):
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
            pass

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n > 0 else b""
        fake = self.server.fake           # type: ignore[attr-defined]
        if self.path.startswith("/api/console/chat/stop"):
            with fake.lock:
                fake.stops.append(self.path)
            self._json(200, {"ok": True})
            return
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        with fake.lock:
            fake.bodies.append(body if isinstance(body, dict) else {})
            frames = list(fake.frames)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for f in frames:
                self.wfile.write((_d(f) + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _output_frame(*texts: str, role: str = "assistant") -> dict:
    """拼一帧官方形状的 `response`（completed + output[]）。"""
    return {"object": "response", "status": "completed",
            "output": [{"role": role,
                        "content": [{"type": "text", "text": t} for t in texts]}]}


def test_response_output_e2e(c: Checker, fake: FakeQwenPaw) -> None:
    print("\n⑧ response.output 端到端（假 QwenPaw 走真 HTTP）")

    # ① 一条 content 增量都没有，正文只在 output[] 里 → 必须给 done
    fake.reset()
    fake.frames = [
        {"object": "response", "status": "created"},
        _output_frame("只有汇总，", "没有增量"),
    ]
    ev = list(A.frames("问题", "s-out1"))
    c.eq(ev, [("done", "只有汇总，没有增量")],
         "★★ 只有 response.output（无 content 增量）→ done 带完整文本（不再误报 AGENT_EMPTY）")
    c.eq(len(fake.stops), 0, "这条是正常收尾 → 不 stop")

    # ② 增量 + output 汇总都在：只认增量，**不许拼两遍**
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": True, "text": "你好"},
        {"object": "content", "type": "text", "delta": True, "text": "，我是助手"},
        _output_frame("你好，我是助手"),
    ]
    ev = list(A.frames("问题", "s-out2"))
    c.eq(ev, [("delta", "你好"), ("delta", "，我是助手"), ("done", "你好，我是助手")],
         "★★ 增量 + output 汇总同时存在 → 不重复（正文只说一遍）")

    # ③ 有 delta=false 的完整值时，优先它；output 里的不同文本不参与（不混两版）
    fake.reset()
    fake.frames = [
        {"object": "content", "type": "text", "delta": False, "text": "完整值那一版"},
        _output_frame("汇总那一版"),
    ]
    ev = list(A.frames("问题", "s-out3"))
    c.eq(ev, [("done", "完整值那一版")],
         "★ 已有 delta=false 完整值 → 不再拿 output 拼（两版文本不混）")

    # ④ output 是空的 / 只有非 assistant → 仍按"没有内容"报 AGENT_EMPTY
    fake.reset()
    fake.frames = [
        {"object": "response", "status": "created"},
        {"object": "response", "status": "completed", "output": []},
    ]
    ev = list(A.frames("问题", "s-out4"))
    c.ok(len(ev) == 1 and ev[0][0] == "error" and ev[0][1] == "AGENT_EMPTY",
         "★ output 为空 → AGENT_EMPTY（不假装有回答）", str(ev))
    fake.reset()
    fake.frames = [_output_frame("这是用户说的话", role="user")]
    ev = list(A.frames("问题", "s-out5"))
    c.ok(len(ev) == 1 and ev[0][0] == "error" and ev[0][1] == "AGENT_EMPTY",
         "★ 只有非 assistant 条目 → 同样算没有内容", str(ev))

    # ⑤ output 里的正文也要过退化护栏（与增量路径同口径）
    fake.reset()
    fake.frames = [_output_frame("！" * 16)]
    ev = list(A.frames("问题", "s-out6"))
    c.ok(len(ev) == 1 and ev[0][0] == "error" and ev[0][1] == "AGENT_DEGENERATED",
         "★★ output 里是一长串标点 → 照样 AGENT_DEGENERATED（护栏没绕过去）", str(ev))

    # ⑥ 请求体没变：仍是开场白 + 问题、channel=console
    c.ok(bool(fake.bodies), "假服务端收到了请求")
    if fake.bodies:
        body = fake.bodies[-1]
        text = ""
        try:
            text = str(body["input"][0]["content"][0]["text"])
        except (KeyError, IndexError, TypeError):
            pass
        c.ok(text.startswith(agent_prompt.PREAMBLE) and text.endswith("问题"),
             "★ 请求体仍是「开场白 + 问题」（分层没改发送内容）", text[:20])
        c.eq(body.get("channel"), "console", "请求体仍显式声明 channel=console")


# ---------------------------------------------------------------------------
# ⑨ 领域 Guard：回答数字溯源（只观察）
# ---------------------------------------------------------------------------
def test_guard(c: Checker) -> None:
    print("\n⑨ agent_guard 领域 Guard（只观察：数字能否在问题/工具输出里找到）")
    G = agent_guard

    c.eq([(x["value"], x["is_pct"], x["raw"])
          for x in G.claim_numbers("保持率 83.32％、容量 1,234.5 mAh")],
         [(83.32, True, "83.32%"), (1234.5, False, "1234.5")],
         "★ 全角％→%、千分位逗号去掉；raw 是归一后的短串")

    c.eq(G.claim_numbers("第 4 圈 10-1 27-188-10-1 testid=247 "
                         "2026-12-09 2025 dataset_id=test_ds"),
         [], "★★ 圈号/短通道/全通道/testid/日期/年份/dataset_id 都不算主张数字")

    c.eq([x["raw"] for x in G.claim_numbers("10-1 保持率 83.32%")],
         ["83.32%"], "★ 短通道 10-1 屏蔽后只留下真正的指标 83.32%")

    c.eq(G.verify_answer("保持率多少", "容量保持率 83.32%", ["83.3%"], 1),
         {"checked": 1, "violations": []},
         "★ 百分数容差 ±0.5：83.32% vs 83.3%（差 0.02）→ 命中")
    c.eq(G.verify_answer("保持率多少", "容量保持率 83.32%", ["84.0%"], 1),
         {"checked": 1,
          "violations": [{"value": 83.32, "raw": "83.32%",
                          "reason": "unverified_number"}]},
         "★ 83.32% vs 84.0%（差 0.68 > 0.5）→ unverified_number")

    c.eq(G.verify_answer("循环数", "共 104 圈", ["共 99 圈"], 1),
         {"checked": 1,
          "violations": [{"value": 104.0, "raw": "104",
                          "reason": "unverified_number"}]},
         "★ 编造：工具输出没有 104 → unverified_number")
    c.eq(G.verify_answer("循环数", "共 104 圈，保持率 83.32%",
                         [{"cycles": 104, "retention": "83.32%"}], 1),
         {"checked": 2, "violations": []},
         "★ 命中：dict 工具返回里的 104 / 83.32% 也能对上")
    c.eq(G.verify_answer("247 号数据集", "247 号数据集", ["别的"], 1),
         {"checked": 1, "violations": []},
         "★ 问题里的数字也在允许集里")

    c.eq(G.verify_answer("循环数", "共 104 圈", [], 0),
         {"checked": 1,
          "violations": [{"value": 104.0, "raw": "104",
                          "reason": "no_tool_call_with_numbers"}]},
         "★ 零工具调用 + 答案有数字 → no_tool_call_with_numbers")
    c.eq(G.verify_answer("你好", "你好，我是助手。", [], 0),
         {"checked": 0, "violations": []},
         "★ 零工具调用 + 答案无数字 → 空（不制造假阳性）")

    c.eq(G.verify_answer("容量", "1.234568 mAh", ["1.2345678 mAh"], 1),
         {"checked": 1, "violations": []},
         "★ 非百分数按 round(v,6) 比较（1.234568 对上 1.2345678）")
    c.eq(G.verify_answer("容量", "1.234568 mAh", ["1.2345 mAh"], 1)
         ["violations"][0]["reason"], "unverified_number",
         "★ 非百分数不做容差（差一点就报）")
    c.eq(G.verify_answer("保持率多少", "83.32%", ["83.32"], 1)
         ["violations"][0]["reason"], "unverified_number",
         "★ 百分数只跟百分数比（单位换算属已知误报边界，见注释）")

    long_raw = G.claim_numbers("1234567890123456789012345")[0]["raw"]
    c.eq(len(long_raw), 20, "★ raw 截到 20 字（violations 不带过长原文）")


def main() -> int:
    c = Checker()
    fake = FakeQwenPaw()
    srv = _Server(("127.0.0.1", 0), _Handler)
    srv.fake = fake                       # type: ignore[attr-defined]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = (A.AGENT_BASE, A.ASK_TIMEOUT, A.STOP_TIMEOUT)
    A.AGENT_BASE = "http://127.0.0.1:%d" % srv.server_address[1]
    A.STOP_TIMEOUT = 3.0
    print(BAR)
    print("agent_transport（纯解析）+ agent_client 分层 + response.output 兼容")
    print("假服务端：%s" % A.AGENT_BASE)
    print(BAR)
    try:
        test_parse_sse_line(c)
        test_tool_name(c)
        test_output_text(c)
        test_tool_call_frame(c)
        test_tool_output_frame(c)
        test_tool_output_state(c)
        test_trace(c)
        test_reexport(c, fake)
        test_response_output_e2e(c, fake)
        test_guard(c)
    finally:
        A.AGENT_BASE, A.ASK_TIMEOUT, A.STOP_TIMEOUT = old
        srv.shutdown()
        srv.server_close()
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
