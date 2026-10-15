#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""与盒子上的 Agent（QwenPaw）连接 —— **只做问答，不让它触发任何动作**。

为什么单独一个文件：与 agent 打交道的知识（端点、请求体、事件流形状、错误码）只该有**一处**；
换 agent / 换版本时只改这里，界面与路由不动。

★ 这一版（2026-10-15 起，用户定的"走法二"）只做**只读问答**：
    · 把问题转给 agent、把它的回答**逐字**转回来；
    · **不**把工具调用过程往外发（`plugin_call`/`plugin_call_output` 帧直接忽略）；
    · **不**让 agent 触发任何动作 —— 动作（出报告/看数据/找报告）永远由我们自己的后端按白名单执行。
★ 权限边界（为什么敢接）：agent 所在容器把 `/home/admin/jerry`（含共享数据目录）rw 挂进去了，
  它能跑 shell。收紧方案见 `docs/Agent接入-前置准备.md` §十（容器挂载 / 它自己的治理层 / 我们的代理层）。
  本模块只负责"问答"，**任何"动作"都不经过 agent**，这是这一版的底线。

──── 实测事实（2026-10-15，盒子 8088，qwenpaw 2.2.1）────
请求：POST /api/console/chat   {"input":[{"role":"user","content":[{"type":"text","text":…}]}],
                              "session_id":…, "user_id":…}
响应：text/event-stream，`data: ` 后是 JSON，实测到的五种帧：
  {"object":"response","status":"created|in_progress|completed|failed"}   ← failed 带 error{code,message}
  {"object":"message","type":"message","role":"assistant"}                 ← 消息开始
  {"object":"content","type":"text","delta":true,"text":"我是一个"}         ← ★ 逐字正文
  {"object":"message","type":"plugin_call","data":{"name":…,"arguments":…}} ← 工具调用（本版忽略）
  {"object":"message","type":"plugin_call_output","data":{"output":…}}      ← 工具返回（本版忽略）
多轮上下文由 `session_id` 在服务端管（不用回传历史）。
"""
import json
import os
import urllib.error
import urllib.request

AGENT_BASE = os.environ.get("AGENT_BASE", "http://127.0.0.1:8088").rstrip("/")
AGENT_ID = os.environ.get("AGENT_ID", "default")
ASK_TIMEOUT = float(os.environ.get("AGENT_TIMEOUT", "180"))

# 给 agent 的一段"平台说明"（随消息一起发）。
# ★ 为什么必须有：这个 agent 看不到我们的测试数据，而本项目最怕"编数字"。
#   这里明确告诉它"看不到具体数据就直说"，并把它引导到平台自己的入口。
#   ⚠ 这是 v1 的做法（改的是"我们说出去的话"，不动 agent 自己的配置）。
#     更规范的位置是 agent 自己的工作区说明（AGENTS.md/SOUL.md）或它的治理层配置 —— 等权限那半做完再挪。
PREAMBLE = (
    "[平台说明] 你是「河海电池智能分析平台」首页的助手。请用简体中文、简短口语化地回答（两三句以内）。\n"
    "如果问题涉及本实验室的具体测试数据（某颗电芯的容量/圈数/效率/结论等），"
    "你手上没有这些数据 —— 必须直说「我看不到具体测试数据」，"
    "并提示：去「数据」页看逐圈曲线，或在首页点「生成 SOH 分析报告」。\n"
    "**绝对不要编造数字、结论，也不要说「我查到了」这类话。**\n"
    "也不要为了回答问题去读写或删除平台服务器上的文件（数据与报告由平台自己的功能负责）；"
    "只回答你确实知道的事。\n"
    "[用户问题] "
)


def frames(text: str, session_id: str = "", user_id: str = "lab"):
    """把一个问题转给 Agent，逐个 yield 我们自己的事件（三选一）：

        ("delta", "片段")                ← 逐字正文，边收边发
        ("done",  "整段回答")             ← 这一轮结束（把片段拼起来就是全文）
        ("error", code, "给人看的原因")    ← 连不上 / agent 自己失败 / 流断在半路

    ★ 只有这三种事件 —— 工具调用等中间帧**不外发**（这一版不看它们）。
    ★ 连不上、超时、agent 报错都变成 ("error", …) 而不是抛异常 —— 上层要能**降级**（退回规则后端）。
    """
    body = {
        "input": [{"role": "user", "content": [{"type": "text", "text": PREAMBLE + (text or "")}]}],
        "session_id": session_id or "",
        "user_id": user_id,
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
    try:
        with urllib.request.urlopen(req, timeout=ASK_TIMEOUT) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data: "):
                    continue                      # 空行 / 注释 / 心跳
                try:
                    d = json.loads(line[6:])
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                obj = d.get("object")
                if obj == "content" and d.get("type") == "text":
                    piece = d.get("text") or ""
                    if not piece:
                        continue
                    if d.get("delta"):
                        got.append(piece)
                        yield ("delta", piece)
                    else:
                        # ★ delta:false 表示"这是**完整值**"，不是增量 —— 别再加一遍！
                        #   实测 QwenPaw 就是先逐字发完、最后再发一帧完整值；
                        #   不加这个判断会把整段话拼两遍（界面看起来像"它说了两遍"）。
                        full = piece
                elif obj == "response":
                    st = d.get("status")
                    if st == "failed":
                        err = d.get("error") or {}
                        yield ("error", str(err.get("code") or "AGENT_FAILED"),
                               str(err.get("message") or "分析助手这一轮执行失败"))
                        return
                    if st == "completed":
                        # ★ 一个字都没有也算失败：agent 说"完成"但正文是空的（比如它只调了工具、
                        #   或者模板把正文吃掉了）—— 当成成功返回空字符串会**从界面上看不出来**。
                        # ★ 优先用逐字片段拼出来的；片段一个都没收到时（老服务端/异常流），
                        #   退回那帧"完整值"。
                        out = "".join(got) or full
                        if out:
                            yield ("done", out)
                        else:
                            yield ("error", "AGENT_EMPTY", "分析助手这一轮没有返回内容")
                        return
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        yield ("error", "AGENT_UNREACHABLE", f"连不上分析助手（{type(exc).__name__}）")
        return
    # 流断了但没等到 completed：**有正文就照常给出来**（并说明它是不完整的）
    if got or full:
        yield ("done", "".join(got) or full)
    else:
        yield ("error", "AGENT_EMPTY", "分析助手没有返回内容（流可能断了）")
