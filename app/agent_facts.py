#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工事实库（facts）—— 项目约定、口径例外、人工标注/偏好/结论。

★ 为什么要有：模型自己"总结"出来的口径，与实验室**人工拍板**的约定不是一回事。
  事实库只收人工录入（`source="human"`），append-only；**模型没有任何写入口**
  （不提供写工具、MCP 层也不接受 model 写）。
★ 落点：`runtime/facts/facts.jsonl`（= `paths.LOGS_DIR.parent / "facts"`）。
  一行一条：
    {"type":"fact","fact_id":...,"kind":...,"scope":...,"text":..., ...}
    {"type":"retire","fact_id":...,"ts":...}
  退役不删原行，只追加一条 retire —— 审计上能看出"什么时候不再用"。
★ 这个模块只用标准库、**不 import console**：它也被 `mcp_actions` 的工具层调用，
  不能把 Web 控制台那一大坨拖进 MCP 进程。
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import datetime
from pathlib import Path

import paths

# 四种 kind 是 v3 定义的唯一分类（别再加第二套 sample/protocol/channel/caveat）。
KINDS = ("annotation", "convention", "preference", "conclusion")
SCOPE_PREFIXES = ("channel:", "dataset:", "instrument:")
TEXT_MAX = 2000
LIMIT_DEFAULT = 10
LIMIT_MAX = 50
FILENAME = "facts.jsonl"


# ---------------------------------------------------------------------------
# 路径与基础校验
# ---------------------------------------------------------------------------
def facts_dir() -> Path:
    """事实库目录：与 `runtime/logs` 同级（`runtime/facts`）。"""
    return paths.LOGS_DIR.parent / "facts"


def facts_path() -> Path:
    return facts_dir() / FILENAME


def _now() -> str:
    """本地时间 + 时区（排障时不用猜是 UTC 还是盒子时区）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _new_fact_id() -> str:
    """`f_<yyyymmddHHMMSS>_<hex6>`（时间便于人读，随机后缀防同秒撞号）。"""
    return f"f_{datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(3)}"


def _valid_kind(kind) -> bool:
    return isinstance(kind, str) and kind in KINDS


def _valid_scope(scope) -> bool:
    """`global` / `channel:<短名>` / `dataset:<dataset_id>` / `instrument:<id>`。

    前缀后的值必须非空、无空白（dataset_id 里的冒号是允许的）。
    """
    if not isinstance(scope, str):
        return False
    s = scope.strip()
    if s == "global":
        return True
    if not any(s.startswith(prefix) for prefix in SCOPE_PREFIXES):
        return False
    rest = s.split(":", 1)[1]
    return bool(rest) and rest == rest.strip() and not any(ch.isspace() for ch in rest)


def _clean_text(text) -> str:
    if not isinstance(text, str):
        raise ValueError("text 必须是字符串")
    body = text.strip()
    if not body:
        raise ValueError("text 不能为空")
    if len(body) > TEXT_MAX:
        raise ValueError(f"text 太长（{len(body)} > {TEXT_MAX} 字）")
    return body


# ---------------------------------------------------------------------------
# 读写
# ---------------------------------------------------------------------------
def _append(record: dict) -> None:
    p = facts_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _iter_records():
    """逐行读；文件不存在/坏行都跳过（事实库坏一行不该让查询整个失败）。"""
    try:
        fh = facts_path().open("r", encoding="utf-8")
    except OSError:
        return
    with fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(rec, dict):
                yield rec


def add(kind: str, scope: str, text: str, confirmed_by: str = "") -> str:
    """追加一条人工事实，返回 `fact_id`；参数不合法抛 `ValueError`。"""
    if not _valid_kind(kind):
        raise ValueError("kind 必须是 " + " / ".join(KINDS))
    if not _valid_scope(scope):
        raise ValueError(
            "scope 必须是 global / channel:<短名> / dataset:<dataset_id> / instrument:<id>")
    if not isinstance(confirmed_by, str):
        raise ValueError("confirmed_by 必须是字符串")
    body = _clean_text(text)
    fact_id = _new_fact_id()
    _append({
        "type": "fact",
        "fact_id": fact_id,
        "kind": kind,
        "scope": scope.strip(),
        "text": body,
        "source": "human",
        "confirmed_by": confirmed_by.strip(),
        "created_at": _now(),
    })
    return fact_id


def load_active() -> list[dict]:
    """按 `fact_id` 应用 retire，只回 active 的事实（坏行跳过，保持录入顺序）。

    ★ 注意本模块定义了同名函数 `list`（计划要求的 API），函数体里不要再用内建
      `list(...)` —— 运行时全局名会解析到本函数。这里用字典/推导式避开。
    """
    active: dict[str, dict] = {}
    for rec in _iter_records():
        rtype = rec.get("type")
        if rtype == "retire":
            fact_id = rec.get("fact_id")
            if isinstance(fact_id, str):
                active.pop(fact_id, None)
            continue
        if rtype != "fact":
            continue
        fact_id = rec.get("fact_id")
        if not isinstance(fact_id, str) or not fact_id:
            continue
        if not _valid_kind(rec.get("kind")) or not _valid_scope(rec.get("scope")):
            continue
        if not isinstance(rec.get("text"), str) or not rec.get("text"):
            continue
        active[fact_id] = rec
    return [fact for fact in active.values()]


def list(kind=None, scope=None, query=None, limit: int = LIMIT_DEFAULT):
    """查 active 事实，返回 `(facts, total)`。

    · `kind` 给了就精确匹配；`scope` 给了则命中 `global` + 该 scope；
    · `query` 是文本子串（大小写不敏感，中文原样）；
    · `total` 是截断前的命中数；列表按**最新录入在前**返回。
    """
    if kind is not None and not _valid_kind(kind):
        raise ValueError("kind 必须是 " + " / ".join(KINDS))
    if scope is not None and not _valid_scope(scope):
        raise ValueError(
            "scope 必须是 global / channel:<短名> / dataset:<dataset_id> / instrument:<id>")
    if query is not None and not isinstance(query, str):
        raise ValueError("query 必须是字符串")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError(f"limit 必须是 1~{LIMIT_MAX} 的整数")
    if limit < 1 or limit > LIMIT_MAX:
        raise ValueError(f"limit 要在 1~{LIMIT_MAX} 之间（收到 {limit}）")

    target_scope = scope.strip() if isinstance(scope, str) else None
    needle = (query or "").strip().casefold()
    matched: list[dict] = []
    for fact in reversed(load_active()):
        if kind is not None and fact.get("kind") != kind:
            continue
        if target_scope is not None and fact.get("scope") not in ("global", target_scope):
            continue
        if needle and needle not in str(fact.get("text") or "").casefold():
            continue
        matched.append(fact)
    return matched[:limit], len(matched)


def retire(fact_id: str) -> bool:
    """追加一条 retire；该 id 不在 active 里（不存在/已退役）返回 False。"""
    if not isinstance(fact_id, str) or not fact_id.strip():
        return False
    fid = fact_id.strip()
    if fid not in {fact.get("fact_id") for fact in load_active()}:
        return False
    _append({"type": "retire", "fact_id": fid, "ts": _now()})
    return True


def active_count() -> int:
    return len(load_active())


def describe(fact: dict) -> str:
    """一条事实的人读写法（CLI 与 MCP 工具共用，避免两处文案漂移）。"""
    line = f"[{fact.get('kind')}] {fact.get('scope')}：{fact.get('text')}"
    if fact.get("confirmed_by"):
        line += f"（确认：{fact['confirmed_by']}）"
    return line


# ---------------------------------------------------------------------------
# CLI（只有人能写：add / retire；list / check 只读）
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="人工事实库：项目约定 / 口径例外 / 偏好 / 人工结论（append-only）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="追加一条事实（返回 fact_id）")
    p_add.add_argument("--kind", required=True, choices=KINDS)
    p_add.add_argument("--scope", required=True,
                       help="global / channel:<短名> / dataset:<dataset_id> / instrument:<id>")
    p_add.add_argument("--text", required=True, help="事实正文（1~2000 字）")
    p_add.add_argument("--confirmed-by", default="", help="确认人（可空）")

    p_list = sub.add_parser("list", help="列出 active 事实")
    p_list.add_argument("--kind", choices=KINDS)
    p_list.add_argument("--scope")
    p_list.add_argument("--query")
    p_list.add_argument("--limit", type=int, default=LIMIT_DEFAULT)

    p_ret = sub.add_parser("retire", help="退役一条事实（追加 retire，不删原行）")
    p_ret.add_argument("fact_id")

    sub.add_parser("check", help="打印文件路径与 active 数")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "add":
            print(add(args.kind, args.scope, args.text, args.confirmed_by))
            return 0
        if args.cmd == "list":
            facts, total = list(kind=args.kind, scope=args.scope,
                                query=args.query, limit=args.limit)
            print(f"共 {total} 条 active 事实（显示 {len(facts)} 条）：")
            for fact in facts:
                print(f"{fact.get('fact_id')} {describe(fact)}")
            if not facts:
                print("没有匹配的事实。")
            return 0
        if args.cmd == "retire":
            if retire(args.fact_id):
                print(f"已退役：{args.fact_id}")
                return 0
            print(f"没有这条 active 事实：{args.fact_id}", file=sys.stderr)
            return 1
        if args.cmd == "check":
            print(f"facts 文件：{facts_path()}")
            print(f"active：{active_count()}")
            return 0
    except (ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
