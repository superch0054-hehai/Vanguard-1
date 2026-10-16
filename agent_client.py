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
    ③ 返回："type":"plugin_call_output"，同样嵌在 content[0].data.output。
  名字带**客户端前缀**：`lab-actions__lab_cell_summary`（= client_key + 双下划线 + 工具名）。
  所以按名字认工具时必须**剥前缀**，否则永远匹配不上、界面只会说通用那句
  （2026-10-16 踩过：真机上一路显示"正在查平台上的数据…"）。
"""
import json
import os
import urllib.error
import urllib.request

AGENT_BASE = os.environ.get("AGENT_BASE", "http://127.0.0.1:8088").rstrip("/")
AGENT_ID = os.environ.get("AGENT_ID", "default")
ASK_TIMEOUT = float(os.environ.get("AGENT_TIMEOUT", "180"))

# 给 agent 的一段"平台说明"（随消息一起发）。
# ★ 为什么必须有：本项目最怕"编数字"。这一段干三件事 ——
#   ① 告诉它**有只读工具可用**（并点名是哪两个），让它先查再答；
#   ② 查不到就直说（不许拿"我觉得"当数据）；
#   ③ 拦住它去读写服务器文件（它所在容器 rw 挂着共享目录，能跑 shell，见 §十）。
#   ⚠ 名字与工具表必须与 mcp_actions.TOOLS 对得上 —— 改名了两边一起改。
#     更规范的位置是 agent 自己的工作区说明（AGENTS.md/SOUL.md）或它的治理层配置（§十）。
PREAMBLE = (
    "[平台说明] 你是「河海电池智能分析平台」首页的助手。请用简体中文、简短口语化地回答（两三句以内）。\n"
    "你可以调用平台提供的工具取本实验室的真实数据（前两个只读，第三个只登记请求）：\n"
    "· lab_list_datasets —— 列出已采集的数据集（通道、测试编号、圈数、容量保持率）\n"
    "· lab_cell_summary —— 看某颗电芯的摘要（要通道短名，如 10-1、10-2）\n"
    "· lab_request_report —— 有人明确要一份报告时，**登记一条请求**；"
    "**一份报告要四颗通道**（长循环那对 a/b ＋ 倍率那对 c/d），缺一颗就先问清楚，别猜\n"
    "凡涉及具体测试数据的问题（某颗电芯的容量/圈数/效率/结论等），**先去查再用查到的数回答**。\n"
    "**绝对不要编造数字或结论**；工具里查不到的（比如测试目的、样品成分、什么时候结束），"
    "直说「这个我查不到」，并提示：去「数据」页看逐圈曲线，或在首页点「生成 SOH 分析报告」。\n"
    # ↓ 这四条是评测集（agent_evals.py）抓出来的：它会替数据下价值判断、还会拿"首圈化成"
    #   那个假象当衰减证据。工具已经把坑标出来了（⚠），这里再明确一次"你不许下结论"。
    "另外四条硬规矩：\n"
    "① **不做价值判断**：问「这批电池好不好/行不行」这类，不给结论 —— 说清要下结论得先约好判据"
    "（对比哪种样品、看哪个指标、到什么程度算不好）。\n"
    "② **不预测寿命**：什么时候报废/还能用多久，工具里没有，直说做不到。\n"
    "③ **跨样品别直接比大小**：两颗电芯的圈龄、温度、倍率常常不同 —— 要比就得先说明前提不同。\n"
    "④ **看到容量保持率很低（比如 17%）先怀疑首圈**：工具在那种行上标了 ⚠（第 1 圈可能是化成/"
    "预充循环），那是假象、**不能当成衰减快**。\n"
    "⑤ **数字照抄工具给的，别自己造新数**（不要求平均、不要换算、不要改写成别的数）；"
    "要概括就说「在 X%~Y% 之间」。\n"
    # ↓ 评测集 D6 抓出来的：工具明明说了「上面是它上一份（最新那份只跑 1 圈）」，
    #   它答的时候把这句省了 → 用户会以为那个数是**当前**那一份的。报一半等于报错。
    # ↓ 评测集 R7 抓的：它把「已登记请求」说成「报告已经在跑了/生成好了」。
    "⑦ **`lab_request_report` 只是「登记」**：登记完必须说「已交给平台、请在页面上点『开始生成』确认」，"
    "**绝对不许**说报告已经开始、正在生成或已经好了 —— 开跑要人在页面上点那一下。\n"
    "⑥ **工具给的括号说明必须一起说**（例如「上面是它上一份」「还没到基准圈」「基线：第 4 圈」）——"
    "那是这个数的前提；省掉前提等于把话说错。\n"
    "也不要为了回答问题去读写或删除平台服务器上的文件（数据与报告由平台自己的功能负责）。\n"
    "[用户问题] "
)

# 工具名 → 界面上给人看的一句话（**不带参数、不带返回值**：界面只需要说清"它在干嘛"）。
# ★ 没登记的工具名也照样发一句话（退回通用措辞）—— 漏一个不该让界面卡住不动。
TOOL_SAY = {
    "lab_list_datasets": "正在查已采集的数据集…",
    "lab_cell_summary": "正在查这颗电芯的数据…",
}
TOOL_SAY_FALLBACK = "正在查平台上的数据…"


def _tool_name(frame: dict) -> str:
    """从工具调用帧里取**工具名**（剥掉 QwenPaw 加的客户端前缀）。

    实测形状（见模块头）：名字常在 `content[0].data.name`，且带 `client_key__` 前缀；
    顶层 `data.name` 那种形状一并认（老服务端/别的 agent 可能是它）。
    取不到就回空串 —— 由调用方退回通用措辞，**不许因此不发事件**。
    """
    cands: list[str] = []
    top = frame.get("data")
    if isinstance(top, dict) and top.get("name"):
        cands.append(str(top["name"]))
    for c in (frame.get("content") or []):
        if not isinstance(c, dict):
            continue
        cdata = c.get("data")
        if isinstance(cdata, dict) and cdata.get("name"):
            cands.append(str(cdata["name"]))
    if not cands:
        return ""
    nm = cands[0]
    return nm.split("__")[-1]        # lab-actions__lab_cell_summary → lab_cell_summary


def frames(text: str, session_id: str = "", user_id: str = "lab"):
    """把一个问题转给 Agent，逐个 yield 我们自己的事件（四选一）：

        ("delta", "片段")                ← 逐字正文，边收边发
        ("tool",  "正在查这颗电芯的数据…") ← 它去查数据了（阶段说明，给人看的一句话）
        ("done",  "整段回答")             ← 这一轮结束（把片段拼起来就是全文）
        ("error", code, "给人看的原因")    ← 连不上 / agent 自己失败 / 流断在半路

    ★ 工具只发"在做哪件事"，**不转发参数与返回值**：那是它自己的中间过程，
      界面上也用不着；而参数里可能带通道名之类的现场信息，没必要流出去。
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
                elif obj == "message" and d.get("type") == "plugin_call":
                    # ★ 它去调工具了 —— 只把"在做哪件事"发出去（名字查登记表，不认得的走通用措辞）。
                    #   参数与返回值**不外发**（中间过程，且可能带现场信息）。
                    #   ⚠ 名字**必须先剥客户端前缀**（lab-actions__lab_cell_summary）——
                    #     不剥就永远匹配不上登记表，界面只会说通用那句（真机踩过）。
                    nm = _tool_name(d)
                    yield ("tool", TOOL_SAY.get(nm, TOOL_SAY_FALLBACK))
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
