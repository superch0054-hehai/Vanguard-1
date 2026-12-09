#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""与盒子上的 Agent（QwenPaw）连接 —— **只做问答，不让它触发任何动作**。

为什么单独一个文件：与 agent 打交道的知识（端点、请求体、事件流形状、错误码）只该有**一处**；
换 agent / 换版本时只改这里，界面与路由不动。

★ 这一版（2026-10-15 起，用户定的"走法二"）只做**只读问答**：
    · 把问题转给 agent、把它的回答**逐字**转回来；
    · 它去查数据时发一条 `tool` 事件（阶段说明，**不带参数/结果**，只让界面能说"正在查…"）；
    · **不**让 agent 触发任何动作 —— 动作（出报告/看数据/找报告）永远由我们自己的后端按白名单执行。
★ 2026-10-15：只读工具已注册进它（`lab_list_datasets` / `lab_cell_summary`，策略默认 deny、
  只 allow 这两个）—— 所以**它现在真的能拿到本实验室的数据**，开场白也跟着改了：
  先查再答，查不到就直说，绝不许编。注册与验收见 `docs/Agent接入-前置准备.md` §十一。
★ 权限边界（为什么敢接）：agent 所在容器把 `/home/admin/jerry`（含共享数据目录）rw 挂进去了，
  它能跑 shell。收紧方案见 `docs/Agent接入-前置准备.md` §十（容器挂载 / 它自己的治理层 / 我们的代理层）。
  本模块只负责"问答"，**任何"动作"都不经过 agent**，这是这一版的底线。

──── 分层（2026-10-29，低风险拆分；网络与事件契约一个字没变）────
· `agent_prompt.py`    —— 开场白与工具话术（纯文字：改它不用懂 SSE）
· `agent_guard.py`     —— 退化输出判定（"什么算重复感叹号"只有一处定义）
· `agent_transport.py` —— SSE 行/帧的**纯解析**（不碰网络、不碰生成器状态，可离线单测）
· 本文件 —— 端点、会话号、409 重试、stop、事件契约（网络与生成器状态都留在这里）
★ 下面这些名字仍然从本模块**重新导出**，调用方与既有测试一个字都不用改：
  `PREAMBLE` / `TOOL_SAY` / `TOOL_SAY_FALLBACK` / `_DEGEN_PREFIX_CHARS` /
  `_is_punct` / `_degenerate_prefix` / `_tool_name` / `_new_session_id` /
  `_stop_chat` / `_frames_once` / `frames`。
★ 为什么不把 `frames` / `_frames_once` / `_stop_chat` 也搬走：`selftest_agent_client.py`
  靠替换**本模块**的 `AGENT_BASE` / `ASK_TIMEOUT` / `urllib.request.urlopen` 来驱动它们；
  搬走会让那些补丁打空 —— 测试会**照旧全绿**，却什么也没验到（比没有测试更坏）。

──── 实测事实（2026-10-15 盒子 8088，qwenpaw 2.2.1）────
请求：POST /api/console/chat   {"input":[{"role":"user","content":[{"type":"text","text":…}]}],
                              "session_id":…, "user_id":…}
响应：text/event-stream，`data: ` 后是 JSON，实测到的五种帧：
  {"object":"response","status":"created|in_progress|completed|failed"}   ← failed 带 error{code,message}
  {"object":"message","type":"message","role":"assistant"}                 ← 消息开始
  {"object":"content","type":"text","delta":true,"text":"我是一个"}         ← ★ 逐字正文
  {"object":"message","type":"plugin_call", …}                             ← 工具调用（见下）
  {"object":"message","type":"plugin_call_output", …}                      ← 工具返回
多轮上下文由 `session_id` 在服务端管（不用回传历史）。

★ 工具调用帧的**真实形状**（2026-10-16 抓下来的原文，别再照"直觉形状"写解析）：
    ① 先来一帧"开始了"：{"type":"plugin_call","status":"in_progress","content":[]}
       —— 它**没有** data 字段；
    ② 再来一帧"调了什么"：{"type":"plugin_call","status":"completed",
         "content":[{"type":"data","data":{"name":"lab-actions__lab_cell_summary",
                                           "arguments":"{\"channel\": \"10-2\"}"}}]}
       —— 名字在 content[0].data.name 里，**不是**顶层 data.name；
    ③ 返回也是**两帧**（2026-12-09 真机抓到的原文，批 6 修复）：
       a. {"type":"plugin_call_output","status":"in_progress","content":[]}
          —— 调用**刚开始**、还没有结果；**不能**拿它去配对（否则真正的返回被丢掉）；
       b. {"type":"plugin_call_output","status":"completed",
             "content":[{"type":"data","data":{"call_id":…,"name":…,
                                               "output":"通道 10-1 …","state":"success"}}]}
          —— `output` 在这里；`state` 是 `success` / `error`，`ok` 以它为准。
  名字带**客户端前缀**：`lab-actions__lab_cell_summary`（= client_key + 双下划线 + 工具名）。
  所以按名字认工具时必须**剥前缀**，否则永远匹配不上、界面只会说通用那句
  （2026-10-16 踩过：真机上一路显示"正在查平台上的数据…"）。

──── 会话、409 与停止（2026-10-28 按 QwenPaw 源码事实补上）────
· 请求体带 `"channel":"console"`：显式声明通道（不写时由服务端按默认值处理，别的通道
  的会话会挤在一起）。
· `session_id` **必须非空**：空值在 QwenPaw 里会落到**共享的 `"default"` 会话** ——
  两个人（或两次互不相干的提问）挤进同一会话，上下文串味、上一轮没收尾时下一轮直接 409。
  调用方没给会话号时，本模块生成 `web-<uuid4 hex>` 并在**这一次调用内部**一直用它。
· 同一 chat 已有任务在跑 → HTTP 409 `A task is already running for this chat`。
· 停止接口：`POST /api/console/chat/stop?chat_id=<chat_id>`（传 session_id 也会被服务端
  解析成 chat_id）。
· ★ **客户端断开后 QwenPaw 不会停** —— 它会在服务端把那一轮跑完。所以凡是"没正常收尾"
  的路径（调用方中途关闭、流超时、流没等到 completed/failed 就断了）都要 best-effort
  调一次 stop；不然那一轮一直占着会话，用户下一次追问必然 409（真机表现为"追问连不上"）。
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

# ★ 分层后的"别处定义、这里照旧可用"的名字（见模块头的"分层"一节）。
#   写成 `from … import 名字` 而不是 `import 模块; 模块.名字`，是为了让
#   `agent_client.PREAMBLE` / `agent_client._degenerate_prefix` 这种既有用法**原样可用**。
from agent_guard import _DEGEN_PREFIX_CHARS, _degenerate_prefix, _is_punct   # noqa: F401
from agent_prompt import PREAMBLE, TOOL_SAY, TOOL_SAY_FALLBACK              # noqa: F401
from agent_transport import (
    output_text_from_frame,
    parse_sse_line,
    tool_call_from_frame,
    tool_name_from_frame,
    tool_output_from_frame,
    tool_output_state_from_frame,
)

AGENT_BASE = os.environ.get("AGENT_BASE", "http://127.0.0.1:8088").rstrip("/")
AGENT_ID = os.environ.get("AGENT_ID", "default")
ASK_TIMEOUT = float(os.environ.get("AGENT_TIMEOUT", "180"))
# 停止请求的短超时：它只是"尽力而为"，绝不能因为停不下来把这一轮的结果拖住。
STOP_TIMEOUT = float(os.environ.get("AGENT_STOP_TIMEOUT", "4"))


def _tool_name(frame: dict) -> str:
    """从工具调用帧里取**工具名**（剥掉 QwenPaw 加的客户端前缀）。

    实现在 `agent_transport.tool_name_from_frame`（纯解析、可离线单测）；这里**保留同名函数**
    是因为 `_frames_once` 与既有调用方都按这个名字取 —— 保留它，任何"替换这个名字"的做法
    （测试桩、临时排查）仍然是打在**实际被调用的那个**上。
    取不到就回空串 —— 由调用方退回通用措辞，**不许因此不发事件**。
    """
    return tool_name_from_frame(frame)


def _new_session_id() -> str:
    """没带会话号时给一个**唯一**的（`web-<uuid4 hex>`）。

    ★ 为什么不能留空：QwenPaw 里空的 `session_id` 会落到**共享的 `"default"` 会话** ——
      两个人（或两次互不相干的提问）挤进同一个会话：上下文串味，而且上一轮没收尾时
      下一轮直接 409。唯一 id 至少保证"一次调用一个会话"。
    """
    return "web-" + uuid.uuid4().hex


def _stop_chat(chat_id: str, timeout: float | None = None) -> bool:
    """尽力让 QwenPaw **停掉这一轮 chat**（`POST /api/console/chat/stop?chat_id=…`）。

    ★ 为什么必须主动停：客户端断开（浏览器关页、控制台写不出去了）**不会**让 agent 停下 ——
      它会在服务端一直跑到结束；那一轮不收尾，用户下一次提问就 409（真机上是"追问必失败"）。
    ★ best-effort：**失败一律吞掉**（返回 False）—— 绝不能因为"停不下来"把这一轮已经
      交给调用方的事件改掉。超时压得很短（`AGENT_STOP_TIMEOUT`，默认 4 秒）。
    ★ 传 session_id 或 chat_id 都行：QwenPaw 会把 session_id 解析成 chat_id（源码事实）。
    """
    if not chat_id:
        return False
    if timeout is None:
        timeout = STOP_TIMEOUT
    url = (AGENT_BASE + "/api/console/chat/stop?chat_id="
           + urllib.parse.quote(str(chat_id), safe=""))
    req = urllib.request.Request(url, method="POST", headers={"X-Agent-Id": AGENT_ID})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            try:
                r.read(4096)          # 读掉回包，连接能干净关闭
            except Exception:
                pass                  # 有的实现/测试假件没有 read，不影响"停"这件事
        return True
    except Exception:
        return False


def _frames_once(text: str, session_id: str, user_id: str, state: dict):
    """**一次**请求的流解析（`frames` 的内层）：发出去、逐帧解析、yield 我们的事件。

    ★ 只做"这一条流"的事：会话号、409 重试、stop 全在外层 —— 只有外层知道
      "这是第几次尝试""调用方是不是中途走了"。
    ★ `state` 是内外层之间"这一轮怎么结束的"记录（外层据此决定要不要 stop）：
        opened  ← 连接是否真建起来（False 多半是"根本没连上"）
        outcome ← done / agent_failed / degenerated / empty / truncated
    ★ HTTPError / URLError / 超时**不在这里分类**，原样抛给外层（那里才知道要不要重试/停）。
    """
    body = {
        "input": [{"role": "user", "content": [{"type": "text", "text": PREAMBLE + (text or "")}]}],
        "session_id": session_id,
        "user_id": user_id,
        # ★ 显式声明通道（与这个入口 /api/console/chat 一致）：不写时服务端按默认值处理。
        "channel": "console",
        "stream": True,
    }
    req = urllib.request.Request(
        AGENT_BASE + "/api/console/chat",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "X-Agent-Id": AGENT_ID},
    )
    got: list[str] = []
    full = ""            # 服务端在最后还会发一帧"完整值"（delta=false），这里接住它备用
    head = ""            # 还没确认正常的开头：只在这一小段里挡退化输出
    head_done = False
    # ★ 已完成的工具调用先挂在这里，等 `plugin_call_output` 到了再配对发出（先进先出）。
    #   参数/返回只在内存里过一道；既有 `("tool", 话术)` 的形状与顺序一个字不动。
    pending: list[dict] = []

    def _drain_pending() -> list[tuple]:
        """把**没等到返回**的调用补成 `ok=False`（任何提前收尾的路径都要先发它们）。"""
        events: list[tuple] = []
        while pending:
            info = pending.pop(0)
            info["output"] = ""
            info["ok"] = False
            events.append(("tool_call", info))
        return events
    with urllib.request.urlopen(req, timeout=ASK_TIMEOUT) as r:
        state["opened"] = True
        for raw in r:
            # 空行 / 注释 / 心跳 / 坏 JSON / 不是对象的帧一律当没看见（解析细节见 agent_transport）。
            d = parse_sse_line(raw)
            if d is None:
                continue
            obj = d.get("object")
            if obj == "content" and d.get("type") == "text":
                piece = d.get("text") or ""
                if not piece:
                    continue
                if d.get("delta"):
                    got.append(piece)
                    if head_done:
                        yield ("delta", piece)
                    else:
                        head += piece
                        # ★ 退化（重复感叹号）在第一句就认得出来：开头 12 个非空白
                        #   字符全是标点/符号 → 直接报错，**一个字符都不往外吐**。
                        if _degenerate_prefix(head):
                            state["outcome"] = "degenerated"
                            for ev in _drain_pending():
                                yield ev
                            yield ("error", "AGENT_DEGENERATED",
                                   "分析助手这一轮输出异常（重复字符），已停止展示")
                            return
                        # 一旦出现中文/字母/数字，就确认是正常回答，把开头一次性放出去
                        if any((not _is_punct(ch)) and (not ch.isspace())
                               for ch in head):
                            head_done = True
                            yield ("delta", head)
                else:
                    # ★ delta:false 表示"这是**完整值**"，不是增量 —— 别再加一遍！
                    #   实测 QwenPaw 就是先逐字发完、最后再发一帧完整值；
                    #   不加这个判断会把整段话拼两遍（界面看起来像"它说了两遍"）。
                    full = piece
            elif obj == "message" and d.get("type") == "plugin_call":
                # ★ 它去调工具了 —— 只把"在做哪件事"发出去（名字查登记表，不认得的走通用措辞）。
                #   参数与返回值**不外发**（中间过程，且可能带现场信息）。
                #   ⚠ 名字**必须先剥客户端前缀**（lab-actions__lab_cell_summary）——
                #     不剥就永远匹配不上登记表，界面只会说通用那句（真机踩过）。
                nm = _tool_name(d)
                yield ("tool", TOOL_SAY.get(nm, TOOL_SAY_FALLBACK))
                # ★ `in_progress`（content=[]）只发上面那句"开始了"；`completed` 才是确定的一次调用，
                #   先挂起来，等 `plugin_call_output` 到了再配对发 `tool_call`。
                info = tool_call_from_frame(d)
                if info is not None:
                    pending.append(info)
            elif obj == "message" and d.get("type") == "plugin_call_output":
                # ★ 真机每回一次工具会发**两帧 output**：先 in_progress（content=[]、没有结果），
                #   completed 才有 output/state。in_progress 帧**不配对、不发事件** ——
                #   拿它配对会把 pending 消耗掉，真正带结果的 completed 帧反而被丢掉
                #   （真机 2026-12-09：旁路 output_chars=0，Guard 把正确数字标成
                #   unverified_number）。旧测试只喂 completed 帧，所以一直没暴露。
                if d.get("status") == "in_progress":
                    continue
                # ★ 与 pending 按**先进先出**配对：每次返回对应最早一次还没配上的调用。
                #   没有 pending 时（流从中间开始/重复帧）无法归属，宁可不发也不乱认。
                if pending:
                    info = pending.pop(0)
                    output = tool_output_from_frame(d)
                    out_state = tool_output_state_from_frame(d)
                    if out_state == "success":
                        ok = True
                    elif out_state == "error":
                        ok = False
                    else:
                        # ★ state 缺失（老服务端/别的 agent）才回退到文本判断；
                        #   output 为空说明"没拿到结果"，同样不算成功。
                        ok = bool(output) and not output.startswith(
                            ("ToolNotFoundError", "Error", "工具执行失败"))
                    info["output"] = output
                    info["ok"] = ok
                    yield ("tool_call", info)
            elif obj == "response":
                st = d.get("status")
                if st == "failed":
                    # ★ agent 自己失败 = 这一轮已经结束（不是"客户端走开"）→ 外层不 stop。
                    state["outcome"] = "agent_failed"
                    err = d.get("error") or {}
                    for ev in _drain_pending():
                        yield ev
                    yield ("error", str(err.get("code") or "AGENT_FAILED"),
                           str(err.get("message") or "分析助手这一轮执行失败"))
                    return
                if st == "completed":
                    # ★ 一个字都没有也算失败：agent 说"完成"但正文是空的（比如它只调了工具、
                    #   或者模板把正文吃掉了）—— 当成成功返回空字符串会**从界面上看不出来**。
                    # ★ 优先用逐字片段拼出来的；片段一个都没收到时（老服务端/异常流），
                    #   退回那帧"完整值"。
                    out = "".join(got) or full
                    if not out:
                        # ★ 官方 API 的 `response` 帧可能把整段正文放在 `output[]` 里，
                        #   一条 content 增量都没有（见 agent_transport.output_text_from_frame）。
                        #   只在"既没有逐字片段、也没有 delta=false 完整值"时才用它 ——
                        #   否则同一段话会进两个口子，正文重复（界面像"它说了两遍"）。
                        out = output_text_from_frame(d)
                    # 只有"完整值"这一帧时也要挡退化（没有逐字片段可判）
                    if not head_done and out and _degenerate_prefix(out):
                        state["outcome"] = "degenerated"
                        for ev in _drain_pending():
                            yield ev
                        yield ("error", "AGENT_DEGENERATED",
                               "分析助手这一轮输出异常（重复字符），已停止展示")
                        return
                    # 开头一直只有少量标点（正常情况很少）—— 结束时补发出去
                    if not head_done and head:
                        head_done = True
                        yield ("delta", head)
                    # ★ 收尾前把没等到返回的调用补成 ok=False（在 done/error 之前）。
                    for ev in _drain_pending():
                        yield ev
                    if out:
                        state["outcome"] = "done"
                        yield ("done", out)
                    else:
                        state["outcome"] = "empty"
                        yield ("error", "AGENT_EMPTY", "分析助手这一轮没有返回内容")
                    return
    # 流断了但没等到 completed/failed：**有正文就照常给出来**（并说明它是不完整的）
    # ★ outcome 标成 truncated：外层据此 best-effort stop —— 这种"对端提前关流"
    #   常常意味着那一轮在服务端还没收尾。
    state["outcome"] = "truncated"
    if got or full:
        out = "".join(got) or full
        if not head_done and _degenerate_prefix(out):
            state["outcome"] = "degenerated"
            for ev in _drain_pending():
                yield ev
            yield ("error", "AGENT_DEGENERATED",
                   "分析助手这一轮输出异常（重复字符），已停止展示")
            return
        if not head_done and head:
            yield ("delta", head)
        for ev in _drain_pending():
            yield ev
        yield ("done", out)
    else:
        for ev in _drain_pending():
            yield ev
        yield ("error", "AGENT_EMPTY", "分析助手没有返回内容（流可能断了）")


def frames(text: str, session_id: str = "", user_id: str = "lab"):
    """把一个问题转给 Agent，逐个 yield 我们自己的事件：

        ("delta", "片段")                ← 逐字正文，边收边发
        ("tool",  "正在查这颗电芯的数据…") ← 它去查数据了（阶段说明，给人看的一句话）
        ("tool_call", {tool,args,args_raw,output,ok})
                                         ← 一次工具调用的**结构化**记账（旁路/trace 用；
                                           不发给界面；没等到返回的收尾时 ok=False）
        ("done",  "整段回答")             ← 这一轮结束（把片段拼起来就是全文）
        ("error", code, "给人看的原因")    ← 连不上 / agent 自己失败 / 流断在半路

    ★ 工具仍只对界面发"在做哪件事"，**参数与返回值不往界面事件里塞**；`tool_call` 是
      给内部旁路/trace 的独立事件，界面层应忽略它（批 2 接旁路）。
    ★ 连不上、超时、agent 报错都变成 ("error", …) 而不是抛异常 —— 上层要能**降级**（退回规则后端）。
    ★ 外层管三件事（内层 `_frames_once` 只管解析一条流）：
      ① 会话号：空 → 生成唯一的 `web-<uuid4hex>`，这一次调用（含 stop）全程用它；
      ② 409：先停掉上一轮、再用**同一个问题**重试一次；仍 409 才报 AGENT_BUSY；
      ③ 没正常收尾（调用方中途关闭 / 超时 / 流没等到 completed 就断了）→ best-effort stop。
    """
    sid = (session_id or "").strip() or _new_session_id()
    retried_busy = False          # 409 只重试一次（否则会一直撞同一轮）
    while True:
        state = {"opened": False, "outcome": None}
        inner = _frames_once(text, sid, user_id, state)
        emitted = False           # 这一轮已经开始往外发事件了吗（有就不重试，避免正文重复）
        try:
            try:
                for ev in inner:
                    emitted = True
                    yield ev
            finally:
                # ★ 调用方关闭生成器时，这里把内层也关掉 → with 块关连接（不等 GC）。
                inner.close()
        except urllib.error.HTTPError as exc:
            # ★ 409 = QwenPaw 那边"同一对话上一轮还没结束"（真机实测：带工具的一轮
            #   回答完之后，同一个 session 再问会一直 409）。客户端断开不会让它停，
            #   所以先**主动停**，再用同一个问题重试一次；仍 409 才如实报忙。
            if exc.code == 409 and not retried_busy and not emitted:
                retried_busy = True
                _stop_chat(sid)
                continue
            if exc.code == 409:
                yield ("error", "AGENT_BUSY",
                       "上一轮还在收尾，请点「开始新对话」再问一次。")
            else:
                yield ("error", f"AGENT_HTTP_{exc.code}",
                       f"分析助手返回 HTTP {exc.code}，请稍后再试。")
            return
        except GeneratorExit:
            # ★ 调用方中途走了（浏览器关页 / 控制台写失败都会关掉这个生成器）。
            #   agent 那边多半还在跑 → 尽力停掉。⚠ close() 里**不能 yield**
            #   （会变成 RuntimeError: generator ignored GeneratorExit）。
            _stop_chat(sid)
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            # ★ 超时不等于"没开始"：连接已经建起来的话，agent 那边还在跑 → 停掉。
            #   （连接都没建立起来的，stop 也没有对象，不去多打一次。）
            if state.get("opened") or isinstance(exc, TimeoutError):
                _stop_chat(sid)
            yield ("error", "AGENT_UNREACHABLE", f"连不上分析助手（{type(exc).__name__}）")
            return
        else:
            # 流正常耗尽但没等到 completed/failed（对端提前关流）→ 那一轮可能还在跑。
            if state.get("outcome") == "truncated":
                _stop_chat(sid)
            return
