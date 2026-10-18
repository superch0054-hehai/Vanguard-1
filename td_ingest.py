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
"""

import base64
import csv
import datetime
import json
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
