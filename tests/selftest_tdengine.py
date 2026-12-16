#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 13 套自检：td_ingest（TDengine 边端入库的主键规则 + REST 客户端）+ td_export（交得出去的那份）—— 全程离线可跑。

为什么单独一套、而且值得用**真样品**：
  · 主键规则（`atime` 秒 ×1000 + 该秒内行序）是整条入库链的生死线 —— 规则错了会**丢点**，
    而查询出来的结果**看起来照样正常**（这正是本项目最怕的一类错）。所以拿
    `dev_data/channel=27-188-10-4/testid=266`（13,436 行真数据）钉住"零重复、严格单调"。
  · REST 那一层用**假 taosAdapter**（stdlib http.server）端到端跑：认证头、BODY、
    `code!=0`、HTTP 错、连不上，都真发一次请求 —— 不碰盒子、不碰真库。
  · `ingest()` 全链路同样打这个假 adapter：先 DDL、5000 行一批、写哈希台账、
    **同哈希再来一次一条 INSERT 都不发**（幂等）、`--force` 真发 DROP、
    `ts_mode=naive` 确实会撞键。假 adapter 自己按收到的 INSERT 记账并回答
    `SELECT COUNT(*)`，所以"我们发出去几行"与"库里几行"是两笔独立的账。

  · ⑪ 起停脚本（`td_start.sh` / `td_stop.sh` / `td_common.sh`）：存在、按 pidfile+/proc
    核对、**不含 pkill**（禁止项，检测器自带反证）；ROOT_SH 清单**解析那一行**再比。
  · ⑫ 三条"静默重复"的守卫 + 半灌自愈（pending）+ **COUNT 自核本身**会抛。
  · ⑬ CLI/口令文件（`--password-file`、`--ledger` 绝对化、BOX_ID 默认）。
  · ⑭ `td_common.sh` 的纯 shell 逻辑（打桩跑真代码）：wait_live 提前 break、端口必须真监听、端口单一出处。
  · ⑮ `td_export`（交得出去的那份）：产物命名 / 元数据键齐全 / ts 唯一单调 / 圈号按工步方向序列
    重算（真夹具 64..78）/ 两次导出字节相同（gzip mtime 固定）/ catalog 幂等 / 空桶拒绝。
  · ⑯ `td_export` 的 `--all` / `--check`（坏桶不中断 / 三方对账 / 未入库三态）
    + catalog 写账锁（活 pid 直接拒、已死/读不出 pid 的陈旧锁清理后照常导出）。
  · ⑰ `td_health` 只读巡检（库参数 / 超表 TAG / 每个 key 的水位与桶对账 / 磁盘 / rc 语义）：
    假 adapter 补 `SELECT SERVER_VERSION()` / `SHOW CREATE DATABASE` / `DESCRIBE` / 水位四条分支，
    返回形状照抄真机（KEEP 三段写法、note=TAG）。

    python selftest_tdengine.py
"""

import base64
import contextlib
import csv
import datetime
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

from selftest_console import Checker
import probe
import td_ingest as T

BAR = "=" * 66
HERE = ROOT
# 真夹具（仓库里的裁剪版样品）：盒子上没有 dev_data ⇒ 这一段会显式 SKIP（按 ⑬/㉟ 的惯例）
FIXTURE = TEST_DIR / "fixtures" / "dev_data" / "channel=27-188-10-4" / "testid=266"
FIXTURE_ROWS = 13436          # 裁剪版样品的确切行数；对不上说明夹具被换过，别当成通过

# 用户态起停脚本（Task 8）。★ 三个一起：td_common.sh 是 start/stop 共用的"认进程"判据。
TD_SCRIPTS = ("td_start.sh", "td_stop.sh", "td_common.sh")


def _banned_hits(text: str) -> list:
    """脚本里出现"按命令行批量杀"那个命令的行号 —— 禁止项检测器（有意做成小函数，便于自证）。"""
    return [i + 1 for i, line in enumerate(text.splitlines()) if "pkill" in line]


def _expect_td(c, label: str, fn, needle: str) -> None:
    """跑 fn()，必须抛 TdError 且消息里带 needle；不抛 / 抛裸异常都算红。"""
    try:
        fn()
    except T.TdError as exc:
        c.ok(needle in str(exc), f"★ {label} → 抛 TdError 且消息点名 {needle}", str(exc)[:100])
    except Exception as exc:             # 裸 KeyError/ValueError/AttributeError 都不过关
        c.ok(False, f"★ {label} → 抛 TdError", f"抛了裸 {type(exc).__name__}: {exc}")
    else:
        c.ok(False, f"★ {label} → 抛 TdError", "没抛")


def test_ts_rule() -> int:
    """①② 主键规则：同秒多行必须靠"秒内行序"错开；真样品上零重复、严格单调。"""
    c = Checker()
    print(BAR); print("① 主键规则 ts_ms：atime 秒 ×1000 + 秒内行序"); print(BAR)

    got = [T.ts_ms("2026-10-04 20:45:24", k) for k in (0, 1, 2)]
    c.ok(got[1] - got[0] == 1 and got[2] - got[1] == 1 and got[0] % 1000 == 0,
         "★ 同秒内 3 行 → ts 相差恰好 1 ms、且第 0 行落在整秒上", str(got))
    # ★ 绝对期望值**硬编码**（不许现算）：2026-10-04 20:45:24 的 UTC+8 epoch 秒 = 1791117924。
    #   本机正好是 +8，"现算的期望"会跟着运行机器的时区跑 —— 那等于没测（跨边端可合并就靠这条）。
    c.ok(got[0] == 1791117924000,
         "★★ 绝对期望值（硬编码 UTC+8）：2026-10-04 20:45:24 → 1791117924000"
         "（换机器 / 换 TZ 必须是同一个键）", f"got={got[0]}")
    c.ok(getattr(T, "TZ_OFFSET", None) == datetime.timedelta(hours=8),
         "★★ 时区写死在常量 TZ_OFFSET = +8（把它改成 0，上面那条绝对期望值必须跟着变红）",
         str(getattr(T, "TZ_OFFSET", None)))

    try:
        T.ts_ms("2026-10-04 20:45:24", 1000)
        c.ok(False, "★ 同一秒第 1000 行 → 抛 TdError（不许悄悄回绕/撞键）", "没抛")
    except T.TdError as exc:
        c.ok("1000" in str(exc), "★ 同一秒第 1000 行 → 抛 TdError，且消息说清是第几行", str(exc)[:90])

    doc = T.ts_ms.__doc__ or ""
    c.ok("行序" in doc and "采样" in doc,
         "★ 口径写进 docstring：亚秒位是**行序**、不是采样时刻（要跟着数据走）", doc[:80])

    # ★★ 同秒计数键必须**归一**（审查实测：按原始字符串数 → 尾随空格那行会撞出同一个主键）
    pair = T.build_ts_list([{"atime": "2026-10-04 20:45:24"},
                            {"atime": "2026-10-04 20:45:24 "}])
    c.ok(pair[1] - pair[0] == 1,
         "★★ 尾随空格的同秒两行 → 主键必须差 1（按原始字符串各数各的就会撞成同一个键）",
         str(pair))

    # ★ atime 写法复用 probe._parse_atime ⇒ 点分隔也要认（协议文档两种都出现过）
    try:
        dot = T.ts_ms("2026-10-04 20.45.24", 0)
        c.ok(dot == got[0],
             "★ 点分隔写法 '2026-10-04 20.45.24' 与冒号写法算同一个键（复用 probe._parse_atime）",
             f"点={dot} 冒号={got[0]}")
    except T.TdError as exc:
        c.ok(False, "★ 点分隔写法 '2026-10-04 20.45.24' 也要认（协议文档两种都出现过）",
             str(exc)[:90])

    # ★ 解析错误也必须包成 TdError（不许裸 KeyError/ValueError —— "桶不合法 → TdError"不破例）
    _expect_td(c, "缺 atime 列", lambda: T.build_ts_list([{"volt": "0.9"}]), "atime")
    _expect_td(c, "atime 格式不对（2026/10/04 20:45:24）",
               lambda: T.build_ts_list([{"atime": "2026/10/04 20:45:24"}]), "atime")

    if not FIXTURE.is_dir():
        print(f"  SKIP  真夹具不在（{FIXTURE}）—— 盒子上没有 dev_data，按 ⑬/㉟ 的惯例跳过")
        return c.report()

    print(BAR); print(f"② 真夹具 {FIXTURE.name}（{FIXTURE_ROWS} 行）→ 零重复、严格单调"); print(BAR)
    rows = T.bucket_rows(FIXTURE)
    c.ok(len(rows) == FIXTURE_ROWS and isinstance(rows[0], dict),
         f"★ 真夹具读进来 {FIXTURE_ROWS} 行（裁剪版的确切行数）", str(len(rows)))
    ts = T.build_ts_list(rows)
    c.ok(len(set(ts)) == len(ts),
         f"★★ 真夹具 {FIXTURE_ROWS} 行 → ts **零重复**（重放不丢点）",
         f"{len(ts) - len(set(ts))} 个重复")
    c.ok(all(ts[i] < ts[i + 1] for i in range(len(ts) - 1)),
         "★★ ts **严格单调**（重放顺序 = 原文件顺序）",
         f"首个不增的位置：{[i for i in range(len(ts) - 1) if ts[i] >= ts[i + 1]][:3]}")
    # 让上面那条"零重复"自证有牙：同一份夹具上，naive 规则（只取 atime）确实会丢点
    naive = [T.ts_ms(r["atime"], 0) for r in rows]
    c.ok(len(set(naive)) < len(naive),
         "★ 同一份夹具上 naive 规则（只用 atime）确有重复点 —— 说明上面那条不是恒真",
         f"naive 唯一值 {len(set(naive))} < {len(naive)}")
    return c.report()


def test_bucket_rows_rejects_seqid_break() -> int:
    """③ seqid 不连续必须在**读入时**就报错 —— 行序是主键的一部分，不能拿一份断号的文件去重放。"""
    c = Checker()
    print(BAR); print("③ bucket_rows：seqid 断裂必须抛 TdError（临时小夹具，不动仓库那份）"); print(BAR)

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "detail.csv"

        def write(body: str) -> None:
            p.write_text(body, encoding="utf-8-sig")   # 带 BOM，顺带验 utf-8-sig 读法

        head = "seqid,atime,volt\n"

        def expect_bad(label: str, body: str) -> None:
            """临时写一份坏桶，必须抛 TdError（裸 KeyError/ValueError 也不过关）。"""
            write(body)
            _expect_td(c, label, lambda: T.bucket_rows(Path(td)), "seqid")

        expect_bad("seqid 跳号 1,3",
                   head + "1,2026-10-04 20:45:24,0.9\n3,2026-10-04 20:45:24,0.8\n")
        expect_bad("seqid 乱序 2,1,3",
                   head + "2,2026-10-04 20:45:24,0.9\n1,2026-10-04 20:45:24,0.8\n"
                          "3,2026-10-04 20:45:24,0.7\n")
        expect_bad("seqid 重复 1,2,2",
                   head + "1,2026-10-04 20:45:24,0.9\n2,2026-10-04 20:45:24,0.8\n"
                          "2,2026-10-04 20:45:24,0.7\n")
        expect_bad("seqid 不是整数（abc）",
                   head + "abc,2026-10-04 20:45:24,0.9\n")
        expect_bad("缺 seqid 列", "atime,volt\n2026-10-04 20:45:24,0.9\n")

        # 反面对照：**从 7 开始的连续段**必须通过（真夹具就是从 28386 开始的裁剪段）
        write(head + "7,2026-10-04 20:45:24,0.9\n8,2026-10-04 20:45:24,0.8\n")
        ok_rows = T.bucket_rows(Path(td))
        c.ok(len(ok_rows) == 2 and ok_rows[0]["seqid"] == "7",
             "★ 连续但不从 1 开始（7,8）→ 正常读出来（裁剪版样品就是这么切出来的）",
             str([r["seqid"] for r in ok_rows]))
    return c.report()


def test_rest_sql_against_fake_adapter() -> int:
    """④ REST 客户端：认证头 / BODY / code!=0 / HTTP 错 / 连不上 —— 五条都真发请求。"""
    c = Checker()
    print(BAR); print("④ REST 客户端（假 taosAdapter：只实现 POST /rest/sql，记下 SQL 与认证头）"); print(BAR)

    state = {"auth": None, "body": None, "path": None,
             "resp": {"code": 0, "column_meta": [], "rows": 1, "data": [["3.3.8.8"]]}}

    class FakeAdapter(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def _send(self, obj, code=200):
            self._send_raw(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                           code, "application/json")

        def _send_raw(self, b, code=200, ctype="text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            state["auth"] = self.headers.get("Authorization")
            state["body"] = self.rfile.read(n).decode("utf-8")
            state["path"] = self.path
            if state["body"] == "BOOM-TRIGGER-HTTP-500":
                self._send({"desc": "server exploded"}, 500)
            elif state["body"] == "TRIGGER-NOT-JSON":
                self._send_raw(b"<html>not json at all</html>")
            elif state["body"] == "TRIGGER-JSON-ARRAY":
                self._send_raw(b"[1, 2, 3]", ctype="application/json")
            else:
                self._send(state["resp"])

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeAdapter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        sql = "SELECT SERVER_VERSION()"
        got = T.rest_sql(base, sql, "root", "s3cret-pw")
        c.ok(got == [["3.3.8.8"]], "★ 正常返回 → data 原样解出来", str(got))
        want_auth = "Basic " + base64.b64encode(b"root:s3cret-pw").decode()
        c.ok(state["auth"] == want_auth,
             "★★ 认证头 = Basic base64(root:口令)（不是明文、不是别的编码）", str(state["auth"]))
        c.ok(state["path"] == "/rest/sql" and state["body"] == sql,
             "★★ BODY 就是那条 SQL（原样、没多拼东西）",
             f"path={state['path']!r} body={state['body']!r}")

        state["resp"] = {"code": 9730, "desc": "Invalid user or password"}
        try:
            T.rest_sql(base, "SELECT 1", "root", "wrong-pw")
            c.ok(False, "★ code!=0 → 抛 TdError（不许把失败当空结果）", "没抛")
        except T.TdError as exc:
            c.ok("9730" in str(exc) and "Invalid user or password" in str(exc),
                 "★★ code!=0 的 TdError 消息里带 code 与 desc", str(exc)[:110])

        try:
            T.rest_sql(base, "BOOM-TRIGGER-HTTP-500", "root", "s3cret-pw")
            c.ok(False, "★ HTTP 500 → 抛 TdError（不许漏成 urllib 的原生异常）", "没抛")
        except T.TdError as exc:
            c.ok("500" in str(exc), "★ HTTP 500 → 抛 TdError 且说清状态码", str(exc)[:110])

        for label, sql_body, needle in (
                ("返回体不是 JSON（HTML）", "TRIGGER-NOT-JSON", "不是 JSON"),
                ("返回体是 JSON 但不是对象（[1,2,3]）", "TRIGGER-JSON-ARRAY", "不是对象")):
            try:
                T.rest_sql(base, sql_body, "root", "s3cret-pw")
                c.ok(False, f"★ {label} → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok(needle in str(exc), f"★ {label} → 抛 TdError 且消息说清原因", str(exc)[:110])

        with socket.socket() as s:            # 占一个端口再放掉 ⇒ 基本没人监听
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]
        try:
            T.rest_sql(f"http://127.0.0.1:{dead_port}", "SELECT 1", "root", "x", timeout=2)
            c.ok(False, "★ 连不上 → 抛 TdError", "没抛")
        except T.TdError as exc:
            c.ok("连不上" in str(exc), "★ 连不上 → 抛 TdError，消息指出是连不上", str(exc)[:110])
    finally:
        srv.shutdown()
    return c.report()


# ── 假 taosAdapter 的"迷你库"：按收到的 INSERT 记账，并回答 SELECT COUNT(*) ────────────
# 库名/表名两边都允许带或不带反引号（我们的子表名带连字符，必须带反引号才合法）。
_IDENT = r"(?:`([^`]+)`|([\w\-]+))"

# ⑰ `SHOW CREATE DATABASE` 的真机返回：**两列** `[库名, 建库语句]`（2026-10-19 实测），
# 下面这串是**逐字照抄**的真机 `data[0][1]`（KEEP 三段写法、COMPACT_TIME_RANGE 逗号都在）——
# 谁把它写短了/改写了，真机上"解析取错格子"这类问题就再也测不出来了。
CREATE_DB_DDL = (
    "CREATE DATABASE `batterylab` BUFFER 64 CACHESIZE 1 CACHEMODEL 'none' COMP 2 DURATION 10d "
    "WAL_FSYNC_PERIOD 3000 MAXROWS 4096 MINROWS 100 STT_TRIGGER 2 KEEP 3650d,3650d,3650d "
    "PAGES 256 PAGESIZE 4 PRECISION 'ms' REPLICA 1 WAL_LEVEL 1 VGROUPS 2 SINGLE_STABLE 0 "
    "TABLE_PREFIX 0 TABLE_SUFFIX 0 TSDB_PAGESIZE 4 WAL_RETENTION_PERIOD 3600 "
    "WAL_RETENTION_SIZE 0 KEEP_TIME_OFFSET 0 ENCRYPT_ALGORITHM 'none' SS_CHUNKPAGES 131072 "
    "SS_KEEPLOCAL 525600m SS_COMPACT 1 COMPACT_INTERVAL 0d COMPACT_TIME_RANGE 0d,0d "
    "COMPACT_TIME_OFFSET 0h")

# ⑰ `DESCRIBE batterylab.points` 的真机列形状：只有 note='TAG' 的 6 行才是 tag
DESCRIBE_POINTS = [
    ["ts", "TIMESTAMP", 8, ""],
    ["seqid", "INT", 4, ""],
    ["stepid", "INT", 4, ""],
    ["cycleid", "INT", 4, ""],
    ["steptype", "NCHAR", 16, ""],
    ["testtime", "BIGINT", 8, ""],
    ["volt", "FLOAT", 4, ""],
    ["curr", "FLOAT", 4, ""],
    ["cap", "FLOAT", 4, ""],
    ["eng", "FLOAT", 4, ""],
    ["cpu", "FLOAT", 4, ""],
    ["box_id", "NCHAR", 32, "TAG"],
    ["devtype", "INT", 4, "TAG"],
    ["tester", "INT", 4, "TAG"],
    ["subdev", "INT", 4, "TAG"],
    ["slot", "INT", 4, "TAG"],
    ["test_run", "NCHAR", 32, "TAG"],
]


def _target_re(cmd: str):
    return re.compile(cmd + r"\s+" + _IDENT + r"\s*\.\s*" + _IDENT, re.I)


RE_INSERT = _target_re(r"INSERT\s+INTO")
RE_DROP = _target_re(r"DROP\s+TABLE\s+IF\s+EXISTS")
RE_COUNT = _target_re(r"SELECT\s+COUNT\(\*\)\s+FROM")
# ⑰ td_health 的水位查询：一条 SQL 拿 COUNT / FIRST(ts) / LAST(ts)（必须先于 RE_COUNT 判定）
RE_WATERMARK = _target_re(r"SELECT\s+COUNT\(\*\)\s*,\s*FIRST\(ts\)\s*,\s*LAST\(ts\)\s+FROM")
# ★ ins_tables 的查询也会被 RE_COUNT 命中（`FROM information_schema.ins_tables`），必须先接住它
RE_INTABLES = re.compile(r"information_schema\s*\.\s*`?ins_tables`?", re.I)
RE_TABLE_LIT = re.compile(r"table_name\s*=\s*'([^']*)'", re.I)


def _tbl(m) -> tuple:
    return m.group(1) or m.group(2), m.group(3) or m.group(4)


def _values_body(sql: str) -> str:
    return sql.split("VALUES", 1)[1]


def _count_tuples(sql: str) -> int:
    """数 VALUES 后面有几个顶层 `(...)` —— 靠括号深度，不靠逗号猜（串里可能有逗号）。"""
    depth, n = 0, 0
    for ch in _values_body(sql):
        if ch == "(":
            depth += 1
            if depth == 1:
                n += 1
        elif ch == ")":
            depth -= 1
    return n


def _tuples_of(sql: str) -> list:
    """把 VALUES 里每个顶层 `(...)` 的内容原样切出来（用来验上到线上的主键）。"""
    out, start, depth = [], None, 0
    for i, ch in enumerate(_values_body(sql)):
        if ch == "(":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and start is not None:
                out.append(_values_body(sql)[start:i])
    return out


def _ts_of(sql: str) -> list:
    return [int(t.split(",")[0]) for t in _tuples_of(sql)]


def _tags_of(sql: str) -> list:
    m = re.search(r"TAGS\s*\(([^)]*)\)", sql)
    if not m:
        return []
    return [t.strip().strip("'\"") for t in m.group(1).split(",")]


def _start_fake_adapter() -> tuple:
    """起一个只实现 `POST /rest/sql` 的假 taosAdapter；返回 (srv, base, state)。

    state["tables"] 就是那台"迷你库"：DROP 把那表清零、INSERT 按 VALUES 元组数累加、
    被问 COUNT(*) 时如实回答 —— 于是"我们发出去几行"与"库里几行"是两笔独立的账。
    可注入的旋钮（都是给"能失败"的用例用的）：
      · state["fail_insert_at"] = N  → 第 N 条 INSERT 返回 `code!=0`（模拟灌到一半断了）
      · state["fail_after_drop"] = True → DROP **照做**（表被清空）之后才返回 `code!=0`
        （模拟"DROP 已经生效、客户端却看到失败"这个最险的窗口）
      · state["count_delta"]   = d  → COUNT(*) 少报/多报 d（模拟静默丢点，验自核会拦）
    """
    state = {"sql": [], "batches": [], "tables": {}, "auth": None,
             "fail_insert_at": None, "fail_after_drop": False, "count_delta": 0,
             "insert_calls": 0,
             # ⑰ td_health 用的返回形状（默认值就是真机实录；用例按需改）
             "server_version": "3.3.8.8", "create_db": CREATE_DB_DDL,
             "create_db_row_prefix": ["batterylab"],      # 真机两列：第 1 格是库名
             "describe": list(DESCRIBE_POINTS), "describe_missing": False,
             "watermarks": {}}

    class FakeAdapter(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def _send(self, obj, code=200):
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n).decode("utf-8")
            state["sql"].append(body)
            state["auth"] = self.headers.get("Authorization")
            m = RE_INSERT.search(body)
            if m:
                state["insert_calls"] += 1
                if state["fail_insert_at"] == state["insert_calls"]:
                    self._send({"code": 9768, "desc": "Query timed out (fake 注入)"})
                    return
                cnt = _count_tuples(body)
                tbl = _tbl(m)[1]
                state["batches"].append(cnt)
                state["tables"][tbl] = state["tables"].get(tbl, 0) + cnt
                self._send({"code": 0, "column_meta": [["affected_rows", "INT", 4]],
                            "data": [[cnt]], "rows": 1})
                return
            m = RE_DROP.search(body)
            if m:
                state["tables"][_tbl(m)[1]] = 0        # ★ 表**真的被清了**
                if state["fail_after_drop"]:
                    self._send({"code": 9768, "desc": "Query timed out (fake: DROP 之后才炸)"})
                    return
                self._send({"code": 0, "column_meta": [["affected_rows", "INT", 4]],
                            "data": [[0]], "rows": 1})
                return
            if RE_INTABLES.search(body):        # ★ 表在不在（必须先于 RE_COUNT 判定）
                mt = RE_TABLE_LIT.search(body)
                tbl = mt.group(1) if mt else ""
                self._send({"code": 0, "column_meta": [["count(*)", "BIGINT", 8]],
                            "data": [[1 if tbl in state["tables"] else 0]], "rows": 1})
                return
            # ── ⑰ td_health 的三条只读查询（形状照抄真机） ─────────────────────────────
            if re.search(r"SELECT\s+SERVER_VERSION\(\)", body, re.I):
                self._send({"code": 0, "column_meta": [["server_version()", "NCHAR", 32]],
                            "data": [[state["server_version"]]], "rows": 1})
                return
            if re.search(r"^\s*SHOW\s+CREATE\s+DATABASE\b", body, re.I):
                # ★ 真机形状是**两列** `[库名, 建库语句]`：建库语句在第 2 格，不在 data[0][0]
                row = list(state.get("create_db_row_prefix") or []) + [state["create_db"]]
                self._send({"code": 0,
                            "column_meta": [["col", "NCHAR", 2048]] * len(row),
                            "data": [row], "rows": 1})
                return
            if re.search(r"^\s*DESCRIBE\b", body, re.I):
                if state["describe_missing"]:
                    self._send({"code": 9820, "desc": "Table does not exist (fake 注入)"})
                    return
                self._send({"code": 0,
                            "column_meta": [["field", "NCHAR", 64], ["type", "NCHAR", 16],
                                            ["length", "INT", 4], ["note", "NCHAR", 8]],
                            "data": state["describe"], "rows": len(state["describe"])})
                return
            m = RE_WATERMARK.search(body)
            if m:                               # ★ 必须先于 RE_COUNT（它也能匹配 COUNT 前缀）
                tbl = _tbl(m)[1]
                wm = state["watermarks"].get(tbl)
                if wm is None:
                    n = max(0, state["tables"].get(tbl, 0) + state["count_delta"])
                    wm = [n, state.get("first_ts"), state.get("last_ts")]
                self._send({"code": 0,
                            "column_meta": [["count(*)", "BIGINT", 8],
                                            ["first(ts)", "TIMESTAMP", 8],
                                            ["last(ts)", "TIMESTAMP", 8]],
                            "data": [list(wm)], "rows": 1})
                return
            m = RE_COUNT.search(body)
            if m:
                cnt = max(0, state["tables"].get(_tbl(m)[1], 0) + state["count_delta"])
                self._send({"code": 0, "column_meta": [["count(*)", "BIGINT", 8]],
                            "data": [[cnt]], "rows": 1})
                return
            self._send({"code": 0, "column_meta": [["affected_rows", "INT", 4]],
                        "data": [[0]], "rows": 1})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeAdapter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", state


def _make_bucket(root: Path, n: int, channel: str = "27-188-10-4", testid: str = "266",
                 per_second: int = 7) -> Path:
    """造一个 n 行的**合法**桶（seqid 1..n 连续；每 per_second 行落在同一秒）。

    ★ 为什么要造而不是用仓库那份裁剪样品（13,436 行）：分批/幂等的断言要与**真机跑的那份**
      是同一批数字（9 批、末批 1821、共 41,821）—— 样品只有 13,436 行，对不上。
    """
    d = Path(root) / f"channel={channel}" / f"testid={testid}"
    d.mkdir(parents=True, exist_ok=True)
    base = datetime.datetime(2026, 10, 4, 20, 45, 0)
    kinds = ("dc", "cc", "rest")
    out = ["seqid,stepid,cycleid,steptype,testtime,atime,volt,curr,cap,eng,CPU,dbc"]
    for i in range(n):
        at = (base + datetime.timedelta(seconds=i // per_second)).strftime("%Y-%m-%d %H:%M:%S")
        out.append(f"{i + 1},{i // 100 + 1},{i // 500},{kinds[i % 3]},{(i % 1000) * 300},{at},"
                   f"0.919277846813202,-0.000577703234739602,4.81459103696125E-08,0,"
                   f"35.8499984741211,[]")
    (d / "detail.csv").write_text("\n".join(out) + "\n", encoding="utf-8-sig")
    (d / "steps.csv").write_text("stepid,cycleid,steptype\n1,1,dc\n", encoding="utf-8")
    (d / "progress.json").write_text('{"testid": "%s", "finished": true}\n' % testid, encoding="utf-8")
    return d


N_ROWS = 41821                     # 真桶（channel=27-188-10-4/testid=266）的确切行数
SUB_NAME = "box-ty1200_ch_27_188_10_4_t266"


def test_ingest_flow_on_fake_adapter() -> int:
    """⑤⑥⑦⑧ ingest()：先建库建表 → 5000 行一批 → 写台账 → 同哈希再来一次只 skip；force 真发 DROP。"""
    c = Checker()
    print(BAR); print(f"⑤⑥⑦⑧ ingest()：{N_ROWS} 行灌进假 taosAdapter（DDL → 分批 → 台账 → 幂等 → force）")
    print(BAR)

    if not hasattr(T, "ingest"):
        c.ok(False, "★ td_ingest.ingest 存在", "还没有（TDD 的第一条红）")
        return c.report()

    srv, base, state = _start_fake_adapter()
    try:
        with tempfile.TemporaryDirectory() as td:
            bucket = _make_bucket(Path(td), N_ROWS)
            ledger = Path(td) / "td_ledger.json"

            stat = T.ingest(bucket, base, "root", "pw", "box-ty1200", ledger)

            # ① 先建库建表（★ 不再按"第 0/1 条"取：台账守卫会先发一条 ins_tables 查询）
            ddl_db = next((s for s in state["sql"] if s.startswith("CREATE DATABASE")), "")
            ddl_st = next((s for s in state["sql"] if s.startswith("CREATE STABLE")), "")
            c.ok(ddl_db.startswith("CREATE DATABASE IF NOT EXISTS batterylab")
                 and "VGROUPS 2" in ddl_db and "BUFFER 64" in ddl_db and "REPLICA 1" in ddl_db,
                 "①a 有一条 CREATE DATABASE ... VGROUPS 2 ... BUFFER 64", ddl_db[:100])
            cols = ("ts TIMESTAMP", "seqid INT", "stepid INT", "cycleid INT", "steptype NCHAR(16)",
                    "testtime BIGINT", "volt FLOAT", "curr FLOAT", "cap FLOAT", "eng FLOAT",
                    "cpu FLOAT")
            c.ok(ddl_st.startswith("CREATE STABLE IF NOT EXISTS batterylab.points")
                 and all(k in ddl_st for k in cols),
                 "①b CREATE STABLE：11 列（`dbc` 不入库、`CPU` 入成 cpu）逐项齐全",
                 ddl_st[:130])
            c.ok("TAGS (box_id NCHAR(32)" in ddl_st and "test_run NCHAR(32)" in ddl_st
                 and "subdev INT" in ddl_st and "slot INT" in ddl_st,
                 "①c TAGS 六项齐全（box_id/devtype/tester/subdev/slot/test_run）", ddl_st[-110:])
            first_insert = min(i for i, s in enumerate(state["sql"]) if RE_INSERT.search(s))
            c.ok(state["sql"].index(ddl_db) < first_insert
                 and state["sql"].index(ddl_st) < first_insert,
                 "①d DDL 都发在 INSERT 之前（先有库表才灌）",
                 str([s[:20] for s in state["sql"][:3]]))

            # ② 分批
            c.ok(state["batches"] == [5000] * 8 + [N_ROWS - 8 * 5000],
                 f"②a {N_ROWS} 行 → 9 批（前 8 批各 5000、末批 {N_ROWS - 8 * 5000}）",
                 str(state["batches"]))
            c.ok(max(state["batches"]) <= T.BATCH_ROWS and T.BATCH_ROWS == 5000,
                 "②b 每批 ≤ BATCH_ROWS = 5000", f"max={max(state['batches'])} BATCH_ROWS={T.BATCH_ROWS}")
            c.ok(sum(state["batches"]) == N_ROWS and stat["batches"] == 9,
                 "②c 发出去的行数总和 = 41821 = 输入行数（批数 9）",
                 f"sum={sum(state['batches'])} stat={stat['batches']}")
            c.ok(stat["rows"] == N_ROWS and stat["db_count"] == N_ROWS,
                 "②d 返回 rows=41821，且灌完自己 COUNT(*) 复核也 = 41821（假库按收到的 INSERT 记的账）",
                 f"rows={stat.get('rows')} db_count={stat.get('db_count')}")
            c.ok(stat["skipped"] is False and stat["elapsed_s"] >= 0,
                 "②e 首次入库 skipped=False、带耗时", str({k: stat.get(k) for k in ("skipped", "elapsed_s")}))

            # ★ 取**第一条** INSERT（走 `first_insert` 那个下标），**不许取最短那条**：
            #   下面 ②j 验的是"键真的上到线上"，期望值是第一批开头的绝对秒（20:45:00 → …900000）；
            #   41,821 行会切成 9 批，最短的是末批 1821 行（起在 22:20:14）—— 拿它来核绝对秒必红。
            first = state["sql"][first_insert]
            c.ok(T.subtable_name("box-ty1200", 27, 188, 10, 4, "266") == SUB_NAME,
                 "②f subtable_name(...) = box-ty1200_ch_27_188_10_4_t266", T.subtable_name(*
                     ("box-ty1200", 27, 188, 10, 4, "266")))
            c.ok(all(f"`batterylab`.`{SUB_NAME}`" in s for s in state["sql"] if RE_INSERT.search(s)),
                 "②g 每条 INSERT 都打在 <box>_ch_27_188_10_4_t266 上（子表名带盒标识，库内全局唯一）",
                 str([s[:60] for s in state["sql"] if RE_INSERT.search(s)][:1]))
            c.ok(_tags_of(first) == ["box-ty1200", "27", "188", "10", "4", "266"],
                 "②h TAGS = 盒标识 + 通道四段 + testid（testid 会重复 ⇒ subdev/slot 一个都不能省）",
                 str(_tags_of(first)))
            c.ok("USING batterylab.points" in first and "`batterylab`.`" + SUB_NAME + "`" in first,
                 "②i 用 INSERT INTO <子表> USING batterylab.points TAGS (...)（超级表 + 子表一起建）",
                 first[:90])

            ts = _ts_of(first)
            c.ok(ts[0] == 1791117900000 and ts[6] == 1791117900006 and ts[7] == 1791117901000,
                 "②j 主键真的上到线上：同一秒 7 行按行序错开 1ms、换秒就进位"
                 "（1791117900000 / …006 / …1000）", str(ts[:9]))
            c.ok(len(set(ts)) == len(ts) and ts == sorted(ts),
                 "②k 一批内 ts 零重复、严格单调（重放不丢点）", f"{len(ts) - len(set(ts))} 个重复")

            # ③ 台账
            led = json.loads(ledger.read_text(encoding="utf-8"))
            c.ok(list(led) == ["box-ty1200|27-188-10-4|266"],
                 "③a 台账键 = '<box_id>|<channel>|<testid>'（★ 终审：必须带盒标识）",
                 str(list(led)))
            e = led["box-ty1200|27-188-10-4|266"]
            c.ok(e["file_hash"] == hashlib.sha256((bucket / "detail.csv").read_bytes()).hexdigest(),
                 "③b file_hash = sha256(detail.csv 的字节)（测试里独立算一遍比对）", str(e["file_hash"])[:20])
            c.ok(e["rows"] == N_ROWS and e["batches"] == 9,
                 "③c 台账记了 rows=41821 / batches=9",
                 str({k: e.get(k) for k in ("rows", "batches")}))
            c.ok(re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", str(e.get("ingested_at"))) is not None,
                 "③d ingested_at 是本地时刻 YYYY-MM-DD HH:MM:SS（不带 ISO 的 T）", str(e.get("ingested_at")))
            c.ok(e["parser_version"] == T.PARSER_VERSION and bool(T.PARSER_VERSION),
                 "③e parser_version 跟着数据走（写法一变就要能看出来）", str(e.get("parser_version")))
            c.ok(e["ts_mode"] == "rule" and e["subtable"] == SUB_NAME,
                 "③f 台账还记下 ts_mode 与子表名（下次重灌知道上次是怎么灌的）",
                 str([e.get("ts_mode"), e.get("subtable")]))
            c.ok(e.get("state") == "done" and Path(e.get("bucket", "")).is_absolute()
                 and Path(e["bucket"]).resolve() == bucket.resolve(),
                 "★ ③g 台账记 state=done 与**绝对路径的桶**（换桶/断点续灌都靠它判断）",
                 str([e.get("state"), e.get("bucket")]))

            # ④ 幂等：同一个桶再灌一次
            state["sql"].clear(); state["batches"].clear()
            stat2 = T.ingest(bucket, base, "root", "pw", "box-ty1200", ledger)
            c.ok(stat2["skipped"] is True and stat2["batches"] == 0,
                 "④a 同一桶第二遍 → skipped=True、batches=0",
                 str({k: stat2.get(k) for k in ("skipped", "batches")}))
            c.ok(not [s for s in state["sql"] if RE_INSERT.search(s)],
                 "④b ★★ 第二遍**一条 INSERT 都没发**（同哈希 ⇒ 幂等，不重灌）",
                 f"收到 {len(state['sql'])} 条 SQL")
            c.ok(state["sql"] == [],
                 "④c 第二遍**一个请求都没发**（skip 是纯本地判断，不碰库）",
                 str([s[:40] for s in state["sql"]]))
            c.ok(json.loads(ledger.read_text(encoding="utf-8")) == led,
                 "④d 台账没被改写（ingested_at 还是第一遍那个）", "台账变了")

            # ⑤ --force：真发 DROP 再重灌
            state["sql"].clear(); state["batches"].clear()
            stat3 = T.ingest(bucket, base, "root", "pw", "box-ty1200", ledger, force=True)
            drops = [s for s in state["sql"] if RE_DROP.search(s)]
            c.ok(len(drops) == 1 and f"`batterylab`.`{SUB_NAME}`" in drops[0],
                 "⑤a --force → **真的发** DROP TABLE IF EXISTS（那张子表，不是只改个标记）",
                 str(drops)[:110])
            c.ok(state["sql"].index(drops[0])
                 < min(i for i, s in enumerate(state["sql"]) if RE_INSERT.search(s)),
                 "⑤b DROP 在 INSERT 之前（先清干净再灌）",
                 str([s[:24] for s in state["sql"][:4]]))
            c.ok(stat3["skipped"] is False and sum(state["batches"]) == N_ROWS,
                 "⑤c force 重灌还是 41821 行（不是接着往上加）",
                 f"sum={sum(state['batches'])} skipped={stat3.get('skipped')}")
            sub_counts = [s for s in state["sql"] if RE_COUNT.search(s) and not RE_INTABLES.search(s)]
            c.ok(sub_counts and sub_counts[-1] == state["sql"][-1],
                 "⑤d 灌完**最后一条**是子表 COUNT(*) 自核（行数不对要能当场看见）",
                 str([s[:60] for s in sub_counts]))

            # ⑥ 桶变了（哈希不同）→ 不许静默当 skip
            with open(bucket / "detail.csv", "a", encoding="utf-8", newline="") as f:
                f.write(f"{N_ROWS + 1},{N_ROWS // 100 + 1},{N_ROWS // 500},dc,0,"
                        f"2026-10-04 22:24:34,0.5,-0.001,0,0,35.8,[]\n")
            state["sql"].clear(); state["batches"].clear()
            stat4 = T.ingest(bucket, base, "root", "pw", "box-ty1200", ledger)
            c.ok(stat4["skipped"] is False and stat4["rows"] == N_ROWS + 1,
                 "⑥a 桶变了（哈希不同）→ 自动重灌 + 更新台账（不许拿旧哈希当 skip 把新行漏掉）",
                 str({k: stat4.get(k) for k in ("skipped", "rows")}))
            c.ok(sum(state["batches"]) == N_ROWS + 1
                 and len([s for s in state["sql"] if RE_DROP.search(s)]) == 1,
                 "⑥b 重灌前先 DROP（否则库里会变成两份、COUNT 还看着挺合理）",
                 f"sum={sum(state['batches'])} drops="
                 f"{len([s for s in state['sql'] if RE_DROP.search(s)])}")
    finally:
        srv.shutdown()
    return c.report()


def test_ts_mode_and_loud_errors() -> int:
    """⑨⑩ ts_mode（rule / naive）与坏输入：一律 TdError，不许静默。"""
    c = Checker()
    print(BAR); print("⑨⑩ ts_mode：rule 用行序、naive 用 atime×1000（会撞键，留给 Task 6 做实验）；坏输入大声报错")
    print(BAR)

    if not hasattr(T, "ingest"):
        c.ok(False, "★ td_ingest.ingest 存在", "还没有（TDD 的第一条红）")
        return c.report()

    srv, base, state = _start_fake_adapter()
    try:
        with tempfile.TemporaryDirectory() as td:
            # 3 行全在同一秒 ⇒ rule 与 naive 的差别在这一秒里就看得出来
            bucket = _make_bucket(Path(td) / "same_sec", 3, channel="27-188-10-5", testid="301",
                                  per_second=99)

            st = T.ingest(bucket, base, "root", "pw", "box-ty1200",
                          Path(td) / "l1.json", ts_mode="rule")
            ins = [s for s in state["sql"] if RE_INSERT.search(s)]
            c.ok(len(ins) == 1 and T.subtable_name("box-ty1200", 27, 188, 10, 5, "301")
                 == "box-ty1200_ch_27_188_10_5_t301" and "box-ty1200_ch_27_188_10_5_t301" in ins[0],
                 "⑨a 换一个通道（10-5/301）→ 子表名与 TAG 跟着变（不是写死 10-4/266）",
                 ins[0][:70] if ins else "没有 INSERT")
            c.ok(_tags_of(ins[0]) == ["box-ty1200", "27", "188", "10", "5", "301"],
                 "⑨b 10-5/301 的 TAG = 27,188,10,5 + 301", str(_tags_of(ins[0])))
            ts = _ts_of(ins[0])
            c.ok(ts == [1791117900000, 1791117900001, 1791117900002],
                 "⑨c rule：同秒 3 行 → 3 个不同主键（差 1ms）", str(ts))

            # ★ 这一遍必须带 force：换了个台账文件（相当于台账丢了）再灌**同一个桶**，
            #   我们的规矩是"台账里没有 key ⇒ 不 DROP"，而那台子表上还留着上一遍的 3 行 ⇒
            #   灌完的 COUNT(*) 自核会（正确地）当场报错。真机上做这个对照也是 `--force --ts-mode naive`
            #   （见 docs/superpowers/plans/2026-10-18-tdengine-poc.md Task 6 Step 2）。
            state["sql"].clear(); state["batches"].clear()
            T.ingest(bucket, base, "root", "pw", "box-ty1200", Path(td) / "l2.json",
                     force=True, ts_mode="naive")
            ins = [s for s in state["sql"] if RE_INSERT.search(s)]
            c.ok(_ts_of(ins[0]) == [1791117900000] * 3,
                 "⑩a naive：同秒 3 行**撞成同一个主键**（atime×1000）—— Task 6 就是拿它去问"
                 "TDengine\"同 ts 是覆盖还是报错\"", str(_ts_of(ins[0])))

            _expect_td(c, "ts_mode 写错（--ts-mode 只认 rule/naive）",
                       lambda: T.ingest(bucket, base, "root", "pw", "box-ty1200",
                                        Path(td) / "l3.json", ts_mode="atime"), "ts_mode")
            _expect_td(c, "桶的目录名不是 channel=/testid= 形状",
                       lambda: T.ingest(Path(td) / "same_sec" / "channel=27-188-10-5", base,
                                        "root", "pw", "box-ty1200", Path(td) / "l4.json"), "testid=")
            empty = Path(td) / "empty" / "channel=27-188-10-4" / "testid=266"
            empty.mkdir(parents=True)          # 名字对、文件不在
            _expect_td(c, "桶里没有 detail.csv",
                       lambda: T.ingest(empty, base, "root", "pw", "box-ty1200",
                                        Path(td) / "l5.json"), "detail.csv")
            bad_ledger = Path(td) / "bad.json"
            bad_ledger.write_text("{oops", encoding="utf-8")
            _expect_td(c, "台账文件不是合法 JSON",
                       lambda: T.ledger_load(bad_ledger), "台账")

            # 缺 volt 列：数字列读不出来也必须 TdError（不许裸 KeyError）
            bad = Path(td) / "bad_bucket" / "channel=27-188-10-4" / "testid=266"
            bad.mkdir(parents=True)
            (bad / "detail.csv").write_text(
                "seqid,stepid,cycleid,steptype,testtime,atime,curr\n"
                "1,1,1,dc,0,2026-10-04 20:45:24,-0.001\n", encoding="utf-8")
            _expect_td(c, "缺 volt 列（第 1 行的 volt 读不出来）",
                       lambda: T.ingest(bad, base, "root", "pw", "box-ty1200",
                                        Path(td) / "l6.json"), "volt")

            # 台账：load/save 往返（空文件 → {}，不是抛错）
            p = Path(td) / "rt.json"
            c.ok(T.ledger_load(p) == {}, "⑩b 台账文件不存在 → 空台账（不是抛错）", "不是 {}")
            T.ledger_save(p, {"27-188-10-4|266": {"rows": 1}})
            c.ok(T.ledger_load(p) == {"27-188-10-4|266": {"rows": 1, "state": "done"}},
                 "⑩c ledger_save/load 往返：原字段一个不少；读的时候会补 state=done"
                 "（认不出 box_id 的旧键原样留着，不猜盒标识）", str(T.ledger_load(p)))
    finally:
        srv.shutdown()
    return c.report()


def test_duplicate_guards_and_pending_resume() -> int:
    """⑫ 三条"静默重复"的口子 + 半灌自愈（pending）+ COUNT 自核本身 —— 全打假 taosAdapter。"""
    c = Checker()
    print(BAR); print("⑫ 守卫：库里已有行 / 同一 key 换桶 / 同字节另一 key；pending 续灌；COUNT 自核拦截")
    print(BAR)

    if not hasattr(T, "STATE_PENDING"):
        c.ok(False, "★ td_ingest 有 pending/done 状态（TDD 的第一条红）", "还没有")
        return c.report()

    srv, base, state = _start_fake_adapter()
    KEY = "box-ty1200|27-188-10-4|266"
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # ── (a) 灌到一半断了（第 2 批超时）→ 台账 pending → 重跑（不带 force）先 DROP 再灌 ──
            bucket = _make_bucket(root / "half", 12000)      # 12000 行 = 3 批（5000/5000/2000）
            ledger = root / "led.json"
            state["fail_insert_at"] = 2
            try:
                T.ingest(bucket, base, "root", "pw", "box-ty1200", ledger)
                c.ok(False, "★★ 第 2 批失败 → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok("重跑" in str(exc) and "pending" in str(exc),
                     "★ ②a 失败消息给出出路（「台账已记 pending ⇒ 直接重跑」；要强灌用 --force）",
                     str(exc)[-110:])
            led = json.loads(ledger.read_text(encoding="utf-8"))
            c.ok(led.get(KEY, {}).get("state") == "pending",
                 "★★ ②b 台账里是 pending（第 1 批 INSERT **之前**就写下了）",
                 str(led.get(KEY, {}).get("state")))
            c.ok(state["tables"].get(SUB_NAME) == 5000,
                 "★ ②c 假库里留下半份行（5000）—— 正是要靠 pending 自愈的场景",
                 str(state["tables"].get(SUB_NAME)))
            c.ok(not [s for s in state["sql"] if RE_DROP.search(s)],
                 "★ ②d 第一遍没有 DROP（首次入库本来就该直接灌）", "第一次就 DROP 了")

            state["fail_insert_at"] = None
            state["sql"].clear(); state["batches"].clear()
            stat = T.ingest(bucket, base, "root", "pw", "box-ty1200", ledger)
            drops = [i for i, s in enumerate(state["sql"]) if RE_DROP.search(s)]
            ins = [i for i, s in enumerate(state["sql"]) if RE_INSERT.search(s)]
            c.ok(stat["skipped"] is False and stat["db_count"] == 12000,
                 "★★ ②e 重跑（**不带 --force**）成功，db_count=12000", str(stat))
            c.ok(len(drops) == 1 and ins and drops[0] < min(ins),
                 "★★ ②f pending 续灌真的**先 DROP 再重灌**（不用人工介入）",
                 f"drops={drops[:2]} insert_at={ins[:2]}")
            c.ok(sum(state["batches"]) == 12000 and state["tables"][SUB_NAME] == 12000,
                 "★ ②g 重灌后库里就是 12000（不是 12000+5000）",
                 f"sum={sum(state['batches'])} db={state['tables'][SUB_NAME]}")
            led = json.loads(ledger.read_text(encoding="utf-8"))
            c.ok(led[KEY]["state"] == "done" and led[KEY]["db_count"] == 12000,
                 "★ ②h 成功后改写 done（并留下 db_count）", str(led[KEY].get("state")))

            # ── (b) 库里已有行、台账里没有该 key → 拒绝，且不发 INSERT ──
            b2 = _make_bucket(root / "g2", 300, channel="27-188-10-6", testid="901")
            sub2 = T.subtable_name("box-ty1200", 27, 188, 10, 6, "901")
            state["sql"].clear(); state["tables"][sub2] = 7
            led2 = root / "led2.json"
            try:
                T.ingest(b2, base, "root", "pw", "box-ty1200", led2)
                c.ok(False, "★★ 库里已有行、台账没有该 key → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok("已经有 7 行" in str(exc) and "--force" in str(exc),
                     "★★ ①守卫：拒绝重灌并且明说出路（--force）", str(exc)[:130])
            c.ok(not [s for s in state["sql"] if RE_INSERT.search(s)],
                 "★★ ①守卫：**一条 INSERT 都没发**（拒绝就是拒绝）",
                 str([s[:40] for s in state["sql"] if RE_INSERT.search(s)]))
            c.ok(not led2.exists(), "★ ①守卫：拒绝发生在写 pending 之前（台账文件都没建）", "台账被写了")

            # ── (c) 同一个 key 换**另一份桶** → 拒绝（否则会把原桶 DROP 掉、装进小桶还报成功）──
            state["tables"][sub2] = 0
            T.ingest(b2, base, "root", "pw", "box-ty1200", led2)     # 先把 300 行那桶灌进去
            other = _make_bucket(root / "g2_other", 301, channel="27-188-10-6", testid="901")
            state["sql"].clear()
            try:
                T.ingest(other, base, "root", "pw", "box-ty1200", led2)
                c.ok(False, "★★ 同一个 key 换成另一份桶 → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok("另一个桶" in str(exc) and "--force" in str(exc),
                     "★★ ②守卫：点名台账记的桶路径，并给出出路（--force）", str(exc)[:130])
            c.ok(not [s for s in state["sql"] if RE_INSERT.search(s)],
                 "★★ ②守卫：也没发 INSERT", "发了")

            # ── (d) 同一份字节已经在**别的 key** 下灌过 → 拒绝 ──
            b3 = _make_bucket(root / "g3", 50, channel="27-188-10-7", testid="902")
            h3 = hashlib.sha256((b3 / "detail.csv").read_bytes()).hexdigest()
            led3 = root / "led3.json"
            led3.write_text(json.dumps({"other-box|27-188-10-7|902": {
                "state": "done", "file_hash": h3, "rows": 50, "bucket": str(b3.resolve()),
                "box_id": "other-box", "channel": "27-188-10-7", "testid": "902"}}),
                encoding="utf-8")
            state["sql"].clear()
            try:
                T.ingest(b3, base, "root", "pw", "box-ty1200", led3)
                c.ok(False, "★★ 同一份字节已在别的 key 下灌过 → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok("已经以" in str(exc) and "--force" in str(exc),
                     "★★ ③守卫：点名是哪个 key 灌过（同内容两张子表没有意义）", str(exc)[:130])

            # ── (e) COUNT 自核本身：库里少一行必须当场抛（这条主防线以前从没验过它会抛）──
            b4 = _make_bucket(root / "g4", 40, channel="27-188-10-8", testid="903")
            led4 = root / "led4.json"
            state["count_delta"] = -1           # 假库少报一行（模拟静默丢点）
            try:
                T.ingest(b4, base, "root", "pw", "box-ty1200", led4)
                c.ok(False, "★★ COUNT(*) 与发出去的行数不等 → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok("对不上" in str(exc) and "pending" in str(exc),
                     "★★ COUNT 自核：消息带差值 + pending 出路（这条是防「静默丢点」的主防线）",
                     str(exc)[:130])
            led4d = json.loads(led4.read_text(encoding="utf-8"))
            c.ok(led4d["box-ty1200|27-188-10-8|903"]["state"] == "pending",
                 "★ COUNT 不过时台账停在 pending（不是 done）", str(led4d))
            state["count_delta"] = 0            # "修好了"再来一遍：不带 force 也要能自愈
            state["sql"].clear()
            stat4 = T.ingest(b4, base, "root", "pw", "box-ty1200", led4)
            c.ok(stat4["skipped"] is False and stat4["db_count"] == 40
                 and [s for s in state["sql"] if RE_DROP.search(s)],
                 "★ COUNT 恢复后重跑自愈（DROP → 灌 → done=40）", str(stat4))

            # ── (g) --force 的窗口：DROP 已生效、客户端才看到失败 → 台账必须已经是 pending ──
            #   （复审残留第 1 条：原顺序是 DROP → 写 pending，窗口里死掉会留下 done + 同哈希 ⇒
            #    原样重跑返回 skipped=True 而库里是 0 行 = 静默丢数）
            b8 = _make_bucket(root / "g8", 200, channel="27-188-10-2", testid="906")
            sub8 = T.subtable_name("box-ty1200", 27, 188, 10, 2, "906")
            led8 = root / "led8.json"
            state["sql"].clear()
            T.ingest(b8, base, "root", "pw", "box-ty1200", led8)      # 先正常灌一份（done）
            state["sql"].clear()
            state["fail_after_drop"] = True                            # DROP 会生效，然后才报错
            try:
                T.ingest(b8, base, "root", "pw", "box-ty1200", led8, force=True)
                c.ok(False, "★★ (g) DROP 之后才炸 → 抛 TdError", "没抛")
            except T.TdError:
                pass
            e8 = json.loads(led8.read_text(encoding="utf-8"))["box-ty1200|27-188-10-2|906"]
            c.ok(e8.get("state") == "pending",
                 "★★ (g) 台账已经是 **pending**（不是 done）—— pending 必须落在 DROP **之前**，"
                 "否则重跑会 skipped=True 而库里已空", str(e8.get("state")))
            c.ok(state["tables"].get(sub8) == 0,
                 "★ (g) 假库那份真的被 DROP 清了（正是最险的那个窗口）", str(state["tables"].get(sub8)))
            state["fail_after_drop"] = False
            state["sql"].clear(); state["batches"].clear()
            stat8 = T.ingest(b8, base, "root", "pw", "box-ty1200", led8)
            drops8 = [i for i, s in enumerate(state["sql"]) if RE_DROP.search(s)]
            ins8 = [i for i, s in enumerate(state["sql"]) if RE_INSERT.search(s)]
            c.ok(stat8["skipped"] is False and stat8["db_count"] == 200,
                 "★★ (g) 不带 force 重跑自愈（**不是** skipped）", str(stat8))
            c.ok(bool(drops8) and bool(ins8) and drops8[0] < min(ins8),
                 "★ (g) 自愈那一路先 DROP 再重灌", f"drops={drops8} ins={ins8[:1]}")

            # ── (h) 别的 key 上只是 pending 也要守（换 --box-id 重跑不许放行）──
            b9 = _make_bucket(root / "g9", 60, channel="27-188-10-3", testid="907")
            h9 = hashlib.sha256((b9 / "detail.csv").read_bytes()).hexdigest()
            led9 = root / "led9.json"
            led9.write_text(json.dumps({"box-other|27-188-10-3|907": {
                "state": "pending", "file_hash": h9, "rows": 60, "bucket": str(b9.resolve()),
                "box_id": "box-other", "channel": "27-188-10-3", "testid": "907"}}),
                encoding="utf-8")
            state["sql"].clear()
            try:
                T.ingest(b9, base, "root", "pw", "box-ty1200", led9)
                c.ok(False, "★★ (h) 别的 key 上是 pending 也要守（换 --box-id 重跑不许放行）", "没抛")
            except T.TdError as exc:
                c.ok("pending" in str(exc) and "--force" in str(exc),
                     "★★ (h) 守卫对 pending 同样生效，且消息说清那份是 pending（半份+全份=两张表）",
                     str(exc)[:130])
            c.ok(not [s for s in state["sql"] if RE_INSERT.search(s)],
                 "★★ (h) 也没发 INSERT", "发了")
            # 反面对照：**同一个 key** 的 pending 仍然自愈（不是一刀切拒绝）—— 见 (a) 那条

            # ── (f) 老形状台账（`channel|testid`）照样读得出来（数据契约：加而不改）──
            b5 = _make_bucket(root / "g5", 25, channel="27-188-10-9", testid="904")
            sub5 = T.subtable_name("box-ty1200", 27, 188, 10, 9, "904")
            h5 = hashlib.sha256((b5 / "detail.csv").read_bytes()).hexdigest()
            led5 = root / "led5.json"
            led5.write_text(json.dumps({"27-188-10-9|904": {
                "file_hash": h5, "rows": 25, "batches": 1, "state": "done", "subtable": sub5,
                "box_id": "box-ty1200", "channel": "27-188-10-9", "testid": "904",
                "parser_version": T.PARSER_VERSION, "ts_mode": "rule",
                "ingested_at": "2026-10-19 00:00:00"}}), encoding="utf-8")
            state["sql"].clear()
            stat5 = T.ingest(b5, base, "root", "pw", "box-ty1200", led5)
            c.ok(stat5["skipped"] is True and state["sql"] == [],
                 "★★ 老形状台账照样命中 → 跳过、**一条请求都不发**（老数据的台账要能读）",
                 f"skipped={stat5.get('skipped')} sql={len(state['sql'])}")
            c.ok(list(T.ledger_load(led5)) == ["box-ty1200|27-188-10-9|904"],
                 "★ ledger_load 把旧键就地升级成带盒标识的新键",
                 str(list(T.ledger_load(led5))))
            up = T.ledger_load(led5)["box-ty1200|27-188-10-9|904"]
            c.ok(up.get("state") == "done" and up.get("upgraded_from") == "27-188-10-9|904",
                 "★ 升级后的条目补齐 state=done 并留下 upgraded_from（读台账的人看得出来）",
                 str({k: up.get(k) for k in ("state", "upgraded_from")}))
            # ★ 已经升级过、但缺 state 的老条目（真机上那份台账就是这个形状）也要补齐
            led6 = root / "led6.json"
            led6.write_text(json.dumps({"box-ty1200|27-188-10-9|904": {
                "file_hash": h5, "rows": 25, "subtable": sub5}}), encoding="utf-8")
            e6 = T.ledger_load(led6)["box-ty1200|27-188-10-9|904"]
            c.ok(e6.get("state") == "done",
                 "★ 缺 state 的老条目读出来补 done（不然台账里两种形状混着）", str(e6.get("state")))
            # ★ 老条目（没记桶路径）+ 内容不同 ⇒ 也没法确认是不是同一个桶 ⇒ 拒绝
            b7 = _make_bucket(root / "g7", 26, channel="27-188-10-9", testid="904")
            state["sql"].clear()
            try:
                T.ingest(b7, base, "root", "pw", "box-ty1200", led6)
                c.ok(False, "★★ 老台账条目没记桶路径、内容又不同 → 抛 TdError", "没抛")
            except T.TdError as exc:
                c.ok("老条目" in str(exc) and "--force" in str(exc),
                     "★★ ②守卫（老条目版）：无法确认是不是同一个桶就拒绝，并给出 --force 出路",
                     str(exc)[:130])
            c.ok(not [s for s in state["sql"] if RE_INSERT.search(s)],
                 "★★ 老条目版守卫也没发 INSERT", "发了")
    finally:
        srv.shutdown()
    return c.report()


def test_cli_and_password_file() -> int:
    """⑬ CLI/口令文件：`--password-file`、口令二选一、`--ledger` 绝对化并打进输出、BOX_ID 默认。"""
    c = Checker()
    print(BAR); print("⑬ CLI：--password-file / 二选一 / --ledger 绝对路径 / BOX_ID 默认（ingest 打成桩）")
    print(BAR)

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)

        envf = root / "td.env"
        envf.write_text("TD_PW=s3cret-pw\r\n", encoding="utf-8")     # 真机那份是 CRLF，也得认
        c.ok(T.read_password_file(envf) == "s3cret-pw",
             "★ --password-file 认 `TD_PW=…`（含 CRLF），不许把 \\r 吃进口令",
             repr(T.read_password_file(envf)))
        bare = root / "bare.txt"
        bare.write_text("only-pw\n", encoding="utf-8")
        c.ok(T.read_password_file(bare) == "only-pw", "★ 也认「整个文件就一行口令」",
             repr(T.read_password_file(bare)))
        cmt = root / "c.env"
        cmt.write_text("# 注释\n\nTD_PW='q p'\n", encoding="utf-8")
        c.ok(T.read_password_file(cmt) == "q p", "★ 跳过注释/空行，成对引号去掉",
             repr(T.read_password_file(cmt)))
        _expect_td(c, "口令文件不存在", lambda: T.read_password_file(root / "nope.env"), "不存在")
        nopw = root / "nopw.env"
        nopw.write_text("OTHER=1\n", encoding="utf-8")
        _expect_td(c, "口令文件里没有 TD_PW", lambda: T.read_password_file(nopw), "TD_PW")

        c.ok(Path(T.DEFAULT_LEDGER).is_absolute(),
             "★★ --ledger 默认是**绝对路径**（相对路径 = 「换个目录跑就静默多灌一份」的入口）",
             T.DEFAULT_LEDGER)
        c.ok(T.DEFAULT_BOX_ID == "box-ty1200", "★ BOX_ID 未设时默认 box-ty1200", T.DEFAULT_BOX_ID)

        seen: dict = {}
        orig = T.ingest

        def fake_ingest(bucket, base, user, pw, box_id, ledger, force=False, ts_mode="rule"):
            seen.update(bucket=bucket, base=base, user=user, pw=pw, box_id=box_id,
                        ledger=ledger, force=force, ts_mode=ts_mode)
            return {"key": "k", "rows": 1, "batches": 1, "skipped": False, "elapsed_s": 0.0}

        T.ingest = fake_ingest
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = T.main(["--bucket", str(root / "b"), "--password-file", str(envf),
                             "--ledger", "rel_ledger.json"])
            out = json.loads(buf.getvalue().strip().splitlines()[-1])
            c.ok(rc == 0 and seen["pw"] == "s3cret-pw",
                 "★ main()：--password-file 读出来的口令真的传下去了（命令行里不出现）",
                 str({k: seen.get(k) for k in ("pw", "rc")}))
            c.ok(Path(seen["ledger"]).is_absolute()
                 and Path(seen["ledger"]) == Path("rel_ledger.json").resolve(),
                 "★★ main()：相对 --ledger 被 resolve 成绝对（不跟着 cwd 漂）", str(seen["ledger"]))
            c.ok(out.get("ledger") == str(seen["ledger"]) and "bucket" in out,
                 "★ main()：输出 JSON 里带上台账与桶的绝对路径（别再猜写到哪了）", str(out))

            with contextlib.redirect_stdout(io.StringIO()):
                rc = T.main(["--bucket", str(root / "b"), "--password", "pw2"])
            c.ok(rc == 0 and seen["pw"] == "pw2" and str(seen["ledger"]) == T.DEFAULT_LEDGER,
                 "★ --password 仍可用；不给 --ledger 就用绝对默认值", str(seen["ledger"]))

            with contextlib.redirect_stdout(io.StringIO()):
                T.main(["--bucket", str(root / "b"), "--password", "pw2", "--box-id", "box-x"])
            c.ok(seen["box_id"] == "box-x", "★ --box-id 能覆盖默认值", seen["box_id"])

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = T.main(["--bucket", str(root / "b"), "--password-file", str(root / "nope.env")])
            c.ok(rc == 1 and "不存在" in err.getvalue(),
                 "★ 口令文件读不到 → rc=1 且说清原因", err.getvalue().strip()[:90])

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                try:
                    T.main(["--bucket", str(root / "b")])
                    c.ok(False, "★★ 口令两条路都不给 → argparse 报错退出（rc=2）", "没退")
                except SystemExit as exc:
                    c.ok(exc.code == 2,
                         "★★ 口令两条路都不给 → argparse 报错退出（rc=2），不许悄悄用空口令",
                         str(exc.code))
        finally:
            T.ingest = orig
    return c.report()


def _run_bash(body: str, timeout: int = 60):
    """在仓库目录里跑一段 bash（用于给纯 shell 逻辑配桩）——没 bash 就返回 None（调用方 SKIP）。"""
    bash = shutil.which("bash")
    if not bash:
        return None
    return subprocess.run([bash, "-c", body], capture_output=True, text=True,
                          cwd=str(SCRIPTS_DIR), timeout=timeout)


def test_common_shell_logic() -> int:
    """⑭ 起停脚本的纯 shell 逻辑（打桩跑真代码）：等待循环提前 break / 端口必须真监听 / 端口单一出处。"""
    c = Checker()
    print(BAR); print("⑭ td_common.sh 行为（bash 桩）：wait_live 提前 break、require_listening、端口单一出处")
    print(BAR)

    body = r"""
set -u
TD=/nonexistent-td LOG=/nonexistent-td
. ./td_common.sh
calls=0; slept=0
find_live() { calls=$((calls+1)); LIVE_PID=4242; [ "$calls" -ge 2 ]; }
sleep() { slept=$((slept+1)); }
wait_live taosd /cfg 10; rc=$?
echo "A rc=$rc calls=$calls slept=$slept pid=$LIVE_PID"
find_live() { return 1; }
slept=0; LIVE_PID=""
wait_live taosd /cfg 4; rc=$?
echo "B rc=$rc slept=$slept"
find_live() { return 2; }
slept=0
wait_live taosd /cfg 4; rc=$?
echo "C rc=$rc slept=$slept"
listening() { return 1; }
( require_listening 6030 taosd ) 2>/tmp/_req_err.$$; echo "D rc=$? err=[$(cat /tmp/_req_err.$$)]"; rm -f /tmp/_req_err.$$
listening() { return 0; }
require_listening 6030 taosd && echo "E 在监听就通过"
echo "F ports=$TD_TAOSD_PORT/$TD_ADAPTER_PORT"
"""
    r = _run_bash(body)
    if r is None:
        print("  SKIP  没有 bash（Windows 上没装 Git Bash 时会这样），跳过 ⑭")
        return c.report()

    out = {}
    for line in r.stdout.splitlines():
        parts = line.split()
        if parts and parts[0] in ("A", "B", "C", "D", "F"):
            out.setdefault(parts[0], []).append(" ".join(parts[1:]))
    a = out.get("A", [""])[0]
    c.ok("rc=0" in a and "calls=2" in a and "slept=1" in a and "pid=4242" in a,
         "★★ wait_live：第 2 次就认到 ⇒ **提前 break**（不是每次白等满 WAIT_LIVENESS）"
         "—— 终审抓的「find_live … || rc=$? 成功时不刷新 rc」的 bug 就在这",
         a or "（什么都没输出）")
    b = out.get("B", [""])[0]
    c.ok("rc=1" in b and "slept=4" in b,
         "★ wait_live：一直认不到 → 等满上限后返回 1（不死循环）", b or "（无输出）")
    cc = out.get("C", [""])[0]
    c.ok("rc=2" in cc and "slept=0" in cc,
         "★ wait_live：发现多个（有歧义）→ 立刻返回 2、一秒都不睡", cc or "（无输出）")
    d = out.get("D", [""])[0]
    c.ok("rc=1" in d and "没监听" in d,
         "★★ require_listening：端口没监听就**当场失败**（不许把「进程在」当成「起好了」）",
         d or "（无输出）")
    c.ok("E 在监听就通过" in r.stdout, "★ require_listening：端口在监听就放行（不是恒失败）",
         r.stdout[-80:].replace("\n", " | "))
    c.ok(out.get("F", [""])[0] == "ports=6030/6041",
         "★ 两个端口号只在 td_common.sh 一处定义（source 出来就是 6030/6041）",
         out.get("F", [""])[0] or "（无输出）")
    return c.report()


def _read_rows(p: Path) -> list:
    """读一份 CSV（utf-8-sig + newline=""，与 td_ingest.bucket_rows 同一读法）—— 只给测试里用。"""
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_export() -> int:
    """⑮ td_export：桶 → 自描述 ndjson.gz + meta.json + catalog.jsonl（真夹具 13,436 行，全程离线）。"""
    c = Checker()
    print(BAR); print("⑮ td_export：产物命名 / 元数据齐全 / ts 唯一单调 / 圈号重算 64..78 / 字节可重放 / catalog 幂等")
    print(BAR)

    try:
        import td_export as E
    except ImportError as exc:              # TDD 的第一条红：模块还不存在
        c.ok(False, "★ td_export 模块存在（还没有就是 TDD 的第一条红）", f"import 失败：{exc}")
        return c.report()

    need_api = ("export_bucket", "cycle_no_of_rows", "COLUMNS", "EXPORTER_VERSION", "TdError")
    c.ok(all(hasattr(E, n) for n in need_api),
         "★ 对外接口齐全（export_bucket / cycle_no_of_rows / COLUMNS / EXPORTER_VERSION / TdError）",
         str([n for n in need_api if not hasattr(E, n)]))
    c.ok(getattr(E, "TdError", None) is T.TdError,
         "★★ TdError **复用 td_ingest 的那个**（不是自己再养一个：调用方 except 的必须是同一个类）",
         str(getattr(E, "TdError", None)))

    # ★ 部署清单的断言只在**本地**能查：`部署.sh` 是本地工具、按约定**不上盒子**，
    #   缺文件时显式 SKIP（与 ⑪ 里 ROOT_SH 那条同一惯例）。
    deploy_p = ROOT / "部署.sh"
    if deploy_p.is_file():
        deploy = deploy_p.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^APP_PY=.*app/\*\.py', deploy, re.M)
        c.ok(m is not None and (APP_DIR / "td_export.py").is_file(),
             "★★ 部署.sh 的 `APP_PY=…app/*.py` 覆盖 app/ 下所有模块（含 td_export.py）",
             str(m.group(0) if m else "")[:120])
    else:
        print("  SKIP  本地没有 部署.sh（盒子上按约定不带它），跳过 RUNTIME_PY 清单检查")

    if not FIXTURE.is_dir():
        print(f"  SKIP  真夹具不在（{FIXTURE}）—— 盒子上没有 dev_data，按 ⑬/㉟ 的惯例跳过")
        return c.report()

    # ★ 期望值不从被测代码里取：manifest 那一行在这里**独立**再读一遍（两份账各自算）
    man = [json.loads(ln) for ln in (TEST_DIR / "fixtures" / "dev_data" / "manifest.jsonl")
           .read_text(encoding="utf-8").splitlines() if ln.strip()]
    man_row = [r for r in man if r.get("channel") == "27-188-10-4" and str(r.get("testid")) == "266"][-1]

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        out1 = root / "out1"
        stat = E.export_bucket(FIXTURE, out1, "box-ty1200")
        gz = out1 / "box-ty1200__10-4__t266.ndjson.gz"
        meta_p = out1 / "box-ty1200__10-4__t266.meta.json"

        # ── ① 命名与产物 ────────────────────────────────────────────────────────────
        c.ok(gz.is_file() and meta_p.is_file(),
             "①a 产物名 = `<box_id>__<短通道>__t<testid>.ndjson.gz` + 同名 `.meta.json`（短通道 10-4）",
             str(sorted(p.name for p in out1.iterdir())) if out1.is_dir() else "输出目录都没建")
        c.ok((out1 / "catalog.jsonl").is_file(),
             "①b 同目录还有 catalog.jsonl（桶 → 产物的索引）",
             str(sorted(p.name for p in out1.iterdir())) if out1.is_dir() else "")
        c.ok(stat.get("rows") == FIXTURE_ROWS and stat.get("file") == gz.name,
             f"①c export_bucket 返回 rows={FIXTURE_ROWS} 与产物名",
             str({k: stat.get(k) for k in ("rows", "file")}))
        out4 = root / "out4"
        E.export_bucket(FIXTURE, out4, "box-x9")
        c.ok((out4 / "box-x9__10-4__t266.ndjson.gz").is_file(),
             "①d 换 box_id → 产物名跟着变（跨边端合并要的全局标识就在名字里）",
             str(sorted(p.name for p in out4.iterdir())) if out4.is_dir() else "")

        # ── ② 元数据：必带键一个不缺 + 跟着数据走 ────────────────────────────────────
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        need = ("box_id", "channel", "testid", "rows", "ts_basis", "cycle_rule",
                "retention_baseline_cycle", "units", "parser_version", "collected_at",
                "finished", "exported_at", "source_bucket", "sha256", "exporter_version")
        missing = [k for k in need if k not in meta]
        c.ok(not missing, f"②a 元数据 {len(need)} 个必带键一个不缺（少一个就红）", f"缺：{missing}")
        c.ok(meta.get("rows") == FIXTURE_ROWS,
             f"②b rows == {FIXTURE_ROWS}", str(meta.get("rows")))
        c.ok(meta.get("retention_baseline_cycle") == 4
             and getattr(E, "RETENTION_BASELINE_CYCLE", None) == 4
             and E.RETENTION_BASELINE_CYCLE == probe.RETENTION_BASELINE_CYCLE,
             "②c retention_baseline_cycle = 4（保持率基准圈，与 probe.RETENTION_BASELINE_CYCLE 同口径 —— "
             "改基准圈要三处一起改）",
             str([meta.get("retention_baseline_cycle"), getattr(E, "RETENTION_BASELINE_CYCLE", None),
                  probe.RETENTION_BASELINE_CYCLE]))
        tb = str(meta.get("ts_basis") or "")
        c.ok("UTC+8" in tb and "行序" in tb and "采样" in tb,
             "②d ts_basis 写明 UTC+8 且亚秒位是**行序**（不是采样时刻）", tb)
        # ★★ ②e~②g（2026-10-19 终审修）：单位必须**对数值本身**加约束。
        #   原来那条是"拿 units 字典自己拼出字符串再查子串"（自证式）—— 对量级零约束：
        #   值真的被 ×1000 了它照样绿。现在分成三条：标签如实 / 值量级 / 与 probe 逐圈对齐。
        #   ★ 逐点在这里解一次，③ 段共用（下面 ②f/②g 与 ③c 都是同一份 pts）。
        raw_pts = gzip.decompress(gz.read_bytes()).decode("utf-8")
        pts = [json.loads(ln) for ln in raw_pts.splitlines() if ln]
        units = meta.get("units") or {}
        cap_u = str(units.get("cap") or "") if isinstance(units, dict) else ""
        c.ok(isinstance(units, dict) and cap_u.startswith("Ah") and "×1000 = mAh" in cap_u
             and str(units.get("curr") or "").startswith("A")
             and str(units.get("eng") or "").startswith("Wh")
             and "mΩ" in str(units.get("dcir") or "")
             and str(units.get("testtime") or "").startswith("ms"),
             "★★ ②e units 如实写**原始单位**（cap 开头是 Ah 并写明 ×1000 = mAh；curr=A、eng=Wh）"
             "—— 桶里 detail.csv、库、对账四指标全按原始量级走，标签写成 mAh 就是给中心一份错契约"
             "（把标签改回 mAh 开头，这条必须红）",
             f"cap={cap_u!r} curr={units.get('curr') if isinstance(units, dict) else units!r}")
        caps = [p["cap"] for p in pts]
        mx = max(abs(v) for v in caps)
        c.ok(mx < 1e-3,
             "★★ ②f 导出行的 cap 是 **Ah 量级**（真夹具 max|cap| ≈ 5.5e-4，硬编码量级约束）"
             "—— 把导出值 ×1000 变成 mAh 必须红",
             f"max|cap|={mx!r}")
        # ★ 与 probe（SOH 口径的唯一出处）**逐圈**对：导出值 ×1000 必须就是它报的 mAh。
        #   期望值现算（不写死），但两条线各自独立：probe 走 steps.csv 的工步块，导出走逐点反算。
        pv = probe.soh_preview(_read_rows(FIXTURE / "steps.csv"), meta.get("finished"))
        want_mah = {c["cycle"]: c["dis_cap"] for c in (pv.get("retention_curve") or [])}
        per_step: dict = {}
        per_type: dict = {}
        for p in pts:
            k = (p["cycle_no"], p["stepid"])
            per_step[k] = max(per_step.get(k, -1e30), p["cap"])
            per_type[k] = p["steptype"]
        got_mah: dict = {}
        for (cno, sid), v in per_step.items():
            if per_type[(cno, sid)] in probe.DISCHARGING_STEPTYPES:
                got_mah[cno] = got_mah.get(cno, 0.0) + v * probe.CAP_TO_MAH
        common = sorted(set(got_mah) & set(want_mah))
        c.ok(len(common) == 15 and len(got_mah) == 15,
             "★★ ②g 导出逐点反算的 15 圈都能在 probe 的 retention_curve 里找到（圈号口径同一套）",
             f"导出 {sorted(got_mah)} / probe 交集 {common}")
        worst = max((abs(got_mah[c] - want_mah[c]) for c in common), default=float("inf"))
        c.ok(worst <= 1e-6,
             "★★ ②h 导出值 ×1000 = probe 报的 mAh（逐圈 15 个，容差 1e-6；差的就是 probe._sig 的取整）"
             "—— 把导出值改成 ×1000（mAh）必须红",
             f"最差 {worst:.3e}（第 {max(common, key=lambda c: abs(got_mah[c] - want_mah[c]))} 圈）")
        c.ok(meta.get("parser_version") == man_row.get("parser_version")
             and meta.get("collected_at") == man_row.get("collected_at"),
             "②i parser_version / collected_at 跟着数据走（与 manifest 那一行逐字相同）",
             str({k: meta.get(k) for k in ("parser_version", "collected_at")}))
        c.ok(meta.get("box_id") == "box-ty1200" and meta.get("channel") == "27-188-10-4"
             and str(meta.get("testid")) == "266" and meta.get("finished") is True
             and meta.get("exporter_version") == E.EXPORTER_VERSION,
             "②j box_id / channel 全名 / testid / finished 都写对，且带 exporter_version",
             str({k: meta.get(k) for k in ("box_id", "channel", "testid", "finished")}))
        c.ok(meta.get("sha256") == hashlib.sha256(gz.read_bytes()).hexdigest(),
             "②k meta 的 sha256 = 产物字节的 sha256（测试里把文件重新读一遍独立算）",
             str(meta.get("sha256"))[:20])

        # ── ③ 逐点：列固定、ts 唯一且严格单调、数值类型 ──────────────────────────────
        lines = [ln for ln in raw_pts.splitlines() if ln]
        c.ok(len(lines) == FIXTURE_ROWS,
             f"③a 解压后正好 {FIXTURE_ROWS} 行（一行一个点）", str(len(lines)))
        c.ok(list(pts[0].keys()) == list(E.COLUMNS) and "atime" not in pts[0] and "dbc" not in pts[0],
             "③b 列固定且顺序 = COLUMNS（`atime`/`dbc` 不入）", str(list(pts[0].keys())))
        ts = [p["ts"] for p in pts]
        c.ok(len(set(ts)) == len(ts) and all(ts[i] < ts[i + 1] for i in range(len(ts) - 1)),
             "★★ ③c ts **唯一且严格单调**（重放不丢点、不撞键）",
             f"{len(ts) - len(set(ts))} 个重复")
        c.ok(isinstance(pts[0]["ts"], int) and isinstance(pts[0]["volt"], float)
             and isinstance(pts[0]["steptype"], str) and isinstance(pts[0]["seqid"], int),
             "③d 数值是数字类型（不许整列塞成字符串）",
             str({k: type(v).__name__ for k, v in pts[0].items()}))
        drows = T.bucket_rows(FIXTURE)                 # 夹具自己再读一遍（不经过 td_export）
        c.ok(ts[0] == T.ts_ms(drows[0]["atime"], 0),
             "③e 第一行的 ts = atime 秒×1000 + 秒内行序 0（主键口径复用 td_ingest）",
             f"ts={ts[0]} 期望={T.ts_ms(drows[0]['atime'], 0)}")

        # ── ④ 圈号：按工步方向序列重算（切片上必须给绝对圈号） ──────────────────────
        cn = [p["cycle_no"] for p in pts]
        c.ok(max(cn) == 78 and len(set(cn)) == 15,
             "★★ ④a 圈号按工步方向序列重算：**最大 78、不同值 15**"
             "（真夹具是整桶 78 圈的尾部切片）",
             f"max={max(cn)} distinct={len(set(cn))}")
        c.ok(min(cn) == 64 and sorted(set(cn)) == list(range(64, 79)),
             "★★ ④b 切片落在 **64..78**（绝对圈号来自 steps.csv 的工步序列，"
             "不是只按明细重算的 1..15）", str(sorted(set(cn))))
        c.ok(all(cn[i] <= cn[i + 1] for i in range(len(cn) - 1)),
             "★ ④c 圈号沿行序不回退（末圈出界/串圈会当场看出来）",
             f"首个回退位置：{[i for i in range(len(cn) - 1) if cn[i] > cn[i + 1]][:3]}")
        srows = _read_rows(FIXTURE / "steps.csv")
        c.ok(E.cycle_no_of_rows(drows, srows) == cn,
             "★ ④d cycle_no_of_rows(明细行, 工步表行) 与产物里的 cycle_no 列**逐行相同**（只有一处口径）",
             "两处算出来不一样")
        _expect_td(c, "不给工步表就要绝对圈号（只按明细重算会整体少一个偏移）",
                   lambda: E.cycle_no_of_rows(drows), "工步")

        # ── ⑤ 确定性：同一份桶导出两次，字节必须完全相同 ────────────────────────────
        out2 = root / "out2"
        E.export_bucket(FIXTURE, out2, "box-ty1200")
        gz2 = out2 / gz.name
        b1, b2 = gz.read_bytes(), gz2.read_bytes()
        c.ok(b1 == b2 and len(b1) > 0,
             "★★ ⑤ 同一份桶导出两次 → ndjson.gz **字节完全相同**（gzip 的 mtime 必须固定成 0）",
             f"{len(b1)} vs {len(b2)} 字节；前 20 字节 {b1[:20]!r} / {b2[:20]!r}")
        meta2 = json.loads((out2 / meta_p.name).read_text(encoding="utf-8"))
        c.ok(meta2["sha256"] == meta["sha256"],
             "★ ⑤b 两次的 sha256 也相同（内容的账，不只是文件长的账）",
             f"{meta['sha256'][:16]} vs {meta2['sha256'][:16]}")

        # ── ⑥ catalog 幂等：按 key 覆盖那一行，不是无条件追加 ───────────────────────
        E.export_bucket(FIXTURE, out1, "box-ty1200")       # 第二次写**同一个目录**
        cat = [json.loads(ln) for ln in (out1 / "catalog.jsonl")
               .read_text(encoding="utf-8").splitlines() if ln.strip()]
        c.ok(len(cat) == 1 and cat[0].get("key") == "box-ty1200|27-188-10-4|266",
             "★★ ⑥a 同一个 key 导两次 → catalog.jsonl 只有**一行**（按 key 覆盖）",
             f"{len(cat)} 行：{[r.get('key') for r in cat]}")
        c.ok(all(k in cat[0] for k in ("key", "file", "sha256", "rows", "exported_at"))
             and cat[0]["sha256"] == meta["sha256"] and cat[0]["rows"] == FIXTURE_ROWS
             and cat[0]["file"] == gz.name,
             "★ ⑥b catalog 行里有 key / 文件 / sha256 / rows / exported_at，且与 meta 对得上",
             str(cat[0]))
        out5 = root / "out5"
        out5.mkdir(parents=True, exist_ok=True)
        (out5 / "catalog.jsonl").write_text(
            json.dumps({"key": "box-ty1200|27-188-10-2|999", "file": "x.ndjson.gz"}) + "\n",
            encoding="utf-8")
        E.export_bucket(FIXTURE, out5, "box-ty1200")
        cat5 = [json.loads(ln) for ln in (out5 / "catalog.jsonl")
                .read_text(encoding="utf-8").splitlines() if ln.strip()]
        c.ok(len(cat5) == 2 and {r["key"] for r in cat5}
             == {"box-ty1200|27-188-10-2|999", "box-ty1200|27-188-10-4|266"},
             "★★ ⑥c 覆盖只针对**同一个 key**：别的桶那一行原样留着（不误删、也不重复）",
             str([r["key"] for r in cat5]))
        out6 = root / "out6"
        out6.mkdir(parents=True, exist_ok=True)
        (out6 / "catalog.jsonl").write_text("{oops\n", encoding="utf-8")
        _expect_td(c, "catalog.jsonl 里有读不出来的行（不许当空目录静默丢掉别人的账）",
                   lambda: E.export_bucket(FIXTURE, out6, "box-ty1200"), "catalog")

        # ── ⑦ 空桶必须拒绝 ─────────────────────────────────────────────────────────
        empty = root / "empty" / "channel=27-188-10-4" / "testid=267"
        empty.mkdir(parents=True)
        (empty / "detail.csv").write_text(
            "seqid,stepid,cycleid,steptype,testtime,atime,volt,curr,cap,eng,CPU,dbc\n",
            encoding="utf-8-sig")      # ★ 只有表头
        (empty / "steps.csv").write_text(
            "startseqid,endseqid,stepindex,stepid,cycleid,steptype\n1,10,1,1,1,dc\n", encoding="utf-8-sig")
        _expect_td(c, "空桶（detail.csv 只有表头）",
                   lambda: E.export_bucket(empty, root / "out7", "box-ty1200"), "没有数据行")
        c.ok(not (root / "out7" / "box-ty1200__10-4__t267.ndjson.gz").exists()
             and not (root / "out7" / "box-ty1200__10-4__t267.meta.json").exists(),
             "★ ⑦b 空桶被拒时**一份产物都不落盘**（不许留下看着像成品的东西）",
             str(sorted(p.name for p in (root / "out7").iterdir()))
             if (root / "out7").is_dir() else "连目录都没建")
    return c.report()


def _stdout_of(fn) -> tuple:
    """跑一个会打印的函数，把 stdout/stderr 一起收下来（--all/--check 的 CLI 用例用）。

    ★ argparse 的 `--all` 还不存在时会 `SystemExit(2)`：这里统一折成 rc，
      免得测试函数自己崩掉、把"还没实现"误报成"某项通过"。
    """
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = fn()
    except SystemExit as exc:                 # argparse 的 error/退出
        rc = int(exc.code or 0)
    return rc, buf.getvalue()


def test_export_all_and_check() -> int:
    """⑯ td_export `--all` / `--check`：单桶失败不中断、三方对账、库行数被改小能发现。

    夹具（全部在临时目录里造，不碰真桶）：
      · A = 真夹具原样复制（明细是**尾部切片**，steps.csv 是全量）→ 导出能算出绝对圈号 64..78；
      · B = 同一份明细 + **裁到同区间的 steps.csv** → 属于"整桶覆盖"，`--check` 要对四指标；
      · C = 只有 detail.csv、没有 steps.csv → `--all` 里必须**只失败它一个**。
    """
    c = Checker()
    print(BAR); print("⑯ td_export --all / --check：坏桶不中断 / ndjson↔库↔桶 三方对账 / 四指标 / rc")
    print(BAR)

    try:
        import td_export as E
    except ImportError as exc:
        c.ok(False, "★ td_export 模块存在", f"import 失败：{exc}")
        return c.report()

    need_api = ("export_all", "scan_buckets", "check_export")
    missing = [n for n in need_api if not hasattr(E, n)]
    c.ok(not missing, "★ --all/--check 的接口齐全（scan_buckets / export_all / check_export）",
         f"缺：{missing}")

    if not FIXTURE.is_dir():
        print(f"  SKIP  真夹具不在（{FIXTURE}）—— 盒子上没有 dev_data，按惯例跳过")
        return c.report()

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        a = data / "channel=27-188-10-4" / "testid=266"
        b = data / "channel=27-188-10-2" / "testid=244"
        bad = data / "channel=27-188-10-3" / "testid=245"
        for d in (a, b):
            d.mkdir(parents=True, exist_ok=True)
        bad.mkdir(parents=True)
        for name in ("detail.csv", "progress.json"):
            shutil.copy2(FIXTURE / name, a / name)
            shutil.copy2(FIXTURE / name, b / name)
        shutil.copy2(FIXTURE / "detail.csv", bad / "detail.csv")   # ★ 故意缺 steps.csv
        shutil.copy2(FIXTURE / "steps.csv", a / "steps.csv")
        srows = _read_rows(FIXTURE / "steps.csv")
        lo, hi = 28386, 41821          # 夹具明细的 seqid 区间（= 尾部切片）
        trim = [r for r in srows if int(r["endseqid"]) >= lo and int(r["startseqid"]) <= hi]
        cols = list(srows[0].keys())
        b_steps = ",".join(cols) + "\n" + "".join(
            ",".join(str(r[k]) for k in cols) + "\n" for r in trim)
        (b / "steps.csv").write_text(b_steps, encoding="utf-8-sig")
        (data / "manifest.jsonl").write_text("\n".join(json.dumps(r) for r in (
            {"channel": "27-188-10-4", "testid": "266",
             "dir": "data/channel=27-188-10-4/testid=266",
             "parser_version": "test-1", "collected_at": "2026-10-18 00:00:00"},
            {"channel": "27-188-10-2", "testid": "244",
             "dir": "data/channel=27-188-10-2/testid=244",
             "parser_version": "test-1", "collected_at": "2026-10-18 00:00:00"},
            {"channel": "27-188-10-3", "testid": "245",
             "dir": "data/channel=27-188-10-3/testid=245",
             "parser_version": "test-1", "collected_at": "2026-10-18 00:00:00"},
        )) + "\n", encoding="utf-8")

        # ── ① --all：坏桶只失败它自己 ────────────────────────────────────────────────
        out = root / "out"
        res = E.export_all(data, out, "box-ty1200")
        c.ok(res.get("ok") == 2 and res.get("failed") == 1,
             "★★ --all：2 个桶成功、1 个坏桶失败（单个失败**不中断**其他桶）",
             str({k: res.get(k) for k in ("ok", "failed")}))
        errs = " ".join(str(e) for e in res.get("errors") or [])
        c.ok("steps.csv" in errs and "245" in errs,
             "★ 失败原因逐个说清（缺 steps.csv、点名 channel/testid）", errs[:160])
        c.ok((out / "box-ty1200__10-4__t266.ndjson.gz").is_file()
             and (out / "box-ty1200__10-2__t244.ndjson.gz").is_file(),
             "★★ 坏桶之后的桶照样导出（两个好的产物都在）",
             str(sorted(p.name for p in out.iterdir())) if out.is_dir() else "输出目录都没建")
        c.ok(not (out / "box-ty1200__10-3__t245.ndjson.gz").exists(),
             "★ 坏桶**一份产物都不落盘**", str(sorted(p.name for p in out.iterdir())))
        cat = [json.loads(ln) for ln in (out / "catalog.jsonl").read_text(encoding="utf-8").splitlines()
               if ln.strip()]
        c.ok({r.get("key") for r in cat} == {"box-ty1200|27-188-10-4|266",
                                            "box-ty1200|27-188-10-2|244"},
             "★ catalog 里只有成功的那两个 key（坏桶不留半条账）", str([r.get("key") for r in cat]))
        rc_all, txt_all = _stdout_of(lambda: E.main([
            "--all", "--data-dir", str(data), "--out", str(root / "out_rc"),
            "--box-id", "box-ty1200"]))
        c.ok(rc_all != 0 and '"failed":1' in txt_all.replace(" ", ""),
             "★★ --all 有失败 → 退出码非 0，且汇总里 failed=1", f"rc={rc_all} {txt_all[-120:]}")

        # ── ② --check：三方一致 → rc=0；四指标对账（B 是整桶覆盖、A 是切片） ─────────
        srv, base, state = _start_fake_adapter()
        try:
            sub_a = T.subtable_name("box-ty1200", 27, 188, 10, 4, "266")
            sub_b = T.subtable_name("box-ty1200", 27, 188, 10, 2, "244")
            state["tables"][sub_a] = FIXTURE_ROWS
            state["tables"][sub_b] = FIXTURE_ROWS
            rc_ok, txt_ok = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw"]))
            c.ok(rc_ok == 0, "★★ --check 三方逐一对上 → rc=0",
                 f"rc={rc_ok} {txt_ok[-200:]}")
            c.ok('"ok":true' in txt_ok.replace(" ", ""),
                 "★ 每个 key 都报 ok=true（不是只报一个总账）", txt_ok[-200:])
            c.ok('"baseline_cap_mah":0.528926' in txt_ok.replace(" ", ""),
                 "★★ 整桶覆盖的 B 真做了四指标对账（第 4 圈 0.528926 与 probe 同口径）",
                 txt_ok[-300:])
            c.ok('"cycle_count":15' in txt_ok.replace(" ", ""),
                 "★ 四指标之一：圈数 15（与 probe 对同一段工步表算出来的一致）", txt_ok[-300:])
            c.ok('"metrics":{"checked":false' in txt_ok.replace(" ", "")
                 or '"checked":false' in txt_ok.replace(" ", ""),
                 "★ A 是尾部切片 → 四指标显式**不做**（写明原因，不静默跳过）", txt_ok[-300:])

            # ── ③ 四指标被改坏 → 必须发现（只改桶里的 steps.csv，导出文件不动） ────────
            steps_p = b / "steps.csv"
            orig_steps = steps_p.read_text(encoding="utf-8-sig")
            rows2 = _read_rows(steps_p)
            for r in rows2:
                if r["steptype"] in ("dc", "cc"):
                    r["cap"] = str(float(r["cap"]) + 1e-3)
            steps_p.write_text(",".join(cols) + "\n" + "".join(
                ",".join(str(r[k]) for k in cols) + "\n" for r in rows2), encoding="utf-8-sig")
            rc_m, txt_m = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw"]))
            c.ok(rc_m != 0 and "四指标" in txt_m,
                 "★★ 桶里工步的 cap 被改（导出文件不动）→ 四指标对账必须发现并 rc 非 0",
                 f"rc={rc_m} {txt_m[-240:]}")
            steps_p.write_text(orig_steps, encoding="utf-8-sig")

            # ── ④ 库行数被故意改小 → 必须发现并 rc 非 0 ─────────────────────────────
            state["tables"][sub_a] = FIXTURE_ROWS - 1
            rc_bad, txt_bad = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw"]))
            c.ok(rc_bad != 0,
                 "★★ 库里 COUNT(*) 比导出行数少 1 → --check 退出码非 0（不许当通过）",
                 f"rc={rc_bad}")
            flat = txt_bad.replace(" ", "")
            c.ok("27-188-10-4|266" in flat and f'"rows_db":{FIXTURE_ROWS - 1}' in flat
                 and f'"rows_file":{FIXTURE_ROWS}' in flat,
                 "★ 差异打印得出来（点名 key，并列出 file / db 两个数）", txt_bad[-300:])
            c.ok('"failed":1' in flat and '"ok":false' in flat,
                 "★ 汇总里 failed=1、该 key ok=false", txt_bad[-200:])

            # ── ⑤ 有 key 未入库 → skipped（不是失败）；--strict 才算失败；--keys 只看子集 ──
            # ★ ④ 把 A 的库行数改小过、没有恢复；先恢复，本段单独验"未入库"这一态。
            state["tables"][sub_a] = FIXTURE_ROWS
            del state["tables"][sub_b]       # 库里还没灌 B
            rc_skip, txt_skip = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw"]))
            flat_skip = txt_skip.replace(" ", "")
            c.ok(rc_skip == 0 and '"skipped_not_ingested":1' in flat_skip
                 and '"failed":0' in flat_skip and '"strict_failed":0' in flat_skip,
                 "★★ 有 key 未入库 → 记 skipped_not_ingested，failed=0、rc 仍为 0（不再天天假红）",
                 f"rc={rc_skip} {txt_skip[-240:]}")
            c.ok('"status":"skipped_not_ingested"' in flat_skip,
                 "★ 每个 key 自己带 status（不是只给总账）", txt_skip[-300:])

            # ★ skip 判定必须排在文件/meta/sha 校验之后：未入库 + 产物被改坏仍是**失败**。
            #   用不同 mtime 重压一份：解出来内容一样（行数不变）、sha256 必然不同。
            b_gz = out / "box-ty1200__10-2__t244.ndjson.gz"
            orig_gz = b_gz.read_bytes()
            b_gz.write_bytes(gzip.compress(gzip.decompress(orig_gz), mtime=123456))
            rc_corrupt, txt_corrupt = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw"]))
            flat_corrupt = txt_corrupt.replace(" ", "")
            c.ok(rc_corrupt != 0 and '"status":"failed"' in flat_corrupt
                 and '"skipped_not_ingested":0' in flat_corrupt,
                 "★★ 未入库 + 导出文件被改坏 → 报 failed（skip 不许盖住产物自身的问题）",
                 f"rc={rc_corrupt} {txt_corrupt[-240:]}")
            b_gz.write_bytes(orig_gz)          # 复原成对的字节

            # ★ strict 混合场景：A 真失败（库少 1 行）+ B 未入库 → failed 只数真的那个，
            #   strict_failed 才把 skip 也算进去（三个数必须自洽）。
            state["tables"][sub_a] = FIXTURE_ROWS - 1
            rc_strict, txt_strict = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw", "--strict"]))
            flat_strict = txt_strict.replace(" ", "")
            c.ok(rc_strict != 0 and '"strict":true' in flat_strict
                 and '"failed":1' in flat_strict
                 and '"skipped_not_ingested":1' in flat_strict
                 and '"strict_failed":2' in flat_strict,
                 "★★ --strict：1 真失败 + 1 未入库 → failed=1 / skipped=1 / strict_failed=2 / rc 非 0",
                 f"rc={rc_strict} {txt_strict[-260:]}")
            state["tables"][sub_a] = FIXTURE_ROWS          # 复原 A

            rc_keys, txt_keys = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw",
                "--keys", "  box-ty1200|27-188-10-4|266  "]))
            flat_keys = txt_keys.replace(" ", "")
            c.ok(rc_keys == 0 and '"ok":1' in flat_keys and '"failed":0' in flat_keys,
                 "★ --keys：每段 strip 后识别（两端带空格），只看点名的那一个 key",
                 f"rc={rc_keys} {txt_keys[-240:]}")

            rc_missing, txt_missing = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw",
                "--keys", "不存在的key"]))
            flat_missing = txt_missing.replace(" ", "")
            c.ok(rc_missing != 0 and '"failed":1' in flat_missing
                 and '"strict_failed":1' in flat_missing,
                 "★ --keys 点名的 key 不在 catalog 里 → failed=1、rc 非 0",
                 f"rc={rc_missing} {txt_missing[-240:]}")

            state["tables"][sub_b] = FIXTURE_ROWS          # 复原夹具

            # ── ⑥ 导出之后桶又长了 → stale_export（不是数据坏）；--strict 才算失败 ──
            import csv as _csv
            with open(b / "detail.csv", encoding="utf-8-sig", newline="") as fh:
                _rd = _csv.DictReader(fh)
                _dcols = _rd.fieldnames or []
                _last = list(_rd)[-1]
            _last = {k: v for k, v in _last.items() if k is not None}
            _last["seqid"] = str(int(float(_last["seqid"])) + 1)   # 连续追加一行：桶比快照多 1
            with open(b / "detail.csv", "a", encoding="utf-8", newline="") as fh:
                _csv.DictWriter(fh, fieldnames=_dcols).writerow(_last)
            rc_stale, txt_stale = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw",
                "--keys", "box-ty1200|27-188-10-2|244"]))
            flat_stale = txt_stale.replace(" ", "")
            c.ok(rc_stale == 0 and '"status":"stale_export"' in flat_stale
                 and '"stale_export":1' in flat_stale and '"failed":0' in flat_stale,
                 "★★ 桶比快照新、库与快照一致 → stale_export，rc 仍为 0（不再当数据坏）",
                 f"rc={rc_stale} {txt_stale[-260:]}")
            rc_stale_s, txt_stale_s = _stdout_of(lambda: E.main([
                "--check", "--out", str(out), "--base", base,
                "--user", "root", "--password", "pw",
                "--keys", "box-ty1200|27-188-10-2|244", "--strict"]))
            c.ok(rc_stale_s != 0 and '"strict_failed":1' in txt_stale_s.replace(" ", ""),
                 "★ --strict：快照旧也算失败 → rc 非 0", f"rc={rc_stale_s}")
        finally:
            srv.shutdown()
            srv.server_close()

        # ── ⑦ catalog 写账锁：同一时刻只许一个进程做「读全量 → 改一行 → 重写」 ─────────
        #   背景：每晚 --all（cron）与手动 --bucket 同时跑会互相覆盖，**丢的是别人的账**，
        #   而且从结果上看不出来。判活口径与 collector._bucket_lock 同一思路（按 pid，不看时间）。
        live_dir = root / "out_lock_live"
        live_dir.mkdir(parents=True, exist_ok=True)
        (live_dir / "catalog.lock").write_text(str(os.getpid()), encoding="utf-8")
        try:
            E.export_bucket(FIXTURE, live_dir, "box-ty1200")
            c.ok(False, "★★ ⑦a catalog.lock 的持有者还活着 → export_bucket 抛 TdError", "没抛")
        except T.TdError as exc:
            c.ok("另一个进程" in str(exc) and str(os.getpid()) in str(exc),
                 "★★ ⑦a catalog.lock 里是**活着的 pid**（本进程）→ 抛 TdError，"
                 "消息点名「另一个进程」与那个 pid（人要能顺着 pid 查是谁）", str(exc)[:130])
        lock_p = live_dir / "catalog.lock"
        c.ok(not (live_dir / "catalog.jsonl").exists() and lock_p.exists()
             and lock_p.read_text(encoding="utf-8").strip() == str(os.getpid()),
             "★★ ⑦b 被拒时**一条账都没写**、别人的锁原样留着（没抢也没删）",
             str(sorted(p.name for p in live_dir.iterdir())))

        ok_dir = root / "out_lock_ok"
        E.export_bucket(FIXTURE, ok_dir, "box-ty1200")
        c.ok((ok_dir / "catalog.jsonl").is_file() and not (ok_dir / "catalog.lock").exists(),
             "★★ ⑦c 正常导出后 catalog.lock **不存在**（finally 必须 unlink，否则下一趟永远被挡）",
             str(sorted(p.name for p in ok_dir.iterdir())))

        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        dead_dir = root / "out_lock_dead"
        dead_dir.mkdir(parents=True, exist_ok=True)
        (dead_dir / "catalog.lock").write_text(str(dead.pid), encoding="utf-8")
        st_dead = E.export_bucket(FIXTURE, dead_dir, "box-ty1200")
        cat_dead = [json.loads(ln) for ln in (dead_dir / "catalog.jsonl")
                    .read_text(encoding="utf-8").splitlines() if ln.strip()]
        c.ok(st_dead.get("rows") == FIXTURE_ROWS and not (dead_dir / "catalog.lock").exists()
             and [r.get("key") for r in cat_dead] == ["box-ty1200|27-188-10-4|266"],
             "★★ ⑦d 锁里是**已退出**子进程的 pid → 当陈旧锁清理掉：导出照样成功、账写进去、锁也清掉",
             f"pid={dead.pid} keys={[r.get('key') for r in cat_dead]} "
             f"锁还在={(dead_dir / 'catalog.lock').exists()}")

        blank_dir = root / "out_lock_blank"
        blank_dir.mkdir(parents=True, exist_ok=True)
        (blank_dir / "catalog.lock").write_text("", encoding="utf-8")
        st_blank = E.export_bucket(FIXTURE, blank_dir, "box-ty1200")
        c.ok(st_blank.get("rows") == FIXTURE_ROWS and not (blank_dir / "catalog.lock").exists(),
             "★ ⑦e 锁里读不出 pid（上次崩在写 pid 之前）→ 当陈旧锁清理后重试一次，导出成功、锁清掉",
             str(sorted(p.name for p in blank_dir.iterdir())))
    return c.report()


def test_health_inspection() -> int:
    """⑰ td_health 只读巡检：库参数 / 超表 TAG / 每个 key 的水位与桶对账 / 磁盘 / rc 语义。

    全程只打**假 taosAdapter**（本地 stdlib http.server），不碰真库、不碰盒子；真机返回
    形状（`SHOW CREATE DATABASE` 的**两列**长串、`DESCRIBE` 的 `note=TAG`）照抄在本文件常量里。
    判据是 rc 与 JSON 字段，不是「输出里有几个字」——每条坏状态都单独构造并复原。
    """
    c = Checker()
    print(BAR); print("⑰ td_health 只读巡检（库参数 / TAG / 水位 / 桶对账 / 磁盘 / rc）"); print(BAR)

    try:
        import td_health as H
    except ImportError as exc:
        c.ok(False, "★ td_health 模块存在", f"import 失败：{exc}")
        return c.report()
    need = ("check_health", "keep_days", "lag_hours", "parse_ts_ms", "main")
    missing = [n for n in need if not hasattr(H, n)]
    c.ok(not missing,
         "★ 巡检接口齐全（check_health / keep_days / lag_hours / parse_ts_ms / main）",
         f"缺：{missing}")
    if missing:
        return c.report()

    # ── 纯函数口径（反证时就把这两处改坏：keep_days 解析 / lag 计算） ───────────────────
    c.ok(H.keep_days("3650d,3650d,3650d") == 3650 and H.keep_days("30d") == 30,
         "★★ keep_days：'3650d,3650d,3650d' 取第一个 = 3650 天、'30d' = 30 天",
         str((H.keep_days("3650d,3650d,3650d"), H.keep_days("30d"))))
    base_ms = 1791117924000          # = 2026-10-04 20:45:24 UTC+8（① 里钉过的同一个键）
    c.ok(H.lag_hours(base_ms, base_ms + 30 * 3600 * 1000) == 30.0,
         "★★ lag_hours：毫秒差 30 小时 → 30.0（误用秒/天数都会红）",
         str(H.lag_hours(base_ms, base_ms + 30 * 3600 * 1000)))
    c.ok(H.parse_ts_ms(base_ms) == base_ms and H.parse_ts_ms(str(base_ms)) == base_ms
         and H.parse_ts_ms("2026-10-04T12:45:24.000Z") == base_ms
         and H.parse_ts_ms("2026-10-04 20:45:24") == base_ms,
         "★★ parse_ts_ms：数字 / 数字串 / Z 结尾 ISO / 无时区本地串都落到同一个毫秒"
         "（无时区按写死的 +8 解释）",
         str([H.parse_ts_ms(base_ms), H.parse_ts_ms(str(base_ms)),
              H.parse_ts_ms("2026-10-04T12:45:24.000Z"),
              H.parse_ts_ms("2026-10-04 20:45:24")]))
    try:
        H.parse_ts_ms("not-a-time")
        c.ok(False, "★ parse_ts_ms：读不出来的值 → 抛 TdError（不许悄悄给 0）", "没抛")
    except T.TdError as exc:
        c.ok("not-a-time" in str(exc),
             "★ parse_ts_ms：读不出来的值 → 抛 TdError 且消息带原值", str(exc)[:100])

    # ★ 真机原串（逐字照抄，见常量注释）先直接过一遍解析器
    c.ok(H.parse_db_options(CREATE_DB_DDL) == {"keep": "3650d", "duration": "10d",
                                               "precision": "ms", "vgroups": 2,
                                               "cachemodel": "none"},
         "★★ 真机 SHOW CREATE DATABASE 原串（逐字）→ keep=3650d / duration=10d / "
         "precision=ms / vgroups=2 / cachemodel=none",
         str(H.parse_db_options(CREATE_DB_DDL)))

    srv, base, state = _start_fake_adapter()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            bucket = _make_bucket(data_dir, 100)      # 连续 seqid 的真桶 → bucket_rows 能读
            sub = T.subtable_name("box-ty1200", 27, 188, 10, 4, "266")
            sub_pending = T.subtable_name("box-ty1200", 27, 188, 10, 2, "244")
            ledger = root / "td_ledger.json"
            first_ms = base_ms
            last_ms = int(time.time() * 1000) - 2 * 3600 * 1000
            state["tables"][sub] = 100
            state["tables"][sub_pending] = 7          # pending 那条：没被过滤就会露出来
            state["watermarks"][sub] = [100, first_ms, last_ms]

            def write_ledger():
                led = {
                    "box-ty1200|27-188-10-4|266": {
                        "state": T.STATE_DONE, "subtable": sub, "bucket": str(bucket),
                        "channel": "27-188-10-4", "testid": "266",
                        "box_id": "box-ty1200", "rows": 100},
                    "box-ty1200|27-188-10-2|244": {
                        "state": T.STATE_PENDING, "subtable": sub_pending,
                        "bucket": str(root / "这个桶不存在"),
                        "channel": "27-188-10-2", "testid": "244",
                        "box_id": "box-ty1200", "rows": 7},
                }
                ledger.write_text(json.dumps(led, ensure_ascii=False), encoding="utf-8")

            write_ledger()

            def run(*extra, as_json=True):
                """跑一次 td_health CLI；`extra` 里同名参数会覆盖默认（argparse 取最后一个）。

                ★ 默认给 `--disk-warn-pct 101`：阈值语义是「已用 ≥ 阈值」才告警，101% 不可能达到
                  ⇒ 与磁盘无关的用例不会被机器当前占用率干扰（旧语义「可用 < 阈值」则必红）。
                """
                args = ["--base", base, "--user", "root", "--password", "pw",
                        "--data-dir", str(data_dir), "--ledger", str(ledger),
                        "--disk-warn-pct", "101"]
                if as_json:
                    args.append("--json")
                args.extend(extra)
                rc, txt = _stdout_of(lambda: H.main(args))
                return rc, txt, (json.loads(txt) if as_json else None)

            # ── ① 正常库：全好 rc=0 ────────────────────────────────────────────────
            rc, txt, obj = run()
            c.ok(rc == 0 and obj.get("ok") is True,
                 "★★ ① 正常库全好 → rc=0、ok=true", f"rc={rc} {txt[-160:]}")
            c.ok(obj.get("warnings") == [] and obj.get("errors") == [],
                 "★ ①b 正常库 warnings / errors 都是空列表",
                 f"warnings={obj.get('warnings')} errors={obj.get('errors')}")
            c.ok(obj.get("server_version") == "3.3.8.8",
                 "★ 连通：SERVER_VERSION() 的值带进汇总", str(obj.get("server_version")))
            c.ok(obj.get("db_options") == {"keep": "3650d", "duration": "10d",
                                           "precision": "ms", "vgroups": 2,
                                           "cachemodel": "none"},
                 "★★ 库参数解析：KEEP 三段取第一段，5 个键齐全且值对",
                 str(obj.get("db_options")))
            c.ok(set(obj.get("tags") or []) == {"box_id", "devtype", "tester",
                                                "subdev", "slot", "test_run"},
                 "★★ ⑦ DESCRIBE 里 note=TAG 的 6 列全部列出、非 TAG 列一个不漏进",
                 str(obj.get("tags")))
            keys = obj.get("keys") or []
            c.ok(len(keys) == 1 and keys[0].get("key") == "box-ty1200|27-188-10-4|266",
                 "★★ key 来源 = 台账里 state=done 且 subtable 非空的记录"
                 "（pending 那条一个都不许进）", str([k.get("key") for k in keys]))
            k0 = keys[0]
            c.ok(k0.get("rows_db") == 100 and k0.get("rows_bucket") == 100
                 and k0.get("lag_h") is not None and 1.9 <= k0["lag_h"] <= 2.1,
                 "★★ ④b 水位：COUNT(*)=100、桶 100 行、延迟 ≈2 小时",
                 str({x: k0.get(x) for x in ("rows_db", "rows_bucket", "lag_h")}))
            c.ok(k0.get("first_ts") == first_ms
                 and k0.get("first_time") == "2026-10-04 20:45",
                 "★★ 毫秒 epoch 同时给本地（写死 +8）的 YYYY-MM-DD HH:MM 字符串",
                 f"first_ts={k0.get('first_ts')} first_time={k0.get('first_time')}")

            rc_h, txt_h, _ = run(as_json=False)
            c.ok(rc_h == 0 and "SERVER_VERSION = 3.3.8.8" in txt_h
                 and "KEEP=3650d" in txt_h and "TAG 6 个" in txt_h,
                 "★ ①c 人读多行：版本 / 库参数 / TAG 数都在，且 rc=0",
                 "\n".join(txt_h.splitlines()[:6]))
            c.ok(any(ln.startswith("OK 水位") for ln in txt_h.splitlines()),
                 "★ ①d 无逐 key 问题时标题行是 `OK 水位：N 个 key`（不因别的错升级成 WARN）",
                 "\n".join(ln for ln in txt_h.splitlines() if "水位" in ln))

            # ── ⑫ 真机两列形状：建库语句不在第 1 格，要去整行里找 ────────────────────
            state["create_db_row_prefix"] = ["batterylab", ""]
            rc, txt, obj = run()
            c.ok(rc == 0 and (obj.get("db_options") or {}) == {
                     "keep": "3650d", "duration": "10d", "precision": "ms",
                     "vgroups": 2, "cachemodel": "none"},
                 "★★ ⑫ 真机两列形状：头一格是库名、建库语句在第 2/3 格也要解析对 ——"
                 "取 data[0][0] 只会拿到「batterylab」、本用例必红",
                 f"rc={rc} db_options={obj.get('db_options')}")
            state["create_db_row_prefix"] = ["batterylab"]

            # ── ② KEEP 不达线 → warning + rc=1 ─────────────────────────────────────
            state["create_db"] = CREATE_DB_DDL.replace("KEEP 3650d,3650d,3650d", "KEEP 30d")
            rc, txt, obj = run()
            c.ok(rc == 1 and obj.get("ok") is False
                 and (obj.get("db_options") or {}).get("keep") == "30d"
                 and any("30" in w and "3650" in w for w in obj.get("warnings") or []),
                 "★★ ② KEEP=30d（低于 3650）→ warning、rc=1，消息写清现值与期望",
                 f"rc={rc} warnings={obj.get('warnings')}")

            # ── ③ PRECISION 不是 ms → warning ──────────────────────────────────────
            state["create_db"] = CREATE_DB_DDL.replace("PRECISION 'ms'", "PRECISION 'us'")
            rc, txt, obj = run()
            c.ok(rc == 1
                 and (obj.get("db_options") or {}).get("precision") == "us"
                 and any("us" in w and "ms" in w for w in obj.get("warnings") or []),
                 "★★ ③ PRECISION='us' → warning、rc=1（要求 ms）",
                 f"rc={rc} warnings={obj.get('warnings')}")

            # ── ④ 还在跑（finished=false）+ 滞后 30 小时 → lag warning ────────────────
            state["create_db"] = CREATE_DB_DDL
            (bucket / "progress.json").write_text('{"finished": false}\n', encoding="utf-8")
            state["watermarks"][sub] = [100, first_ms,
                                        int(time.time() * 1000) - 30 * 3600 * 1000]
            rc, txt, obj = run()
            k0 = (obj.get("keys") or [{}])[0]
            c.ok(rc == 1 and k0.get("lag_h") is not None and 29.9 <= k0["lag_h"] <= 30.1
                 and k0.get("finished") is False and k0.get("lag_state") == "running"
                 and any("30" in w and "24" in w for w in obj.get("warnings") or []),
                 "★★ ④ 桶里 finished=false（还在跑）+ LAST 30 小时前 → lag warning、rc=1",
                 f"rc={rc} lag={k0.get('lag_h')} warnings={obj.get('warnings')}")

            # ── ④c 已结束（finished=true）+ 滞后 30 小时 → 不判滞后（人读带说明） ──────
            (bucket / "progress.json").write_text('{"finished": true}\n', encoding="utf-8")
            rc, txt, obj = run()
            k0 = (obj.get("keys") or [{}])[0]
            rc_h2, txt_h2, _ = run(as_json=False)
            c.ok(rc == 0 and k0.get("finished") is True and k0.get("lag_state") == "finished"
                 and not obj.get("warnings") and not obj.get("errors")
                 and any("（已结束，不按滞后判）" in ln for ln in txt_h2.splitlines()),
                 "★★ ④c 桶里 finished=true（测试已结束）+ 滞后 30 小时 → 不告警、rc=0，"
                 "人读写「OK …（已结束，不按滞后判）」",
                 f"rc={rc} lag_state={k0.get('lag_state')} warnings={obj.get('warnings')}")

            # ── ④d 老桶读不到 finished → 只给 INFO、不计 warning ──────────────────────
            (bucket / "progress.json").unlink()
            rc, txt, obj = run()
            k0 = (obj.get("keys") or [{}])[0]
            rc_h3, txt_h3, _ = run(as_json=False)
            c.ok(rc == 0 and k0.get("finished") is None and k0.get("lag_state") == "unknown"
                 and not obj.get("warnings") and obj.get("info")
                 and any(ln.startswith("INFO") and "仅参考" in ln
                         for ln in txt_h3.splitlines()),
                 "★★ ④d 老桶没有 finished 标记（读不到）→ INFO「仅参考」、不计 warning、rc=0",
                 f"rc={rc} info={obj.get('info')} warnings={obj.get('warnings')}")
            (bucket / "progress.json").write_text('{"finished": true}\n', encoding="utf-8")

            # ── ⑤ 桶行数与库不一致 → warning（写差多少） ────────────────────────────
            state["watermarks"][sub] = [99, first_ms, last_ms]
            rc, txt, obj = run()
            k0 = (obj.get("keys") or [{}])[0]
            c.ok(rc == 1 and k0.get("rows_db") == 99 and k0.get("rows_bucket") == 100
                 and any("差 1" in w for w in obj.get("warnings") or []),
                 "★★ ⑤ 桶 100 行 ≠ 库 99 行 → warning 并写明差 1、rc=1",
                 f"rc={rc} rows_db={k0.get('rows_db')} warnings={obj.get('warnings')}")

            # ── ⑥ FIRST/LAST 返回 ISO 字符串（REST 默认的 UTC）也要算对 ──────────────
            now_iso = datetime.datetime.fromtimestamp(
                last_ms / 1000.0, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            state["watermarks"][sub] = [100, "2026-10-04T12:45:24.000Z", now_iso]
            rc, txt, obj = run()
            k0 = (obj.get("keys") or [{}])[0]
            c.ok(rc == 0 and k0.get("first_ts") == first_ms
                 and k0.get("first_time") == "2026-10-04 20:45"
                 and k0.get("lag_h") is not None and 1.9 <= k0["lag_h"] <= 2.1,
                 "★★ ⑥ FIRST/LAST 是 ISO 字符串 → 照样解析成同一个毫秒（UTC → +8 显示）",
                 f"rc={rc} first={k0.get('first_ts')} lag={k0.get('lag_h')}")

            # ── ⑦ 时间戳读不出来 → 只坏这一个 key，不崩整工具 ───────────────────────
            state["watermarks"][sub] = [100, "garbage", "garbage"]
            rc, txt, obj = run()
            k0 = (obj.get("keys") or [{}])[0]
            c.ok(rc == 1 and any("garbage" in e for e in obj.get("errors") or [])
                 and k0.get("lag_h") is None and k0.get("errors"),
                 "★★ FIRST/LAST 解析不了 → 该 key 记 error、rc=1，整工具不崩",
                 f"rc={rc} errors={obj.get('errors')}")
            state["watermarks"][sub] = [100, first_ms, last_ms]      # 复原

            # ── ⑧ 超表不存在（DESCRIBE 报错）→ error ────────────────────────────────
            state["describe_missing"] = True
            rc, txt, obj = run()
            c.ok(rc == 1 and any(str(e).startswith("超表") for e in obj.get("errors") or [])
                 and obj.get("tags") == [],
                 "★★ 超表不存在（DESCRIBE 报错）→ error、rc=1（不是空 tags 静默通过）",
                 f"rc={rc} errors={obj.get('errors')}")
            state["describe_missing"] = False

            # ── ⑨ 磁盘：语义是「**已用 ≥ 阈值**」才告警 ─────────────────────────────
            rc, txt, obj = run("--disk-warn-pct", "1")
            used = (obj.get("disk") or {}).get("used_pct")
            c.ok(rc == 1 and used is not None and used >= 1
                 and any("磁盘" in w and "阈值 1" in w for w in obj.get("warnings") or []),
                 "★★ ⑨ --disk-warn-pct 1（已用必然 ≥1%）→ 磁盘 warning、rc=1",
                 f"rc={rc} disk={obj.get('disk')} warnings={obj.get('warnings')}")
            rc, txt, obj = run("--disk-warn-pct", "101")
            c.ok(rc == 0 and not any("磁盘" in w for w in obj.get("warnings") or [])
                 and (obj.get("disk") or {}).get("used_pct") is not None,
                 "★★ ⑨b --disk-warn-pct 101：已用 ≥101% 不可能 → 不告警、rc=0"
                 "（把判断改回「可用 < 阈值」这条必红）",
                 f"rc={rc} warnings={obj.get('warnings')}")
            rc_h4, txt_h4, _ = run("--disk-warn-pct", "101", as_json=False)
            c.ok(rc_h4 == 0 and any(
                     re.search(r"OK\s+磁盘：已用 [\d.]+%，可用 [\d.]+ GB", ln)
                     for ln in txt_h4.splitlines()),
                 "★ ⑨c 人读磁盘行 = `OK 磁盘：已用 x%，可用 y GB`（不在明细行复述阈值）",
                 "\n".join(ln for ln in txt_h4.splitlines() if "磁盘" in ln))
            rc_h5, txt_h5, _ = run("--disk-warn-pct", "1", as_json=False)
            warn_lines = [ln for ln in txt_h5.splitlines() if "磁盘" in ln and "达到阈值" in ln]
            c.ok(len(warn_lines) == 1 and warn_lines[0].startswith("WARN"),
                 "★ ⑨d 同一条磁盘 warning 只印一遍（末尾汇总段），明细行不复述原因",
                 "\n".join(ln for ln in txt_h5.splitlines() if "磁盘" in ln))

            # ── ⑩ 人读输出：WARN / ERROR 前缀 ──────────────────────────────────────
            state["create_db"] = CREATE_DB_DDL.replace("KEEP 3650d,3650d,3650d", "KEEP 30d")
            rc_h, txt_h, _ = run(as_json=False)
            lines = txt_h.splitlines()
            c.ok(rc_h == 1 and any(ln.startswith("WARN") for ln in lines)
                 and any(ln.startswith("OK") for ln in lines),
                 "★ ⑩ 人读输出：warning 行以 WARN 开头、正常行以 OK 开头",
                 "\n".join(lines[:8]))
            low_lines = [ln for ln in lines if "低于要求" in ln]
            c.ok(len(low_lines) == 1 and low_lines[0].startswith("WARN"),
                 "★ ⑩e 库参数 warning 也只印一遍（分类行只给值，不复述原因）",
                 "\n".join(ln for ln in lines if "KEEP" in ln))
            state["create_db"] = CREATE_DB_DDL

            with socket.socket() as s:            # 占一个端口再放掉 ⇒ 基本没人监听
                s.bind(("127.0.0.1", 0))
                dead_port = s.getsockname()[1]
            rc_d, txt_d, obj_d = run("--base", f"http://127.0.0.1:{dead_port}")
            c.ok(rc_d == 1 and obj_d.get("ok") is False and obj_d.get("errors")
                 and obj_d.get("server_version") is None,
                 "★★ ⑩b 连不上 adapter → errors 非空、rc=1、不抛异常（--json 照样给完整对象）",
                 f"rc={rc_d} errors={(obj_d.get('errors') or [''])[0][:80]}")
            rc_dh, txt_dh, _ = run("--base", f"http://127.0.0.1:{dead_port}", as_json=False)
            c.ok(rc_dh == 1 and any(ln.startswith("ERROR") for ln in txt_dh.splitlines()),
                 "★ ⑩c 连不上时人读输出有 ERROR 前缀行",
                 "\n".join(txt_dh.splitlines()[:4]))
            c.ok(any(ln.startswith("SKIP") for ln in txt_dh.splitlines())
                 and "KEEP=None" not in txt_dh,
                 "★ ⑩d 连不上时库侧各项显式 SKIP（未检查），不许把「没查」印成 OK/None",
                 "\n".join(txt_dh.splitlines()[:6]))

            # ── ⑪ --out：导出目录旁证（不改变 rc 语义） ────────────────────────────
            (root / "out").mkdir()
            (root / "out" / "catalog.jsonl").write_text(
                json.dumps({"key": "box-ty1200|27-188-10-4|266"}) + "\n", encoding="utf-8")
            rc, txt, obj = run("--out", str(root / "out"))
            k0 = (obj.get("keys") or [{}])[0]
            c.ok(rc == 0 and (obj.get("export") or {}).get("catalog_rows") == 1
                 and k0.get("exported") is True,
                 "★ ⑪ --out：带上导出目录 catalog 的覆盖情况（rc 仍只看库侧）",
                 f"rc={rc} export={obj.get('export')}")
    finally:
        srv.shutdown()
        srv.server_close()
    return c.report()


def test_start_stop_scripts() -> int:
    """⑪ 起停脚本：用户态、按 pidfile + /proc 核对、**绝不按命令行批量杀**（禁止项这条能红）。"""
    c = Checker()
    print(BAR); print("⑪ 起停脚本 td_start.sh / td_stop.sh / td_common.sh（存在 + 关键字 + 禁止项）")
    print(BAR)

    missing = [n for n in TD_SCRIPTS if not (SCRIPTS_DIR / n).is_file()]
    c.ok(not missing,
         "★ 三个脚本都在 scripts/（td_common.sh = start/stop 共用的认进程判据，唯一出处）",
         f"缺：{missing}")
    if missing:
        return c.report()
    src = {n: (SCRIPTS_DIR / n).read_text(encoding="utf-8", errors="replace") for n in TD_SCRIPTS}

    c.ok("setsid" in src["td_start.sh"],
         "★ td_start.sh 用 setsid 起进程（新会话，ssh 断开不带走）", "没有 setsid")
    c.ok("pidfile" in src["td_start.sh"] and "pidfile" in src["td_stop.sh"],
         "★★ 起、停两个脚本都按 pidfile 管进程（$TD/log/<名字>.pid）",
         str({n: "pidfile" in src[n] for n in TD_SCRIPTS}))
    c.ok("/proc/" in src["td_common.sh"] and "cmdline" in src["td_common.sh"]
         and "exe" in src["td_common.sh"],
         "★★ 认进程读 /proc/<pid>/cmdline 与 /proc/<pid>/exe 双重核对（不是只看 pidfile 里的数字）",
         "td_common.sh 里没有 /proc 核对")
    c.ok('. "$HERE/td_common.sh"' in src["td_start.sh"]
         and '. "$HERE/td_common.sh"' in src["td_stop.sh"],
         "★★ 两个入口脚本都 source td_common.sh —— 起与停用**同一套**判据"
         "（否则会出现'起说已在跑、停说没在跑'）", "有一个没 source")
    c.ok('kill "$LIVE_PID"' in src["td_stop.sh"] and "kill -9" not in src["td_stop.sh"],
         "★ td_stop.sh 只发 SIGTERM（kill <pid>），没有 kill -9 兜底（硬杀会打断落盘/元数据）",
         "找不到 kill $LIVE_PID 或出现了 kill -9")
    c.ok(re.search(r'^STOP_WAIT="\$\{STOP_WAIT:-15\}"', src["td_stop.sh"], re.M) is not None,
         "★ 等 15 s 后才判失败（STOP_WAIT 默认 15，可按需覆盖）",
         str(re.findall(r"STOP_WAIT=.*", src["td_stop.sh"])[:2]))
    common = src["td_common.sh"]
    c.ok(re.search(r'^TD_TAOSD_PORT="\$\{TD_TAOSD_PORT:-6030\}"', common, re.M) is not None
         and re.search(r'^TD_ADAPTER_PORT="\$\{TD_ADAPTER_PORT:-6041\}"', common, re.M) is not None,
         "★★ 两个端口号**只在 td_common.sh 定义一次**（起、停共用同一个出处）",
         str(re.findall(r"^TD_\w*PORT=.*", common, re.M)))
    c.ok(not re.search(r'^\s*TD_TAOSD_PORT=', src["td_start.sh"], re.M)
         and not re.search(r'^\s*TD_TAOSD_PORT=', src["td_stop.sh"], re.M)
         and not re.search(r'^\s*TD_ADAPTER_PORT=', src["td_start.sh"], re.M)
         and not re.search(r'^\s*TD_ADAPTER_PORT=', src["td_stop.sh"], re.M),
         "★★ 两个入口脚本不再各写一份端口号（终审建议：改端口只改一处）",
         str([n for n in ("td_start.sh", "td_stop.sh")
              if re.search(r'^\s*TD_\w*PORT=', src[n], re.M)]))
    # ★★ 「已在跑」分支必须**真的调用** require_listening（复审残留第 3 条）：
    #   原来写成全文子串匹配 —— 把那行**注释掉**字面量还在，断言照样绿（假绿）。
    #   现在从锚点注释往下截出这个分支，**去掉注释行**后只认可执行行。
    start = src["td_start.sh"].find("TD-ALREADY-RUNNING")
    seg = src["td_start.sh"][start:] if start >= 0 else ""
    m_fi = re.search(r"^\s*fi\s*$", seg, re.M)
    if m_fi:
        seg = seg[:m_fi.end()]
    code_lines = [ln.strip() for ln in seg.splitlines()
                  if ln.strip() and not ln.strip().startswith("#")]
    calls = [ln for ln in code_lines if re.match(r'require_listening\s+"\$port"', ln)]
    c.ok(start >= 0 and len(calls) == 1,
         "★★ 「已在跑」分支里 require_listening 是**真实调用**（锚点定位 + 去注释只认可执行行；"
         "把那行注释掉必须红）",
         f"anchor@{start} calls={calls}")

    # ★★ 禁止项（这条要能红：给任一脚本塞一行 `pkill -f taosd` 就会命中）。
    hits = {n: _banned_hits(s) for n, s in src.items()}
    c.ok(not any(hits.values()),
         "★★ 三个脚本里都没有 pkill（按命令行批量杀会把自己的 ssh 会话一起杀掉，项目踩过两次）",
         str({n: h for n, h in hits.items() if h}))
    # 自证：同一个检测器喂一行违规内容必须报红 —— 否则上面那条可能是"恒绿"
    c.ok(_banned_hits("x\npkill -f taosd\ny") == [2],
         "★ 反证：检测器对 'pkill -f taosd' 那一行确实命中（说明上面那条不是恒真）",
         str(_banned_hits("x\npkill -f taosd\ny")))

    # ★ 部署清单的断言只在**本地**能查：`部署.sh` 是本地工具、按约定**不上盒子**
    #   （盒子上 ~/batterylab/ 没有它）⇒ 缺文件时显式 SKIP，与「盒子没 node 就 SKIP」同一惯例。
    deploy_p = ROOT / "部署.sh"
    if deploy_p.is_file():
        deploy = deploy_p.read_text(encoding="utf-8", errors="replace")
        # ★★ 解析 `ROOT_SH="…"` 那一行的**实际取值**再比（终审：子串匹配连注释里出现都算过）
        m = re.search(r'^SCRIPTS=.*scripts/\*\.sh', deploy, re.M)
        c.ok(m is not None and all((SCRIPTS_DIR / n).is_file() for n in TD_SCRIPTS),
             "★★ 部署.sh 的 `SCRIPTS=…scripts/*.sh` 覆盖 scripts/ 下所有脚本（含 td_*.sh）",
             str(m.group(0) if m else "")[:120])
        m_cd = re.search(r'^SCRIPTS=.*scripts/check_delivery\.py', deploy, re.M)
        c.ok(m_cd is not None and (SCRIPTS_DIR / "check_delivery.py").is_file(),
             "★★ 部署.sh 的 SCRIPTS 清单必须包含 scripts/check_delivery.py（盒子 selftest_delivery.py 依赖它）",
             str(m_cd.group(0) if m_cd else "")[:160])
        c.ok((SCRIPTS_DIR / "service.sh").is_file(),
             "★ scripts/ 里 service.sh 仍在（它是原来的唯一成员）")
        # ★ 备份环节的断言要**只看那一段**：`for f in $ROOT_SH` 在 --check/核对等别处也出现，
        #   只按全文匹配会"被别处的同名字样蒙过"（反证时抓到的假绿）。
        bk = re.search(r'step "\d+\. 备份.*?\n\} \| ssh', deploy, re.S)
        bk_txt = bk.group(0) if bk else ""
        c.ok(bk_txt and re.search(r'for f in \$SCRIPTS\b', bk_txt) is not None,
             "★★ 部署.sh 的**备份那一段**真的把 $SCRIPTS 备了一份（覆盖前留旧版）",
             str(re.findall(r".*SCRIPTS.*", bk_txt)[:3]) or bk_txt[:60])
    else:
        print("  SKIP  本地没有 部署.sh（盒子上按约定不带它），跳过 ROOT_SH 清单检查")

    bash = shutil.which("bash")
    if bash:
        bad = []
        for n in TD_SCRIPTS:
            r = subprocess.run([bash, "-n", str(SCRIPTS_DIR / n)], capture_output=True, text=True)
            if r.returncode != 0:
                bad.append((n, (r.stderr or "").strip()[:120]))
        c.ok(not bad, "★ `bash -n` 三个脚本语法都过（语法错会安静地半路崩）", str(bad))
    else:
        print("  SKIP  bash 不在 PATH，跳过 bash -n 语法检查")
    return c.report()


def test_ingest_all() -> int:
    """⑱ td_ingest --all：逐桶隔离、台账跳过未变的桶、坏桶只失败它自己。"""
    c = Checker()
    print(BAR); print("⑱ td_ingest --all：批量入库 / 幂等跳过 / 坏桶不中断 / rc")
    print(BAR)
    import td_ingest as T
    c.ok(hasattr(T, "ingest_all") and hasattr(T, "scan_buckets"),
         "★ --all 的接口齐全（scan_buckets / ingest_all）")

    if not FIXTURE.is_dir():
        print(f"  SKIP  真夹具不在（{FIXTURE}）—— 盒子上没有 dev_data，按惯例跳过")
        return c.report()

    with tempfile.TemporaryDirectory() as td:
        root = Path(td); data = root / "data"
        good = data / "channel=27-188-10-4" / "testid=266"
        bad = data / "channel=27-188-10-3" / "testid=245"
        for d in (good, bad):
            d.mkdir(parents=True, exist_ok=True)
        for name in ("detail.csv", "steps.csv"):
            shutil.copy2(FIXTURE / name, good / name)
        rows = _read_rows(FIXTURE / "detail.csv")
        cols = list(rows[0].keys())
        broken = rows[:1] + rows[2:]        # 去掉第 2 行 → seqid 断（ingest 必拒）
        (bad / "detail.csv").write_text(
            ",".join(cols) + "\n" + "".join(
                ",".join(str(r[k]) for k in cols) + "\n" for r in broken),
            encoding="utf-8-sig")

        srv, base, state = _start_fake_adapter()
        try:
            import td_export as E
            c.ok([str(p) for p in T.scan_buckets(data)] == [str(p) for p in E.scan_buckets(data)],
                 "★ td_ingest/td_export 两处 scan_buckets 口径一致（同目录同顺序）")
            ledger = root / "ledger.json"
            res = T.ingest_all(data, base, "root", "pw", "box-ty1200", ledger)
            c.ok(res["ok"] == 1, "★ --all：好桶入库 1 个",
                 str({k: res.get(k) for k in ("ok", "skipped", "failed")}))
            c.ok(res["failed"] == 1, "★★ 坏桶只失败它自己（不中断其他桶）")
            c.ok(any("245" in str(e) for e in res["errors"]),
                 "★ 失败原因点名桶（能定位是哪一个）", str(res["errors"])[:160])

            res2 = T.ingest_all(data, base, "root", "pw", "box-ty1200", ledger)
            c.ok(res2["skipped"] == 1, "★★ 同一份字节再跑一次 → 走台账跳过（不再灌）")
            c.ok(res2["ok"] == 0, "★ 跳过的不算 ok（三态互斥）")
        finally:
            srv.shutdown(); srv.server_close()
    return c.report()


def test_ingest_from_export() -> int:
    """⑲ td_ingest --export：库与导出同一份快照、幂等、坏文件拒绝。"""
    c = Checker()
    print(BAR); print("⑲ td_ingest --export：读快照 / 幂等 / 坏文件"); print(BAR)
    import td_ingest as T
    import td_export as E
    if not FIXTURE.is_dir():
        print(f"  SKIP  真夹具不在（{FIXTURE}）—— 盒子上没有 dev_data，按惯例跳过")
        return c.report()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td); data = root / "data"
        b = data / "channel=27-188-10-4" / "testid=266"
        b.mkdir(parents=True)
        for n in ("detail.csv", "steps.csv"):
            shutil.copy2(FIXTURE / n, b / n)
        (data / "manifest.jsonl").write_text(json.dumps({
            "channel": "27-188-10-4", "testid": "266",
            "dir": "data/channel=27-188-10-4/testid=266",
            "parser_version": "test-1", "collected_at": "2026-10-18 00:00:00"}) + "\n",
            encoding="utf-8")
        out = root / "out"
        rec = E.export_bucket(b, out, "box-ty1200")
        gz = out / rec["file"]
        sub = T.subtable_name("box-ty1200", 27, 188, 10, 4, "266")
        srv, base, state = _start_fake_adapter()
        try:
            ledger = root / "ledger.json"
            st = T.ingest_export(gz, base, "root", "pw", "box-ty1200", ledger)
            c.ok(st["rows"] == rec["rows"] and not st["skipped"],
                 "★ --export：入库行数与导出一致", str(st))
            c.ok(state["tables"].get(sub) == rec["rows"],
                 "★★ 库里的行数 = 导出快照行数（同一份快照；从桶入库会是另一个时刻）")
            st2 = T.ingest_export(gz, base, "root", "pw", "box-ty1200", ledger)
            c.ok(st2["skipped"], "★ 同一份导出再灌一次 → skipped（台账幂等）")

            # 坏文件：meta 的 sha 与字节对不上 → 拒绝（不许"看着能解开就当成功"）
            bad = out / "bad.ndjson.gz"
            bad.write_bytes(gz.read_bytes() + b"x")
            (out / "bad.meta.json").write_text(
                (out / rec["meta_file"]).read_text(encoding="utf-8"), encoding="utf-8")
            try:
                T.ingest_export(bad, base, "root", "pw", "box-ty1200", ledger)
                c.ok(False, "★★ 导出被改坏 → 拒绝", "没抛")
            except T.TdError as exc:
                c.ok("sha256" in str(exc) or "改过" in str(exc),
                     "★★ 导出被改坏 → 拒绝，消息说清 sha 对不上", str(exc)[:120])

            res = T.ingest_exports(out, base, "root", "pw", "box-ty1200", ledger)
            c.ok(res["skipped"] == 1 and res["failed"] == 1,
                 "★★ --all-exports：好的一份 skipped、坏的一份 failed（互不拖累）",
                 str({k: res.get(k) for k in ("ok", "skipped", "failed")}))
        finally:
            srv.shutdown(); srv.server_close()
    return c.report()


TESTS = (test_ts_rule, test_bucket_rows_rejects_seqid_break, test_rest_sql_against_fake_adapter,
         test_ingest_flow_on_fake_adapter, test_ts_mode_and_loud_errors,
         test_duplicate_guards_and_pending_resume, test_cli_and_password_file,
         test_start_stop_scripts, test_common_shell_logic, test_export,
         test_export_all_and_check, test_health_inspection, test_ingest_all,
         test_ingest_from_export)


def main() -> int:
    rcs = [t() for t in TESTS]
    print()
    print(BAR)
    print("第 13 套自检（td_ingest + td_export）汇总：" + ("全部通过 ✅" if not any(rcs) else "有失败项 ❌"))
    print(BAR)
    return 1 if any(rcs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
