import datetime
import gzip
import hashlib
import json
from pathlib import Path

import probe
import td_ingest as T
from td_ingest import TdError
from td_export_format import (
    COLUMNS, CYCLE_RULE, EXPORTER_VERSION, RETENTION_BASELINE_CYCLE,
    TS_BASIS, UNITS, _bucket_channel_testid, _manifest_row, _ndjson_gz_bytes,
    _points, _steps_rows, _step_seqid_ranges, _write_bytes_atomic,
    artifact_name, cycle_no_of_rows, short_channel,
)
from td_export_catalog import _catalog_lock, _catalog_upsert

def export_bucket(bucket, out_dir, box_id: str) -> dict:
    """把一个桶导成"交得出去的那份"；返回 `{key, file, meta_file, rows, sha256, …}`。

    顺序：拆桶名 → 读明细（`td_ingest.bucket_rows`，seqid 必须连续）→ **空桶当场拒** →
    读工步表 → 算圈号（绝对值）→ 算主键 ts → 找 manifest 那一行（出身）→ 写 `ndjson.gz`
    → 写 `meta.json` → **持锁**按 key 覆盖 `catalog.jsonl`（只有写账那一段上锁）。
    ★ 任何一步不成立都抛 `TdError`，**一份产物都不落盘**（宁可没有，也不要一份看着像成品的错数据）。
    """
    bucket = Path(bucket).resolve()
    out_dir = Path(out_dir)
    channel, testid = _bucket_channel_testid(bucket)

    detail = bucket / "detail.csv"
    if not detail.is_file():
        # ★ 目录在、明细不在（刚起的测试/被挪走的桶）—— 与"空桶"一样当场报错：
        #   批量模式下这一条只失败它自己，绝不能拖垮其他桶。
        raise TdError(f"桶里没有 detail.csv：{detail}")

    rows = T.bucket_rows(bucket)          # ★ 读法与 seqid 连续性校验 = td_ingest 那一套
    if not rows:
        raise TdError(f"桶里 detail.csv 没有数据行（只有表头？）：{bucket / 'detail.csv'} —— "
                      f"空桶不导出（一份 set 里多一个空产物，比没有更难查）")

    cycles = cycle_no_of_rows(rows, _steps_rows(bucket))
    ts = T.build_ts_list(rows)            # ★ 主键口径 = td_ingest.ts_ms（唯一出处）
    points = _points(rows, ts, cycles)

    man = _manifest_row(bucket, channel, testid)
    if man is None:
        raise TdError(f"manifest.jsonl 里没有这个桶那一行（channel={channel}, testid={testid}）："
                      f"parser_version / collected_at 拿不到 —— 产物的出身不明，不许导")

    exported_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    name = artifact_name(box_id, channel, testid)
    meta_name = name[:-len(".ndjson.gz")] + ".meta.json"
    gz_bytes = _ndjson_gz_bytes(points)
    sha = hashlib.sha256(gz_bytes).hexdigest()

    meta = {
        "box_id": str(box_id),
        "channel": channel,
        "testid": testid,
        "rows": len(points),
        "columns": list(COLUMNS),
        "ts_basis": TS_BASIS,
        "cycle_rule": CYCLE_RULE,
        "retention_baseline_cycle": RETENTION_BASELINE_CYCLE,
        "units": dict(UNITS),
        "parser_version": man.get("parser_version"),
        "collected_at": man.get("collected_at"),
        "finished": probe.bucket_finished(bucket),
        "exported_at": exported_at,
        "source_bucket": str(bucket),
        "sha256": sha,
        "exporter_version": EXPORTER_VERSION,
    }
    # ★ 先写数据产物、再写 meta：meta 里的 sha256 说的是**已经落盘的那份字节**。
    _write_bytes_atomic(out_dir / name, gz_bytes)
    _write_bytes_atomic(out_dir / meta_name,
                        (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    rec = {
        "key": T.ledger_key(box_id, channel, testid),   # ★ 与入库台账同一套键（带盒标识）
        "file": name,
        "meta_file": meta_name,
        "rows": len(points),
        "sha256": sha,
        "exported_at": exported_at,
        "exporter_version": EXPORTER_VERSION,
    }
    # ★ catalog 的「读全量 → 改一行 → 重写」是跨进程的读-改-写：**只把这一段**放进锁里。
    #   读桶 / 算圈号 / 写产物都在锁外 —— 慢活不该挡住别的导出（锁只护那几毫秒的写账）。
    with _catalog_lock(out_dir):
        _catalog_upsert(out_dir / "catalog.jsonl", rec)

    return {"key": rec["key"], "file": name, "meta_file": meta_name, "rows": len(points),
            "sha256": sha, "out_dir": str(out_dir), "exported_at": exported_at,
            "short_channel": short_channel(channel), "exporter_version": EXPORTER_VERSION}


# ── 批量：扫全桶，单个失败不中断 ─────────────────────────────────────────────────────

def scan_buckets(data_dir) -> list:
    """扫 `data_dir` 下所有 `channel=*/testid=*/` 桶（排序后返回）。

    ★ 只认**顶层**这一层（盒子上 `data/live/` 是历史空目录，桶都在 data 根下）；
      目录在但内容不全的桶**照样返回** —— 由 `export_bucket` 当场报错，
      批量模式再把它记成"这一桶失败"，不许"看着不对就悄悄跳过"。
    """
    root = Path(data_dir)
    if not root.is_dir():
        raise TdError(f"数据目录不存在：{root}")
    buckets = sorted(p for p in root.glob("channel=*/testid=*") if p.is_dir())
    if not buckets:
        raise TdError(f"{root} 下一个 channel=*/testid=*/ 桶都没有："
                      f"目录给错了，还是数据还没落下来？")
    return buckets


def export_all(data_dir, out_dir, box_id: str) -> dict:
    """把 `data_dir` 下所有桶逐个导出；**一个桶失败只记它自己，继续后面的桶**。

    返回 `{mode, ok, failed, results, errors, out}`：
      · `results` = 成功桶的 `export_bucket` 统计；
      · `errors`  = `[{"bucket": …, "error": …}, …]`（逐桶说清为什么失败）。

    ★ 这里**故意**连非 `TdError` 的异常也接住（记成 `TypeName: msg`）：
      批量任务的首要承诺是"一个坏桶不拖垮其他桶"。错误照样进 `errors`、
      照样让退出码非 0 —— 不是静默降级。
    """
    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TdError(f"输出目录建不出来（{out_dir}）：{type(exc).__name__}: {exc}") from exc

    results: list = []
    errors: list = []
    for bucket in scan_buckets(data_dir):
        try:
            results.append(export_bucket(bucket, out_dir, box_id))
        except TdError as exc:
            errors.append({"bucket": str(bucket), "error": str(exc)})
        except Exception as exc:                 # noqa: BLE001 —— 见 docstring：坏桶不拖垮批量
            errors.append({"bucket": str(bucket), "error": f"{type(exc).__name__}: {exc}"})
    return {"mode": "all", "ok": len(results), "failed": len(errors),
            "results": results, "errors": errors, "out": str(out_dir)}


# ── 对账：ndjson.gz 行数 ↔ 库里 COUNT(*) ↔ 桶里 detail.csv 行数（+ 四指标） ─────────

def _read_points(path) -> list:
    """读一份 `.ndjson.gz` 成逐点 dict 列表（同时就是行数）。读不出来 → `TdError`。"""
    p = Path(path)
    try:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except (OSError, EOFError, ValueError) as exc:
        raise TdError(f"导出文件读不出来（{p}）：{type(exc).__name__}: {exc}") from exc


def metrics_from_points(points: list, finished: bool | None = None) -> dict:
    """从导出的逐点行**反算**四个指标（圈数 / 第 4 圈 / 末圈 / 保持率）。

    口径与 `probe.soh_preview(steps.csv)` 逐条对齐（否则对账会"自己跟自己比"）：
      · `cap` 是**工步内累计** ⇒ 先按 `(cycle_no, stepid)` 取该步的末值（max），
        再把**同圈的充电步 / 放电步分别求和**；不能对明细逐行求和（会重复累计）。
      · 圈号沿用 `probe` 的"有效圈顺序号"：把所有圈按 `cycle_no` 排序，只留下
        放电容量 > 0 的圈，第 i 个有效圈 = 第 i 圈；`finished is False` 时剔末圈。
      · 保持率 = 末圈 ÷ 第 4 圈；没跑到第 4 圈 → None（不许拿第 1 圈凑）。
      · 容量统一 ×1000 成 mAh，并用 `probe._sig` 取有效数字（与 probe 同一个出处）。

    ★ 同一圈里同一个 `stepid` 出现两种方向 ⇒ `TdError`（落位有歧义，指标会算错）。
    """
    per_step: dict = {}
    step_type: dict = {}
    for n, p in enumerate(points, 1):
        try:
            cno = int(p["cycle_no"])
            sid = int(p["stepid"])
            cap = float(p["cap"])
        except (KeyError, TypeError, ValueError) as exc:
            raise TdError(f"导出文件第 {n} 行缺 cycle_no/stepid/cap：{exc}") from exc
        k = (cno, sid)
        if k not in per_step or cap > per_step[k]:
            per_step[k] = cap
        st = str(p.get("steptype") or "").strip().lower()
        if k in step_type and step_type[k] != st:
            raise TdError(f"第 {cno} 圈的 stepid={sid} 同时出现 steptype="
                          f"{step_type[k]!r} 与 {st!r}：这一步的方向有歧义，四指标会算错")
        step_type[k] = st

    cycles: dict = {}
    for (cno, sid), cap in per_step.items():
        st = step_type[(cno, sid)]
        d = cycles.setdefault(cno, [0.0, 0.0])       # [充电, 放电]
        if st in probe.CHARGING_STEPTYPES:
            d[0] += cap
        elif st in probe.DISCHARGING_STEPTYPES:
            d[1] += cap

    ordered = sorted(cycles.items())
    usable = [(i + 1, v[1] * probe.CAP_TO_MAH)
              for i, (_cno, v) in enumerate(ordered) if v[1] > 0]
    dropped = None
    if finished is False and len(usable) >= 2:
        dropped = usable[-1][0]
        usable = usable[:-1]
    if not usable:
        return {"checked": True, "available": False,
                "reason": "导出的明细里找不到有效的放电容量（cap），四指标没有定义",
                "dropped_last_cycle": dropped}

    base = next((cap for no, cap in usable if no == RETENTION_BASELINE_CYCLE), None)
    last = usable[-1][1]
    return {
        "checked": True, "available": True,
        "cycle_count": len(usable),
        "baseline_cycle": RETENTION_BASELINE_CYCLE,
        "baseline_cap_mah": probe._sig(base) if base is not None else None,
        "last_cap_mah": probe._sig(last),
        "retention_pct": round(last / base * 100, 4) if base else None,
        "dropped_last_cycle": dropped,
    }


def probe_metrics_of(bucket) -> dict:
    """用 `probe.soh_preview`（**工步层**，项目里 SOH 口径的唯一出处）算同一组指标。"""
    finished = probe.bucket_finished(Path(bucket))
    pv = probe.soh_preview(_steps_rows(bucket), finished)
    if not pv.get("available"):
        return {"available": False, "reason": pv.get("reason")}
    curve = [c for c in pv.get("retention_curve") or [] if "cycle" in c]
    base = next((c for c in curve if c.get("cycle") == RETENTION_BASELINE_CYCLE), None)
    return {
        "available": True,
        "cycle_count": pv.get("cycle_count"),
        "baseline_cycle": pv.get("retention_baseline_cycle"),
        "baseline_cap_mah": base.get("dis_cap") if base else None,
        "last_cap_mah": pv.get("last_discharge_cap_mah"),
        "retention_pct": pv.get("capacity_retention_pct"),
        "dropped_last_cycle": pv.get("dropped_last_cycle"),
    }


def _covers_whole_steps(points: list, steps_rows: list) -> tuple:
    """这份明细是不是覆盖了**整张工步表**？返回 `(bool, 说明)`。

    ★ 只在"整桶"上才做四指标对账：桶的明细可能是**尾部切片**（dev_data 的样品就是
      64..78 圈），这时 `probe.soh_preview(steps)` 算的是整桶 78 圈、导出的点只有 15 圈 ——
      两者本来就不可比。判据 = 明细首尾 seqid 恰好等于工步表有效区间的首尾。
    """
    ranges = _step_seqid_ranges(steps_rows)
    lo = min(a for a, _b, _n in ranges)
    hi = max(b for _a, b, _n in ranges)
    first = int(points[0]["seqid"])
    last = int(points[-1]["seqid"])
    if first == lo and last == hi:
        return True, f"明细 seqid {first}..{last} = 工步表有效区间"
    return False, f"导出只覆盖工步表的一段（明细 seqid {first}..{last}，工步表 {lo}..{hi}），四指标与整桶不可比"


def _close(a, b, tol: float) -> bool:
    """两个数都对得上（None 只与 None 算对上）。"""
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol


def _metric_diffs(ours: dict, ref: dict) -> list:
    """把导出反算的四指标与 `probe` 的逐项比；返回差异说明列表（空 = 全对）。"""
    if not ref.get("available"):
        return [f"probe 算不出四指标：{ref.get('reason')}"]
    if not ours.get("available"):
        return [f"导出反算不出四指标：{ours.get('reason')}"]
    out = []
    if ours.get("cycle_count") != ref.get("cycle_count"):
        out.append(f"圈数 {ours.get('cycle_count')} ≠ probe {ref.get('cycle_count')}")
    # 容量用 1e-6 mAh 容差（两边都是同一批 float、只是求和路径不同；1e-6 远小于显示精度）
    for key, label in (("baseline_cap_mah", "第 4 圈"),
                       ("last_cap_mah", "末圈")):
        if not _close(ours.get(key), ref.get(key), 1e-6):
            out.append(f"{label} {ours.get(key)} ≠ probe {ref.get(key)}")
    # 保持率：probe 只给 2 位小数（99.53），导出给 4 位（99.5284）⇒ 容差 0.01
    if not _close(ours.get("retention_pct"), ref.get("retention_pct"), 0.01):
        out.append(f"保持率 {ours.get('retention_pct')} ≠ probe {ref.get('retention_pct')}")
    return out
