from __future__ import annotations

from pathlib import Path

from mcp_core import ToolResult

# ---------------------------------------------------------------------------
# 人工事实查询（lab_facts_lookup，2026-12-09 Agent v3 批 4）
# ---------------------------------------------------------------------------
_FACTS_LIMIT_DEFAULT = 10
_FACTS_LIMIT_MAX = 50
_FACTS_ARGS = {"kind", "scope", "query", "limit"}


def _facts_error(message: str) -> ToolResult:
    """参数非法 → 正文说明 + isError（不泄露路径）。"""
    return ToolResult(
        f"参数不合法：{message}。",
        meta={"ok": False, "status": "invalid_argument", "fact_ids": [],
              "total": 0, "shown": 0, "truncated": False,
              "error": {"code": "INVALID_ARGUMENT", "message": message}},
        data={"facts": []}, is_error=True)


def tool_facts_lookup(root: Path, args: dict | None = None) -> ToolResult:
    """查**人工录入**的事实（只读，`lab_facts_lookup`）。

    ★ 事实库是 append-only 的 `runtime/facts/facts.jsonl`（与 logs 同级）；
      这里只读，**没有任何写入口** —— 模型写不了事实。
    ★ 正文自足：每条一行 `[kind] scope：text（确认：xxx）`；**不出现文件路径**；
      空结果明确说「没有匹配的事实」。完整记录放 structuredContent。
    ★ `meta.fact_ids/total/shown/truncated`；limit 默认 10、最大 50。
    """
    import agent_facts
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _facts_error("arguments 必须是对象")
    extra = sorted(set(args) - _FACTS_ARGS)
    if extra:
        return _facts_error("不认识的参数：" + "、".join(extra))

    limit = args.get("limit", _FACTS_LIMIT_DEFAULT)
    if limit is None:
        limit = _FACTS_LIMIT_DEFAULT
    if isinstance(limit, bool) or not isinstance(limit, int):
        try:
            limit = int(str(limit).strip())
        except (TypeError, ValueError):
            return _facts_error(
                f"limit 必须是 1~{_FACTS_LIMIT_MAX} 的整数（收到 {args.get('limit')!r}）")
    if limit < 1 or limit > _FACTS_LIMIT_MAX:
        return _facts_error(
            f"limit 要在 1~{_FACTS_LIMIT_MAX} 之间（收到 {limit}）")

    try:
        facts, total = agent_facts.list(kind=args.get("kind"),
                                        scope=args.get("scope"),
                                        query=args.get("query"), limit=limit)
    except ValueError as exc:
        return _facts_error(str(exc))

    if not facts:
        return ToolResult(
            "没有匹配的事实（平台上还没有这条信息的人工记录）。",
            meta={"ok": True, "status": "ok", "fact_ids": [], "total": 0,
                  "shown": 0, "truncated": False},
            data={"facts": []})

    lines = [f"命中 {total} 条事实（显示 {len(facts)}/{total}）："]
    lines += [agent_facts.describe(fact) for fact in facts]
    truncated = total > len(facts)
    if truncated:
        lines.append(f"（共 {total} 条命中，只显示前 {len(facts)} 条；"
                     f"请缩小查询条件，不分页。）")
    meta = {"ok": True, "status": "ok",
            "fact_ids": [f.get("fact_id") for f in facts if f.get("fact_id")],
            "total": total, "shown": len(facts), "truncated": truncated}
    if truncated:
        meta["hint"] = (f"共 {total} 条命中，只显示前 {len(facts)} 条；"
                        f"请缩小查询条件（不分页）。")
    return ToolResult("\n".join(lines), meta=meta, data={"facts": facts})
