#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""td_ingest —— TDengine 边端入库的**纯逻辑 + REST 客户端**（只用标准库，盒子无外网也能跑）。

本文件负责"把桶里的明细点变成能进库的行"这件事里**最容易错、又最看不出错**的那一层：

| 环节 | 规则 | 为什么 |
|---|---|---|
| 主键 | `ts_ms = atime 的秒 ×1000 + 该秒内行序` | 设备只给到秒；`testtime` 是工步内相对毫秒（77% 重复、每工步归零）⇒ 都不能单独当键 |
| 读桶 | 按文件顺序、**校验 `seqid` 连续** | 行序是主键的一部分；断号的文件重放出来是错的，必须当场报错 |
| 写库 | taosAdapter REST（`POST /rest/sql`，Basic 认证） | 零新依赖；`code!=0` / HTTP 错 / 连不上**一律抛 `TdError`**，不许静默 |

★ 为什么主键非这样不可（2026-10-18 实测）：直接拿 `atime×1000` 当键，全量 41,821 行会丢
  2,797 点（6.69%，同秒最多 10 行）；加上"秒内行序"后**零重复、严格单调**（可重放）。
★ **原始 CSV 桶永远是家底，库只是查询层** —— 这里的规则错一点，查询结果看起来照样正常，
  所以每条规则都有 `selftest_tdengine.py` 里的断言钉着（真样品 13,436 行 + 假 taosAdapter）。
★ 亚秒位是**行序**、不是采样时刻；`atime` 按**写死的 UTC+8**（`TZ_OFFSET`）换算成 epoch、
  不跟着运行机器的时区变 —— 这两条口径都要跟着数据走（见 `AGENTS.md` §五之二）。
★ `atime` 的**写法**复用 `probe._parse_atime`（空格/点两种时间分隔都认；项目里的唯一出处），
  但解析失败一律抛 `TdError`；同秒计数按**解析出的秒**，等价写法不会各算各的行序而撞键。

★ 落库那一层（`ensure_schema` / `subtable_name` / `ingest`）**只做三件事**：建库建表、按
  `BATCH_ROWS` 分批 INSERT、把"这个桶的这份字节已经灌过"记进哈希台账。口径与边界：
  · 子表名带盒标识（`<box>_ch_27_188_10_4_t266`），TAG 六项 = 盒 + 通道四段 + testid
    （★ testid 会重复，所以 subdev/slot 一个都不能省）；
  · 幂等判据 = 台账里同 key 的 `file_hash`（sha256(detail.csv 字节)）与这次相同 → **一条 SQL
    都不发**；`force` / 哈希变了 → 先 `DROP TABLE IF EXISTS` 再重灌（否则库里会变成两份）；
  · 灌完自己发一条 `COUNT(*)` 复核，与发出去的行数不等就抛 `TdError` —— 不许把"少灌了"当成功。
  · `ts_mode="naive"`（只用 atime×1000）**故意留着一个会撞键的口径**，专供后续实验量 TDengine
    同 ts 的默认行为；日常入库只许用 `"rule"`。
"""

import argparse
import base64
import csv
import datetime
import hashlib
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import probe          # ★ 只为复用 probe._parse_atime（atime 写法的唯一出处，见 _epoch_sec）

# ★ 时区**写死**，不许跟着运行机器的时区变：主键就是库里的时间轴，而我们的 `atime` 是
#   **盒子本地时间（UTC+8）**（设备/采集器给的就是这个）。跟着本机 TZ 走的后果实测过：
#   同一条 atime 在 UTC 与 +8 下算出的键相差 28,800,000 ms ⇒ 两台不同时区的边端数据
#   会整体错开**而且从结果上看不出来**；同一台机器换 TZ 重建还会双份入库。
#   项目宗旨第 4 条："时间戳统一、可被合并"。
TZ_OFFSET = datetime.timedelta(hours=8)


class TdError(RuntimeError):
    """td_ingest 的"说得清原因"的错：桶不合法 / 连不上 / taosAdapter 报错 / SQL 失败。"""


def _epoch_sec(atime: str) -> int:
    """`atime`（秒级字符串）→ epoch 秒（按写死的 UTC+8，见 `TZ_OFFSET`）。

    ★ 写法**复用 `probe._parse_atime`** —— 它是项目里 atime 写法的唯一出处（协议文档里
      出现过空格与点两种时间分隔：`… 20:45:24` / `… 20.45.24`，它都认），别在这里再养
      一份解析。与它唯一的区别：解析不了就抛 `TdError`（它那边返回 None）——
      "桶不合法 → TdError"这条承诺不能在时间解析上破例。
    """
    t = probe._parse_atime(atime)
    if t is None:
        raise TdError(f"atime 解析不了：{atime!r}"
                      f"（认空格/点两种写法，如 'YYYY-MM-DD HH:MM:SS' / 'YYYY-MM-DD HH.MM.SS'）")
    return int(t.replace(tzinfo=datetime.timezone(TZ_OFFSET)).timestamp())


def _key(sec: int, seq_in_second: int) -> int:
    """(epoch 秒, 秒内行序) → 主键毫秒。**规则只在这一处**（ts_ms 与 build_ts_list 共用）。"""
    if seq_in_second >= 1000:
        raise TdError(f"同一秒内超过 1000 行（第 {seq_in_second} 行）：亚秒位放不下，本主键规则失效")
    return sec * 1000 + seq_in_second


def ts_ms(atime: str, seq_in_second: int) -> int:
    """主键毫秒时间戳 = `atime` 的秒 ×1000 + **该秒内的行序**（同一秒按 seqid 升序数第几行）。

    ★ 亚秒位是**行序**，**不是采样时刻** —— 设备只把 atime 给到秒（`testtime` 是工步内
      相对毫秒、77% 重复，不能当键），所以同秒多行必须靠行序错开、否则重放会丢点。
      实测：naive 规则（atime×1000）在全量 41,821 行上丢 2,797 点（6.69%）。
    ★ 行序 ≥1000 时规则失效（秒内放不下）—— 抛 TdError，不许悄悄回绕或撞键。
    ★ `atime` 是**盒子本地时间（UTC+8）**，按常量 `TZ_OFFSET` 写死换算 —— 不跟着运行机器的
      时区变（否则两台不同时区的边端时间轴整体错开、同机换 TZ 重建还会双份入库）。
    """
    return _key(_epoch_sec(atime), seq_in_second)


def bucket_rows(ddir: Path) -> list[dict]:
    """读一个桶的 `detail.csv`（utf-8-sig + newline=""），**校验 seqid 连续**后原样返回。

    行序 = 主键的亚秒位 ⇒ 只有"从某处开始、逐行 +1"的文件才能重放：
    跳号 / 乱序 / 重复都抛 `TdError`（宁可不入库，也不入一份对不上号的数据）。
    ★ 不要求从 1 开始：裁剪过的样品（如 dev_data 的那份从 28386 起）同样合法。
    """
    with open(Path(ddir) / "detail.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    try:
        seq = [int(r["seqid"]) for r in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise TdError(f"detail.csv 的 seqid 读不出来（{type(exc).__name__}: {exc}）："
                      f"这份桶不合法，行序做不了主键") from exc
    if seq and seq != list(range(seq[0], seq[0] + len(seq))):
        raise TdError(f"seqid 不是连续递增（首行 {seq[0]}，共 {len(seq)} 行）："
                      f"这份桶不能按行序做可重放主键")
    return rows


def build_ts_list(rows: list[dict]) -> list[int]:
    """把整桶的行按顺序转成主键列表：每个**解析出来的秒**内部各自计数行序。

    ★ 计数键必须用**归一后的值**（这里直接用解析出来的秒，别用原始字符串）：
      `'… 20:45:24'` 与 `'… 20:45:24 '`（尾随空格）、以及空格/点两种写法，都是同一个采样秒 ——
      按原始字符串各数各的（都从 0 起）就会算出**完全相同的两个主键**，
      TDengine 同 ts 覆盖 ⇒ 丢点，而且从查询结果上看不出来。
    ★ 若输入是**被裁过的桶**（不是从原文件第一行开始），且切点落在某一秒中间，这一秒
      剩余行的亚秒位会与先前的同秒行撞键 —— 所以**落库只吃完整桶**；裁剪版只用于离线自检。
    """
    seen: dict[int, int] = {}
    out: list[int] = []
    for r in rows:
        try:
            at = r["atime"]
        except (KeyError, TypeError) as exc:
            raise TdError(f"这一行没有 atime 列（{type(exc).__name__}: {exc}）："
                          f"桶的列不对，做不了主键") from exc
        sec = _epoch_sec(at)
        k = seen.get(sec, 0)
        out.append(_key(sec, k))
        seen[sec] = k + 1
    return out


def rest_sql(base: str, sql: str, user: str, password: str, timeout: float = 30) -> list:
    """向 taosAdapter 发一条 SQL（`POST /rest/sql`，BODY 就是 SQL，Basic 认证），返回 `data`。

    ★ 三种失败**都要大声报错**（连不上 / HTTP 错 / `code!=0`）—— 一律 `TdError`，
      消息里带上能定位的东西（地址、状态码、code、desc）；绝不把失败当"空结果"返回。
    """
    url = base.rstrip("/") + "/rest/sql"
    auth = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url, data=sql.encode("utf-8"), method="POST",
        headers={"Authorization": "Basic " + auth})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:            # 是 URLError 的子类，得先接住
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except OSError:
            pass
        raise TdError(f"taosAdapter 返回 HTTP {exc.code}（{url}）：{detail}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise TdError(f"连不上 taosAdapter（{url}）：{type(exc).__name__}: {exc}") from exc
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise TdError(f"taosAdapter 返回的不是 JSON（{url}）：{raw[:200]!r}") from exc
    if not isinstance(body, dict):               # 合法 JSON 但不是对象（如 [1,2,3] / "ok"）
        raise TdError(f"taosAdapter 返回的 JSON 不是对象（{url}）：{raw[:200]!r}")
    if body.get("code") != 0:
        raise TdError(f"SQL 失败 code={body.get('code')}：{body.get('desc')}")
    # ★ `data` 为 null **是正常的**（INSERT / DDL 的响应本来就没有结果集）—— 这里的 `or []`
    #   是刻意为之：别改成"没有 data 就报失败"。
    return body.get("data") or []


# ── 建库建表 + 子表命名 + 哈希台账 + 分批灌桶 ────────────────────────────────────────────

DB = "batterylab"
BATCH_ROWS = 5000          # 一条 INSERT 的 VALUES 行数（真机实测：41,821 行 → 9 批）
PARSER_VERSION = "td_ingest-1"   # 桶→库的什么口径灌进去的；改规则就要改它（跟着数据走）
DEFAULT_BOX_ID = os.environ.get("BOX_ID") or "box-ty1200"

DDL_DB = ("CREATE DATABASE IF NOT EXISTS {db} "
          "VGROUPS 2 REPLICA 1 BUFFER 64 PAGES 256 PAGESIZE 4 CACHEMODEL 'none' CACHESIZE 1")
DDL_STABLE = ("CREATE STABLE IF NOT EXISTS {db}.points ("
              "ts TIMESTAMP, seqid INT, stepid INT, cycleid INT, steptype NCHAR(16), "
              "testtime BIGINT, volt FLOAT, curr FLOAT, cap FLOAT, eng FLOAT, cpu FLOAT) "
              "TAGS (box_id NCHAR(32), devtype INT, tester INT, subdev INT, slot INT, "
              "test_run NCHAR(32))")


def _check_db(db: str) -> str:
    """库名只许普通标识符（它会被拼进 SQL；这里不是 SQL 注入的战场，但也不许乱来）。"""
    if not db or not all(ch.isalnum() or ch == "_" for ch in db) or db[0].isdigit():
        raise TdError(f"库名不合法：{db!r}（只许字母数字下划线、不以数字开头）")
    return db


def ensure_schema(base: str, user: str, password: str, db: str = DB) -> None:
    """建库 + 建超表（两条 DDL，幂等）。**必须先有库表再灌**，所以放在第一批 INSERT 之前。

    ★ 参数与表结构是**照抄**项目定的那份（VGROUPS 2 / BUFFER 64 / 11 列 / 6 个 TAG）：
      列里没有 `dbc`（库内不留扩展位）、`CPU` 进来叫 `cpu`、`atime` 不进来（信息在 ts 里）。
    """
    db = _check_db(db)
    rest_sql(base, DDL_DB.format(db=db), user, password)
    rest_sql(base, DDL_STABLE.format(db=db), user, password)


def subtable_name(box_id: str, devtype: int, tester: int, subdev: int, slot: int,
                  test_run: str) -> str:
    """子表名 = `<box>_ch_<devtype>_<tester>_<subdev>_<slot>_t<test_run>`。

    ★ **必须带盒标识**：`testid` 会重复（同批启动的通道可能共用），跨边端合并时
      `(box_id, channel, testid)` 才唯一 —— 库内子表名也就得把盒标识写进去。
    """
    box = str(box_id).strip()
    if not box or "`" in box or any(ch.isspace() for ch in box):
        raise TdError(f"box_id 不合法：{box_id!r}（不许空、空白或反引号）")
    try:
        nums = [int(devtype), int(tester), int(subdev), int(slot)]
    except (TypeError, ValueError) as exc:
        raise TdError(f"通道四段不是整数：{devtype!r},{tester!r},{subdev!r},{slot!r}") from exc
    run = str(test_run).strip()
    if not run or "`" in run or any(ch.isspace() for ch in run):
        raise TdError(f"testid 不合法：{test_run!r}（不许空、空白或反引号）")
    return f"{box}_ch_" + "_".join(str(n) for n in nums) + f"_t{run}"


def ledger_load(path) -> dict:
    """读哈希台账（JSON 对象，键 `"<channel>|<testid>"`）；文件不存在 → `{}`。

    ★ 不存在返回空台账（第一次跑就是这情形）；**存在但读不出来/不是 JSON 对象 → TdError**
      —— 台账坏了当空台账处理，就会把已经灌过的桶再灌一遍（库里两份、COUNT 还看着挺合理）。
    """
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise TdError(f"台账读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
    if not raw.strip():
        return {}
    try:
        led = json.loads(raw)
    except ValueError as exc:
        raise TdError(f"台账不是合法 JSON（{p}）：{exc}") from exc
    if not isinstance(led, dict):
        raise TdError(f"台账的顶层不是 JSON 对象（{p}）：{type(led).__name__}")
    return led


def ledger_save(path, ledger: dict) -> None:
    """把台账写回（先写临时文件再 `os.replace`，避免写一半留下坏 JSON）。"""
    if not isinstance(ledger, dict):
        raise TdError(f"台账必须是 dict，收到 {type(ledger).__name__}")
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, p)
    except OSError as exc:
        raise TdError(f"台账写不进去（{p}）：{type(exc).__name__}: {exc}") from exc


def _bucket_key(bucket) -> tuple:
    """从桶路径 `…/channel=<全名>/testid=<测试号>/` 拆出 key 与通道四段。

    ★ 形状不对就抛 TdError（消息里点明 `testid=`）—— 拆不出来就不知道该灌给谁，
      猜一个默认值会让数据挂到别人名下，而且从查询结果上看不出来。
    """
    p = Path(bucket)
    if not p.name.startswith("testid=") or not p.parent.name.startswith("channel="):
        raise TdError(f"桶的目录名必须形如 channel=<全名>/testid=<测试号>（{p}）："
                      f"拿不到 channel= 与 testid= 就不知道这桶是谁的")
    channel = p.parent.name.split("=", 1)[1]
    testid = p.name.split("=", 1)[1]
    parts = channel.split("-")
    if len(parts) != 4:
        raise TdError(f"通道全名不是 <devtype>-<tester>-<subdev>-<slot> 形状：{channel!r}")
    try:
        nums = tuple(int(x) for x in parts)
    except ValueError as exc:
        raise TdError(f"通道全名的四段不是整数：{channel!r}") from exc
    if not testid:
        raise TdError(f"testid= 后面是空的（{p}）")
    return channel, testid, nums


def _sql_str(s) -> str:
    """字符串字面量：转义反斜杠与单引号（steptype 是 NCHAR，必须走这条）。"""
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _cell_int(row: dict, col: str, lineno: int) -> str:
    try:
        return str(int(str(row[col]).strip()))
    except (KeyError, TypeError, ValueError) as exc:
        raise TdError(f"第 {lineno} 行的 {col} 读不出来（{row.get(col)!r}）："
                      f"桶的列不对，灌进去会变成错数") from exc


def _cell_float(row: dict, col: str, lineno: int) -> str:
    try:
        v = float(str(row[col]).strip())
    except (KeyError, TypeError, ValueError) as exc:
        raise TdError(f"第 {lineno} 行的 {col} 读不出来（{row.get(col)!r}）："
                      f"桶的列不对，灌进去会变成错数") from exc
    if not math.isfinite(v):
        raise TdError(f"第 {lineno} 行的 {col} 不是有限数（{v!r}）：不许把 nan/inf 塞进库")
    return repr(v)


def _insert_sql(db: str, sub: str, tags: tuple, rows: list, ts: list,
                start: int, end: int) -> str:
    """拼一条 `INSERT INTO <子表> USING <超表> TAGS (...) VALUES (...), ...`。"""
    tag_sql = ", ".join(_sql_str(t) if isinstance(t, str) else str(int(t)) for t in tags)
    vals = []
    for i in range(start, end):
        r = rows[i]
        n = i + 1                       # 只用于报错时说"第几行"
        vals.append("(%d,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)" % (
            ts[i],
            _cell_int(r, "seqid", n), _cell_int(r, "stepid", n),
            _cell_int(r, "cycleid", n), _sql_str(r.get("steptype", "")),
            _cell_int(r, "testtime", n),
            _cell_float(r, "volt", n), _cell_float(r, "curr", n),
            _cell_float(r, "cap", n), _cell_float(r, "eng", n),
            _cell_float(r, "CPU", n)))
    return (f"INSERT INTO `{_check_db(db)}`.`{sub}` USING {db}.points "
            f"TAGS ({tag_sql}) VALUES " + ",".join(vals))


def _ts_list(rows: list, ts_mode: str) -> list:
    """按 `ts_mode` 生成主键列表：`rule` = 秒×1000+秒内行序；`naive` = atime×1000（会撞键）。"""
    if ts_mode == "rule":
        return build_ts_list(rows)
    if ts_mode == "naive":
        # ★ 故意留的**会撞键**口径（同秒多行共用一个 ts）—— 后续实验拿它量 TDengine
        #   对重复 ts 的默认行为。日常入库别用。
        return [_key(_epoch_sec(r["atime"]), 0) for r in rows]
    raise TdError(f"ts_mode 只认 'rule' 与 'naive'，收到 {ts_mode!r}"
                  f"（naive 会撞键，只用于实验）")


def ingest(bucket, base: str, user: str, password: str, box_id: str, ledger,
           force: bool = False, ts_mode: str = "rule") -> dict:
    """把一个桶灌进 TDengine；返回 `{"key","rows","batches","skipped","elapsed_s",...}`。

    顺序：拆桶名 → 算哈希 → 读台账 → **哈希相同就整段跳过（一个请求都不发）** →
    读明细并校验 seqid → 建库建表 → （force / 哈希变了）先 DROP 子表 → 分批 INSERT →
    自己 `COUNT(*)` 复核 → 写台账。
    """
    t0 = time.time()
    if ts_mode not in ("rule", "naive"):
        raise TdError(f"ts_mode 只认 'rule' 与 'naive'，收到 {ts_mode!r}"
                      f"（naive 会撞键，只用于实验）")
    channel, testid, (devtype, tester, subdev, slot) = _bucket_key(bucket)
    detail = Path(bucket) / "detail.csv"
    if not detail.is_file():
        raise TdError(f"桶里没有 detail.csv：{detail}")
    try:
        file_hash = hashlib.sha256(detail.read_bytes()).hexdigest()
    except OSError as exc:
        raise TdError(f"detail.csv 读不出来（{detail}）：{type(exc).__name__}: {exc}") from exc

    key = f"{channel}|{testid}"
    sub = subtable_name(box_id, devtype, tester, subdev, slot, testid)
    led = ledger_load(ledger)
    entry = led.get(key) or {}

    # ★ 幂等的唯一判据：同一份字节已经灌过 → 什么都不发（连 DDL 都不发，纯本地判断）。
    if not force and entry.get("file_hash") == file_hash:
        return {"key": key, "rows": entry.get("rows", 0), "batches": 0, "skipped": True,
                "elapsed_s": round(time.time() - t0, 3), "subtable": sub}

    rows = bucket_rows(bucket)
    if not rows:
        raise TdError(f"桶里 detail.csv 一行数据都没有：{detail}")
    ts = _ts_list(rows, ts_mode)

    ensure_schema(base, user, password, db=DB)
    if force or key in led:
        # 哈希变了 / 明确要求重灌 ⇒ 先清掉这张子表，否则库里会变成两份、COUNT 还看着挺合理。
        rest_sql(base, f"DROP TABLE IF EXISTS `{DB}`.`{sub}`", user, password)

    tags = (box_id, devtype, tester, subdev, slot, testid)
    batches = 0
    for start in range(0, len(rows), BATCH_ROWS):
        rest_sql(base, _insert_sql(DB, sub, tags, rows, ts, start,
                                   min(start + BATCH_ROWS, len(rows))), user, password)
        batches += 1

    data = rest_sql(base, f"SELECT COUNT(*) FROM `{DB}`.`{sub}`", user, password)
    try:
        db_count = int(data[0][0])
    except (IndexError, TypeError, ValueError) as exc:
        raise TdError(f"COUNT(*) 的结果读不出来：{data!r}") from exc
    if db_count != len(rows):
        raise TdError(f"入库行数对不上：发出去 {len(rows)} 行，库里 COUNT(*)={db_count}"
                      f"（差 {len(rows) - db_count}）—— 停下查 MIN(ts)/MAX(ts)/重复键，别当成功")

    led[key] = {
        "file_hash": file_hash, "rows": len(rows), "batches": batches,
        "ingested_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "parser_version": PARSER_VERSION, "ts_mode": ts_mode, "subtable": sub,
        "channel": channel, "testid": testid, "box_id": box_id, "db_count": db_count,
    }
    ledger_save(ledger, led)
    return {"key": key, "rows": len(rows), "batches": batches, "skipped": False,
            "elapsed_s": round(time.time() - t0, 3), "db_count": db_count, "subtable": sub}


def main(argv=None) -> int:
    """命令行入口：灌一个桶，最后打印**一行 JSON**（成功/跳过都是这一行）。

    ★ 口令只从参数/环境来，**不写进台账、不打印**。
    """
    ap = argparse.ArgumentParser(description="把一个桶（channel=/testid=/detail.csv）灌进 TDengine")
    ap.add_argument("--bucket", required=True, help="桶目录（…/channel=<全名>/testid=<号>）")
    ap.add_argument("--base", default="http://127.0.0.1:6041", help="taosAdapter 地址")
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", required=True)
    ap.add_argument("--box-id", default=DEFAULT_BOX_ID,
                    help=f"盒标识（默认取环境变量 BOX_ID，否则 {DEFAULT_BOX_ID}）")
    ap.add_argument("--ledger", default="td_ledger.json", help="哈希台账路径（JSON）")
    ap.add_argument("--force", action="store_true", help="先 DROP 子表再重灌")
    ap.add_argument("--ts-mode", default="rule", choices=("rule", "naive"),
                    help="rule=秒×1000+秒内行序；naive=atime×1000（会撞键，仅供实验）")
    a = ap.parse_args(argv)
    try:
        stat = ingest(a.bucket, a.base, a.user, a.password, a.box_id, a.ledger,
                      force=a.force, ts_mode=a.ts_mode)
    except TdError as exc:
        print(f"入库失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(stat, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

