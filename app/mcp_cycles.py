from __future__ import annotations

import json
import math
from pathlib import Path

import data_contract
from mcp_core import ToolResult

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
        try:
            run = dataset_access.resolve_run(root, dataset_id)
        except (ValueError, OSError):
            return _cycle_error("data_corrupt", "source_binding_invalid", [dataset_id])
        except dataset_access.DatasetAccessError as exc:
            return _cycle_error(exc.status, exc.message, [dataset_id])
        if run is None:
            return _cycle_error("dataset_not_found", dataset_id, [dataset_id])
    else:
        try:
            tid = str(int(testid))
        except ValueError:
            tid = testid  # 通用查询只接受已登记的非数字来源运行号。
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
        try:
            run = dataset_access.resolve_run(root, dataset_id)
        except (ValueError, OSError):
            return _cycle_error("data_corrupt", "source_binding_invalid", [dataset_id])
        except dataset_access.DatasetAccessError as exc:
            return _cycle_error(exc.status, exc.message, [dataset_id])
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
