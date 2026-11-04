#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""td_health —— TDengine 边端**只读巡检**：通不通 / 库参数 / 超表 TAG / 每个 key 的水位 / 磁盘。

为什么要有它（项目宗旨第 1、3、4 条）：
  · 数据是长期资产，程序只是维护者 —— 「数据到哪了、延迟多久、参数对不对、盘还够不够」
    必须**一眼看得出来**，而不是等人去翻日志；
  · 现有 `td_export.py --check` 只对账**文件侧**（导出产物 ↔ 库 ↔ 桶），
    库里侧的库参数、保留策略、水位与磁盘没有出口 —— 这个工具补的就是那一层；
  · 只读：**只发 SELECT / SHOW / DESCRIBE**。任何写操作（CREATE / INSERT / DROP / ALTER …）
    都不在这个文件里出现，也不允许以后加进来。

检查项（顺序执行；连不上就停，不再往下猜）：
  1. **通**：`SELECT SERVER_VERSION()`（复用 `td_ingest.rest_sql` —— 连不上 / HTTP 错 /
     `code != 0` 一律抛 `TdError`，不许静默）；
  2. **库参数**：`SHOW CREATE DATABASE <db>` → `KEEP / DURATION / PRECISION / VGROUPS / CACHEMODEL`；
     ★ 真机返回是**两列** `[[库名, "CREATE DATABASE …"]]`（2026-10-19 实测），所以建库语句
     要在**第 0 行的所有单元格**里找 `CREATE DATABASE`（不许死盯第 1 格，否则整排参数读成 None
     并误报一堆 warning）；`KEEP` 解析成天数（`3650d` 与 `3650d,3650d,3650d` 都认，后者取第一个）；
     `KEEP < --keep-min-days` 或 `PRECISION != ms` → warning；
  3. **超表与 TAG**：`DESCRIBE <db>.points`，`note == TAG` 的列名全部列出；表不存在 → error；
  4. **每个 key 的水位**：key 来自台账里 `state=done` 且 `subtable` 非空的记录（台账读法照抄
     `td_ingest.ledger_load`，不另造格式）；`SELECT COUNT(*), FIRST(ts), LAST(ts)` 一次拿三个值；
     台账里 `bucket` 路径存在时再用 `td_ingest.bucket_rows` 算桶行数并与之对账；
     ★ 滞后只看**还在跑**的测试：桶里 `progress.json.finished` 为 `False` 且
     `lag > --lag-warn-h` → warning；`True`（已结束）→ 不按滞后判，人读写「（已结束，不按滞后判）」；
     读不到（老桶无标记）→ 只给 `INFO`（仅参考），**不计 warning**；
     `rows_bucket != rows_db` → warning；
  5. **磁盘**：`--data-dir` 所在盘 `shutil.disk_usage` 的**已用比例**，`已用 ≥ --disk-warn-pct` → warning
     （语义是"盘快满了才叫"；「可用低于阈值」正好反了 —— 2026-10-19 真机 66% 可用被误报过）；
  6. **汇总**：`{"ok", "server_version", "db_options", "tags", "keys", "disk",
     "warnings", "errors", "info"}`；退出码 = 有任何 warning/error → 1，全好 → 0；
     人读只把 warning/error 印在**末尾汇总段**，分类行只给状态前缀与数值（不重复印第二遍）。

★ **时间口径写死 UTC+8**（与 `td_ingest.TZ_OFFSET` 同一个出处）：`FIRST(ts)/LAST(ts)` 可能是
  数字（毫秒）也可能是 REST 默认的 UTC ISO 串（`…Z`）—— 两种都认，但**显示**一律换算成
  盒子本地（+8）的 `YYYY-MM-DD HH:MM`，不跟着运行机器的时区变（否则同一份数据在两台机器上
  会显示成两个时间，而且从结果上看不出来）。
★ `FIRST(ts)/LAST(ts)` 解析不了时**只把该 key 记 error**（`errors` 里点名 key），**绝不让整工具崩** ——
  一颗坏数据不该让其余 key 的巡检结果全丢掉。
★ 所有失败都是"大声报错"：查不到就进 `errors`（rc=1），不降级成"看起来正常"。

CLI：

    python3 td_health.py                       # 人读多行
    python3 td_health.py --json                # 单个 JSON 对象
    python3 td_health.py --password-file td.env --data-dir ~/batterylab/data \
                         --ledger ~/batterylab/td_ledger.json
    python3 td_health.py --keep-min-days 3650 --lag-warn-h 24 --disk-warn-pct 85
"""

import argparse
import datetime
import json
import math
import re
import shutil
import sys
import time
from pathlib import Path

import paths

import td_ingest as T
import probe                     # ★ 只为复用 bucket_finished（progress.json.finished 的唯一出处）
from td_ingest import TdError

DEFAULT_KEEP_MIN_DAYS = 3650
DEFAULT_LAG_WARN_H = 24.0
DEFAULT_DISK_WARN_PCT = 85.0


# ── 解析小工具：口径只在这里写一次 ────────────────────────────────────────────────────────

def _safe_ident(value, what: str) -> str:
    """库/子表名拼进 SQL 前的检查：不许空、空白或反引号。

    ★ 台账是本地 JSON，但子表名会被拼进 SQL —— 这里不是"防注入的战场"，只是不让一个
      坏名字把整条巡检变成一条看不懂的语法错误。
    """
    s = str(value or "").strip()
    if not s or "`" in s or any(ch.isspace() for ch in s):
        raise TdError(f"{what} 不合法：{value!r}（不许空、空白或反引号）")
    return s


def _first_cell(data, what: str):
    """从 `rest_sql` 的 data 里取**第一行第一列**；形状不对 → TdError。

    ★ 只给"确定只有一个值"的查询用（如 `SELECT SERVER_VERSION()`）。
      `SHOW CREATE DATABASE` **不许**用它 —— 真机返回两列（见 `_create_statement`）。
    """
    try:
        value = data[0][0]
    except (IndexError, TypeError) as exc:
        raise TdError(f"{what} 的结果读不出来：{data!r}") from exc
    if value is None:
        raise TdError(f"{what} 返回空值：{data!r}")
    return value


def _create_statement(data) -> str:
    """`SHOW CREATE DATABASE` 的返回 → 建库语句字符串。

    ★ 真机实测（2026-10-19）：返回是**两列** `[['batterylab', "CREATE DATABASE `batterylab` …"]]`
      —— 建库语句在 **`data[0][1]`**。所以这里在**第 0 行的所有单元格**里找第一个含
      `CREATE DATABASE` 的字符串，不许死盯某一列（盯 `data[0][0]` 只能拿到库名，
      于是 KEEP/PRECISION/VGROUPS/CACHEMODEL 全部读成 None、真机上误报三条 warning）。
    找不到 → TdError（宁可报错，也不拿库名去解析参数）。
    """
    try:
        row = data[0]
    except (IndexError, TypeError) as exc:
        raise TdError(f"SHOW CREATE DATABASE 的结果读不出来：{data!r}") from exc
    if not isinstance(row, (list, tuple)):
        raise TdError(f"SHOW CREATE DATABASE 的第一行不是单元格列表：{data!r}")
    for cell in row:
        if isinstance(cell, str) and "CREATE DATABASE" in cell.upper():
            return cell
    raise TdError(f"SHOW CREATE DATABASE 的返回里找不到 CREATE DATABASE 语句：{data!r}")


def _as_int(value, what: str) -> int:
    """COUNT(*) 一类的整数：认 int / 整数值 float / 数字串；其余 → TdError。"""
    if isinstance(value, bool):
        raise TdError(f"{what} 不是整数：{value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise TdError(f"{what} 不是整数：{value!r}")
        return int(value)
    s = str(value).strip()
    try:
        return int(s)
    except ValueError:
        pass
    try:
        f = float(s)
    except ValueError as exc:
        raise TdError(f"{what} 不是整数：{value!r}") from exc
    if not math.isfinite(f) or not f.is_integer():
        raise TdError(f"{what} 不是整数：{value!r}")
    return int(f)


def parse_ts_ms(value, what: str = "ts") -> int:
    """`FIRST(ts)` / `LAST(ts)` → 毫秒 epoch。数字与字符串**都认**；解析不了 → TdError。

    认的形状（真机 REST 默认是第一种字符串）：
      · `2026-09-28T13:50:01.000Z`（UTC，REST 默认）
      · `2026-09-28T21:50:01.000+08:00`（带 `?tz=Asia/Shanghai` 时）
      · `2026-09-28 21:50:01`（无时区 → 按项目写死的 UTC+8 解释）
      · `1791117924000` / `"1791117924000"`（毫秒整数）
    ★ 无时区串按 UTC+8 解释，与 `td_ingest.TZ_OFFSET` 同一口径 —— 不跟着运行机器的 TZ 变。
    """
    if isinstance(value, bool):
        raise TdError(f"{what} 读不出来（布尔值）：{value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TdError(f"{what} 读不出来（非有限数）：{value!r}")
        return int(round(value))
    s = str(value).strip()
    if not s:
        raise TdError(f"{what} 读不出来（空字符串）")
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        f = float(s)
        if not math.isfinite(f):
            raise TdError(f"{what} 读不出来（非有限数）：{value!r}")
        return int(round(f))
    text = s
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError as exc:
        raise TdError(f"{what} 读不出来：{value!r}（认毫秒整数或 ISO 时间串）") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone(T.TZ_OFFSET))
    try:
        return int(round(dt.timestamp() * 1000))
    except (OverflowError, OSError, ValueError) as exc:
        raise TdError(f"{what} 换算成毫秒失败：{value!r}（{type(exc).__name__}: {exc}）") from exc


def fmt_ms(ms) -> str:
    """毫秒 epoch → 盒子本地（写死 UTC+8）的 `YYYY-MM-DD HH:MM`。

    ★ 不跟运行机器的时区走：同一个 `last_ts` 在两台机器上必须显示成同一个时间
      （项目宗旨第 4 条「时间戳统一」）。
    """
    dt = datetime.datetime.fromtimestamp(int(ms) / 1000.0,
                                          tz=datetime.timezone(T.TZ_OFFSET))
    return dt.strftime("%Y-%m-%d %H:%M")


def keep_days(value):
    """`KEEP` 值 → 天数；`3650d,3650d,3650d` 取**第一个**分量。

    认 `d`（天，缺省）/ `h`（小时）/ `m`（分钟）/ `s`（秒）后缀与纯数字（按天）。
    解析不了 → `None`（调用方负责发 warning，不在这里猜一个默认值）。
    """
    raw = str(value or "").strip().strip("'\"")
    if not raw:
        return None
    first = raw.split(",", 1)[0].strip().strip("'\"")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]?)", first)
    if not m:
        return None
    number = float(m.group(1))
    unit = (m.group(2) or "d").lower()
    factor = {"d": 1.0, "h": 1.0 / 24, "m": 1.0 / 1440, "s": 1.0 / 86400}.get(unit)
    if factor is None:
        return None
    days = number * factor
    return int(days) if float(days).is_integer() else round(days, 4)


def lag_hours(last_ts: int, now_ms: int) -> float:
    """`(now - last_ts) / 3600`，保留 2 位小数（毫秒 → 小时）。

    ★ 单列一个函数是为了让口径只有一处：测试直接钉「30 小时差 = 30.0 小时」，
      改坏这里（比如误用秒/天数）必须当场红。
    """
    return round((int(now_ms) - int(last_ts)) / 3600000.0, 2)


def parse_db_options(ddl: str) -> dict:
    """把 `SHOW CREATE DATABASE` 的长串解析成 `db_options`。

    真机形状（2026-10-19 实录）：
      `CREATE DATABASE `batterylab` BUFFER 64 CACHESIZE 1 CACHEMODEL 'none' COMP 2
       DURATION 10d … PRECISION 'ms' … KEEP 3650d,3650d,3650d … VGROUPS 2 …`
    返回的 5 个键**固定**：keep / duration / precision / vgroups / cachemodel；读不到的写 `None`
    （由调用方发 warning，不在这里悄悄补默认值）。
    """
    text = str(ddl or "")

    def grab(name: str, pattern: str = r"[^\s]+"):
        m = re.search(rf"\b{name}\s+({pattern})", text, re.I)
        return m.group(1).strip().strip("'\"") if m else None

    # KEEP 可能是 `3650d`，也可能是 `3650d,3650d,3650d`（甚至逗号后带空格）
    keep_raw = grab("KEEP", r"[^\s,]+(?:\s*,\s*[^\s,]+)*")
    keep = keep_raw.split(",", 1)[0].strip().strip("'\"") if keep_raw else None
    duration = grab("DURATION")
    precision = grab("PRECISION")
    vgroups_raw = grab("VGROUPS")
    cachemodel = grab("CACHEMODEL")
    vgroups = None
    if vgroups_raw is not None:
        try:
            vgroups = int(vgroups_raw)
        except ValueError:
            vgroups = None
    return {"keep": keep, "duration": duration, "precision": precision,
            "vgroups": vgroups, "cachemodel": cachemodel}


def tag_names(describe_rows) -> list:
    """`DESCRIBE` 的返回行 → tag 列名（`note == TAG`，大小写不敏感）。

    ★ 真机返回四列 `field / type / length / note`；形状不对 → TdError（不猜）。
    """
    tags = []
    for row in describe_rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            raise TdError(f"DESCRIBE 的行不是 field/type/length/note 四列：{row!r}")
        if str(row[3]).strip().upper() == "TAG":
            name = str(row[0]).strip()
            if name:
                tags.append(name)
    return tags


# ── 磁盘 / 导出目录（只读的旁证，不改变 rc 语义） ──────────────────────────────────────────

def _disk_check(data_dir, warn_pct: float, warnings: list, errors: list) -> dict:
    """`--data-dir` 所在盘：总/已用/可用 + `used_pct`；**已用 ≥ 阈值** → warning。

    ★ 阈值语义：`--disk-warn-pct 85` 是「**已用**到 85% 才告警」，不是「可用低于 85% 告警」——
      后者会把"可用 66%（健康）"误报成红（2026-10-19 真机踩过）。
    ★ 目录可能还没建（第一次跑）：往上找到存在的父目录，量的是**它会落在的那块盘**。
    """
    requested = Path(str(data_dir)).expanduser()
    probe_path = requested
    try:
        while not probe_path.exists() and probe_path != probe_path.parent:
            probe_path = probe_path.parent
        usage = shutil.disk_usage(probe_path)
    except OSError as exc:
        errors.append(f"磁盘：查不到 {requested} 所在磁盘的用量"
                      f"（{type(exc).__name__}: {exc}）")
        return {"path": str(requested), "used_pct": None, "free_pct": None, "warn_pct": warn_pct}
    total, used, free = usage.total, usage.used, usage.free
    used_raw = used * 100.0 / total if total else 0.0
    used_pct = round(used_raw, 2)
    free_pct = round(free * 100.0 / total, 2) if total else 0.0
    info = {
        "path": str(probe_path),
        "requested": str(requested),
        "total_gb": round(total / 1024 ** 3, 2),
        "used_gb": round(used / 1024 ** 3, 2),
        "free_gb": round(free / 1024 ** 3, 2),
        "used_pct": used_pct,
        "free_pct": free_pct,
        "warn_pct": warn_pct,
    }
    if used_raw >= warn_pct:
        warnings.append(f"磁盘：{probe_path} 已用 {used_pct}%（达到阈值 {warn_pct}%）")
    return info


def _export_info(out_dir) -> dict:
    """可选的导出目录旁证：`catalog.jsonl` 里有多少条、有哪些 key。

    ★ `--out` 不参与 rc 判定（数据库侧巡检是主角）；读不出来也只记 `error` 字段，
      不因为"可选目录坏了"把整次巡检判红。
    """
    d = Path(str(out_dir)).expanduser()
    info = {"dir": str(d), "catalog_rows": None, "keys": [], "error": None}
    p = d / "catalog.jsonl"
    if not p.is_file():
        return info
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        return info
    keys = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("key"):
            keys.append(str(rec["key"]))
    info["catalog_rows"] = len(keys)
    info["keys"] = sorted(set(keys))
    return info


# ── 单个 key 的水位 ───────────────────────────────────────────────────────────────────────

def _bucket_finished(bucket) -> bool | None:
    """桶里 `progress.json` 的 `finished`（同一口径复用 `probe.bucket_finished`，不另读一份）。

    `True` = 测试已结束（滞后不判）；`False` = 还在跑（按 `--lag-warn-h` 判）；
    `None` = 桶不在 / 老桶没这个标记 / 读不出来（只给 `INFO`，仅参考）。
    """
    if not bucket:
        return None
    v = probe.bucket_finished(Path(str(bucket)).expanduser())
    return v if isinstance(v, bool) else None


def _check_key(base: str, user: str, password: str, db: str, key: str, entry: dict,
               now_ms: int, lag_warn_h: float, export_keys=None) -> dict:
    """一个台账 key 的库行数 / 首末 ts / 延迟 / 桶行数对账。**任何解析失败都只记到本 key。**

    返回：`{"key", "subtable", "bucket", "rows_db", "first_ts", "first_time", "last_ts",
    "last_time", "lag_h", "finished", "lag_state", "rows_bucket", "ok",
    "warnings", "errors", "notes"}`。
    ★ `lag_state`：`ok`（无需处理）/ `finished`（滞后但测试已结束，不判）/
      `running`（滞后且还在跑 → warning）/ `unknown`（滞后但看不出是否进行中 → 只记 notes）。
    """
    out = {
        "key": key,
        "subtable": entry.get("subtable"),
        "bucket": entry.get("bucket"),
        "rows_db": None,
        "first_ts": None,
        "first_time": None,
        "last_ts": None,
        "last_time": None,
        "lag_h": None,
        "finished": None,
        "lag_state": None,
        "rows_bucket": None,
        "exported": (key in export_keys) if export_keys is not None else None,
        "ok": True,
        "warnings": [],
        "errors": [],
        "notes": [],
    }

    def warn(msg: str) -> None:
        out["warnings"].append(msg)

    def fail(msg: str) -> None:
        out["errors"].append(msg)

    # ── 库侧：一条 SQL 三个值 ──────────────────────────────────────────────────────────
    try:
        sub = _safe_ident(entry.get("subtable"), "台账 subtable")
        out["subtable"] = sub
        sql = f"SELECT COUNT(*), FIRST(ts), LAST(ts) FROM `{db}`.`{sub}`"
        data = T.rest_sql(base, sql, user, password)
        if not data or not isinstance(data[0], (list, tuple)) or len(data[0]) < 3:
            raise TdError(f"水位查询结果读不出来：{data!r}")
        row = data[0]
        rows_db = _as_int(row[0], "COUNT(*)")
        out["rows_db"] = rows_db
        if rows_db == 0:
            # 台账说 done、库里 0 行：没有 last_ts 可算延迟，但必须让人看见。
            warn(f"{key}：库里 0 行（这份桶还没入库，或曾被清空）")
        else:
            first_ts = parse_ts_ms(row[1], "FIRST(ts)")
            last_ts = parse_ts_ms(row[2], "LAST(ts)")
            if first_ts > last_ts:
                fail(f"{key}：FIRST(ts) 晚于 LAST(ts)（{first_ts} > {last_ts}）—— 水位不可信")
            else:
                out["first_ts"] = first_ts
                out["first_time"] = fmt_ms(first_ts)
                out["last_ts"] = last_ts
                out["last_time"] = fmt_ms(last_ts)
                lag = lag_hours(last_ts, now_ms)
                out["lag_h"] = lag
                if lag > lag_warn_h:
                    # ★ 滞后只对"还在跑"的测试有意义：已结束的测试滞后 500+ 小时是正常的。
                    finished = _bucket_finished(entry.get("bucket"))
                    out["finished"] = finished
                    if finished is True:
                        # 已结束：滞后大是正常的 —— 不告警、也不进 INFO，只在明细行尾说明
                        out["lag_state"] = "finished"
                    elif finished is False:
                        out["lag_state"] = "running"
                        warn(f"{key}：最新 ts 距今 {lag} 小时（阈值 {lag_warn_h} 小时，"
                             f"桶里 finished=false：仍在进行）")
                    else:
                        out["lag_state"] = "unknown"
                        out["notes"].append(
                            f"{key}：最新 ts 距今 {lag} 小时（阈值 {lag_warn_h} 小时），"
                            f"桶里看不出是否进行中（无 finished 标记）—— 仅参考")
                else:
                    out["lag_state"] = "ok"
    except TdError as exc:
        fail(f"{key}：{exc}")
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        # 兜底：任何解析/格式化漏网之鱼都只砸这一个 key，不许整工具崩。
        fail(f"{key}：{type(exc).__name__}: {exc}")

    # ── 桶侧：台账 bucket 路径存在时才算（不存在就不猜） ─────────────────────────────────
    bucket = entry.get("bucket")
    if bucket:
        bp = Path(str(bucket)).expanduser()
        if bp.is_dir():
            try:
                rows_bucket = len(T.bucket_rows(bp))
                out["rows_bucket"] = rows_bucket
                if out["rows_db"] is not None and rows_bucket != out["rows_db"]:
                    diff = out["rows_db"] - rows_bucket
                    warn(f"{key}：桶 {rows_bucket} 行 ≠ 库 {out['rows_db']} 行"
                         f"（差 {abs(diff)} 行）")
            except TdError as exc:
                fail(f"{key}：桶对账失败：{exc}")
            except (OSError, ValueError, TypeError) as exc:
                fail(f"{key}：桶对账失败（{type(exc).__name__}: {exc}）")
        else:
            out["bucket_exists"] = False

    out["ok"] = not out["warnings"] and not out["errors"]
    return out


# ── 主巡检 ───────────────────────────────────────────────────────────────────────────────

def check_health(base: str = "http://127.0.0.1:6041", user: str = "root",
                 password: str = "", db: str = T.DB, data_dir="data",
                 ledger=T.DEFAULT_LEDGER, keep_min_days: float = DEFAULT_KEEP_MIN_DAYS,
                 lag_warn_h: float = DEFAULT_LAG_WARN_H,
                 disk_warn_pct: float = DEFAULT_DISK_WARN_PCT,
                 out=None, now_ms=None) -> dict:
    """跑完六类检查，返回汇总 dict（不打印、不改任何东西）。

    `ok = 没有任何 warning / error`；连不上 taosAdapter 时**立即返回**（errors 非空），
    不再发后续 SQL —— "失败就停，不猜"。
    """
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    db = T._check_db(str(db))
    warnings: list = []
    errors: list = []
    notes: list = []
    summary = {
        "ok": False,
        "base": base,
        "db": db,
        "server_version": None,
        "db_options": {},
        "tags": [],
        "keys": [],
        "disk": {},
        "warnings": warnings,
        "errors": errors,
        "info": notes,
    }
    export = _export_info(out) if out else None
    if export is not None:
        summary["export"] = export

    # ⑤ 磁盘先量（本地操作，与库连通性无关；连不上库时也照样给这一行）
    summary["disk"] = _disk_check(data_dir, disk_warn_pct, warnings, errors)

    # ① 通：失败就停，别再往下猜
    try:
        data = T.rest_sql(base, "SELECT SERVER_VERSION()", user, password)
        summary["server_version"] = str(_first_cell(data, "SERVER_VERSION()"))
    except TdError as exc:
        errors.append(f"连通：{exc}")
        summary["ok"] = False
        return summary

    # ② 库参数（★ 真机两列：建库语句要在整行单元格里找，见 _create_statement）
    try:
        ddl_rows = T.rest_sql(base, f"SHOW CREATE DATABASE {db}", user, password)
        ddl = _create_statement(ddl_rows)
        opts = parse_db_options(str(ddl))
        summary["db_options"] = opts
        days = keep_days(opts.get("keep"))
        if opts.get("keep") is None:
            warnings.append(f"库参数：SHOW CREATE DATABASE 里读不到 KEEP"
                            f"（要求 ≥ {keep_min_days} 天）")
        elif days is None:
            warnings.append(f"库参数：KEEP={opts.get('keep')!r} 解析不出天数"
                            f"（要求 ≥ {keep_min_days} 天）")
        elif days < keep_min_days:
            warnings.append(f"库参数：KEEP={opts.get('keep')}（{days} 天）"
                            f"低于要求 {keep_min_days} 天")
        precision = (opts.get("precision") or "").lower()
        if precision != "ms":
            warnings.append(f"库参数：PRECISION={opts.get('precision')!r}，要求 'ms'"
                            f"（主键 ts 按毫秒设计）")
        if opts.get("vgroups") is None:
            warnings.append("库参数：VGROUPS 读不出来")
    except TdError as exc:
        errors.append(f"库参数：{exc}")

    # ③ 超表与 TAG
    try:
        rows = T.rest_sql(base, f"DESCRIBE {db}.points", user, password)
        tags = tag_names(rows)
        if not tags:
            raise TdError(f"{db}.points 的 DESCRIBE 里没有 note=TAG 的列"
                          f"（返回 {len(rows or [])} 行）—— 超表可能不完整")
        summary["tags"] = tags
    except TdError as exc:
        errors.append(f"超表：{exc}")

    # ④ 每个 key 的水位
    try:
        led = T.ledger_load(ledger)
    except TdError as exc:
        errors.append(f"台账：{exc}")
        led = {}
    export_keys = None
    if export is not None and export.get("catalog_rows") is not None:
        export_keys = set(export.get("keys") or [])
    done = [(k, e) for k, e in sorted(led.items())
            if isinstance(e, dict) and e.get("state") == T.STATE_DONE
            and str(e.get("subtable") or "").strip()]
    for key, entry in done:
        item = _check_key(base, user, password, db, key, entry, now_ms,
                          lag_warn_h, export_keys=export_keys)
        summary["keys"].append(item)
        for w in item["warnings"]:
            warnings.append(w)
        for e in item["errors"]:
            errors.append(e)
        for n in item["notes"]:
            notes.append(n)          # INFO：看得出但不算告警（如老桶看不出是否还在跑的滞后）

    summary["ok"] = not warnings and not errors
    return summary


# ── 人读输出 ─────────────────────────────────────────────────────────────────────────────

def _cat_status(summary: dict, prefix: str, key_items=None) -> str:
    """某一类该用什么前缀：有 error → ERROR、只有 warning → WARN、否则 OK。"""
    if key_items is not None:
        if any(k.get("errors") for k in key_items):
            return "ERROR"
        if any(k.get("warnings") for k in key_items):
            return "WARN"
        return "OK"
    for e in summary.get("errors") or []:
        if str(e).startswith(prefix):
            return "ERROR"
    for w in summary.get("warnings") or []:
        if str(w).startswith(prefix):
            return "WARN"
    return "OK"


def render(summary: dict) -> str:
    """人读多行：分类行只给**状态前缀 + 数值**；warning/error 只印在**末尾汇总段**一遍。

    ★ 去重（2026-10-19 真机反馈）：以前同一条磁盘/库参数 warning 既进分类行、又进汇总段，
      读起来像两条。现在分类行不再复述原因（磁盘行只写已用/可用），原因统一在 `WARN` 行。
    ★ 连不上 taosAdapter 时，库侧那几类**显式写 SKIP（未检查）** —— 不许把"没查"印成 "OK"。
    ★ `INFO` 行（如老桶看不出是否还在跑的滞后）只是提示，**不计入 warnings/errors、不影响 rc**。
    """
    s = summary
    lines = [f"TDengine 只读巡检 · {s.get('base')} · 库 {s.get('db')}"]
    connected = s.get("server_version") is not None

    if connected:
        lines.append(f"OK   连通：SERVER_VERSION = {s['server_version']}")
    else:
        lines.append("ERROR 连通：连不上或查询失败（见下方 errors）")

    if connected:
        o = s.get("db_options") or {}
        lines.append(
            f"{_cat_status(s, '库参数')} 库参数：KEEP={o.get('keep')} DURATION={o.get('duration')} "
            f"PRECISION={o.get('precision')} VGROUPS={o.get('vgroups')} "
            f"CACHEMODEL={o.get('cachemodel')}")
    else:
        lines.append("SKIP  库参数：未检查（连不上 taosAdapter）")

    if connected:
        tags = s.get("tags") or []
        lines.append(f"{_cat_status(s, '超表')} 超表：{s.get('db')}.points，"
                     f"TAG {len(tags)} 个"
                     + (f"（{', '.join(tags)}）" if tags else ""))
    else:
        lines.append("SKIP  超表：未检查（连不上 taosAdapter）")

    keys = s.get("keys") or []
    if connected:
        # ★ 标题行的状态只看**逐 key** 的 warning/error（没逐 key 问题时就是 OK）；
        #   不拿"台账读不出来"之类去升级它 —— 那些有自己的 ERROR 行。
        status = _cat_status(s, "水位", keys)
        lines.append(f"{status} 水位：{len(keys)} 个 key")
        for k in keys:
            st = "ERROR" if k.get("errors") else ("WARN" if k.get("warnings") else "OK")
            rows_db = k.get("rows_db")
            rows_db_s = "?" if rows_db is None else str(rows_db)
            first_t = k.get("first_time") or "—"
            last_t = k.get("last_time") or "—"
            lag = k.get("lag_h")
            lag_s = "未知" if lag is None else f"{lag:.2f} 小时"
            extra = ""
            if k.get("rows_bucket") is not None:
                extra = f"；桶 {k['rows_bucket']} 行"
            if k.get("exported") is not None:
                extra += f"；已导出 {'是' if k['exported'] else '否'}"
            if k.get("lag_state") == "finished":
                # 测试已结束：滞后大是正常的，status 保持 OK，只在行尾说明
                extra += "（已结束，不按滞后判）"
            lines.append(f"{st}     {k.get('key')}：库 {rows_db_s} 行，"
                         f"{first_t} → {last_t}，延迟 {lag_s}{extra}")
    else:
        lines.append("SKIP  水位：未检查（连不上 taosAdapter）")

    d = s.get("disk") or {}
    if d.get("used_pct") is not None:
        lines.append(f"{_cat_status(s, '磁盘')} 磁盘：已用 {d.get('used_pct')}%，"
                     f"可用 {d.get('free_gb')} GB")
    else:
        lines.append("ERROR 磁盘：查不到用量（见下方 errors）")

    e = s.get("export")
    if e:
        if e.get("catalog_rows") is None:
            lines.append(f"OK   导出：{e.get('dir')}（没有 catalog.jsonl）")
        else:
            covered = sum(1 for k in keys if k.get("exported"))
            lines.append(f"OK   导出：{e.get('dir')} catalog {e.get('catalog_rows')} 条"
                         f"（覆盖 {covered}/{len(keys)} 个 key）")

    for n in s.get("info") or []:
        lines.append("INFO  " + str(n))
    for w in s.get("warnings") or []:
        lines.append("WARN  " + str(w))
    for err in s.get("errors") or []:
        lines.append("ERROR " + str(err))
    lines.append(f"汇总：{'通过 ✅' if s.get('ok') else '不通过 ❌'}；"
                 f"warnings={len(s.get('warnings') or [])}，"
                 f"errors={len(s.get('errors') or [])}，"
                 f"info={len(s.get('info') or [])}")
    return "\n".join(lines)


# ── CLI ────────────────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    """命令行入口。退出码：有任何 warning/error → 1；全好 → 0；参数错误由 argparse 给 2。"""
    ap = argparse.ArgumentParser(
        description="TDengine 边端只读巡检（只发 SELECT/SHOW/DESCRIBE，绝不写库）")
    ap.add_argument("--base", default="http://127.0.0.1:6041", help="taosAdapter 地址")
    ap.add_argument("--user", default="root", help="库用户")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--password", default=None,
                   help="口令（会进 ps/历史 —— 优先用 --password-file）")
    g.add_argument("--password-file", default=None,
                   help="从文件读口令（td.env，形如 TD_PW=…）")
    ap.add_argument("--db", default=T.DB, help=f"库名（默认 {T.DB}）")
    ap.add_argument("--data-dir", default=str(paths.DATA_DIR),
                    help="数据根目录（量它所在磁盘的已用/可用空间；目录不存在时量最近的父目录）")
    ap.add_argument("--out", default=None,
                    help="导出目录（可选；只用来在结果里带上 catalog.jsonl 的覆盖情况，不改 rc 语义）")
    ap.add_argument("--ledger", default=T.DEFAULT_LEDGER,
                    help=f"入库台账（JSON；默认 {T.DEFAULT_LEDGER}）")
    ap.add_argument("--keep-min-days", type=float, default=DEFAULT_KEEP_MIN_DAYS,
                    help=f"KEEP 至少多少天（默认 {DEFAULT_KEEP_MIN_DAYS}）")
    ap.add_argument("--lag-warn-h", type=float, default=DEFAULT_LAG_WARN_H,
                    help=f"最新 ts 距今超过多少小时告警（默认 {DEFAULT_LAG_WARN_H:g}）")
    ap.add_argument("--disk-warn-pct", type=float, default=DEFAULT_DISK_WARN_PCT,
                    help=f"磁盘**已用**超过百分之几告警（默认 {DEFAULT_DISK_WARN_PCT:g}）")
    ap.add_argument("--json", action="store_true", help="输出单个 JSON 对象（默认人读多行）")
    a = ap.parse_args(argv)

    pw = a.password
    if not pw and a.password_file:
        try:
            pw = T.read_password_file(a.password_file)
        except TdError as exc:
            if a.json:
                print(json.dumps({"ok": False, "server_version": None, "db_options": {},
                                  "tags": [], "keys": [], "disk": {}, "warnings": [],
                                  "errors": [f"口令：{exc}"]}, ensure_ascii=False))
            else:
                print(f"巡检失败：{exc}", file=sys.stderr)
            return 1
    if not pw:
        ap.error("--password 或 --password-file 必须给一个（命令行里的口令会进 ps/历史）")

    summary = check_health(
        base=a.base, user=a.user, password=pw, db=a.db, data_dir=a.data_dir,
        ledger=a.ledger, keep_min_days=a.keep_min_days, lag_warn_h=a.lag_warn_h,
        disk_warn_pct=a.disk_warn_pct, out=a.out)
    if a.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print(render(summary))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
