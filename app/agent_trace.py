#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 工具轨迹（trace）—— **脱敏**的领域留痕。

★ 为什么单独一层：旁路（每会话的 `*.tools.jsonl`，批 2）是给用户回看的；这里记的是
  **跨会话的领域事实**（哪个数据集、什么版本/指纹、参数指纹、是否成功），用来回答
  "这个数是从哪一批数据算出来的"。两边的字段与脱敏口径不同，混在一起迟早会漏存原文。
★ 只记指纹，不记原文：`args_digest = sha256(canonical JSON)[:16]`；完整 args/output
  **一律不落盘**。`dataset_*` 取不到就写 `null`，不编。
★ best-effort：目录/文件写不进去只 stderr 喊一次，**绝不**打断这一轮回答。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import paths

# 输出文本里我们自己的数据集标识（mcp_actions 的正文格式）：`dataset_id=<短名>`。
# 短名到空白/全角竖线/常见中英文标点/右括号为止 —— 否则 `（dataset_id=test_ds）`
# 会把右括号吞进 ID。取到值后再 rstrip 一次，兜住正则字符类可能漏掉的尾巴。
_DATASET_ID_RE = re.compile(r'''dataset_id=([^\s｜，。；、）)】」』"']+)''')
_DATASET_ID_TRAILING = "，。；、）)】」』\"'"
_WARNED = False

# 旁路里允许留下的**参数白名单**：只放查询/定位用的领域键；整段参数（含自由文本、
# 现场路径）一律不落盘。键名与各工具 schema 对齐（batch 2/6）。
TOOL_ARG_KEYS = (
    "channel", "testid", "dataset_id", "instrument",
    "from_cycle", "to_cycle", "limit", "since", "until",
    "kind", "scope", "query",
    "ch_a", "ch_b", "ch_c", "ch_d", "ds_a", "ds_b", "ds_c", "ds_d",
)
EXCERPT_LIMIT = 500


def digest_args(args) -> str:
    """参数的**稳定指纹**：canonical JSON（键排序、紧凑分隔、保留中文）的 sha256 前 16 位。

    ★ 键顺序不同但语义相同的参数必须同指纹（sort_keys）；中文不转义（ensure_ascii=False），
      与仓库其它 JSON 落盘口径一致。
    """
    payload = json.dumps(args, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _default_log_dir() -> Path:
    return paths.LOGS_DIR / "agent"


def _now() -> str:
    """本地时间 + 时区（排障时不用猜是 UTC 还是盒子时区）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _output_text(output) -> str:
    """把工具返回统一成文本（str 原样；dict/list 用 JSON；其它用 str）。"""
    if isinstance(output, str):
        return output
    if isinstance(output, (dict, list)):
        try:
            return json.dumps(output, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
    if output is None:
        return ""
    return str(output)


def dataset_ids_from_output(output) -> list[str]:
    """从返回文本里提取 `dataset_id=…`（去重保序；取不到回空列表）。

    ★ 这是**回退**路径：真机（2026-12-09）QwenPaw 2.2.1 会把 `structuredContent`
      整段拼在工具正文后面，正常情况下应优先用尾部 JSON 的 `meta`
      （见 `meta_from_output`）—— `lab_cell_summary` 的正文里没有 `dataset_id=`。
    """
    seen: list[str] = []
    for match in _DATASET_ID_RE.findall(_output_text(output)):
        match = match.rstrip(_DATASET_ID_TRAILING)
        if match and match not in seen:
            seen.append(match)
    return seen


def _tail_meta(text: str) -> dict | None:
    """解析 output 末尾被拼进来的 `structuredContent` JSON，取出 `meta`。

    ★ 2026-12-09 真机：QwenPaw 2.2.1 会把 structuredContent 整段拼进模型可见的
      工具输出（`正文 + {"meta": {...}}`），trace 只能从这段尾巴里取领域元信息。
    ★ 从最后一个 `{` 往前试：JSON 是嵌套对象时，最后一个 `{` 不一定是起点；
      限制回溯次数，避免正文里大量 `{` 时退化成无界解析。解析不出/没有 meta → None。
    """
    pos = len(text)
    for _ in range(20):
        idx = text.rfind("{", 0, pos)
        if idx < 0:
            return None
        try:
            tail = json.loads(text[idx:])
        except (TypeError, ValueError):
            pos = idx
            continue
        if isinstance(tail, dict) and isinstance(tail.get("meta"), dict):
            return tail["meta"]
        pos = idx
    return None


def meta_from_output(output) -> dict:
    """从工具返回文本提取 trace 的领域元信息（**尾部 JSON 优先，正则回退**）。

    返回 `{dataset_ids, dataset_version, data_fingerprint}`：
      · 末尾能解析出 `{"meta": ...}` → 用 meta 里的三个字段（`lab_cell_summary`
        正文没有 `dataset_id=`，以前只能拿到空列表）；
      · 解析失败 → 回退现有 `dataset_id=...` 正则，版本/指纹写 None（不编）。
    """
    meta = _tail_meta(_output_text(output))
    if meta is not None:
        raw_ids = meta.get("dataset_ids")
        ids: list[str] = []
        for value in (raw_ids if isinstance(raw_ids, list) else []):
            item = str(value)
            if item and item not in ids:
                ids.append(item)
        return {"dataset_ids": ids,
                "dataset_version": meta.get("dataset_version") or None,
                "data_fingerprint": meta.get("data_fingerprint") or None}
    return {"dataset_ids": dataset_ids_from_output(output),
            "dataset_version": None,
            "data_fingerprint": None}


def _args_for_digest(info: dict):
    """指纹用的参数：优先解析后的 `args`；解析失败退回原始字符串（别都撞 null）。"""
    args = info.get("args")
    if args is None and info.get("args_raw"):
        args = info.get("args_raw")
    return args


def filter_tool_args(args) -> dict:
    """只保留旁路白名单键（`TOOL_ARG_KEYS`）；不是 dict / 没有白名单键 → 空对象。"""
    if not isinstance(args, dict):
        return {}
    return {key: args[key] for key in TOOL_ARG_KEYS if key in args}


def build_tool_record(info: dict, session_id: str = "", turn_id: str = "",
                      ts: str | None = None) -> dict:
    """拼出**侧写（旁路）**的一行脱敏工具记录 —— 给用户回看的 `*.tools.jsonl`。

    与 `write_tool`（跨会话 trace）共用 `_now/digest_args/dataset_ids_from_output`，
    但这里的重点是**可读**：参数只留白名单键，返回只留前 500 字摘要。
    `args_digest` 仍按完整参数算（与 trace 同口径，便于两边对上是同一次调用）。
    """
    info = info if isinstance(info, dict) else {}
    output_text = _output_text(info.get("output"))
    extracted = meta_from_output(info.get("output"))
    return {
        "type": "tool",
        "ts": ts or _now(),
        "session_id": str(session_id or ""),
        "turn_id": str(turn_id or ""),
        "tool": str(info.get("tool") or ""),
        "args": filter_tool_args(info.get("args")),
        "args_digest": digest_args(_args_for_digest(info)),
        "ok": bool(info.get("ok")),
        "output_chars": len(output_text),
        "output_excerpt": output_text[:EXCERPT_LIMIT],
        "dataset_ids": extracted["dataset_ids"],
        "dataset_version": info.get("dataset_version") or extracted["dataset_version"],
        "data_fingerprint": info.get("data_fingerprint") or extracted["data_fingerprint"],
    }


def _append(log_dir, payload: dict) -> None:
    """按天追加一行 JSONL；任何异常吞掉（目录/写失败只喊一次）。"""
    global _WARNED
    try:
        target = Path(log_dir) if log_dir is not None else _default_log_dir()
        target.mkdir(parents=True, exist_ok=True)
        path = target / (datetime.now().strftime("%Y-%m-%d") + ".jsonl")
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception as exc:                       # noqa: BLE001 —— best-effort，绝不外抛
        if not _WARNED:
            _WARNED = True
            try:
                print(f"[WARN] agent trace 写入失败（这一轮照常）："
                      f"{type(exc).__name__}: {exc}", file=sys.stderr)
            except Exception:                      # noqa: BLE001 —— 连 stderr 都写不了就算了
                pass


def write_tool(log_dir=None, session_id: str = "", turn_id: str = "",
               info: dict | None = None) -> None:
    """记**一次工具调用**（一行 `kind="tool"`）；`log_dir=None` 用 `runtime/logs/agent`。

    `info` 就是 `agent_client` 事件的 payload：`{tool,args,args_raw,output,ok}`；
    若将来带上 `dataset_version/data_fingerprint` 就直接采用，否则写 `null`。
    ★ 完整 args/output 不落盘：参数只留 16 位指纹，返回只从文本里提 dataset_id。
    """
    info = info if isinstance(info, dict) else {}
    # 参数解析失败（args=None）时退回原始字符串做指纹：否则所有坏参数都撞同一个 null。
    args = _args_for_digest(info)
    # ★ 真机（2026-12-09）：QwenPaw 2.2.1 会把 structuredContent 拼在 output 尾部，
    #   优先从那段 JSON 的 meta 取 dataset_ids/版本/指纹，解析失败才回退正文正则。
    extracted = meta_from_output(info.get("output"))
    payload = {
        "ts": _now(),
        "session_id": str(session_id or ""),
        "turn_id": str(turn_id or ""),
        "kind": "tool",
        "tool": str(info.get("tool") or ""),
        "args_digest": digest_args(args),
        "ok": bool(info.get("ok")),
        "dataset_ids": extracted["dataset_ids"],
        "dataset_version": info.get("dataset_version") or extracted["dataset_version"],
        "data_fingerprint": info.get("data_fingerprint") or extracted["data_fingerprint"],
    }
    _append(log_dir, payload)


def write_turn(log_dir=None, session_id: str = "", turn_id: str = "",
               tools_used: int = 0, guard_result=None, kind: str = "answer") -> None:
    """记**一轮回答**（默认一行 `kind="answer"`）；Guard 在批 3 接，这里先留参数。

    `guard_result` 原样落盘（只观察的结论）；`tools_used` 是本轮 `tool_call` 事件数。
    `kind` 允许调用方显式写 `answer`（保留默认，将来若要区分"中断/失败"可扩展）。
    """
    payload = {
        "ts": _now(),
        "session_id": str(session_id or ""),
        "turn_id": str(turn_id or ""),
        "kind": str(kind or "answer"),
        "tools_used": int(tools_used or 0),
        "guard_result": guard_result,
    }
    _append(log_dir, payload)
