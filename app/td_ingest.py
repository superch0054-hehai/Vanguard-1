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

★ **时间基准（2026-10-19 真机实测，读侧最容易错的一处）**：REST 读回的 `ts` 默认是 **UTC（`…Z`）**；
  而 SQL 里写 `'YYYY-MM-DD HH:MM:SS'` 字面量会按**盒子本地（+08）**解析 —— 同一个库里两种写法
  差 8 小时，**两边都能正常返回**（实测：读回 `2026-09-28T13:50:01.000Z`，而
  `WHERE ts='2026-09-28 21:50:01'` 命中、`'2026-09-28 13:50:01'` 不命中）。
  读侧要么带 `?tz=Asia/Shanghai`（返回 `…+08:00`），要么明确接受 Z 自己换算；
  我们**写**进去的永远是毫秒整数，不受这条影响（见 §主键 `ts_ms`）。
"""

import argparse
import base64
import csv
import datetime
import gzip
import hashlib
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
import paths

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


def ledger_key(box_id: str, channel: str, testid: str) -> str:
    """台账的键：`<box_id>|<channel>|<testid>`。

    ★ 为什么必须带 box_id：子表名里就有它 —— 同一份桶用不同 `--box-id` 跑会写到**不同的子表**，
      只用 `<channel>|<testid>` 做键时，换盒标识就是一次"悄无声息的重灌"（两侧都报成功）。
    ★ 老的 `<channel>|<testid>` 形状**照样读得出来**（`ledger_load` 里就地升级，认得出 box_id 才升）。
    """
    return f"{box_id}|{channel}|{testid}"


def _normalize_ledger(led: dict) -> dict:
    """读台账时的**归一**（加而不改）：旧键就地升级成 `box_id|channel|testid`；缺 `state` 的老条目补 `done`。

    ★ 为什么补 state：它是 2026-10-19 才有的（`pending`/`done`）。老条目没写 state，语义就是
      "当时灌完了"（不然不会写这条台账）；不补也能跳过（判据只是 `state != pending`），
      但读台账的人会看到两种形状 —— "自描述"这条口径要求它读起来一致。
    ★ 认不出 box_id 的旧键**原样留着**：它不会命中新键 ⇒ 由"库里已有行就拒绝"那道守卫挡住（要 `--force`）。
    """
    out: dict = {}
    for k, v in led.items():
        if not isinstance(v, dict):
            out[k] = v
            continue
        e = dict(v)
        e.setdefault("state", STATE_DONE)
        parts = k.split("|")
        if len(parts) != 2:
            out[k] = e
            continue
        box, ch, tid = e.get("box_id"), e.get("channel"), e.get("testid")
        if not (box and ch and tid) or ledger_key(box, ch, tid) in led:
            out[k] = e
            continue
        e.setdefault("upgraded_from", k)
        out[ledger_key(box, ch, tid)] = e
    return out


def ledger_load(path) -> dict:
    """读哈希台账（JSON 对象，键 `<box_id>|<channel>|<testid>`）；文件不存在 → `{}`。

    ★ 不存在返回空台账（第一次跑就是这情形）；**存在但读不出来/不是 JSON 对象 → TdError**
      —— 台账坏了当空台账处理，就会把已经灌过的桶再灌一遍（库里两份、COUNT 还看着挺合理）。
    ★ 旧键形状（`<channel>|<testid>`）与缺 `state` 的老条目在这里**就地归一**（见 `_normalize_ledger`）。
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
    return _normalize_ledger(led)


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


STATE_PENDING = "pending"   # 已经开始灌这份桶、但没跑到收尾（断了/COUNT 自核没过）
STATE_DONE = "done"         # 灌完且 COUNT 自核通过


def table_exists(base: str, user: str, password: str, sub: str, db: str = DB) -> bool:
    """库里有没有这张子表（查 `information_schema.ins_tables`，不靠报错文案猜）。

    ★ 为什么不用"直接 COUNT(*)，报错就当 0"：那要靠解析错误文案（版本/语言一变就失灵），
      而"把存在误判成不存在"的后果是**接着往上灌** —— 正是要防的那类静默重复。
    """
    data = rest_sql(base, "SELECT COUNT(*) FROM information_schema.ins_tables "
                          f"WHERE db_name={_sql_str(_check_db(db))} AND table_name={_sql_str(sub)}",
                    user, password)
    try:
        return int(data[0][0]) > 0
    except (IndexError, TypeError, ValueError) as exc:
        raise TdError(f"ins_tables 的查询结果读不出来：{data!r}") from exc


def table_rows(base: str, user: str, password: str, sub: str, db: str = DB) -> int:
    """目标子表里已有多少行（表不存在 → 0）。

    ★ 这是"台账之外"的唯一事实来源：台账丢了 / 换了工作目录 / 换了 `--box-id` 时，
      先问一句库里有没有行，才能挡住"同一份数据再灌一遍还报成功"。
    """
    if not table_exists(base, user, password, sub, db=db):
        return 0
    data = rest_sql(base, f"SELECT COUNT(*) FROM `{_check_db(db)}`.`{sub}`", user, password)
    try:
        return int(data[0][0])
    except (IndexError, TypeError, ValueError) as exc:
        raise TdError(f"COUNT(*) 的结果读不出来：{data!r}") from exc


def _ledger_entry(box_id: str, channel: str, testid: str, bucket: Path, file_hash: str,
                  rows: int, sub: str, ts_mode: str, state: str,
                  batches: int = 0, db_count=None) -> dict:
    """一条台账记录。`bucket` 记的是**绝对路径** —— 它就是"这份 key 用的是哪个桶"的凭据。"""
    e = {
        "state": state, "file_hash": file_hash, "rows": rows, "batches": batches,
        "ingested_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "parser_version": PARSER_VERSION, "ts_mode": ts_mode, "subtable": sub,
        "channel": channel, "testid": testid, "box_id": box_id,
        "bucket": str(bucket),
    }
    if db_count is not None:
        e["db_count"] = db_count
    return e


def ingest(bucket, base: str, user: str, password: str, box_id: str, ledger,
           force: bool = False, ts_mode: str = "rule") -> dict:
    """把一个桶灌进 TDengine；返回 `{"key","rows","batches","skipped","elapsed_s",...}`。

    顺序：拆桶名 → 算哈希 → 读台账 → **同一份字节已灌过 → 整段跳过（一个请求都不发）** →
    读明细并校验 seqid → 台账没有依据时**先确认库里是空的** → 建库建表 →
    **先落一条 `pending` 台账** → （force / 续灌 / 内容变了）DROP → 分批 INSERT →
    自己 `COUNT(*)` 复核 → 改写成 `done`。
    ★ `pending` 必须落在 DROP **之前**：否则"DROP 完、台账还没写"的窗口里死掉，重跑会以为已经灌过
      （skipped、库里却是空的）。

    ★ 三条"静默重复/静默丢数据"的口子都堵上（2026-10-19 终审）：
      ① 台账里没有这个 key，但库里那张表已经有行 ⇒ **拒绝**（要 `--force`）——
         否则换个目录/换个 `--box-id` 跑就会静默多出一张子表；
      ② 同一个 key 换**另一个桶**（台账记了 `bucket` 路径）⇒ **拒绝**（要 `--force`）——
         否则会把真桶的数据 DROP 掉、装进一份小桶，还报成功；
      ③ 同一份字节已经以**别的 key** 灌过 ⇒ 拒绝 —— 同内容两张子表没有意义，只会让人对不上账。
    ★ 灌到一半断了（超时/断电）：第一批 INSERT 之前就把 `pending` 写进台账，下一轮看到 `pending`
      就走"先 DROP 再重灌"，**不用人工 `--force`**；错误消息里也明说了这一条。
    """
    t0 = time.time()
    if ts_mode not in ("rule", "naive"):
        raise TdError(f"ts_mode 只认 'rule' 与 'naive'，收到 {ts_mode!r}"
                      f"（naive 会撞键，只用于实验）")
    bucket = Path(bucket).resolve()          # ★ 台账里记绝对路径：别跟着 cwd 漂
    channel, testid, (devtype, tester, subdev, slot) = _bucket_key(bucket)
    detail = bucket / "detail.csv"
    if not detail.is_file():
        raise TdError(f"桶里没有 detail.csv：{detail}")
    try:
        file_hash = hashlib.sha256(detail.read_bytes()).hexdigest()
    except OSError as exc:
        raise TdError(f"detail.csv 读不出来（{detail}）：{type(exc).__name__}: {exc}") from exc

    key = ledger_key(box_id, channel, testid)
    sub = subtable_name(box_id, devtype, tester, subdev, slot, testid)
    led = ledger_load(ledger)
    entry = led.get(key) if isinstance(led.get(key), dict) else None

    reingest = False
    if force:
        pass
    elif entry and entry.get("file_hash") == file_hash:
        if entry.get("state") == STATE_PENDING:
            reingest = True                   # 上一轮没跑到收尾 ⇒ 续灌（库里可能留了半份行）
        else:
            # ★ 幂等的唯一判据：同一份字节已经灌过 → 什么都不发（连 DDL 都不发，纯本地判断）。
            return {"key": key, "rows": entry.get("rows", 0), "batches": 0, "skipped": True,
                    "elapsed_s": round(time.time() - t0, 3), "subtable": sub}
    elif entry:
        old_bucket = entry.get("bucket")
        if not old_bucket:
            # 老条目（升级过来的那种）没记桶路径 ⇒ 没法确认"这份桶"是不是当初那份 —— 宁可拒绝
            raise TdError(f"台账里 {key} 是**老条目**（没记桶路径），而现在这份桶的内容与它不同："
                          f"无法确认是不是同一个桶 —— 拒绝（确认要重灌请加 --force）。")
        if Path(old_bucket).resolve() != bucket:
            raise TdError(f"台账里 {key} 记的是**另一个桶**：{old_bucket}；现在要灌的是 {bucket}。"
                          f"同一个 key 换桶会把原桶的数据 DROP 掉 —— 拒绝。"
                          f"（确认要换成这份桶，请加 --force）")
        reingest = True                       # 同一个桶、内容变了（哈希不同）⇒ 正常重灌

    # ★ 口子③：同一份字节已经在别的 key 下灌过（**pending 也算** —— 见 2026-10-19 复审残留第 2 条）
    if not force:
        others = [k for k, e in led.items()
                  if k != key and isinstance(e, dict) and e.get("file_hash") == file_hash]
        if others:
            detail = "、".join(f"{k}（{led[k].get('state') or STATE_DONE}）" for k in others)
            raise TdError(f"这份桶的字节（sha256 {file_hash[:12]}…）在台账里已经以 {detail} 记着："
                          f"再灌一份就是同内容两张子表"
                          f"（那份是 pending 也一样 —— 半份 + 全份同样是两张表）。确认要灌请加 --force。")

    rows = bucket_rows(bucket)
    if not rows:
        raise TdError(f"桶里 detail.csv 一行数据都没有：{detail}")

    # ★ 口子①：台账里没有依据（没记录 / 记的是别的桶）时，库里必须是空的
    if not reingest:
        existing = table_rows(base, user, password, sub)
        if existing and not force:
            raise TdError(f"库里 `{DB}`.`{sub}` 已经有 {existing} 行，"
                          f"而台账里没有 {key} 这份记录（台账被换过/换了工作目录/换了 --box-id？）——"
                          f"拒绝重灌，免得库里两份。确认要重灌请加 --force。")

    ts = _ts_list(rows, ts_mode)
    ensure_schema(base, user, password, db=DB)

    # ★ 先落 pending **再** DROP（2026-10-19 复审残留第 1 条）：顺序反过来的话，"DROP 已返回、
    #   pending 还没写盘"之间死掉，台账仍是 done + 同哈希 ⇒ 原样重跑会回 `skipped=True, rows=N`，
    #   而库里其实已经被 DROP 空了 —— 这正是最忌讳的"静默丢数"。先写 pending 之后，
    #   这个窗口里死掉也会被 pending 状态救回来（下一轮先 DROP 再重灌）。
    led[key] = _ledger_entry(box_id, channel, testid, bucket, file_hash, len(rows), sub,
                             ts_mode, state=STATE_PENDING)
    ledger_save(ledger, led)

    if force or reingest:
        # 哈希变了 / 明确要求重灌 ⇒ 先清掉这张子表，否则库里会变成两份、COUNT 还看着挺合理。
        rest_sql(base, f"DROP TABLE IF EXISTS `{DB}`.`{sub}`", user, password)

    tags = (box_id, devtype, tester, subdev, slot, testid)
    batches = 0
    hint = ("—— 这份桶在台账里已记 pending：**直接重跑**就会先 DROP 再重灌"
            "（要在没有台账的情况下强灌用 --force）")
    try:
        for start in range(0, len(rows), BATCH_ROWS):
            rest_sql(base, _insert_sql(DB, sub, tags, rows, ts, start,
                                       min(start + BATCH_ROWS, len(rows))), user, password)
            batches += 1
        db_count = table_rows(base, user, password, sub)
    except TdError as exc:
        raise TdError(f"{exc} {hint}") from exc
    if db_count != len(rows):
        raise TdError(f"入库行数对不上：发出去 {len(rows)} 行，库里 COUNT(*)={db_count}"
                      f"（差 {len(rows) - db_count}）—— 停下查 MIN(ts)/MAX(ts)/重复键，别当成功。"
                      f"{hint}")

    led[key] = _ledger_entry(box_id, channel, testid, bucket, file_hash, len(rows), sub,
                             ts_mode, state=STATE_DONE, batches=batches, db_count=db_count)
    ledger_save(ledger, led)
    return {"key": key, "rows": len(rows), "batches": batches, "skipped": False,
            "elapsed_s": round(time.time() - t0, 3), "db_count": db_count, "subtable": sub}


# ★ 台账默认**绝对路径**（不跟着工作目录走）：相对路径是"换个目录跑就静默多灌一份"的入口之一。
DEFAULT_LEDGER = str(paths.STATE_DIR / "td_ledger.json")


def read_password_file(path) -> str:
    """从文件读口令：认 `TD_PW=…` 那种 td.env，也认"整个文件就一行口令"。读不到 → TdError。

    ★ 为什么要有它：`--password` 会进 `ps` 与 shell 历史；密钥文件（`chmod 600`）更干净。
    """
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TdError(f"口令文件不存在：{p}")
    except OSError as exc:
        raise TdError(f"口令文件读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
    pw = ""
    for line in raw.splitlines():
        s = line.strip().lstrip("\ufeff")
        if not s or s.startswith("#"):
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            if k.strip() == "TD_PW":
                pw = v.strip().strip("'\"")
                break
            continue
        if not pw:
            pw = s                       # 文件里只有一行口令的情形
    if not pw:
        raise TdError(f"口令文件里没有 TD_PW=…（也没有可当口令的一行）：{p}")
    return pw


def scan_buckets(data_dir) -> list[Path]:
    """扫 `data_dir` 下所有 `channel=*/testid=*/` 桶（排序后返回）。

    与 `td_export.scan_buckets` 同一口径（顶层这一层；目录在就返回，内容全不全交给下游报）。
    ★ 不能反过来 import `td_export`（它已经 import 本模块，会成环）—— 这里各写一份，
      改动时两处一起改（`selftest_tdengine.py` 有一条断言钉住两处结果一致）。
    """
    root = Path(data_dir)
    if not root.is_dir():
        raise TdError(f"数据目录不存在：{root}")
    buckets = sorted(p for p in root.glob("channel=*/testid=*") if p.is_dir())
    if not buckets:
        raise TdError(f"{root} 下一个 channel=*/testid=*/ 桶都没有：目录给错了，还是数据还没落下来？")
    return buckets


def ingest_all(data_dir, base: str, user: str, password: str, box_id: str, ledger,
               force: bool = False, ts_mode: str = "rule") -> dict:
    """把 `data_dir` 下所有桶逐个灌进库；**一个桶失败只记它自己，继续后面的桶**。

    返回 `{"mode":"all","ok","skipped","failed","results","errors","ledger"}`：
      · `skipped` = 台账里同一份字节已灌过（`ingest` 自己判的，这里照抄它的 `skipped`）；
      · `errors`  = `[{"bucket": …, "error": …}, …]`（逐桶说清为什么失败）。
    ★ 与 `td_export.export_all` 同一原则：批量任务的首要承诺是"一个坏桶不拖垮其他桶"，
      但**绝不静默跳过** —— 每个坏桶都进 `errors` 并让退出码非 0。
    """
    results, errors = [], []
    n_skip = 0
    for bucket in scan_buckets(data_dir):
        try:
            stat = ingest(bucket, base, user, password, box_id, ledger,
                          force=force, ts_mode=ts_mode)
        except TdError as exc:
            errors.append({"bucket": str(bucket), "error": str(exc)})
            continue
        except Exception as exc:                     # noqa: BLE001 —— 与 export_all 同一原则
            errors.append({"bucket": str(bucket), "error": f"{type(exc).__name__}: {exc}"})
            continue
        stat["bucket"] = str(bucket)
        results.append(stat)
        if stat.get("skipped"):
            n_skip += 1
    return {"mode": "all", "ok": len(results) - n_skip, "skipped": n_skip,
            "failed": len(errors), "results": results, "errors": errors,
            "ledger": str(Path(ledger).resolve())}


def ingest_export(export_file, base: str, user: str, password: str, box_id: str, ledger,
                  force: bool = False) -> dict:
    """把一个**导出快照**（ndjson.gz + meta.json）灌进库。

    ★ 与 `ingest()` 的唯一区别是"数据从哪来"：这里读导出文件，主键直接用行里的 `ts`。
      这样**库与导出是同一份快照**；从桶入库会在导出之后又长几行，对账永远差一截（实测 6 个假红）。
    ★ 幂等：同一份文件字节已灌过 → skipped；每晚重新导出后字节变了 → DROP 子表重灌。
    ★ 来源切换：台账里同 key 记着另一个来源时，只允许 meta.source_bucket 与 key 对得上的切换
      （= 同一个测试的桶 → 它的快照），否则拒绝（防"换成别的小桶还报成功"）。
    """
    t0 = time.time()
    p = Path(export_file).resolve()
    if not p.is_file():
        raise TdError(f"导出文件不存在：{p}")
    if not p.name.endswith(".ndjson.gz"):
        raise TdError(f"导出文件名必须形如 <…>.ndjson.gz：{p.name}")
    meta_p = p.with_name(p.name[:-len(".ndjson.gz")] + ".meta.json")
    if not meta_p.is_file():
        raise TdError(f"导出缺少 meta：{meta_p}（没有它就不知道这份快照是谁的）")
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TdError(f"meta 读不出来（{meta_p}）：{type(exc).__name__}: {exc}") from exc
    if not isinstance(meta, dict):
        raise TdError(f"meta 不是对象：{meta_p}")

    channel = str(meta.get("channel") or "")
    testid = str(meta.get("testid") or "")
    if not channel or not testid:
        raise TdError(f"meta 缺 channel/testid：{meta_p}")
    if str(meta.get("box_id") or "") != str(box_id):
        raise TdError(f"meta 的 box_id={meta.get('box_id')!r} 与 --box-id={box_id!r} 不一致 —— "
                      f"换盒标识会把同一份数据灌成另一张子表，拒绝")
    parts = channel.split("-")
    if len(parts) != 4:
        raise TdError(f"meta.channel 不是四段：{channel!r}")
    try:
        nums = tuple(int(x) for x in parts)
    except ValueError as exc:
        raise TdError(f"meta.channel 的四段不全是整数：{channel!r}") from exc
    key = ledger_key(box_id, channel, testid)
    sub = subtable_name(box_id, *nums, testid)

    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise TdError(f"导出文件读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
    file_hash = hashlib.sha256(raw).hexdigest()
    if meta.get("sha256") and meta["sha256"] != file_hash:
        raise TdError(f"导出文件被改过：sha256 {file_hash[:12]}… ≠ meta {str(meta['sha256'])[:12]}…")
    try:
        text = gzip.decompress(raw).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TdError(f"导出文件解不开（{p}）：{type(exc).__name__}: {exc}") from exc
    rows = []
    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError as exc:
            raise TdError(f"第 {i} 行不是 JSON：{line[:80]!r}") from exc
        if not isinstance(r, dict):
            raise TdError(f"第 {i} 行不是对象：{line[:80]!r}")
        r["CPU"] = r.get("cpu")          # 桶里的列名是 CPU；导出里叫 cpu（_insert_sql 用前者）
        rows.append(r)
    if meta.get("rows") is not None and int(meta["rows"]) != len(rows):
        raise TdError(f"导出行数对不上：meta {meta['rows']} ≠ 文件 {len(rows)}")
    if not rows:
        raise TdError(f"导出文件没有数据行：{p}")
    try:
        ts = [int(float(r["ts"])) for r in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise TdError(f"导出行里 ts 读不出来（{type(exc).__name__}: {exc}）") from exc

    led = ledger_load(ledger)
    entry = led.get(key) if isinstance(led.get(key), dict) else None
    reingest = False
    if force:
        pass
    elif entry and entry.get("file_hash") == file_hash:
        if entry.get("state") == STATE_PENDING:
            reingest = True
        else:
            return {"key": key, "rows": entry.get("rows", 0), "batches": 0, "skipped": True,
                    "elapsed_s": round(time.time() - t0, 3), "subtable": sub}
    elif entry:
        src = Path(str(meta.get("source_bucket") or ""))
        same = (src.name == f"testid={testid}" and src.parent.name == f"channel={channel}")
        if not same:
            raise TdError(f"台账里 {key} 记的来源是 {entry.get('bucket')!r}，而这份导出的 "
                          f"source_bucket={str(src)!r} 对不上 —— 无法确认是同一个测试，"
                          f"拒绝（确认要重灌请加 --force）")
        reingest = True                  # 同一个测试：桶 → 它的导出快照，允许切换并重灌

    if not force:
        others = [k for k, e in led.items()
                  if k != key and isinstance(e, dict) and e.get("file_hash") == file_hash]
        if others:
            raise TdError(f"这份导出的字节（sha256 {file_hash[:12]}…）在台账里已经以 "
                          f"{'、'.join(others)} 记着 —— 同内容两张子表没有意义，拒绝")

    if not reingest:
        existing = table_rows(base, user, password, sub)
        if existing and not force:
            raise TdError(f"库里 `{DB}`.`{sub}` 已经有 {existing} 行，而台账里没有 {key} 这份记录 ——"
                          f"拒绝重灌，免得库里两份。确认要重灌请加 --force。")

    ensure_schema(base, user, password, db=DB)
    led[key] = _ledger_entry(box_id, channel, testid, p, file_hash, len(rows), sub,
                             "export", state=STATE_PENDING)
    ledger_save(ledger, led)
    if force or reingest:
        rest_sql(base, f"DROP TABLE IF EXISTS `{DB}`.`{sub}`", user, password)

    tags = (box_id, *nums, testid)
    batches = 0
    try:
        for start in range(0, len(rows), BATCH_ROWS):
            rest_sql(base, _insert_sql(DB, sub, tags, rows, ts, start,
                                       min(start + BATCH_ROWS, len(rows))), user, password)
            batches += 1
        db_count = table_rows(base, user, password, sub)
    except TdError as exc:
        raise TdError(f"{exc} —— 这份导出在台账里已记 pending：**直接重跑**会先 DROP 再重灌") from exc
    if db_count != len(rows):
        raise TdError(f"入库行数对不上：发出去 {len(rows)} 行，库里 COUNT(*)={db_count}"
                      f"（差 {len(rows) - db_count}）—— 停下查重复键，别当成功")
    led[key] = _ledger_entry(box_id, channel, testid, p, file_hash, len(rows), sub,
                             "export", state=STATE_DONE, batches=batches, db_count=db_count)
    ledger_save(ledger, led)
    return {"key": key, "rows": len(rows), "batches": batches, "skipped": False,
            "elapsed_s": round(time.time() - t0, 3), "db_count": db_count, "subtable": sub}


def ingest_exports(out_dir, base: str, user: str, password: str, box_id: str, ledger,
                   force: bool = False) -> dict:
    """把导出目录下所有 `*.ndjson.gz` 逐个灌进库；单份失败只记它自己。"""
    files = sorted(Path(out_dir).glob("*.ndjson.gz"))
    if not files:
        raise TdError(f"{out_dir} 下一个 *.ndjson.gz 都没有：先跑 td_export.py")
    results, errors = [], []
    n_skip = 0
    for f in files:
        try:
            stat = ingest_export(f, base, user, password, box_id, ledger, force=force)
        except TdError as exc:
            errors.append({"file": str(f), "error": str(exc)})
            continue
        except Exception as exc:                     # noqa: BLE001 —— 与 ingest_all 同一原则
            errors.append({"file": str(f), "error": f"{type(exc).__name__}: {exc}"})
            continue
        stat["file"] = str(f)
        results.append(stat)
        if stat.get("skipped"):
            n_skip += 1
    return {"mode": "exports", "ok": len(results) - n_skip, "skipped": n_skip,
            "failed": len(errors), "results": results, "errors": errors,
            "ledger": str(Path(ledger).resolve())}


def main(argv=None) -> int:
    """命令行入口：灌一个桶，最后打印**一行 JSON**（成功/跳过都是这一行）。

    ★ 口令从 `--password` **或** `--password-file`（推荐后者：命令行会进 `ps`/历史）；
      口令不写进台账、不打印。输出 JSON 里带上**绝对路径的台账位置**，免得再猜写到哪了。
    """
    ap = argparse.ArgumentParser(description="把一个桶（channel=/testid=/detail.csv）灌进 TDengine")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--bucket", help="桶目录（…/channel=<全名>/testid=<号>）")
    g.add_argument("--all", action="store_true", help="灌 --data-dir 下所有桶（单桶失败不中断）")
    g.add_argument("--export", help="导出快照（…ndjson.gz；读快照，不读桶）")
    g.add_argument("--all-exports", action="store_true", help="灌 --out 下所有导出快照")
    ap.add_argument("--data-dir", default=str(paths.DATA_DIR), help="--all 的数据根目录")
    ap.add_argument("--out", default=None, help="--all-exports 的导出目录")
    ap.add_argument("--base", default="http://127.0.0.1:6041", help="taosAdapter 地址")
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", default=None,
                    help="口令（会进 ps/历史 —— 优先用 --password-file）")
    ap.add_argument("--password-file", default=None,
                    help="从文件读口令（td.env，形如 TD_PW=…）；与 --password 二选一")
    ap.add_argument("--box-id", default=DEFAULT_BOX_ID,
                    help=f"盒标识（默认取环境变量 BOX_ID，否则 {DEFAULT_BOX_ID}）")
    ap.add_argument("--ledger", default=DEFAULT_LEDGER,
                    help=f"哈希台账路径（JSON；默认 {DEFAULT_LEDGER}，相对路径会 resolve 成绝对）")
    ap.add_argument("--force", action="store_true", help="先 DROP 子表再重灌")
    ap.add_argument("--ts-mode", default="rule", choices=("rule", "naive"),
                    help="rule=秒×1000+秒内行序；naive=atime×1000（会撞键，仅供实验）")
    a = ap.parse_args(argv)

    pw = a.password
    if not pw and a.password_file:
        try:
            pw = read_password_file(a.password_file)
        except TdError as exc:
            print(f"入库失败：{exc}", file=sys.stderr)
            return 1
    if not pw:
        ap.error("--password 或 --password-file 必须给一个（命令行里的口令会进 ps/历史）")

    ledger = Path(a.ledger).resolve()        # ★ 相对路径先落地成绝对，别跟着 cwd 漂
    if a.export:
        try:
            stat = ingest_export(a.export, a.base, a.user, pw, a.box_id, ledger, force=a.force)
        except TdError as exc:
            print(f"入库失败：{exc}", file=sys.stderr)
            return 1
        stat["ledger"] = str(ledger)
        stat["file"] = str(Path(a.export).resolve())
        print(json.dumps(stat, ensure_ascii=False))
        return 0
    if a.all_exports:
        if not a.out:
            ap.error("--all-exports 需要 --out <导出目录>")
        try:
            res = ingest_exports(a.out, a.base, a.user, pw, a.box_id, ledger, force=a.force)
        except TdError as exc:
            print(f"入库失败：{exc}", file=sys.stderr)
            return 1
        print(json.dumps({k: res[k] for k in ("mode", "ok", "skipped", "failed", "ledger")},
                         ensure_ascii=False))
        for e in res["errors"]:
            print(f"  ❌ {e['file']}：{e['error']}", file=sys.stderr)
        return 1 if res["failed"] else 0
    if a.all:
        try:
            res = ingest_all(a.data_dir, a.base, a.user, pw, a.box_id, ledger,
                             force=a.force, ts_mode=a.ts_mode)
        except TdError as exc:
            print(f"入库失败：{exc}", file=sys.stderr)
            return 1
        print(json.dumps({k: res[k] for k in ("mode", "ok", "skipped", "failed", "ledger")},
                         ensure_ascii=False))
        for e in res["errors"]:
            print(f"  ❌ {e['bucket']}：{e['error']}", file=sys.stderr)
        return 1 if res["failed"] else 0
    try:
        stat = ingest(a.bucket, a.base, a.user, pw, a.box_id, ledger,
                      force=a.force, ts_mode=a.ts_mode)
    except TdError as exc:
        print(f"入库失败：{exc}", file=sys.stderr)
        return 1
    stat["ledger"] = str(ledger)
    stat["bucket"] = str(Path(a.bucket).resolve())
    print(json.dumps(stat, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

