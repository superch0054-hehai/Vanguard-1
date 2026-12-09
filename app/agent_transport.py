#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 流里的**纯解析**（不碰网络、不碰生成器状态）—— 可以单独测。

★ 为什么切这一层：SSE 的帧形状是"换 agent / 换版本时最容易变、也最容易写错"的那部分；
  而它一旦写错，表现只是"界面少一句话"或"正文重复一遍"，从日志上看不出来。
  纯函数的输入输出能用几十行离线用例钉死，不需要起 HTTP 服务。
★ 这里**不放**任何网络调用、会话号、stop/重试逻辑 —— 那些留在 `agent_client`，
  因为 `selftest_agent_client.py` 靠替换 `agent_client.AGENT_BASE` / `ASK_TIMEOUT` /
  `urllib.request.urlopen` 来驱动它们；搬走就会让那些补丁打空（patch 生效不了的测试
  会**照旧全绿**，那比没有测试更坏）。
"""
import json

# SSE 的 `data:` 前缀。实测 QwenPaw 发的是 `data: {json}`（冒号后一个空格），
# 原实现就按这个形状切；这里保持**一字不差**（放宽成 `data:` 会把某些注释行也吃进来）。
SSE_DATA_PREFIX = "data: "


def strip_prefix_name(name: str) -> str:
    """剥掉 QwenPaw 加的**客户端前缀**：`lab-actions__lab_cell_summary` → `lab_cell_summary`。

    ★ 前缀 = 注册时的 `client_key` + 双下划线。不剥就永远匹配不上工具话术表，
      界面只会说通用那句（2026-10-16 真机踩过，一路"正在查平台上的数据…"）。
    ★ 只取最后一段：万一将来前缀里又套了别的分隔，工具名仍然是最后那个。
    """
    return str(name or "").split("__")[-1]


def parse_sse_line(line) -> dict | None:
    """把**一行** SSE 原文变成帧 dict；不是我们认的帧就返回 `None`。

    接受 `bytes`（`for raw in response` 拿到的就是它）或 `str`。规则与原内联代码一致：
      · 先 `strip()`（行尾 `\\r\\n`、空行、心跳都靠它处理掉）；
      · 必须以 `data: ` 开头 —— 其它（`event:` / 注释 / 空行）一律跳过；
      · `data:` 后面必须是**合法 JSON 且是对象**；坏 JSON、数组、字符串都返回 `None`
        （原实现在那里 `continue`，也就是"当没看见"）。
    ★ 不在这里吞异常日志：坏帧本来就是流里的噪音，每帧打一行会把日志淹掉。
    """
    if isinstance(line, (bytes, bytearray)):
        text = bytes(line).decode("utf-8", "replace")
    else:
        text = str(line)
    text = text.strip()
    if not text.startswith(SSE_DATA_PREFIX):
        return None
    try:
        d = json.loads(text[len(SSE_DATA_PREFIX):])
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    return d


def _call_data_from_frame(frame: dict) -> dict | None:
    """找出工具调用帧里**带 name/arguments 的那个 data 字典**；没有就回 `None`。

    顺序与 `tool_name_from_frame` 的历史口径一致：**顶层 data.name 优先**，
    其次 `content[]` 里第一个有 name 的 `data`。名字和参数必须从**同一个**字典取，
    否则遇到两种形状混用的帧会把 A 的名字配上 B 的参数。
    """
    if not isinstance(frame, dict):
        return None
    top = frame.get("data")
    if isinstance(top, dict) and top.get("name"):
        return top
    content = frame.get("content")
    if isinstance(content, list):
        for c in content:
            if not isinstance(c, dict):
                continue
            cdata = c.get("data")
            if isinstance(cdata, dict) and cdata.get("name"):
                return cdata
    return None


def tool_name_from_frame(frame: dict) -> str:
    """从工具调用帧里取**工具名**（已剥客户端前缀）；取不到回空串。

    实测形状（见 `agent_client` 模块头）：名字常在 `content[0].data.name`
    （`{"type":"data","data":{"name":"lab-actions__lab_cell_summary", …}}`）；
    顶层 `data.name` 那种形状一并认（老服务端/别的 agent 可能是它）。
    ★ 顺序保持原实现：**顶层优先**，其次 `content[]` 里第一个有 name 的。
    ★ 取不到回空串 —— 由调用方退回通用措辞，**不许因此不发事件**（界面会像卡住）。
    """
    data = _call_data_from_frame(frame)
    if data is None:
        return ""
    return strip_prefix_name(str(data.get("name") or ""))


def tool_call_from_frame(frame: dict) -> dict | None:
    """从 `plugin_call` 帧取出**一次工具调用**（不含返回）：`{tool, args, args_raw}`。

    · `tool`     —— 已剥客户端前缀的裸工具名；
    · `args`     —— `arguments` 是合法 JSON **且是对象**时给 dict，否则 `None`（不猜）；
    · `args_raw` —— 服务端给的原始字符串（解析失败也原样留着，便于排障/留指纹）。
    ★ `in_progress`（实测 `content=[]`、没有 data）或没有名字的帧 → `None`：
      此时还不知道调了什么，不能算一次调用。
    ★ 名字和参数从**同一个 data 字典**取（见 `_call_data_from_frame`），不跨形状拼。
    """
    if not isinstance(frame, dict):
        return None
    ftype = frame.get("type")
    if ftype is not None and ftype != "plugin_call":
        return None
    # 明确排除"开始了"那一帧：即便将来它带上半截 data，也不是一次确定的调用。
    if frame.get("status") == "in_progress":
        return None
    data = _call_data_from_frame(frame)
    if data is None:
        return None
    tool = strip_prefix_name(str(data.get("name") or ""))
    if not tool:
        return None
    raw = data.get("arguments")
    if isinstance(raw, str):
        args_raw = raw
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        args = parsed if isinstance(parsed, dict) else None
    else:
        # 形状少见（比如已给成 dict）：不伪造原文；dict 可直接用，其它一律不猜。
        args_raw = ""
        args = raw if isinstance(raw, dict) else None
    return {"tool": tool, "args": args, "args_raw": args_raw}


def tool_output_from_frame(frame: dict) -> str:
    """从 `plugin_call_output` 帧的 `content[0].data.output` 取**文本**。

    output 实测是字符串；也兼容 dict / list（用 `json.dumps(ensure_ascii=False)`
    统一成字符串，保留中文）和数字/布尔（`str`）。取不到（没有 content/data/output、
    或 output 是 `None`）一律回空串 —— 不抛异常，由调用方决定 `ok`。
    """
    if not isinstance(frame, dict):
        return ""
    content = frame.get("content")
    if not isinstance(content, list) or not content:
        return ""
    first = content[0]
    if not isinstance(first, dict):
        return ""
    data = first.get("data")
    if not isinstance(data, dict):
        return ""
    out = data.get("output")
    if isinstance(out, str):
        return out
    if isinstance(out, (dict, list)):
        try:
            return json.dumps(out, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
    if out is None:
        return ""
    return str(out)


def tool_output_state_from_frame(frame: dict) -> str:
    """从 `plugin_call_output` 帧的 `content[0].data.state` 取**执行状态**。

    实测真机（2026-12-09）：`plugin_call_output` 会发**两帧** ——
      ① `status:"in_progress"`、`content:[]`（调用刚开始，还没有结果）；
      ② `status:"completed"`、`content[0].data.state` 是 `"success"` / `"error"`。
    所以 `ok` 必须以这里的 state 为准；`state` 缺失时才由调用方回退到 output 文本判断。
    ★ 取不到（没有 content/data/state、或 state 不是字符串）一律回空串 —— 不猜、不抛异常。
    """
    if not isinstance(frame, dict):
        return ""
    content = frame.get("content")
    if not isinstance(content, list) or not content:
        return ""
    first = content[0]
    if not isinstance(first, dict):
        return ""
    data = first.get("data")
    if not isinstance(data, dict):
        return ""
    state = data.get("state")
    return state if isinstance(state, str) else ""


def output_text_from_frame(frame: dict) -> str:
    """从官方 `response` 帧的 `output[]` 里取**最终正文**（按顺序拼起来）。

    为什么需要它：官方 API tutorial 的 `response` 帧可能**不带 content 增量帧**，
    而是把整段话放在
        {"object":"response","status":"completed",
         "output":[{"role":"assistant","content":[{"type":"text","text":"..."}]}]}
    —— 只认 `content` 帧的实现会把这种"其实有回答"的一轮报成 AGENT_EMPTY
    （用户看到"助手没有返回内容"，而服务端明明答了）。

    规则（严格，宁可报空也不猜）：
      · 只取 `role == "assistant"` 的条目（`user`/`tool` 之类的条目不是它的回答）；
      · 只取 `content[]` 里 `type == "text"` 的段；其它段（图片、工具参数…）忽略；
      · 多段按出现顺序拼接；
      · 形状不对（没有 `output`、不是列表、`text` 不是字符串）一律当"没有"，不抛异常。
    """
    if not isinstance(frame, dict):
        return ""
    out = frame.get("output")
    if not isinstance(out, list):
        return ""
    parts: list[str] = []
    for item in out:
        if not isinstance(item, dict):
            continue
        if item.get("role") != "assistant":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for seg in content:
            if not isinstance(seg, dict):
                continue
            if seg.get("type") != "text":
                continue
            txt = seg.get("text")
            if isinstance(txt, str) and txt:
                parts.append(txt)
    return "".join(parts)
