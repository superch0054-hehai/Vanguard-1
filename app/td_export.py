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

★ **catalog.jsonl 的写账有进程锁**（`out_dir/catalog.lock`，见 `_catalog_lock`）：
  它的更新是"读全量 → 改一行 → 重写"，不是原子的。每晚 `--all`（cron）与手动 `--bucket`
  同时跑，后写完的那个会把别人刚记的账整段覆盖掉 —— 而且**从结果上看不出来**。
  锁只覆盖**写账那一段**（读桶 / 算指标 / 写产物都在锁外，慢活不挡别人）。

★ **本文件只有一种失败方式：抛 `TdError`**（桶没有明细行 / steps.csv 缺失或与明细对不上 /
  manifest 里没有这个桶 / catalog 读不出来 …）。不做任何"算不出来就少写一列"的静默降级 ——
  本项目最贵的教训都是"从结果上看不出来"那一类。

CLI（三种用法）：

    # 单桶
    python3 td_export.py --bucket ~/batterylab/data/channel=27-188-10-4/testid=266 \
                         --out ~/batterylab/export --box-id box-ty1200

    # 全量（扫 data-dir 下所有 channel=*/testid=*/；单个桶失败不中断其他桶）
    python3 td_export.py --all --data-dir ~/batterylab/data --out <共享目录>/导出 --box-id box-ty1200

    # 三方对账（ndjson.gz 行数 ↔ 库里 COUNT(*) ↔ 桶里 detail.csv 行数；全量覆盖的桶再做四指标）
    python3 td_export.py --check --out <共享目录>/导出 \
                         --base http://127.0.0.1:6041 --user root --password-file td.env

    # --check 的三态：ok / skipped_not_ingested（catalog 有、库里还没灌 —— 不算错）
    # / failed。要"库必须跟得上"就加 --strict（skip 也算失败）；只看几个 key 用 --keys a,b。
    python3 td_export.py --check --out <共享目录>/导出 --password-file td.env \
                         --strict --keys 'box-ty1200|27-188-10-4|266'
    """

import argparse
import contextlib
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

EXPORTER_VERSION = "td_export-2"
"""产物口径的版本号（跟着数据走）。**改了列 / 主键 / 圈号 / 单位就改它** —— 合并方靠它对账。

★ td_export-2（2026-10-19 终审）：`units` 标签**改回如实写原始单位**（A / Ah / Wh）——
  值是原样带出的（桶里 detail.csv 就是 A / Ah / Wh），标签却写着 mA / mAh / mWh + "×1000"
  的"换算后"名字，等于给中心一份自相矛盾的契约。**数值一个字节没动**，所以 `ndjson.gz`
  的 sha256 与 td_export-1 完全相同（10-4/266 实测 `0221905b…15f1`）—— 这也说明这次改的是标签。
"""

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
    "curr": "A（原始；×1000 = mA；充电为正、放电为负）",
    "cap": "Ah（原始；×1000 = mAh；**工步内累计**，算某圈要按圈求和）",
    "eng": "Wh（原始；×1000 = mWh；工步内累计）",
    "volt": "V",
    "testtime": "ms（工步内相对毫秒、每工步归零 —— 77% 重复，**不能当键**）",
    "dcir": "mΩ（DCIR 不在本表里，见桶里 steps.csv 的 dcir 列）",
    "cpu": "设备上报的 CPU 值（协议未写明单位，原样带出）",
}
"""各列的**真实单位**（★ 2026-10-19 终审修的：这里写的是**原值**的单位，不是换算后的）。

★ 为什么不写 mA / mAh / mWh：这份表里的 `curr/cap/eng` 与桶里 `detail.csv` **逐行相等**，
  而原始值就是 **A / Ah / Wh**（协议文档 v1.19 的写法；`probe.CAP_TO_MAH = 1000` 就是那个换算，
  实测对照过 BTSDA 导出）。标签写成 mAh 会让"拿文件去合并/复算"的一方整体差 1000 倍，
  而且**从数字上看不出来** —— 这是给中心的契约文件，最不能错的一处。
★ 页面/报告里显示的 mAh / mA 是 ×1000 **之后**的值（那边口径不变）；本文件一律给原始值。
"""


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

def _try_create_lock(path: Path) -> bool:
    """用 `O_CREAT|O_EXCL` 原子创建锁文件并写入本进程 pid。已存在 → False（不抛）。"""
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError as exc:
        raise TdError(f"锁文件建不出来（{path}）：{type(exc).__name__}: {exc}") from exc
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
    finally:
        # ★ 必须立刻关闭：Windows 上打开着的文件删不掉，finally 里的 unlink 会失败。
        os.close(fd)
    return True


def _read_lock_pid(path: Path) -> int | None:
    """读锁文件里的 pid。读不到/不是整数 → None（视为"没有可解析的 pid"）。"""
    try:
        return int(Path(path).read_text(encoding="utf-8").strip())
    except (OSError, ValueError, TypeError):
        return None


def _pid_alive(pid) -> bool:
    """pid 还活着吗（只探测、无副作用）。

    ★ 判据与 `collector._pid_alive` 同一套（那边是更早的出处；本文件独立可跑，所以不 import）：
      · Linux（盒子）`os.kill(pid, 0)` 语义正确：`PermissionError` 说明进程在（只是不是我的）。
      · Windows 不能用 `os.kill(pid, 0)`：它问的是"还能不能开句柄"，父进程没回收的**已结束**
        进程照样报活着（2026-10-16 console.py 踩过）⇒ 走 OpenProcess + GetExitCodeProcess
        （STILL_ACTIVE=259）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        _SYNCHRONIZE = 0x00100000
        _STILL_ACTIVE = 259
        _ERROR_ACCESS_DENIED = 5
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        ctypes.set_last_error(0)
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if not h:
            # ★ 拒绝访问 = 进程在、只是跨用户不让我开 → 视为活着（别抢活锁）；
            #   无效参数（进程真的没了）才是 False。
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _catalog_lock(out_dir):
    """`catalog.jsonl` 的**读-改-写**互斥：同一时刻只许一个进程写这份索引。

    锁 = `<out_dir>/catalog.lock`（`O_EXCL` 创建、内容写 pid、正常结束 unlink）。
    ★ 已存在时**按持有者 pid 判活**（不看时间，与 `collector._bucket_lock` 同一思路）：
      活着 → `TdError`；已死 / 读不出（上次崩在写 pid 之前）→ 视为陈旧锁，清理后**重试一次**；
      仍抢不到 → `TdError`。**不许等、不许静默跳过** —— 少写一条账就是"丢别人的账"。
    ★ `finally` 只在锁里仍是**本进程的 pid** 时才删：万一锁被别人清掉后又拿走，
      这里 unlink 会把别人的锁删掉，两个进程就同时写账了。
    """
    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TdError(f"输出目录建不出来（{out_dir}）：{type(exc).__name__}: {exc}") from exc
    lock = out_dir / "catalog.lock"
    if not _try_create_lock(lock):
        held = _read_lock_pid(lock)
        if held is not None and _pid_alive(held):
            raise TdError(f"catalog 正在被另一个进程写（pid {held}），稍后重试")
        # ★ pid 已死 / 读不出 ⇒ 陈旧锁。清理后只重试一次：再抢不到说明确实有人在写。
        try:
            os.unlink(lock)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise TdError(f"陈旧锁清不掉（{lock}）：{type(exc).__name__}: {exc}") from exc
        if not _try_create_lock(lock):
            again = _read_lock_pid(lock)
            raise TdError(f"catalog 正在被另一个进程写（pid {again if again is not None else '?'}），"
                          f"稍后重试")
    try:
        yield
    finally:
        if _read_lock_pid(lock) == os.getpid():
            try:
                os.unlink(lock)
            except FileNotFoundError:
                pass


def _catalog_upsert(path, record: dict) -> list:
    """把一条记录写进 `catalog.jsonl`：**同 key 覆盖那一行**，别的行原样保留。

    ★ 不是无条件追加：同一个桶导两次就多一行"同一个 key、不同时间"的记录，合并方要靠
      key 去重，等于把"哪个才是最新"这个坑留给别人。
    ★ 读不出来（坏行 / 不是对象 / 没有 key）→ `TdError`：当空索引处理会把别人导过的
      记录悄悄抹掉，而且从结果上看不出来。
    ★ 本函数**自己不拿锁**：读-改-写不是原子的，调用方必须持有 `_catalog_lock`
      （见 `export_bucket`）；只读的 `--check` 不用锁。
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


def main(argv=None) -> int:
    """命令行入口：单桶导出 / 批量导出 / 三方对账。最后打印**一行 JSON 汇总**。

    退出码：`--all` 有任一桶失败 → 1；`--check` 有任一 key 不一致/查不了 → 1
    （默认**不含**「未入库」，它们记 `skipped_not_ingested`；`--strict` 时 `strict_failed`
    把它们也算进去，rc 只看 `strict_failed`）；参数错误由 argparse 给 2；成功 0。
    """
    ap = argparse.ArgumentParser(
        description="桶 → 自描述 ndjson.gz（+ meta.json + catalog.jsonl）；--all 批量；--check 三方对账")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--bucket", help="桶目录（…/channel=<全名>/testid=<号>）")
    g.add_argument("--all", action="store_true", help="扫 --data-dir 下所有桶逐个导出")
    g.add_argument("--check", action="store_true", help="对 --out 下已导出的 key 做三方对账")
    ap.add_argument("--out", required=True, help="产物目录（catalog.jsonl 也在这里）")
    ap.add_argument("--data-dir", default=None,
                    help="--all 的数据目录（含 channel=*/testid=*/）；--check 时可选，用于找不到源桶时兜底")
    ap.add_argument("--box-id", default=T.DEFAULT_BOX_ID,
                    help=f"盒标识（默认取环境变量 BOX_ID，否则 {T.DEFAULT_BOX_ID}）")
    ap.add_argument("--base", default="http://127.0.0.1:6041",
                    help="--check 的 taosAdapter 地址")
    ap.add_argument("--user", default="root", help="--check 的库用户")
    ap.add_argument("--password", default=None,
                    help="--check 的口令（会进 ps/历史 —— 优先用 --password-file）")
    ap.add_argument("--password-file", default=None,
                    help="--check 从文件读口令（td.env，形如 TD_PW=…）")
    ap.add_argument("--strict", action="store_true", help="--check 时把「未入库」也算失败")
    ap.add_argument("--keys", default="", help="--check 只对这几个 key（逗号分隔）")
    a = ap.parse_args(argv)

    if a.all:
        if not a.data_dir:
            ap.error("--all 需要 --data-dir（含 channel=*/testid=*/ 的数据根目录）")
        try:
            res = export_all(a.data_dir, a.out, a.box_id)
        except TdError as exc:
            print(f"批量导出失败：{exc}", file=sys.stderr)
            return 1
        for e in res["errors"]:
            print(f"导出失败（{e['bucket']}）：{e['error']}", file=sys.stderr)
        for r in res["results"]:
            print(json.dumps(r, ensure_ascii=False))
        print(json.dumps({"mode": "all", "ok": res["ok"], "failed": res["failed"],
                          "out": res["out"]}, ensure_ascii=False))
        return 1 if res["failed"] else 0

    if a.check:
        pw = a.password
        if not pw and a.password_file:
            try:
                pw = T.read_password_file(a.password_file)
            except TdError as exc:
                print(f"对账失败：{exc}", file=sys.stderr)
                return 1
        if not pw:
            ap.error("--check 需要 --password 或 --password-file")
        try:
            res = check_export(a.out, a.base, a.user, pw, data_dir=a.data_dir,
                               strict=a.strict,
                               keys=[k.strip() for k in a.keys.split(",") if k.strip()])
        except TdError as exc:
            print(f"对账失败：{exc}", file=sys.stderr)
            return 1
        for r in res["results"]:
            print(json.dumps(r, ensure_ascii=False))
        for r in res["results"]:
            if not r.get("ok"):
                print(f"对账不一致（{r.get('key')}）：" + "；".join(r.get("diffs") or []),
                      file=sys.stderr)
        print(json.dumps({"mode": "check", "ok": res["ok"],
                          "skipped_not_ingested": res["skipped_not_ingested"],
                          "stale_export": res["stale_export"],
                          "failed": res["failed"], "strict_failed": res["strict_failed"],
                          "strict": res["strict"],
                          "out": res["out"]}, ensure_ascii=False))
        return 1 if res["strict_failed"] else 0

    try:
        stat = export_bucket(a.bucket, a.out, a.box_id)
    except TdError as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(stat, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
