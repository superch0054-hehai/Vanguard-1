import hashlib
import json
from pathlib import Path

import probe
import td_ingest as T
from td_ingest import TdError
from td_export_format import (
    RETENTION_BASELINE_CYCLE, _steps_rows, artifact_name,
)
from td_export_export import (
    _covers_whole_steps, _metric_diffs, _read_points, metrics_from_points,
    probe_metrics_of,
)

def _catalog_records(path) -> list:
    """读 `catalog.jsonl`（`--check` 的 key 清单）；空/坏/重复 key → `TdError`。"""
    p = Path(path)
    if not p.is_file():
        raise TdError(f"没有 catalog.jsonl（{p}）：还没导出过任何桶（先跑 --all/--bucket）")
    rows = []
    seen = set()
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:                       # ★ 权限/坏盘也要是 TdError（不给调用方漏 traceback）
        raise TdError(f"catalog 读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:
            raise TdError(f"catalog.jsonl 第 {n} 行不是合法 JSON（{p}）：{exc}") from exc
        if not isinstance(rec, dict) or not rec.get("key"):
            raise TdError(f"catalog.jsonl 第 {n} 行不是带 key 的对象（{p}）：{line[:80]!r}")
        if rec["key"] in seen:
            raise TdError(f"catalog.jsonl 第 {n} 行的 key 重复（{rec['key']}）："
                          f"索引有歧义，先查清楚哪一条才是最新的")
        seen.add(rec["key"])
        rows.append(rec)
    if not rows:
        raise TdError(f"catalog.jsonl 里一条记录都没有（{p}）：没有可对账的导出")
    return rows


def _check_one(rec: dict, out_dir: Path, base: str, user: str, password: str,
               data_dir=None) -> dict:
    """对账一个 key：文件行数 / 库 COUNT(*) / 桶明细行数（+ 全量覆盖时的四指标）。

    返回里的 `status` 只有三种：`ok` / `skipped_not_ingested`（库里还没这张子表 —
    入库是手动的，不算错）/ `failed`。
    """
    key = str(rec["key"])
    parts = key.split("|")
    if len(parts) != 3:
        raise TdError(f"catalog 的 key 不是 `<box_id>|<channel>|<testid>` 形状：{key!r}")
    box_id, channel, testid = parts

    name = rec.get("file") or artifact_name(box_id, channel, testid)
    meta_name = rec.get("meta_file") or (name[:-len(".ndjson.gz")] + ".meta.json")
    file_p = out_dir / name
    meta_p = out_dir / meta_name
    if not file_p.is_file():
        raise TdError(f"catalog 指向的文件不存在：{file_p}")
    if not meta_p.is_file():
        raise TdError(f"缺同名 meta.json：{meta_p}（产物的出处/口径没跟着文件走）")

    try:
        raw_meta = meta_p.read_text(encoding="utf-8")
    except OSError as exc:
        raise TdError(f"meta.json 读不出来（{meta_p}）：{type(exc).__name__}: {exc}") from exc
    try:
        meta = json.loads(raw_meta)
    except ValueError as exc:
        raise TdError(f"meta.json 不是合法 JSON（{meta_p}）：{exc}") from exc
    points = _read_points(file_p)
    rows_file = len(points)

    # 库：子表名与入库用同一套（`td_ingest.subtable_name`，带盒标识）
    channel_parts = channel.split("-")
    if len(channel_parts) != 4:
        raise TdError(f"通道全名不是四段：{channel!r}")
    try:
        chan_nums = [int(x) for x in channel_parts]      # ★ 裸 ValueError 不许漏出去（只抛 TdError）
    except ValueError as exc:
        raise TdError(f"通道全名的四段不全是整数（{channel!r}）：{exc}") from exc
    sub = T.subtable_name(box_id, *chan_nums, testid)
    # ★ 先问一句"库里有没有这张子表"，但**不在这里 return**：skip 的结论要等文件 / meta / sha
    #   都验完 —— 否则「未入库 + 导出文件被改坏」会被 skip 盖住，看着像没事。
    table_ready = T.table_exists(base, user, password, sub)
    rows_db = T.table_rows(base, user, password, sub) if table_ready else 0

    # 桶：优先用 meta 里记的绝对路径；导出被搬到别的机器时用 --data-dir 兜底
    bucket = Path(str(meta.get("source_bucket") or ""))
    if not (bucket / "detail.csv").is_file() and data_dir:
        bucket = Path(data_dir) / f"channel={channel}" / f"testid={testid}"
    if not (bucket / "detail.csv").is_file():
        raise TdError(f"找不到源桶（meta.source_bucket={meta.get('source_bucket')!r}）："
                      f"换机器对账请加 --data-dir")
    rows_bucket = len(T.bucket_rows(bucket))

    diffs = []
    if table_ready and rows_file != rows_db:
        diffs.append(f"行数：导出 {rows_file} ≠ 库 {rows_db}（差 {rows_file - rows_db}）")
    # ★ 「桶比导出新」不是数据坏：导出是一份快照，桶每天在长（白天随手对账全是这种）。
    #   只有**库与导出逐一对上、且没有别的差异**时才算 stale_export；桶比导出少是真异常。
    bucket_grew = rows_bucket > rows_file
    if rows_file > rows_bucket:
        diffs.append(f"行数：导出 {rows_file} ≠ 桶 {rows_bucket}（差 {rows_file - rows_bucket}）")
    if rec.get("rows") is not None and int(rec["rows"]) != rows_file:
        diffs.append(f"catalog.rows={rec.get('rows')} ≠ 文件 {rows_file}")
    if meta.get("rows") is not None and int(meta["rows"]) != rows_file:
        diffs.append(f"meta.rows={meta.get('rows')} ≠ 文件 {rows_file}")
    try:
        file_bytes = file_p.read_bytes()
    except OSError as exc:
        raise TdError(f"导出文件读不出来（{file_p}）：{type(exc).__name__}: {exc}") from exc
    sha = hashlib.sha256(file_bytes).hexdigest()
    for label, want in (("meta.sha256", meta.get("sha256")), ("catalog.sha256", rec.get("sha256"))):
        if want and want != sha:
            diffs.append(f"{label} {str(want)[:12]}… ≠ 文件 {sha[:12]}…")

    # ★ 三态之一：catalog 里有、库里还没这张子表 ⇒「未入库」，**不是不一致**。
    #   入库是手动的（td_ingest 单独跑），每日 cron 的 --check 不该因此天天 rc=1；
    #   要"库必须跟得上"的场景用 --strict 把它算失败。
    #   ★ 判定放在这里（文件/meta/sha 都验完）：此刻已有 diffs ⇒ 这是**真失败**，
    #     未入库只是"还没灌"，不能把产物自身对不上的问题一起盖掉。
    if not table_ready:
        return {"key": key, "file": name,
                "status": "failed" if diffs else "skipped_not_ingested",
                "ok": not diffs,
                "rows_file": rows_file, "rows_db": rows_db, "rows_bucket": rows_bucket,
                "diffs": diffs,
                "reason": ("库里还没有这张子表（未入库）；但导出产物自身对不上 —— 这就是失败"
                           if diffs else "库里还没有这张子表（未入库）—— 不是不一致")}

    # 四指标：只在整桶覆盖时做（切片与整桶本来就不可比），并显式写明跳过原因
    steps_rows = _steps_rows(bucket)
    whole, why = _covers_whole_steps(points, steps_rows)
    if whole:
        ours = metrics_from_points(points, meta.get("finished"))
        ref = probe_metrics_of(bucket)
        if ref.get("available"):
            mdiffs = _metric_diffs(ours, ref)
            metrics = {"checked": True, "export": ours, "probe": ref, "diffs": mdiffs}
            diffs.extend(f"四指标：{d}" for d in mdiffs)
        else:
            metrics = {"checked": False,
                       "reason": f"probe 算不出四指标：{ref.get('reason')}"}
    else:
        metrics = {"checked": False, "reason": why}

    if diffs:
        if bucket_grew:
            diffs.append(f"行数：导出 {rows_file} ≠ 桶 {rows_bucket}"
                         f"（桶比快照多 {rows_bucket - rows_file} 行）")
        status = "failed"
    elif bucket_grew and rows_db == rows_file:
        status = "stale_export"        # 库 = 快照；只是桶又长了（--strict 才算失败）
    else:
        status = "ok"
    return {"key": key, "file": name, "rows_file": rows_file, "rows_db": rows_db,
            "rows_bucket": rows_bucket, "ok": status != "failed", "diffs": diffs,
            "status": status, "metrics": metrics}


def check_export(out_dir, base: str, user: str, password: str, data_dir=None,
                 strict: bool = False, keys=None) -> dict:
    """三方对账。四种状态互斥：ok / skipped_not_ingested / stale_export / failed。

    ★ skipped = catalog 里有、库里还没这张子表（入库是手动的）—— 不是错误；
      stale_export = 库与导出快照一致，只是桶比快照新（导出是快照，桶每天在长）—— 也不算错误；
      `strict=True` 时这两个都算失败（给"库和快照都必须最新"的场景用）。
    ★ 计数自洽：`ok + skipped_not_ingested + stale_export + failed == len(results)`；
      `strict_failed = failed + (strict 时的 skipped + stale_export)` —— 退出码只看 `strict_failed`。
    """
    out_dir = Path(out_dir)
    recs = _catalog_records(out_dir / "catalog.jsonl")
    wanted = set(keys or [])
    if wanted:
        recs = [r for r in recs if r.get("key") in wanted]
    results = []
    for rec in recs:
        try:
            results.append(_check_one(rec, out_dir, base, user, password, data_dir=data_dir))
        except TdError as exc:
            results.append({"key": rec.get("key"), "status": "failed", "ok": False,
                            "diffs": [str(exc)]})
    found = {r.get("key") for r in results}
    for k in sorted(wanted - found):
        results.append({"key": k, "status": "failed", "ok": False,
                        "diffs": [f"catalog 里没有这个 key：{k}"]})
    ok_n = sum(1 for r in results if r.get("status") == "ok")
    skip_n = sum(1 for r in results if r.get("status") == "skipped_not_ingested")
    stale_n = sum(1 for r in results if r.get("status") == "stale_export")
    bad_n = sum(1 for r in results if r.get("status") == "failed")
    strict_failed = bad_n + (skip_n + stale_n if strict else 0)
    return {"mode": "check", "ok": ok_n, "skipped_not_ingested": skip_n,
            "stale_export": stale_n, "failed": bad_n, "strict": bool(strict),
            "strict_failed": strict_failed, "results": results, "out": str(out_dir)}
