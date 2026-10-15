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
import json
import time
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"      # MCP 协议版本（initialize 时回给客户端）
SERVER_NAME = "hhu-batterylab-actions"
SERVER_VERSION = "0.1"

AUDIT_LOG = Path("logs/mcp_actions.log")   # 相对运行目录（盒子上是 ~/batterylab/）


# ---------------------------------------------------------------------------
# 工具实现（**只读**）
# ---------------------------------------------------------------------------
def _short_channel(full: str) -> str:
    parts = str(full or "").split("-")
    return "-".join(parts[2:]) if len(parts) == 4 else str(full or "")


def tool_list_datasets(root: Path) -> str:
    """列出已采集的数据集（通道 / 测试编号 / 圈数 / 容量保持率）。

    ★ 首圈像化成循环的那些**要当场标出来**（2026-10-16 评测集抓到的真事故）：
      不标的话 agent 会把"17.01%"当事实讲，进而下结论"这批电池衰减很快、表现不行"
      —— 而那个数只是"第 1 圈是化成、分母偏大"造成的假象（曲线其实是平的）。
      网页与 `make_share` 早就标了，工具这里必须同样标（同一份判据：`console.retention_caveat`）。
    """
    import console                        # 只读地用控制台那套取数口径（唯一出处）
    recs = console.load_manifest(root)
    if not recs:
        return "还没有采集到任何数据集。"
    lines = [f"共 {len(recs)} 份数据集（通道 ｜ 测试编号 ｜ 圈数 ｜ 容量保持率）："]
    n_caveat = 0
    for r in recs:
        soh = console.resolve_soh(root, r)
        keep = soh.get("capacity_retention_pct")
        mark = ""
        if console.retention_caveat(soh):
            mark = "  ⚠首圈疑为化成循环，这个保持率偏低"
            n_caveat += 1
        lines.append("- {} ｜ {} ｜ {} ｜ {}{}".format(
            _short_channel(str(r.get("channel") or "")), r.get("testid"),
            soh.get("cycle_count", "—"),
            ("%s%%" % keep) if keep is not None else "—", mark))
    if n_caveat:
        lines.append(f"（带 ⚠ 的 {n_caveat} 份：第 1 圈可能是化成/预充循环，"
                     f"以它为基准算的保持率会明显偏低，**不能据此判断电池衰减**；"
                     f"要看趋势请用不带 ⚠ 的那些，或让我给某颗电芯的详细摘要。）")
    return "\n".join(lines)


def _tid_int(v) -> int:
    """testid 转 int（脏数据→0；只用来排序，不许因此抛异常）。"""
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def _testid_of(d: Path | None) -> str:
    return d.name.split("=")[-1] if d is not None else "—"


def _digest(channel: str, testid, soh: dict) -> str:
    """把一份 SOH 说成一句话 —— **永远带测试编号**（数字要能对上是哪一份数据集）。

    ★ 首圈像化成循环时**把那个坑顶出来**（`console.retention_caveat` 与网页上那条警告
      是同一份判据）：这时"末圈 ÷ 首圈"会明显偏低（实测 17% 而曲线其实是平的），
      不给提示的话 agent 会**自信地**把这个数报出去 —— 这种错从数字上看不出来。
    """
    def g(k, unit="", nd=1):
        v = soh.get(k)
        return "—" if v is None else (f"{float(v):.{nd}f}{unit}")
    import console
    out = (f"通道 {channel}（测试编号 {testid}）：共 {soh.get('cycle_count', '—')} 圈；"
           f"首圈放电容量 {g('first_discharge_cap_mah')} mAh，末圈 {g('last_discharge_cap_mah')} mAh；"
           f"容量保持率 {g('capacity_retention_pct', '%', 2)}（基线第 1 圈）；"
           f"首次库伦效率 {g('coulomb_efficiency_first_pct', '%', 2)}；"
           f"内阻 DCIR 首→末 {g('dcir_first_mohm', '', 0)} → {g('dcir_last_mohm', '', 0)} mΩ。")
    ratio = console.retention_caveat(soh)
    if ratio:
        out += (f"⚠ 注意：第 1 圈可能是化成（预充）循环（其容量约为后续圈的 {ratio:.1f} 倍），"
                f"以它为基准的这个保持率会**明显偏低**，别直接当成电池衰减。")
    return out


def tool_cell_summary(root: Path, channel: str) -> str:
    """某颗电芯的摘要（按短名，如 "10-1"）：圈数 / 首末圈容量 / 保持率 / 首效 / 内阻。

    ★ 规则（2026-10-16 修）：先取该通道**当前**数据集（与页面、报告同一口径）；
      若它还没采到可用数据（新一轮测试刚起就是这样），**退到该通道最近一份有数的**，
      并在句尾说明 —— 原来直接回"没有可用数据"，而"列数据集"里明明列着这颗电芯的 88%，
      真机上被 agent 如实转述成"这两颗电芯我查不到数据"，等于答错。
    ★ 真机现场：10-3 / 10-4 的最新 testid 是刚起的新测试，`latest_dataset` 会取到它、
      `soh_preview` 说不可用 ⇒ 一律回"没有数据"。**"最新"不等于"有数据"。**
    """
    import console
    ch = str(channel).strip()
    recs = [r for r in console.load_manifest(root)
            if _short_channel(str(r.get("channel") or "")) == ch]
    cur = console.latest_dataset(root, ch)
    if cur is not None:
        soh = console.channel_soh(root, ch)
        if soh:
            return _digest(ch, _testid_of(cur), soh)
    if not recs:
        return f"没有通道 {ch} 的数据（可用的通道名形如 10-1、10-2）。"
    for r in sorted(recs, key=lambda x: _tid_int(x.get("testid")), reverse=True):
        soh = console.resolve_soh(root, r)
        if soh.get("cycle_count"):
            note = "（该通道最新的一份测试还没采到充放电数据，上面是它上一份）" if cur else ""
            return _digest(ch, r.get("testid"), soh) + note
    return f"通道 {ch} 有数据集，但都还没有可用的充放电数据。"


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
             "effect": "allow" if t["annotations"].get("readOnlyHint") else "ask"}
            for t in TOOLS]


def _audit(line: str, client: str = "") -> None:
    """每次调用写一行：时间 · 允许/拒绝/异常 · 工具名 · 参数（截断）· 客户端。

    ⚠ **记不到"谁"**：MCP 请求里没有用户身份（QwenPaw 转发时也不带会话 id），
      所以只能记到"哪个客户端在调"（User-Agent）。要记到"哪次对话/哪个用户"，
      得让它转发身份（它目前没做）—— 这是**已知限制**，别写成"审计到人"。
      写不了也不影响工具本身。
    """
    try:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{line}\t{client or '-'}\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# JSON-RPC / MCP 协议层
# ---------------------------------------------------------------------------
def _ok(mid, result) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _err(mid, code, message) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(msg: dict, root: Path, client: str = "") -> dict | None:
    """处理一条 JSON-RPC 消息；**通知**（没有 id）返回 None（按协议不回包）。

    只实现 MCP 里真正用得上的四个方法：
      initialize / notifications/initialized / tools/list / tools/call
    `client` 只用于审计（User-Agent 之类的"哪个客户端在调"），**不参与任何判断**。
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
            text = tool["handler"](root, args)
            _audit(f"允许\t{name}\t{json.dumps(args, ensure_ascii=False)[:200]}", client)
            return _ok(mid, {"content": [{"type": "text", "text": text}], "isError": False})
        except Exception as exc:                       # noqa: BLE001
            _audit(f"异常\t{name}\t{type(exc).__name__}: {str(exc)[:160]}", client)
            return _ok(mid, {"content": [{"type": "text",
                                          "text": f"工具执行失败：{type(exc).__name__}: {exc}"}],
                             "isError": True})
    return _err(mid, -32601, f"不支持的方法：{method}")
