from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

import data_contract
import paths

PROTOCOL_VERSION = "2025-06-18"      # MCP 协议版本（initialize 时回给客户端）
SERVER_NAME = "hhu-batterylab-actions"
SERVER_VERSION = "0.1"

AUDIT_LOG = paths.LOGS_DIR / "mcp_actions.log"


@dataclass
class ToolResult:
    """工具的返回值：人读正文 + 机器可读 meta/data。

    ★ **正文仍然是给人读的那段话**（与改造前逐字一致）；meta 只进
      MCP 的 `structuredContent`，**绝不拼进正文**（模型会连 JSON 尾巴一起转述）。
    ★ `data` 仍保留给进程内调用/单测使用，但 **不再下发到 `structuredContent`**：
      QwenPaw 2.2.1 会把整段 `structuredContent` 拼进模型可见的工具输出
      （2026-12-09 真机），逐圈 `data.cycles` 最多 48 KB，等于每次调用都吃掉上下文。
    """
    text: str
    meta: dict = field(default_factory=dict)
    data: dict | None = None
    # ★ 参数非法等「调用方给错了」的情况置 true（MCP 的 isError）；
    #   正常的业务解释（例如 214 没有历史数据集）**不置**。
    is_error: bool = False

# ---------------------------------------------------------------------------
# 审计
# ---------------------------------------------------------------------------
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


def _as_tool_result(value) -> ToolResult:
    """把 handler 的返回值归一化；旧的纯字符串实现也照收（正文不变）。"""
    if isinstance(value, ToolResult):
        return value
    return ToolResult(str(value))


def _meta_for(name: str, extra: dict | None = None) -> dict:
    """拼统一的 meta 信封：契约字段由服务端补，handler 只给自己知道的。"""
    meta = {
        "contract_version": data_contract.CONTRACT_VERSION,
        "tool": name,
        "ok": True,
        "dataset_ids": [],
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "warnings": [],
    }
    for key, value in (extra or {}).items():
        meta[key] = value
    meta["dataset_ids"] = list(meta.get("dataset_ids") or [])
    meta["warnings"] = list(meta.get("warnings") or [])
    return meta
