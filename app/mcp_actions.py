#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""我们的「动作工具」服务 —— 以 MCP 协议暴露给盒子上的 Agent（QwenPaw）。

为什么是 MCP：QwenPaw 的 `drivers/handlers/` **只实现了 MCP 一种连接器**，
"让 agent 能调用我们平台的动作用"这条路的规范形态就是：**我们写一个 MCP 服务器，
把白名单里的动作暴露出去；agent 调它，我们的代码执行**。见
`docs/Agent接入-前置准备.md` §十三。

★ 边界（本项目的红线，别越）：
  · **动作的实现永远在这里** —— agent 只决定"调哪个工具"，决定不了"怎么执行"。
  · 这一版只放**只读**工具（列数据集 / 看某颗电芯摘要）；"生成报告"这类真动作
    等策略（ALLOW/ASK/DENY）配好再加。
  · 每个调用都写一行审计（谁、什么时候、调了什么、成功没有）。

★ 这个模块**只做协议与工具**，不自己做 HTTP：由 `console.py` 的 `/mcp` 路由转发进来
  （控制台本来就在盒子上常驻，少一个要运维的进程）。这样它也能被纯单测直接调。
"""
from __future__ import annotations

import json
from pathlib import Path

from mcp_core import (
    AUDIT_LOG, PROTOCOL_VERSION, SERVER_NAME, SERVER_VERSION, ToolResult,
    _as_tool_result, _audit, _err, _meta_for, _ok,
)
from mcp_datasets import (
    _QUERY_LIMIT_DEFAULT, _QUERY_LIMIT_MAX, _dataset_meta_for_path,
    _dataset_meta_for_record, _digest, _human_query_time, _manifest_rec_for,
    _query_error_result, _query_line, _retention_text, _short_channel,
    _testid_of, _tid_int, tool_cell_summary, tool_list_datasets,
    tool_query_datasets,
)
from mcp_cycles import (
    _CYCLE_LIMIT_DEFAULT, _CYCLE_LIMIT_MAX, _collect_mode, _cycle_bound,
    _cycle_error, _cycle_limit, _cycle_metric_line, _drop_interior_cycle,
    _instrument_not_collected, _metric_num, _text_arg, tool_cycle_metrics,
)
from mcp_facts import (
    _FACTS_LIMIT_DEFAULT, _FACTS_LIMIT_MAX, _facts_error, tool_facts_lookup,
)
from mcp_report import (
    PENDING_NAME, clear_pending, pending_path, read_pending, tool_request_report,
    write_pending,
)


# 工具登记表：名字 / 说明 / 入参 schema / 实现
# ★ 这份表就是**白名单的源头**：注册到 QwenPaw 时只报这里的名字，别的它看不到。
TOOLS = (
    {
        "name": "lab_list_datasets",
        "description": "列出本实验室已采集的电池测试数据集（通道、测试编号、圈数、容量保持率）。只读。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        # ★ 只读工具：readOnlyHint=true + destructiveHint=false（客户端据此不必弹确认）
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
        "handler": lambda root, args: tool_list_datasets(root),
    },
    {
        "name": "lab_query_datasets",
        "description": ("按设备/通道/测试编号/采集时间筛选数据集（只读）。"
                        "返回 dataset_id、采集时间、圈数、容量保持率；"
                        "不返回文件路径。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "instrument": {"type": "string",
                               "description": "设备 ID，例如 neware_bts_188"},
                "channel": {"type": "string",
                            "description": "通道短名（10-1）或全名（27-188-10-1）"},
                "testid": {"type": ["string", "integer"],
                           "description": "测试编号，例如 247"},
                "since": {"type": "string",
                          "description": "起始时间（含）：YYYY-MM-DD 或 ISO 时间"},
                "until": {"type": "string",
                          "description": "结束时间（含）：YYYY-MM-DD 或 ISO 时间"},
                "limit": {"type": "integer", "minimum": 1,
                          "maximum": _QUERY_LIMIT_MAX, "default": _QUERY_LIMIT_DEFAULT,
                          "description": "最多返回条数（默认 20，最大 100）"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
        "handler": lambda root, args: tool_query_datasets(root, args),
    },
    {
        "name": "lab_cycle_metrics",
        "description": ("看一份数据集的逐圈指标（放电容量、容量保持率、库仑效率、DCIR）。"
                        "可按圈号范围筛选；圈数多时自动等距抽样。只读，不返回文件路径。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "string",
                               "description": "数据集 ID，例如 neware_bts_188:27-188-10-1:247"},
                "channel": {"type": "string",
                            "description": "通道短名（10-1）或全名（27-188-10-1）"},
                "testid": {"type": ["string", "integer"],
                           "description": "测试编号，例如 247"},
                "from_cycle": {"type": "integer", "minimum": 1,
                               "description": "起始圈号（含，1 起）"},
                "to_cycle": {"type": "integer", "minimum": 1,
                             "description": "结束圈号（含）"},
                "limit": {"type": "integer", "minimum": 1,
                          "maximum": _CYCLE_LIMIT_MAX, "default": _CYCLE_LIMIT_DEFAULT,
                          "description": "最多返回多少圈（默认 300，最大 300）"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
        "handler": lambda root, args: tool_cycle_metrics(root, args),
    },
    {
        "name": "lab_cell_summary",
        "description": "看某一颗电芯的摘要指标（圈数、首末圈容量、容量保持率、首次库伦效率、内阻）。只读。",
        "inputSchema": {
            "type": "object",
            "properties": {"channel": {"type": "string",
                                       "description": "通道短名，例如 10-1、10-2"}},
            "required": ["channel"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
        "handler": lambda root, args: tool_cell_summary(root, args.get("channel", "")),
    },
    {
        "name": "lab_request_report",
        "description": ("向平台登记生成一份 SOH 分析报告。**必须传四份具体数据集的 dataset_id**"
                        "（先查 lab_query_datasets / lab_list_datasets，不要传通道名）："
                        "长循环那对（ds_a 实验样 / ds_b 对比样）＋ 倍率那对（ds_c 实验样 / ds_d 对比样）。"
                        "只登记请求，**不会立刻开跑** —— 使用者在页面上点确认后才开始。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ds_a": {"type": "string", "description": "长循环 · 实验样 的 dataset_id"},
                "ds_b": {"type": "string", "description": "长循环 · 对比样 的 dataset_id"},
                "ds_c": {"type": "string", "description": "倍率 · 实验样 的 dataset_id"},
                "ds_d": {"type": "string", "description": "倍率 · 对比样 的 dataset_id"},
            },
            "required": ["ds_a", "ds_b", "ds_c", "ds_d"],
            "additionalProperties": False,
        },
        # ★ 它**不是只读**（会写一条待确认请求）—— 如实标 true 会让客户端以为没副作用。
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
        # ★★ 显式声明策略意图 = allow：**这一步本身没有任何危险**（只是登记一条待确认请求），
        #   真正的动作在人点确认之后、由我们自己的后端执行。
        #   若按注解推成 ask，QwenPaw 会**阻塞等 300 秒**（实测）⇒ 演示先卡住再报连不上。
        #   所以这里的 allow 不是"放松"，是"把闸门放在正确的地方"（我们页面上那一下）。
        "policy_effect": "allow",
        "handler": lambda root, args: tool_request_report(root, args.get("ds_a", ""), args.get("ds_b", ""),
                                                           args.get("ds_c", ""), args.get("ds_d", "")),
    },
    {
        "name": "lab_facts_lookup",
        "description": ("查平台上**人工录入**的事实（项目约定、口径例外、偏好、人工结论）。"
                        "只读；查不到就直说没有，不要自己编。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string",
                         "enum": ["annotation", "convention", "preference", "conclusion"],
                         "description": "事实类型：人工标注 / 约定 / 偏好 / 结论"},
                "scope": {"type": "string",
                          "description": ("作用域：global / channel:<短名> / "
                                          "dataset:<dataset_id> / instrument:<设备 ID>")},
                "query": {"type": "string", "description": "在事实文本里找子串"},
                "limit": {"type": "integer", "minimum": 1,
                          "maximum": _FACTS_LIMIT_MAX, "default": _FACTS_LIMIT_DEFAULT,
                          "description": "最多返回条数（默认 10，最大 50）"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
        "handler": lambda root, args: tool_facts_lookup(root, args),
    },
)

def tool_names() -> list[str]:
    return [t["name"] for t in TOOLS]


def tool_specs() -> list[dict]:
    """给 `tools/list` 的四个字段（name / description / inputSchema / annotations）。

    ★ 注解是 **MCP 官方规范**要求的四个 hint（readOnlyHint / destructiveHint /
      idempotentHint / openWorldHint）。**它们是提示、不是安全边界** —— 真正的边界是
      本文件那份白名单 + 服务端校验；写注解是为了让客户端（QwenPaw）能按只读/破坏性
      自动决定"要不要弹确认"，而不是让模型猜。
    """
    return [{k: t[k] for k in ("name", "description", "inputSchema", "annotations")}
            for t in TOOLS]


def policy_tool_defaults() -> list[dict]:
    """由**工具表本身**推出每个工具的默认策略：只读 → allow，其余 → ask。

    ★ 为什么要推出来而不是另写一份：策略是"权限的第二个落点"，手写必然与工具表漂移
      （加了个只读工具忘了配策略 ⇒ 默认 deny ⇒ agent 调不到，且**从日志上看不出来**）。
      这里是"唯一真相在代码里、别处只做派生"的那步派生。
    """
    return [{"tool_name": t["name"],
             "effect": t.get("policy_effect")
                       or ("allow" if t["annotations"].get("readOnlyHint") else "ask")}
            for t in TOOLS]

def handle(msg: dict, root: Path, client: str = "") -> dict | None:
    """处理一条 JSON-RPC 消息；**通知**（没有 id）返回 None（按协议不回包）。

    只实现 MCP 里真正用得上的四个方法：
      initialize / notifications/initialized / tools/list / tools/call
    `client` 只用于审计（User-Agent 之类的"哪个客户端在调"），**不参与任何判断**。

    ★ `tools/call` 成功时，`content` 仍是改造前那段人读正文（逐字不变）；
      `meta` 装在 MCP 原生字段 `structuredContent` 里（2025-06-18），
      **不往正文塞 JSON 尾巴**。`structuredContent` 只在 handler 给了 meta/data 时附加。
    ★ **只下发 `{"meta": ...}`，不再带 `data`**：QwenPaw 2.2.1 会把整个
      `structuredContent` 拼进模型可见的工具输出（2026-12-09 真机），
      `data.cycles` 最多 48 KB，一次调用就吃掉大量上下文。
    """
    if not isinstance(msg, dict):
        return _err(None, -32600, "不是合法的 JSON-RPC 消息")
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        return _ok(mid, {"protocolVersion": PROTOCOL_VERSION,
                         "capabilities": {"tools": {"listChanged": False}},
                         "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}})
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None                     # 通知：不回包
    if method == "tools/list":
        return _ok(mid, {"tools": tool_specs()})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if tool is None:
            # ★ 白名单外一律拒绝（并记账）—— 这一层是"必须经过"的关口，不是摆设
            _audit(f"拒绝\t{name}\t（不在白名单里）", client)
            return _err(mid, -32602, f"没有这个工具：{name}")
        try:
            res = _as_tool_result(tool["handler"](root, args))
            _audit(f"允许\t{name}\t{json.dumps(args, ensure_ascii=False)[:200]}", client)
            result = {"content": [{"type": "text", "text": res.text}],
                      "isError": bool(res.is_error)}
            if res.meta or res.data is not None:
                # ★ 只留 meta，data 不再下发：QwenPaw 2.2.1 会把 structuredContent
                #   整段拼进模型可见的工具输出，数据体（如 data.cycles 最多 48 KB）
                #   会直接撑大上下文。ToolResult.data 仍保留给进程内调用/单测。
                result["structuredContent"] = {"meta": _meta_for(name, res.meta)}
            return _ok(mid, result)
        except Exception as exc:                       # noqa: BLE001
            _audit(f"异常\t{name}\t{type(exc).__name__}: {str(exc)[:160]}", client)
            meta = _meta_for(name, {"ok": False,
                                    "error": {"code": "INTERNAL", "message": str(exc)}})
            return _ok(mid, {"content": [{"type": "text",
                                          "text": f"工具执行失败：{type(exc).__name__}: {exc}"}],
                             "isError": True,
                             "structuredContent": {"meta": meta}})
    return _err(mid, -32601, f"不支持的方法：{method}")
