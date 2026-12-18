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
import csv
import hashlib
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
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
# 工具实现（**只读**）
# ---------------------------------------------------------------------------
def _short_channel(full: str) -> str:
    parts = str(full or "").split("-")
    return "-".join(parts[2:]) if len(parts) == 4 else str(full or "")


def _dataset_meta_for_record(rec: dict) -> dict:
    """一份 manifest 记录 → `dataset_ids`（单份）与 `dataset_version`（能算才给）。"""
    if not isinstance(rec, dict):
        return {}
    meta: dict = {}
    dataset_id = data_contract.dataset_id_for_record(rec)
    meta["dataset_ids"] = [dataset_id] if dataset_id else []
    version = data_contract.dataset_version(rec)
    if version:
        meta["dataset_version"] = version
    # 内容版本（指纹优先）—— 与 dataset_version 并存，不替换：
    # 前者是"数据是哪一版"，后者是"最后一次记录时间"，两者含义不同。
    content = data_contract.content_version(rec)
    if content:
        meta["content_version"] = content
    return meta


def _manifest_rec_for(recs: list[dict], short: str, testid) -> dict | None:
    """在该通道的 manifest 记录里找 testid 对应的那条（live 新测试可能还没有记录）。"""
    tid = str(testid)
    return next((r for r in recs
                 if _short_channel(str(r.get("channel") or "")) == short
                 and str(r.get("testid")) == tid), None)


def _dataset_meta_for_path(recs: list[dict], short: str, d: Path | None) -> dict:
    """当前数据集目录 → meta。

    manifest 有记录就照记录拼；刚起、只落在 live 的新测试没有 manifest 记录，
    仍用完整通道名 + instrument 拼出 id（版本未知，就不给 `dataset_version`）。
    """
    if d is None:
        return {}
    tid = _testid_of(d)
    rec = _manifest_rec_for(recs, short, tid)
    if rec is not None:
        return _dataset_meta_for_record(rec)
    full = next((str(r.get("channel") or "") for r in recs
                 if _short_channel(str(r.get("channel") or "")) == short), "")
    if not full:
        return {}
    dataset_id = data_contract.make_dataset_id(
        data_contract.instrument_for_channel(full), full, tid)
    return {"dataset_ids": [dataset_id]} if data_contract.is_valid_dataset_id(dataset_id) else {}


def _retention_text(card: dict, baseline_cycle: int) -> str:
    """容量保持率的人读写法：没到基准圈就明确说「未到基准圈」（缺数 ≠ 衰减）。"""
    keep = card.get("retention_pct")
    if keep is None:
        return "未到基准圈"
    try:
        shown = f"{float(keep):g}"
    except (TypeError, ValueError):
        shown = str(keep)
    return f"{shown}%（基准第{baseline_cycle}圈）"


def _query_line(card: dict, baseline_cycle: int) -> str:
    """筛选结果的一行（**不出现任何路径**）。"""
    cycle = card.get("cycle_count")
    cycle_text = "—" if cycle is None else str(cycle)
    state = "已采完" if card.get("finished") else "采集中"
    return ("- dataset_id={} ｜ {} ｜ 测试 {} ｜ {} ｜ {} 圈 ｜ {} ｜ {}".format(
        card.get("dataset_id") or "—",
        _short_channel(str(card.get("channel") or "")),
        card.get("testid") or "—",
        _human_query_time(card.get("collected_at")),
        cycle_text,
        _retention_text(card, baseline_cycle),
        state,
    ))


def _human_query_time(value) -> str:
    import dataset_info as console
    return console.human_ts(value)


_QUERY_TEXT_MAX_BYTES = 12 * 1024
_QUERY_LIMIT_DEFAULT = 20
_QUERY_LIMIT_MAX = 100
_QUERY_ARGS = {"instrument", "channel", "testid", "since", "until", "limit"}


def _query_error_result(res: dict) -> ToolResult:
    """dataset_info.query_datasets 的错误标记 → ToolResult（含 meta/正文/is_error）。"""
    status = str(res.get("status") or "invalid_argument")
    filters = dict(res.get("filters") or {})
    message = str(res.get("error") or res.get("message") or "查询失败")
    filters.pop("limit", None)
    echoed = "、".join(f"{k}={v}" for k, v in filters.items()) or "无"

    if status == "instrument_not_collected":
        instrument_id = str(res.get("instrument_id") or "")
        text = (f"instrument={instrument_id}：该设备只做实时状态，"
                f"平台没有它的历史数据集（不是「0 条数据」）。")
        meta = {"ok": True, "status": status, "instrument_id": instrument_id,
                "not_collected": True, "dataset_ids": [], "total": 0,
                "shown": 0, "truncated": False, "filters": res.get("filters") or {}}
        return ToolResult(text, meta=meta, data={"cards": []})

    texts = {
        "invalid_argument": f"参数不合法：{message}（当前筛选：{echoed}）。",
        "unknown_instrument": f"查不了：{message}",
        "data_corrupt": f"数据集清单读不出来：{message}",
    }
    text = texts.get(status, f"查询失败：{message}")
    meta = {"ok": False, "status": status, "dataset_ids": [], "total": 0,
            "shown": 0, "truncated": False,
            "error": {"code": status.upper(), "message": message},
            "filters": res.get("filters") or {}}
    return ToolResult(text, meta=meta, data={"cards": []}, is_error=True)


def tool_query_datasets(root: Path, args: dict | None = None) -> ToolResult:
    """按 instrument / channel / testid / 时间筛数据集（只读，`lab_query_datasets`）。

    ★ 正文自足：命中数 + 每行 `dataset_id=… ｜ 通道 ｜ 测试号 ｜ 时间 ｜ 圈数 ｜ 保持率`；
      **不出现文件路径/盘符/`.csv`**。完整卡片放 structuredContent。
    ★ 默认 20 行、最多 100 行、正文 ≤12 KB；超出就截断并给 hint，不分页。
    """
    import dataset_info as console
    if args is None:
        args = {}
    if not isinstance(args, dict):
        res = {"status": "invalid_argument", "error": "arguments 必须是对象",
               "filters": {}}
        return _query_error_result(res)
    extra = sorted(set(args) - _QUERY_ARGS)
    if extra:
        res = {"status": "invalid_argument",
               "error": "不认识的参数：" + "、".join(extra),
               "filters": {k: v for k, v in args.items() if k in _QUERY_ARGS}}
        return _query_error_result(res)

    limit = args.get("limit", _QUERY_LIMIT_DEFAULT)
    res = console.query_datasets(
        root, instrument=args.get("instrument"), channel=args.get("channel"),
        testid=args.get("testid"), since=args.get("since"),
        until=args.get("until"), limit=limit)
    if res.get("status") != "ok":
        return _query_error_result(res)

    total = int(res.get("total") or 0)
    cards = list(res.get("records") or [])
    baseline_cycle = console.RETENTION_BASELINE_CYCLE

    if not cards:
        filters = dict(res.get("filters") or {})
        filters.pop("limit", None)
        echoed = "、".join(f"{k}={v}" for k, v in filters.items()) or "无"
        text = f"没有命中任何数据集（当前筛选：{echoed}）。"
        meta = {"status": "ok", "dataset_ids": [], "total": 0, "shown": 0,
                "truncated": False, "filters": res.get("filters") or {}}
        return ToolResult(text, meta=meta, data={"cards": []})

    shown_cards = cards
    while True:
        lines = [f"命中 {total} 份（显示 {len(shown_cards)}/{total}）："]
        lines += [_query_line(c, baseline_cycle) for c in shown_cards]
        truncated = total > len(shown_cards)
        if truncated:
            lines.append(f"（共 {total} 份命中，只显示前 {len(shown_cards)} 份；"
                         f"请缩小筛选范围，不分页。）")
        text = "\n".join(lines)
        if len(text.encode("utf-8")) <= _QUERY_TEXT_MAX_BYTES or len(shown_cards) <= 1:
            break
        shown_cards = shown_cards[:-1]       # 正文 12 KB 硬上限

    shown = len(shown_cards)
    truncated = total > shown
    ids = [c.get("dataset_id") for c in shown_cards if c.get("dataset_id")]
    meta = {"status": "ok", "dataset_ids": ids, "total": total, "shown": shown,
            "truncated": truncated, "filters": res.get("filters") or {}}
    if truncated:
        meta["hint"] = res.get("hint") or (
            f"共 {total} 份命中，只显示前 {shown} 份；请缩小筛选范围（不分页）。")
    return ToolResult(text, meta=meta, data={"cards": shown_cards})


def tool_list_datasets(root: Path) -> ToolResult:
    """列出已采集的数据集（通道 / 测试编号 / 圈数 / 容量保持率 + dataset_id）。

    ★ 口径（2026-10-16 用户拍板）：容量保持率的**基准圈是第 4 圈**（化成 0.1C×3 圈之后的
      首个 1C 循环），与报告、页面一致。没跑到第 4 圈的**不给数**（写「未到基准圈」）——
      那是**缺数**，不是衰减；**不许**拿第 1 圈凑一个偏低的数出来。
    ★ 曾经这里给"首圈疑为化成"的行标过 ⚠（因为那时基准是第 1 圈、分母偏大、数字假低；
      实测踩过：agent 拿 17.01% 下结论"这批电池衰减快"）。基准改成第 4 圈之后那个坑
      不存在了，⚠ 也一并撤掉 —— 留着只会误导（**别把已经解掉的坑继续标着**）。
    ★ 2026-12-08（Agent v3 批 3）：实现**委托**给 `tool_query_datasets`（limit 50），
      每行追加 `dataset_id=…`；原有文案逐字保留（“共 N 份数据集…基准：第 4 圈”
      “未到基准圈”那段不动）。
    """
    import dataset_info as console
    res = tool_query_datasets(root, {"limit": 50})
    if res.is_error:
        return res
    cards = (res.data or {}).get("cards") or []
    if not cards:
        return ToolResult("还没有采集到任何数据集。", meta={"dataset_ids": []})
    base_cyc = console.RETENTION_BASELINE_CYCLE
    total = int((res.meta or {}).get("total") or len(cards))
    lines = [f"共 {total} 份数据集"
             f"（通道 ｜ 测试编号 ｜ 圈数 ｜ 容量保持率，基准：第 {base_cyc} 圈）："]
    n_short = 0
    for c in cards:
        keep = c.get("retention_pct")
        if keep is None:
            n_short += 1
        lines.append("- {} ｜ {} ｜ {} ｜ {} ｜ dataset_id={}".format(
            _short_channel(str(c.get("channel") or "")), c.get("testid"),
            c.get("cycle_count") if c.get("cycle_count") is not None else "—",
            ("%s%%" % keep) if keep is not None else "未到基准圈",
            c.get("dataset_id") or "—"))
    if n_short:
        lines.append(f"（有 {n_short} 份标着「未到基准圈」：它们还没跑到第 {base_cyc} 圈，"
                     f"所以不给保持率 —— 这是**数据还不够**，不是衰减。）")
    # ★ 列表是**多份**数据集：只给全量 id，不给唯一的 dataset_version。
    dataset_ids = [c.get("dataset_id") for c in cards if c.get("dataset_id")]
    return ToolResult("\n".join(lines),
                      meta={"dataset_ids": dataset_ids,
                            "total": total,
                            "shown": len(cards),
                            "truncated": bool((res.meta or {}).get("truncated")),
                            "status": "ok"})


def _tid_int(v) -> int:
    """testid 转 int（脏数据→0；只用来排序，不许因此抛异常）。"""
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def _testid_of(d: Path | None) -> str:
    return d.name.split("=")[-1] if d is not None else "—"


def _digest(channel: str, testid, soh: dict, caveat: str = "") -> str:
    """把一份 SOH 说成一句话 —— **永远带测试编号**（数字要能对上是哪一份数据集）。

    ★ 首圈像化成循环时**把那个坑顶出来**（`console.retention_caveat` 与网页上那条警告
      是同一份判据）：这时"末圈 ÷ 首圈"会明显偏低（实测 17% 而曲线其实是平的），
      不给提示的话 agent 会**自信地**把这个数报出去 —— 这种错从数字上看不出来。
    """
    def g(k, unit="", nd=1):
        v = soh.get(k)
        return "—" if v is None else (f"{float(v):.{nd}f}{unit}")
    import dataset_info as console
    out = (f"通道 {channel}（测试编号 {testid}）：共 {soh.get('cycle_count', '—')} 圈；"
           f"首圈放电容量 {g('first_discharge_cap_mah')} mAh，末圈 {g('last_discharge_cap_mah')} mAh；"
           f"容量保持率 {g('capacity_retention_pct', '%', 2)}"
           f"（{('基线：第 %d 圈' % soh['retention_baseline_cycle']) if soh.get('retention_baseline_cycle') else '基线'}"
           + ("；数据还没跑到基准圈，暂不计算" if soh.get("capacity_retention_pct") is None else "")
           # ★ 退档说明**贴在数字旁边**，不甩在句尾：实测模型总结时会把它省掉（评测题 D6）
           #   —— 贴着数字的括号更容易被一起抄走。
           + (("；★ " + caveat) if caveat else "")
           + "）；"
           f"首次库伦效率 {g('coulomb_efficiency_first_pct', '%', 2)}；"
           f"内阻 DCIR 首→末 {g('dcir_first_mohm', '', 0)} → {g('dcir_last_mohm', '', 0)} mΩ。")
    ratio = console.retention_caveat(soh)
    if ratio:
        # ★ 2026-10-16：基准改成第 4 圈之后，化成**不再**影响保持率 —— 这句话必须跟着改。
        #   （原来写"以它为基准的这个保持率会明显偏低"，现在不成立了；留着就会误导。）
        out += (f"注：第 1 圈是化成（预充）循环（容量约为后续圈的 {ratio:.1f} 倍）——"
                f"首圈放电容量与首圈内阻要按化成解读，别当成正常循环；"
                f"容量保持率**不受影响**（基准是第 {soh.get('retention_baseline_cycle') or 4} 圈）。")
    return out


def tool_cell_summary(root: Path, channel: str) -> ToolResult:
    """某颗电芯的摘要（按短名，如 "10-1"）：圈数 / 首末圈容量 / 保持率 / 首效 / 内阻。

    ★ 规则（2026-10-16 修）：先取该通道**当前**数据集（与页面、报告同一口径）；
      若它还没采到可用数据（新一轮测试刚起就是这样），**退到该通道最近一份有数的**，
      并在句尾说明 —— 原来直接回"没有可用数据"，而"列数据集"里明明列着这颗电芯的 88%，
      真机上被 agent 如实转述成"这两颗电芯我查不到数据"，等于答错。
    ★ 真机现场：10-3 / 10-4 的最新 testid 是刚起的新测试，`latest_dataset` 会取到它、
      `soh_preview` 说不可用 ⇒ 一律回"没有数据"。**"最新"不等于"有数据"。**
    ★ meta 里的 `dataset_ids/dataset_version` 必须指**这条摘要实际用的那份**；
      退档到上一份时在 `warnings` 里点明（正文已有原话，这里只给短句）。
    """
    import dataset_info as console
    ch = str(channel).strip()
    recs = [r for r in console.load_manifest(root)
            if _short_channel(str(r.get("channel") or "")) == ch]
    cur = console.latest_dataset(root, ch)
    if cur is not None:
        soh = console.channel_soh(root, ch)
        # ★ 当前那份**能算出保持率**才直接回它（"有圈数"不够 —— 刚起的新测试可能只跑了 1~3 圈，
        #   还到不了基准圈。那时回"未到基准圈"虽然老实，但对"这颗电芯保持率多少"没用，
        #   还会让人以为这颗电芯没数据）。算不出就往下退到最近一份算得出的。
        if soh and soh.get("capacity_retention_pct") is not None:
            return ToolResult(_digest(ch, _testid_of(cur), soh),
                              meta=_dataset_meta_for_path(recs, ch, cur))
        if soh and soh.get("cycle_count"):
            # 当前那份有数据但算不出保持率（没到基准圈）—— 退档时**把原因说清**
            for r in sorted(recs, key=lambda x: _tid_int(x.get("testid")), reverse=True):
                s2 = console.resolve_soh(root, r)
                if s2.get("capacity_retention_pct") is not None:
                    _caveat = (f"这是**上一份**测试（编号 {r.get('testid')}）的数；"
                               f"最新那份（编号 {_testid_of(cur)}）只跑了 {soh.get('cycle_count')} 圈、"
                               f"还没到第 {soh.get('retention_baseline_cycle')} 圈（基准圈）")
                    meta = _dataset_meta_for_record(r)
                    meta["warnings"] = [
                        f"退档：最新 testid={_testid_of(cur)} 未到基准圈，使用 testid={r.get('testid')}"]
                    return ToolResult(_digest(ch, r.get("testid"), s2, caveat=_caveat),
                                      meta=meta)
            return ToolResult(_digest(ch, _testid_of(cur), soh),     # 只有这一份 → 如实说它算不出
                              meta=_dataset_meta_for_path(recs, ch, cur))
    if not recs:
        return ToolResult(f"没有通道 {ch} 的数据（可用的通道名形如 10-1、10-2）。",
                          meta={"dataset_ids": []})
    for r in sorted(recs, key=lambda x: _tid_int(x.get("testid")), reverse=True):
        soh = console.resolve_soh(root, r)
        if soh.get("cycle_count"):
            _note = (f"这是**上一份**测试（编号 {r.get('testid')}）的数；"
                     f"该通道最新那份（编号 {_testid_of(cur)}）还没采到充放电数据") if cur else ""
            meta = _dataset_meta_for_record(r)
            if cur is not None:
                meta["warnings"] = [
                    f"退档：最新 testid={_testid_of(cur)} 没有可用数据，使用 testid={r.get('testid')}"]
            return ToolResult(_digest(ch, r.get("testid"), soh, caveat=_note), meta=meta)
    return ToolResult(f"通道 {ch} 有数据集，但都还没有可用的充放电数据。",
                      meta={"dataset_ids": []})


# ---------------------------------------------------------------------------
# 逐圈指标工具（lab_cycle_metrics，2026-12-08 Agent v3 批 4）
# ---------------------------------------------------------------------------
_CYCLE_TEXT_MAX_BYTES = 24 * 1024
_CYCLE_STRUCT_MAX_BYTES = 48 * 1024
_CYCLE_LIMIT_DEFAULT = 300
_CYCLE_LIMIT_MAX = 300
_CYCLE_ARGS = {"dataset_id", "channel", "testid", "from_cycle", "to_cycle", "limit"}


def _text_arg(value) -> str:
    return "" if value is None else str(value).strip()


def _cycle_bound(value, name: str) -> tuple[int | None, str]:
    """from_cycle / to_cycle：缺省 → None；给了就必须是 ≥1 的整数。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, ""
    if isinstance(value, bool):
        return None, f"{name} 必须是整数：{value!r}"
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None, f"{name} 必须是整数：{value!r}"
    if n < 1:
        return None, f"{name} 要从 1 起（收到 {value!r}）"
    return n, ""


def _cycle_limit(value) -> tuple[int, str]:
    if value is None:
        return _CYCLE_LIMIT_DEFAULT, ""
    if isinstance(value, bool):
        return 0, f"limit 必须是 1~{_CYCLE_LIMIT_MAX} 的整数（收到 {value!r}）"
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return 0, f"limit 必须是 1~{_CYCLE_LIMIT_MAX} 的整数（收到 {value!r}）"
    if n < 1 or n > _CYCLE_LIMIT_MAX:
        return 0, f"limit 要在 1~{_CYCLE_LIMIT_MAX} 之间（收到 {value!r}）"
    return n, ""


def _collect_mode(instrument_id: str) -> str:
    """设备配置里的 collect 模式；查不到返回空串。"""
    for dev in data_contract.load_devices():
        if _text_arg(dev.get("instrument_id")) == instrument_id:
            return _text_arg(dev.get("collect")).lower()
    return ""


def _cycle_error(status: str, message: str, dataset_ids: list[str] | None = None,
                 extra: dict | None = None) -> ToolResult:
    """逐圈工具的结构化错误（正文自足、不出现路径）。"""
    texts = {
        "invalid_argument": f"参数不合法：{message}。",
        "dataset_not_found": f"找不到这个数据集：{message}。",
        "no_steps": "这个数据集还没有工步层数据（steps.csv），暂时给不了逐圈指标。",
        "no_usable_cycles": f"这个数据集没有可用的放电圈：{message}。",
        "data_corrupt": f"这个数据集的工步层数据读不出来：{message}。",
        "snapshot_busy": "这个数据集正在被采集器写入，暂时不能读取，请稍后重试。",
        "data_unavailable": "这个数据集暂时无法读取（存储访问失败或文件不可读）。",
    }
    text = texts.get(status, f"逐圈指标查询失败：{message}。")
    meta = {"ok": False, "status": status,
            "dataset_ids": list(dataset_ids or []),
            "total_cycles": 0, "shown": 0, "sampled": False,
            "error": {"code": status.upper(), "message": message}}
    if extra:
        meta.update(extra)
    return ToolResult(text, meta=meta, data={"cycles": []}, is_error=True)


def _instrument_not_collected(instrument_id: str) -> ToolResult:
    """214 这类「只做实时状态、不采集历史」的设备：不是 0 条数据，是根本不采。"""
    instrument_id = instrument_id or "—"
    text = (f"instrument={instrument_id}：该设备只做实时状态，没有历史逐圈数据"
            f"（不是「没有数据」，是平台不采集它的历史）。")
    meta = {"ok": True, "status": "instrument_not_collected",
            "instrument_id": instrument_id, "not_collected": True,
            "dataset_ids": [], "total_cycles": 0, "shown": 0, "sampled": False}
    return ToolResult(text, meta=meta, data={"cycles": [], "available": False},
                      is_error=False)


def _metric_num(value, digits: int | None = None) -> str:
    if value is None:
        return "—"
    try:
        x = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{x:.{digits}f}" if digits is not None else f"{x:g}"


def _cycle_metric_line(c: dict) -> str:
    """正文的一圈（空值写 —；未到基准圈明确写出来）。"""
    cap = _metric_num(c.get("dis_cap_mah"))
    if c.get("retention_pct") is None:
        keep = "保持率—（未到基准圈）"
    else:
        keep = f"保持率 {_metric_num(c.get('retention_pct'))}%"
    ce = ("CE —" if c.get("ce_pct") is None
          else f"CE {_metric_num(c.get('ce_pct'))}%")
    dcir = ("DCIR — mΩ" if c.get("dcir_mohm") is None
            else f"DCIR {_metric_num(c.get('dcir_mohm'), 0)} mΩ")
    return f"第{c.get('cycle')}圈：放电 {cap} mAh，{keep}，{ce}，{dcir}"


def _drop_interior_cycle(rows: list[dict], baseline_cycle) -> bool:
    """正文/结构超字节上限时从中间丢一圈（首圈、基准圈、末圈永远保留）。"""
    if len(rows) <= 1:
        return False
    keep = {rows[0].get("cycle"), rows[-1].get("cycle"), baseline_cycle}
    mid = len(rows) // 2
    for delta in range(len(rows)):
        i = mid - delta
        if 0 <= i < len(rows) and rows[i].get("cycle") not in keep:
            rows.pop(i)
            return True
        j = mid + delta
        if 0 < j < len(rows) - 1 and rows[j].get("cycle") not in keep:
            rows.pop(j)
            return True
    return False


def tool_cycle_metrics(root: Path, args: dict | None = None) -> ToolResult:
    """一份数据集的逐圈指标（只读，`lab_cycle_metrics`）。

    ★ 与页面/报告同一份读取函数：`dataset_info.resolve_dataset` → `dataset_access.open_snapshot`
      → `probe.soh_preview` + `probe.cycle_series`。
      **不读 detail.csv，不出现任何文件路径**。
    ★ `meta.data_fingerprint = sha256(steps.csv 原始字节)`：两次调用的指纹不同，
      即说明桶被补写/重写（数字能钉到本次读取的字节）。
    ★ 圈数超过 limit 时**精确取 min(N, limit) 个**（按上限等距抽样），并
      **强制保留首圈、基准第 4 圈、末圈**；
      正文 ≤24 KB、structuredContent ≤48 KB（超了继续从中间丢，强制保留的三圈不动）。
    """
    import figures
    import probe
    import dataset_info as console
    import dataset_access

    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _cycle_error("invalid_argument", "arguments 必须是对象")
    extra = sorted(set(args) - _CYCLE_ARGS)
    if extra:
        return _cycle_error("invalid_argument", "不认识的参数：" + "、".join(extra))

    dataset_id = _text_arg(args.get("dataset_id"))
    channel = _text_arg(args.get("channel"))
    testid = _text_arg(args.get("testid"))
    has_testid = bool(testid)
    has_pair = bool(channel) or has_testid
    if dataset_id and has_pair:
        return _cycle_error("invalid_argument",
                            "dataset_id 与 channel+testid 只能二选一，不能都给")
    if not dataset_id and not has_pair:
        return _cycle_error("invalid_argument",
                            "要给 dataset_id，或者同时给 channel+testid")
    if not dataset_id and not (channel and has_testid):
        return _cycle_error("invalid_argument", "channel 和 testid 要一起给")

    from_cycle, err = _cycle_bound(args.get("from_cycle"), "from_cycle")
    if err:
        return _cycle_error("invalid_argument", err)
    to_cycle, err = _cycle_bound(args.get("to_cycle"), "to_cycle")
    if err:
        return _cycle_error("invalid_argument", err)
    if from_cycle is not None and to_cycle is not None and from_cycle > to_cycle:
        return _cycle_error("invalid_argument",
                            f"from_cycle 不能大于 to_cycle（{from_cycle} > {to_cycle}）")
    limit, err = _cycle_limit(args.get("limit"))
    if err:
        return _cycle_error("invalid_argument", err)

    run = None
    if dataset_id:
        parsed = data_contract.parse_dataset_id(dataset_id)
        if parsed is None:
            return _cycle_error(
                "invalid_argument",
                f"dataset_id 格式不对：{dataset_id!r}（应为 <instrument>:<channel>:<testid>）")
        if _collect_mode(parsed["instrument_id"]) == "none":
            return _instrument_not_collected(parsed["instrument_id"])
        run = dataset_access.resolve_run(root, dataset_id)
        if run is None:
            return _cycle_error("dataset_not_found", dataset_id, [dataset_id])
    else:
        try:
            tid = str(int(testid))
        except ValueError:
            return _cycle_error("invalid_argument", f"testid 必须是整数：{testid!r}")
        q = console.query_datasets(root, channel=channel, testid=tid, limit=1)
        status = str(q.get("status") or "")
        if status == "instrument_not_collected":
            return _instrument_not_collected(str(q.get("instrument_id") or ""))
        if status != "ok":
            message = str(q.get("error") or q.get("message") or "查询失败")
            mapped = status if status in ("invalid_argument", "data_corrupt") else "data_corrupt"
            return _cycle_error(mapped, message)
        found = list(q.get("records") or [])
        if not found or not _text_arg(found[0].get("dataset_id")):
            return _cycle_error("dataset_not_found",
                                f"channel={channel} testid={tid}")
        dataset_id = _text_arg(found[0].get("dataset_id"))
        parsed = data_contract.parse_dataset_id(dataset_id) or {}
        if _collect_mode(str(parsed.get("instrument_id") or "")) == "none":
            return _instrument_not_collected(str(parsed.get("instrument_id") or ""))
        run = dataset_access.resolve_run(root, dataset_id)
        if run is None:
            return _cycle_error("dataset_not_found", dataset_id, [dataset_id])

    try:
        snapshot = dataset_access.open_snapshot(run)
        metrics = dataset_access.snapshot_metrics(snapshot)
    except dataset_access.DatasetAccessError as exc:
        status = str(exc.status or "data_unavailable")
        message = str(exc.message or "")
        if status == "no_steps":
            return _cycle_error("no_steps", "", [dataset_id])
        return _cycle_error(status, message, [dataset_id])

    soh = metrics["soh"]
    series = metrics["series"]
    finished = metrics["finished"]
    fingerprint = metrics["fingerprint"]
    if not series.get("available"):
        return _cycle_error(
            "no_usable_cycles",
            str(series.get("reason") or soh.get("reason") or "没有可用圈"),
            [dataset_id])

    all_rows = list(series.get("cycles") or [])
    selected = [c for c in all_rows
                if (from_cycle is None or c.get("cycle", 0) >= from_cycle)
                and (to_cycle is None or c.get("cycle", 0) <= to_cycle)]
    if not selected:
        return _cycle_error(
            "no_usable_cycles",
            f"筛选区间（第 {from_cycle or 1}~{to_cycle or series.get('total')} 圈）内没有可用圈",
            [dataset_id])

    filtered_total = len(selected)
    baseline_cycle = series.get("baseline_cycle") or probe.RETENTION_BASELINE_CYCLE
    sampled = False
    stride = 1
    rows = list(selected)
    if filtered_total > limit:
        if limit < 3:
            return _cycle_error(
                "invalid_argument",
                "limit 太小：要同时保留首圈、基准第 4 圈、末圈，至少给 3")
        sampled = True
        # 展示用步长（“约”）：实际抽样按 limit 精确取数，不再按 stride 跳点。
        stride = max(1, round(filtered_total / limit))
        forced = {0, filtered_total - 1}
        base_idx = next((i for i, c in enumerate(selected)
                         if c.get("cycle") == baseline_cycle), None)
        if base_idx is not None:
            forced.add(base_idx)
        remaining = limit - len(forced)
        candidates = [i for i in range(filtered_total) if i not in forced]
        if remaining <= 0:
            picked = []
        elif remaining >= len(candidates):
            picked = candidates
        elif remaining == 1:
            picked = [candidates[(len(candidates) - 1) // 2]]
        else:
            picked = {candidates[round(k * (len(candidates) - 1) / (remaining - 1))]
                      for k in range(remaining)}
        rows = [selected[i] for i in sorted(forced | set(picked))]

    version = run.dataset_version if run is not None else ""
    warnings: list[str] = []
    if series.get("dropped_last_cycle") is not None:
        warnings.append(
            f"in_progress_last_cycle_dropped：进行中的末圈（第 "
            f"{series['dropped_last_cycle']} 圈）已剔除（数据还在写）")
    if not any(c.get("cycle") == baseline_cycle for c in all_rows):
        warnings.append(
            f"below_baseline_cycle：数据还没跑到第 {baseline_cycle} 圈（基准圈），"
            f"保持率暂不计算")

    def _render() -> str:
        lines = [f"dataset_id={dataset_id} ｜ 数据集版本（临时：采集时间）="
                 f"{version or '—'} ｜ 共 {series.get('total')} 圈（基准第4圈）"]
        if sampled:
            lines.append(
                f"（按上限等距抽样显示 {len(rows)}/{filtered_total} 圈；"
                f"已保留首圈、基准第4圈、末圈）")
        elif from_cycle is not None or to_cycle is not None:
            lines.append(
                f"（筛选第 {from_cycle if from_cycle is not None else 1}–"
                f"{to_cycle if to_cycle is not None else series.get('total')} 圈，"
                f"显示 {len(rows)} 圈）")
        lines += [_cycle_metric_line(c) for c in rows]
        return "\n".join(lines)

    def _legacy_data() -> dict:
        return {"summary": soh, "cycles": rows,
                "total": series.get("total"),
                "dropped_last_cycle": series.get("dropped_last_cycle"),
                "baseline_cycle": baseline_cycle}

    def _data() -> dict:
        out = _legacy_data()
        out["run"] = run.public_dict()
        out["snapshot"] = {
            "snapshot_id": snapshot.snapshot_id,
            "steps_sha256": snapshot.steps_sha256,
            "progress_sha256": snapshot.progress_sha256,
            "finished": finished,
            "row_count": snapshot.row_count,
        }
        return out

    text = ""
    while True:
        meta = {"status": "ok", "dataset_ids": [dataset_id],
                "total_cycles": series.get("total") or 0,
                "filtered_cycles": filtered_total,
                "shown": len(rows), "sampled": sampled, "stride": stride,
                "data_fingerprint": fingerprint, "finished": finished,
                "warnings": warnings}
        if version:
            meta["dataset_version"] = version
        text = _render()
        payload = {"meta": meta, "data": _legacy_data()}
        text_ok = len(text.encode("utf-8")) <= _CYCLE_TEXT_MAX_BYTES
        struct_ok = len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) \
            <= _CYCLE_STRUCT_MAX_BYTES
        if (text_ok and struct_ok) or not _drop_interior_cycle(rows, baseline_cycle):
            break
        sampled = True
        stride = max(stride, math.ceil(filtered_total / max(1, len(rows))))

    return ToolResult(text, meta=meta, data=_data())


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
        "description": ("请求平台生成一份 SOH 分析报告。**一份报告要四颗通道（两条对）**："
                        "长循环那对（ch_a 实验样 / ch_b 对比样）＋ 倍率那对（ch_c 实验样 / ch_d 对比样）。"
                        "只登记请求，**不会立刻开跑** —— 使用者在页面上点确认后才开始。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ch_a": {"type": "string", "description": "长循环 · 实验样 通道短名，例如 10-1"},
                "ch_b": {"type": "string", "description": "长循环 · 对比样 通道短名，例如 10-2"},
                "ch_c": {"type": "string", "description": "倍率 · 实验样 通道短名，例如 10-3"},
                "ch_d": {"type": "string", "description": "倍率 · 对比样 通道短名，例如 10-4"},
            },
            "required": ["ch_a", "ch_b", "ch_c", "ch_d"],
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
        "handler": lambda root, args: tool_request_report(root, args.get("ch_a", ""), args.get("ch_b", ""),
                                                           args.get("ch_c", ""), args.get("ch_d", "")),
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


# ---------------------------------------------------------------------------
# 「待确认」的生成报告请求 —— ★ 这个工具**自己什么都不做**，只登记
#
#   ★ 边界（本项目的红线）：agent 永远启动不了任何东西。
#     它只能说"我想请你出这份报告"，把**通道与请求时间**写进一个小文件；
#     真正开跑只有一条路：人在页面上点「开始生成」→ 走 `console.report_start`
#     （与首页浮层、POST /ai/run 完全同一条校验过的路）。
#   ★ 为什么不用 QwenPaw 的 ask 闸门：实测它会**阻塞等 300 秒**然后拒绝，
#     而我们的问答只等 180 秒 —— 演示时会先卡住再报"连不上"（见 docs §14.6）。
PENDING_NAME = "待确认报告.json"          # 与 报告生成.json 同目录（<data_dir>.parent/logs/）


def pending_path(root: Path) -> Path:
    return paths.LOGS_DIR / PENDING_NAME


def read_pending(root: Path) -> dict:
    """当前有没有待确认的请求？坏文件当没有（页面上宁可少一条提示，也不能崩）。"""
    try:
        d = json.loads(pending_path(root).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and d.get("ch_a") and d.get("ch_b") else {}


def write_pending(root: Path, rec: dict) -> None:
    p = pending_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")


def clear_pending(root: Path) -> None:
    try:
        pending_path(root).unlink()
    except OSError:
        pass


def tool_request_report(root: Path, ch_a: str, ch_b: str,
                        ch_c: str = "", ch_d: str = "") -> ToolResult:
    """登记一条"请平台生成报告"的请求（**不启动任何东西**），等人在页面上确认。

    ★ **一份报告要四颗通道**（两条对）——与首页那个"确认这次对比的四个通道"浮层一致：
        · a/b = 长循环那对（实验样 / 对比样）
        · c/d = 倍率那对（实验样 / 对比样）
      ⚠ 少给 c/d 会出一份**没有倍率那对**的报告（"倍率"那节全是"数据未到"），
        而**验收闸门抓不到**（它不是占位符）—— 2026-10-16 我用两通道试过，
        真机上就出了这么一份，用户一眼看出来的。所以这里**必须四颗**。

    通道必须真存在（拿 manifest 校验）——不能让 agent 编一个通道名，
    让人在一个不存在的对比上点确认；四颗还不能重复。

    ★ 校验失败**仍是正常文本返回**（`isError=false`），只是 meta 里 `ok=false` +
      短 error；正文与改造前逐字一致。
    """
    import dataset_info as console
    vals = {"长循环·实验样": ch_a, "长循环·对比样": ch_b,
            "倍率·实验样": ch_c, "倍率·对比样": ch_d}
    vals = {k: str(v or "").strip() for k, v in vals.items()}
    miss = [k for k, v in vals.items() if not v]
    if miss:
        text = (f"报告要**四颗**通道（两条对）：{'、'.join(miss)} 还没给。"
                f"长循环那对是 a/b、倍率那对是 c/d，比如 10-1 / 10-2 / 10-3 / 10-4。")
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "缺少通道：" + "、".join(miss)}})
    given = list(vals.values())
    dup = sorted({x for x in given if given.count(x) > 1})
    if dup:
        text = f"四颗通道里 {'、'.join(dup)} 重复了 —— 每条对的实验样与对比样要是**不同的**电芯。"
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "通道重复：" + "、".join(dup)}})
    recs = console.load_manifest(root)
    known = sorted({console.short_channel(str(r.get("channel") or "")) for r in recs})
    bad = [x for x in given if x not in known]
    if bad:
        text = (f"没有通道 {'、'.join(bad)}。本实验室目前在用的通道是："
                f"{'、'.join(known) if known else '（一份数据都还没有）'}。")
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "UNKNOWN_CHANNEL",
                                                "message": "没有通道：" + "、".join(bad)}})
    # 四颗通道各自**当前最新**数据集的 id（找不到就跳过 —— 按计划不因此让请求失败）。
    dataset_ids = []
    for short in given:
        ids = _dataset_meta_for_path(recs, short, console.latest_dataset(root, short)).get(
            "dataset_ids") or []
        if ids:
            dataset_ids.append(ids[0])
    write_pending(root, {"ch_a": vals["长循环·实验样"], "ch_b": vals["长循环·对比样"],
                         "ch_c": vals["倍率·实验样"], "ch_d": vals["倍率·对比样"],
                         "requested_at": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "agent"})
    text = (f"已把请求交给平台：{vals['长循环·实验样']} vs {vals['长循环·对比样']}（长循环）"
            f"＋ {vals['倍率·实验样']} vs {vals['倍率·对比样']}（倍率），共四颗。"
            f"**这还没有开始跑** —— 请让使用者在页面上点「开始生成」来确认；"
            f"在确认之前不要说报告已经开始或已经生成。")
    return ToolResult(text, meta={"dataset_ids": dataset_ids})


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
