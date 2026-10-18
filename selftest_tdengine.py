#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第 13 套自检：td_ingest（TDengine 边端入库的主键规则 + REST 客户端）—— 全程离线可跑。

为什么单独一套、而且值得用**真样品**：
  · 主键规则（`atime` 秒 ×1000 + 该秒内行序）是整条入库链的生死线 —— 规则错了会**丢点**，
    而查询出来的结果**看起来照样正常**（这正是本项目最怕的一类错）。所以拿
    `dev_data/channel=27-188-10-4/testid=266`（13,436 行真数据）钉住"零重复、严格单调"。
  · REST 那一层用**假 taosAdapter**（stdlib http.server）端到端跑：认证头、BODY、
    `code!=0`、HTTP 错、连不上，都真发一次请求 —— 不碰盒子、不碰真库。

    python selftest_tdengine.py
"""

import base64
import datetime
import json
import socket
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


TESTS = (test_ts_rule, test_bucket_rows_rejects_seqid_break, test_rest_sql_against_fake_adapter)


def main() -> int:
    rcs = [t() for t in TESTS]
    print()
    print(BAR)
    print("第 13 套自检（td_ingest）汇总：" + ("全部通过 ✅" if not any(rcs) else "有失败项 ❌"))
    print(BAR)
    return 1 if any(rcs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
