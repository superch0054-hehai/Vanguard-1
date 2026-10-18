#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 13 套自检：td_ingest（TDengine 边端入库的主键规则 + REST 客户端）—— 全程离线可跑。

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
    核对、**不含 pkill**（禁止项，检测器自带反证）。

    python selftest_tdengine.py
"""

import base64
import datetime
import hashlib
import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from selftest_console import Checker
import td_ingest as T

BAR = "=" * 66
HERE = Path(__file__).resolve().parent
# 真夹具（仓库里的裁剪版样品）：盒子上没有 dev_data ⇒ 这一段会显式 SKIP（按 ⑬/㉟ 的惯例）
FIXTURE = HERE / "dev_data" / "channel=27-188-10-4" / "testid=266"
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


def _target_re(cmd: str):
    return re.compile(cmd + r"\s+" + _IDENT + r"\s*\.\s*" + _IDENT, re.I)


RE_INSERT = _target_re(r"INSERT\s+INTO")
RE_DROP = _target_re(r"DROP\s+TABLE\s+IF\s+EXISTS")
RE_COUNT = _target_re(r"SELECT\s+COUNT\(\*\)\s+FROM")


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
    """
    state = {"sql": [], "batches": [], "tables": {}, "auth": None}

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
                cnt = _count_tuples(body)
                tbl = _tbl(m)[1]
                state["batches"].append(cnt)
                state["tables"][tbl] = state["tables"].get(tbl, 0) + cnt
                self._send({"code": 0, "column_meta": [["affected_rows", "INT", 4]],
                            "data": [[cnt]], "rows": 1})
                return
            m = RE_DROP.search(body)
            if m:
                state["tables"][_tbl(m)[1]] = 0
                self._send({"code": 0, "column_meta": [["affected_rows", "INT", 4]],
                            "data": [[0]], "rows": 1})
                return
            m = RE_COUNT.search(body)
            if m:
                cnt = state["tables"].get(_tbl(m)[1], 0)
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

            # ① 先建库建表
            ddl_db, ddl_st = state["sql"][0], state["sql"][1]
            c.ok(ddl_db.startswith("CREATE DATABASE IF NOT EXISTS batterylab")
                 and "VGROUPS 2" in ddl_db and "BUFFER 64" in ddl_db and "REPLICA 1" in ddl_db,
                 "①a 第一条 SQL = CREATE DATABASE ... VGROUPS 2 ... BUFFER 64", ddl_db[:100])
            cols = ("ts TIMESTAMP", "seqid INT", "stepid INT", "cycleid INT", "steptype NCHAR(16)",
                    "testtime BIGINT", "volt FLOAT", "curr FLOAT", "cap FLOAT", "eng FLOAT",
                    "cpu FLOAT")
            c.ok(ddl_st.startswith("CREATE STABLE IF NOT EXISTS batterylab.points")
                 and all(k in ddl_st for k in cols),
                 "①b 第二条 = CREATE STABLE：11 列（`dbc` 不入库、`CPU` 入成 cpu）逐项齐全",
                 ddl_st[:130])
            c.ok("TAGS (box_id NCHAR(32)" in ddl_st and "test_run NCHAR(32)" in ddl_st
                 and "subdev INT" in ddl_st and "slot INT" in ddl_st,
                 "①c TAGS 六项齐全（box_id/devtype/tester/subdev/slot/test_run）", ddl_st[-110:])
            first_insert = min(i for i, s in enumerate(state["sql"]) if RE_INSERT.search(s))
            c.ok(first_insert >= 2, "①d DDL 都发在 INSERT 之前（先有库表才灌）",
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
            c.ok(list(led) == ["27-188-10-4|266"], "③a 台账键 = '<channel>|<testid>'", str(list(led)))
            e = led["27-188-10-4|266"]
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
            c.ok(len([s for s in state["sql"] if RE_COUNT.search(s)]) == 1,
                 "⑤d 灌完发**一条** COUNT(*) 自核（行数不对要能当场看见）",
                 str([s[:60] for s in state["sql"] if RE_COUNT.search(s)]))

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
            c.ok(T.ledger_load(p) == {"27-188-10-4|266": {"rows": 1}},
                 "⑩c ledger_save/load 往返一致（utf-8 JSON）", "往返不一致")
    finally:
        srv.shutdown()
    return c.report()


def test_start_stop_scripts() -> int:
    """⑪ 起停脚本：用户态、按 pidfile + /proc 核对、**绝不按命令行批量杀**（禁止项这条能红）。"""
    c = Checker()
    print(BAR); print("⑪ 起停脚本 td_start.sh / td_stop.sh / td_common.sh（存在 + 关键字 + 禁止项）")
    print(BAR)

    missing = [n for n in TD_SCRIPTS if not (HERE / n).is_file()]
    c.ok(not missing,
         "★ 三个脚本都在仓库根（td_common.sh = start/stop 共用的认进程判据，唯一出处）",
         f"缺：{missing}")
    if missing:
        return c.report()
    src = {n: (HERE / n).read_text(encoding="utf-8", errors="replace") for n in TD_SCRIPTS}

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
    c.ok("6030" in src["td_start.sh"] and "6041" in src["td_start.sh"],
         "★ td_start.sh 等的是两个真端口（6030 taosd → 6041 taosAdapter）", "端口不在脚本里")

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
    #   （盒子上 ~/batterylab/ 没有它）⇒ 缺文件时显式 SKIP，与 ⑬/㉟「盒子没 node 就 SKIP」同一惯例。
    deploy_p = HERE / "部署.sh"
    if deploy_p.is_file():
        deploy = deploy_p.read_text(encoding="utf-8", errors="replace")
        c.ok(all(n in deploy for n in TD_SCRIPTS),
             "★★ 部署.sh 的 ROOT_SH 清单里有这三个 .sh（漏了的话盒子上那份**永远不会更新**）",
             str([n for n in TD_SCRIPTS if n not in deploy]))
    else:
        print("  SKIP  本地没有 部署.sh（盒子上按约定不带它），跳过 ROOT_SH 清单检查")

    bash = shutil.which("bash")
    if bash:
        bad = []
        for n in TD_SCRIPTS:
            r = subprocess.run([bash, "-n", str(HERE / n)], capture_output=True, text=True)
            if r.returncode != 0:
                bad.append((n, (r.stderr or "").strip()[:120]))
        c.ok(not bad, "★ `bash -n` 三个脚本语法都过（语法错会安静地半路崩）", str(bad))
    else:
        print("  SKIP  bash 不在 PATH，跳过 bash -n 语法检查")
    return c.report()


TESTS = (test_ts_rule, test_bucket_rows_rejects_seqid_break, test_rest_sql_against_fake_adapter,
         test_ingest_flow_on_fake_adapter, test_ts_mode_and_loud_errors, test_start_stop_scripts)


def main() -> int:
    rcs = [t() for t in TESTS]
    print()
    print(BAR)
    print("第 13 套自检（td_ingest）汇总：" + ("全部通过 ✅" if not any(rcs) else "有失败项 ❌"))
    print(BAR)
    return 1 if any(rcs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
