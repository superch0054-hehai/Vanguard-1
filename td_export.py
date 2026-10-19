#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""td_export —— 边端**交得出去的那份**导出器：桶 → 自描述 `ndjson.gz` + `meta.json` + `catalog.jsonl`。

为什么要有它（项目宗旨第 1、2、4 条）：`channel=/testid=/` 的桶是**家底**，但它是给人看的
CSV + 一堆列；要交给云端 / 别的边端去合并，必须有一份**字段写死、口径写死、能重放**的产物。
"能不能合并"取决于这一份，而不是报告长什么样。所以这份产物自己带全部口径（`meta.json`），
再配一份机器可读的索引（`catalog.jsonl`）。

产物（**名字写死，别改名**）：

| 文件 | 是什么 |
|---|---|
| `<box_id>__<短通道>__t<testid>.ndjson.gz` | 一行一个采样点；列 = `COLUMNS`（见下） |
| 同名 `.meta.json` | 自描述：口径 / 单位 / 来源 / 行数 / 产物 sha256 |
| 同目录 `catalog.jsonl` | 索引；**按 `key = "<box_id>|<通道全名>|<testid>"` 覆盖那一行**（不是无条件追加） |

★ **两处口径都复用单一出处，不在本文件里重造**：
  · 主键 `ts` = `atime` 的秒 ×1000 + **该秒内行序**（亚秒位是行序、不是采样时刻；时区写死
    **UTC+8**）—— 直接用 `td_ingest.ts_ms()` / `build_ts_list()`（连同 `bucket_rows()` 的
    "seqid 必须连续"校验）。这两条是本项目"重放不丢点"的生死线（naive 口径实测丢 6.69%）。
  · 圈号 = **工步方向序列重算**（`probe.assign_cycle_index` / `group_cycles` / `cycle_index_of`
    同一规则：放电方向工步带队开新圈、`rest` 透明、充电方向不单独开圈），落到 `steps.csv`
    的 `[startseqid, endseqid]` 上——**必须落工步表**，因为明细可能是**整桶的尾部切片**：
    只按明细重算得到的是"本段第几圈"（真夹具会算成 1..15），而真值是**绝对圈号 64..78**。
  · `TdError` 也从 `td_ingest` 复用（调用方 `except` 的必须是同一个类）。

★ **字节可重放**：`gzip.GzipFile(mtime=0)` + 写死的压缩级别 + 不带文件名 ⇒ 同一份桶导出两次，
  `ndjson.gz` 的字节**完全相同**（sha256 一样）。压缩头里带运行时刻的话，同一份数据每次
  哈希都不同 —— 合并方就没法靠哈希对账了。

★ **本文件只有一种失败方式：抛 `TdError`**（桶没有明细行 / steps.csv 缺失或与明细对不上 /
  manifest 里没有这个桶 / catalog 读不出来 …）。不做任何"算不出来就少写一列"的静默降级 ——
  本项目最贵的教训都是"从结果上看不出来"那一类。

CLI（单桶；`--all` / `--check` 是下一个任务）：

    python3 td_export.py --bucket ~/batterylab/data/channel=27-188-10-4/testid=266 \
                         --out ~/batterylab/export --box-id box-ty1200
"""

import argparse
import csv
import datetime
import gzip
import hashlib
import io
import json
import math
import os
import sys
from pathlib import Path

import probe           # ★ 圈号规则的唯一出处（assign_cycle_index / cycle_index_of）
import td_ingest as T  # ★ 主键/读桶的唯一出处（ts_ms / build_ts_list / bucket_rows）
from td_ingest import TdError   # ★ 复用：调用方 except 的必须是同一个类

EXPORTER_VERSION = "td_export-1"
"""产物口径的版本号（跟着数据走）。**改了列 / 主键 / 圈号 / 单位就改它** —— 合并方靠它对账。"""

# 每行一个点，列**固定且有序**：`dbc` 不入（扩展位，当前都是空）、`atime` 不入（信息在 ts 里）。
COLUMNS = ("seqid", "ts", "cycle_no", "stepid", "cycleid", "steptype", "testtime",
           "volt", "curr", "cap", "eng", "cpu")

RETENTION_BASELINE_CYCLE = probe.RETENTION_BASELINE_CYCLE
"""容量保持率的基准圈（= 4，化成 0.1C×3 圈之后的首个 1C 循环）。★ 单一出处仍是 `probe`。"""

TS_BASIS = ("ts = atime 的秒 ×1000 + 该秒内行序（亚秒位是**行序**，不是采样时刻）；"
            "时区写死 UTC+8（不跟着运行机器的时区变）")

CYCLE_RULE = ("按工步方向序列重算（probe.assign_cycle_index / group_cycles 同一规则）："
              "放电方向工步带队开新圈、rest 透明、充电方向不单独开圈；"
              "绝对圈号靠把明细行按 seqid 落进 steps.csv 的 [startseqid, endseqid]")

UNITS = {
    "ts": "ms（epoch 毫秒；基准 = UTC+8 的 atime 秒 + 秒内行序）",
    "curr": "mA（充电为正、放电为负；原始值是 A，×1000）",
    "cap": "mAh（**工步内累计**，算某圈要按圈求和；原始值 Ah，×1000）",
    "eng": "mWh（工步内累计；原始值 Wh，×1000）",
    "volt": "V",
    "testtime": "ms（工步内相对毫秒、每工步归零 —— 77% 重复，**不能当键**）",
    "dcir": "mΩ（DCIR 不在本表里，见桶里 steps.csv 的 dcir 列）",
    "cpu": "设备上报的 CPU 值（协议未写明单位，原样带出）",
}


# ── 小工具：取值/命名一律"说不清就抛 TdError" ─────────────────────────────────────────

def _int_cell(row: dict, col: str, lineno: int) -> int:
    try:
        return int(str(row[col]).strip())
    except (KeyError, TypeError, ValueError) as exc:
        raise TdError(f"第 {lineno} 行的 {col} 读不出来（{row.get(col)!r}）："
                      f"桶的列不对，导出去就是错数") from exc


def _float_cell(row: dict, col: str, lineno: int) -> float:
    try:
        v = float(str(row[col]).strip())
    except (KeyError, TypeError, ValueError) as exc:
        raise TdError(f"第 {lineno} 行的 {col} 读不出来（{row.get(col)!r}）："
                      f"桶的列不对，导出去就是错数") from exc
    if not math.isfinite(v):
        raise TdError(f"第 {lineno} 行的 {col} 不是有限数（{v!r}）："
                      f"不许把 nan/inf 写进交出去的产物")
    return v


def _safe_token(what: str, value) -> str:
    """能当文件名的一段：不许空 / 空白 / 路径分隔符 / `..`（名字就是身份，不许歧义）。"""
    v = str(value).strip()
    if not v or any(c in v for c in "/\\\0") or ".." in v or any(c.isspace() for c in v):
        raise TdError(f"{what} 不能当文件名用：{value!r}（不许空/空白/路径分隔符/..）")
    return v


def short_channel(channel: str) -> str:
    """通道短名（界面上用的那种）：`27-188-10-4` → `10-4`。"""
    parts = str(channel).split("-")
    if len(parts) < 2 or not all(parts):
        raise TdError(f"通道全名拆不出短名（应形如 <设备>-<机号>-<子设备>-<槽位>）：{channel!r}")
    return "-".join(parts[-2:])


def artifact_name(box_id: str, channel: str, testid: str) -> str:
    """产物名：`<box_id>__<短通道>__t<testid>.ndjson.gz`。
    ★ **盒标识写进文件名**：`testid` 会重复（同批启动的通道会共用），跨边端合并时
      `(box_id, channel, testid)` 才唯一 —— 名字里就得看得见。
    """
    return (f"{_safe_token('box_id', box_id)}__{short_channel(channel)}__"
            f"t{_safe_token('testid', testid)}.ndjson.gz")


def _bucket_channel_testid(bucket: Path) -> tuple:
    """从桶路径拆出 (channel 全名, testid) —— 形状校验**复用 `td_ingest._bucket_key`**（唯一出处）。"""
    channel, testid, _nums = T._bucket_key(Path(bucket))
    return channel, testid


# ── 圈号：工步方向序列重算，落在 steps.csv 的 seqid 区间上 ──────────────────────────

def _steps_rows(bucket) -> list:
    """读桶里的 `steps.csv`（工步层）。读不出/一行都没有 → `TdError`（没有它就没有绝对圈号）。"""
    p = Path(bucket) / "steps.csv"
    if not p.is_file():
        raise TdError(f"桶里没有 steps.csv：{p} —— 圈号按工步方向序列重算，"
                      f"没有工步表就定不了绝对圈号（不许拿明细 cycleid 凑）")
    try:
        with open(p, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError as exc:
        raise TdError(f"steps.csv 读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
    if not rows:
        raise TdError(f"steps.csv 一行都没有：{p} —— 没有工步序列就算不出圈号")
    return rows


def _step_seqid_ranges(steps_rows: list) -> list:
    """工步表的落位区间：`[(startseqid, endseqid, 该行在 steps_rows 里的下标), …]`。

    ★ 为什么靠 `seqid` 区间而不是 `(stepid, cycleid)`：区间是工步表**自己写的**
      "这一步覆盖哪几行明细"，切片/断号/某一步没落点都天然吃得下；而 `stepid` 会重复
      （同一模板步在每个循环里都出现）、`cycleid` 还比明细大 1 —— 拿它们拼键等于再养一套口径。
    · 空工步（`startseqid > endseqid`，设备没落点）不覆盖任何行，但**仍在方向序列里**参与圈号。
    · 区间重叠/倒序 → `TdError`：行序落位有歧义，圈号会串，宁可不出。
    """
    out = []
    for n, r in enumerate(steps_rows, 1):
        a, b = _int_cell(r, "startseqid", n), _int_cell(r, "endseqid", n)
        if a > b:
            continue
        if out and a <= out[-1][1]:
            raise TdError(f"steps.csv 第 {n} 行的区间与前一步重叠/倒序（{(out[-1][0], out[-1][1])} "
                          f"→ {(a, b)}）：明细行该落哪一步有歧义，圈号会串")
        out.append((a, b, n - 1))
    if not out:
        raise TdError("steps.csv 里没有任何有效区间（startseqid/endseqid 全是空的）："
                      "明细行落不到工步上，圈号无从谈起")
    return out


def cycle_no_of_rows(rows: list, steps_rows: list | None = None) -> list:
    """逐行给出**绝对**圈号（人话口径，第 1 圈起）—— 与 `probe` 的圈号规则同一套。

    规则（`probe.assign_cycle_index`，项目里唯独一处）：新的一圈起于"领头方向"的工步
    （本项目这套是 `dc` 放电步），且此后已经出现过反方向（`cc`）的工步；`rest` 透明。
    ★ 绝对性靠 `steps_rows`：把每行按 `seqid` 落进 `steps.csv` 的 `[startseqid, endseqid]`，
      取那一步重算出来的圈号 —— 明细是整桶的**尾部切片**时，这一步不能省：只按明细重算
      得到的是"本段第几圈"（真夹具 13,436 行会算成 1..15），而真值是 **64..78**。
    ★ 不给工步表就**抛 `TdError`**：那种情况下算出来的数在整桶上看着对、在切片上悄悄错，
      正是本项目最怕的"从结果上看不出来"。
    """
    if not steps_rows:
        raise TdError("cycle_no_of_rows 需要工步表（steps.csv 的行）才能给出**绝对**圈号："
                      "只按明细重算得到的是「本段第几圈」，切片上会整体少一个偏移"
                      "（真夹具会算成 1..15，真值是 64..78）—— 不许猜")
    idx = probe.cycle_index_of(steps_rows)
    if idx is None:
        raise TdError("工步序列切不出合格的圈块（probe.cycle_index_of 返回 None，"
                      "意味着某些步块缺了充/放的一半）：这份桶的圈号口径不成立 —— "
                      "宁可不出，也不出一份分错圈的数据")
    ranges = _step_seqid_ranges(steps_rows)
    out = []
    j = 0
    prev = None
    for n, r in enumerate(rows, 1):
        s = _int_cell(r, "seqid", n)
        if prev is not None and s <= prev:
            raise TdError(f"第 {n} 行的 seqid={s} 不是递增（上一行 {prev}）："
                          f"落位靠 seqid，乱序/重复就会串圈（桶里 detail.csv 该是连续的）")
        prev = s
        while j < len(ranges) and ranges[j][1] < s:
            j += 1
        if j >= len(ranges) or not (ranges[j][0] <= s <= ranges[j][1]):
            raise TdError(f"第 {n} 行（seqid={s}）落不进 steps.csv 的任何工步区间："
                          f"工步表与明细对不上（steps.csv 是旧的？）—— 圈号无从谈起")
        out.append(idx[ranges[j][2]])
    return out


# ── 产物字节：列固定、数字是数字、gzip 头可重放 ────────────────────────────────────

def _points(rows: list, ts: list, cycles: list) -> list:
    """合成逐点行（列顺序 = `COLUMNS`，数值保持数字类型）。"""
    if not (len(rows) == len(ts) == len(cycles)):
        raise TdError(f"行数对不上（明细 {len(rows)} / 主键 {len(ts)} / 圈号 {len(cycles)}）："
                      f"只可能是内部错，不许截断成「能用」的那部分")
    out = []
    for i, (r, t, c) in enumerate(zip(rows, ts, cycles), 1):
        out.append({
            "seqid": _int_cell(r, "seqid", i),
            "ts": int(t),
            "cycle_no": int(c),
            "stepid": _int_cell(r, "stepid", i),
            "cycleid": _int_cell(r, "cycleid", i),
            "steptype": str(r.get("steptype") or "").strip(),
            "testtime": _int_cell(r, "testtime", i),
            "volt": _float_cell(r, "volt", i),
            "curr": _float_cell(r, "curr", i),
            "cap": _float_cell(r, "cap", i),
            "eng": _float_cell(r, "eng", i),
            "cpu": _float_cell(r, "CPU", i),
        })
    return out


def _ndjson_gz_bytes(points: list) -> bytes:
    """逐点 JSON 压成 gzip。★ 字节可重放的三个条件：`mtime=0`、不写文件名、压缩级别写死。"""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as gz:
        for p in points:
            gz.write((json.dumps(p, ensure_ascii=False, separators=(",", ":")) + "\n")
                     .encode("utf-8"))
    return buf.getvalue()


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    """先写临时文件再 `os.replace` —— 别让"写了一半的产物"看着像成品（掉电/杀进程时尤其）。"""
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        os.replace(tmp, p)
    except OSError as exc:
        raise TdError(f"写不进去（{p}）：{type(exc).__name__}: {exc}") from exc


# ── 来源：manifest.jsonl 那一行（parser_version / collected_at 跟着数据走） ────────

def _manifest_row(bucket, channel: str, testid: str) -> dict | None:
    """在数据目录的 `manifest.jsonl` 里找这个桶那一行；**同 key 取最后一行**（= 最新）。

    ★ 桶不在索引里 → 返回 None，由调用方**大声报错**：`parser_version`/`collected_at` 是
      产物的"出身"，来源不明时不许导一份自描述不起来的产物。
    ★ 索引里有**读不出来的行** → `TdError`（与 `td_ingest.ledger_load` 同一态度：索引坏了
      不许当空/少几条处理）。⚠ 显示侧（`console` / `make_share`）是"坏行跳过"—— 那是为了
      界面别被一行脏数据搞崩；**交出去的产物**要的是"出身说得清"，两者有意不同。
    ★ 顺手核对那一行的 `dir` 尾部（`channel=…/testid=…`）—— 对不上说明拿到的是**别的桶**的
      记录，宁可报错。
    """
    p = Path(bucket).parent.parent / "manifest.jsonl"
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise TdError(f"manifest.jsonl 读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
    hit = None
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:
            raise TdError(f"manifest.jsonl 第 {n} 行不是合法 JSON（{p}）：{exc}") from exc
        if not isinstance(rec, dict):
            continue
        if str(rec.get("channel") or "") == channel and str(rec.get("testid") or "") == testid:
            hit = rec
    if hit is None:
        return None
    d = str(hit.get("dir") or "").replace("\\", "/")
    segs = [s for s in d.split("/") if s]
    if len(segs) >= 2 and segs[-2].startswith("channel=") and segs[-1].startswith("testid="):
        if segs[-2:] != [f"channel={channel}", f"testid={testid}"]:
            raise TdError(f"manifest.jsonl 里 (channel={channel}, testid={testid}) 那一行的 dir "
                          f"指向别的桶：{d} —— 出处对不上，不许拿它当这个桶的出身")
    return hit


# ── catalog.jsonl：按 key 覆盖那一行 ──────────────────────────────────────────────

def _catalog_upsert(path, record: dict) -> list:
    """把一条记录写进 `catalog.jsonl`：**同 key 覆盖那一行**，别的行原样保留。

    ★ 不是无条件追加：同一个桶导两次就多一行"同一个 key、不同时间"的记录，合并方要靠
      key 去重，等于把"哪个才是最新"这个坑留给别人。
    ★ 读不出来（坏行 / 不是对象 / 没有 key）→ `TdError`：当空索引处理会把别人导过的
      记录悄悄抹掉，而且从结果上看不出来。
    """
    p = Path(path)
    rows: list = []
    if p.exists():
        try:
            raw = p.read_text(encoding="utf-8")
        except OSError as exc:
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
            rows.append(rec)
    for i, rec in enumerate(rows):
        if rec.get("key") == record["key"]:
            rows[i] = record           # ★ 覆盖那一行（位置不动：谁先导谁在前）
            break
    else:
        rows.append(record)
    data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")
    _write_bytes_atomic(p, data)
    return rows


# ── 入口：一个桶 → 三份产物 ──────────────────────────────────────────────────────

def export_bucket(bucket, out_dir, box_id: str) -> dict:
    """把一个桶导成"交得出去的那份"；返回 `{key, file, meta_file, rows, sha256, …}`。

    顺序：拆桶名 → 读明细（`td_ingest.bucket_rows`，seqid 必须连续）→ **空桶当场拒** →
    读工步表 → 算圈号（绝对值）→ 算主键 ts → 找 manifest 那一行（出身）→ 写 `ndjson.gz`
    → 写 `meta.json` → 按 key 覆盖 `catalog.jsonl`。
    ★ 任何一步不成立都抛 `TdError`，**一份产物都不落盘**（宁可没有，也不要一份看着像成品的错数据）。
    """
    bucket = Path(bucket).resolve()
    out_dir = Path(out_dir)
    channel, testid = _bucket_channel_testid(bucket)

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
    _catalog_upsert(out_dir / "catalog.jsonl", rec)

    return {"key": rec["key"], "file": name, "meta_file": meta_name, "rows": len(points),
            "sha256": sha, "out_dir": str(out_dir), "exported_at": exported_at,
            "short_channel": short_channel(channel), "exporter_version": EXPORTER_VERSION}


def main(argv=None) -> int:
    """命令行入口：导一个桶，最后打印**一行 JSON**（失败走 stderr、rc=1）。"""
    ap = argparse.ArgumentParser(
        description="把一个桶导出成自描述 ndjson.gz（+ 同名 meta.json + catalog.jsonl）")
    ap.add_argument("--bucket", required=True, help="桶目录（…/channel=<全名>/testid=<号>）")
    ap.add_argument("--out", required=True, help="产物目录（catalog.jsonl 也写在这里）")
    ap.add_argument("--box-id", default=T.DEFAULT_BOX_ID,
                    help=f"盒标识（默认取环境变量 BOX_ID，否则 {T.DEFAULT_BOX_ID}）")
    a = ap.parse_args(argv)
    try:
        stat = export_bucket(a.bucket, a.out, a.box_id)
    except TdError as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(stat, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
