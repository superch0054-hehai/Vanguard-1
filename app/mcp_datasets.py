from __future__ import annotations

from pathlib import Path

import data_contract
from mcp_core import ToolResult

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
