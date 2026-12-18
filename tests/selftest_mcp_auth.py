#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`/mcp` 的共享 token 鉴权（fail-closed；`mcp_auth.py` + `console.py` + `mcp_sync`）。

★ 为什么单独一套：这条链上有三处**坏了从结果上看不出来**的地方 ——
    ① token 不可用（缺失/空/不可读/非法 UTF-8）必须**拒绝**，有合法 token 时必须校验；
       判反了要么白加一层鉴权、要么把 agent 直接掐死；
    ② 我们这边收紧了、QwenPaw 那边没带上头 ⇒ agent "调不到工具"，两边日志都没有
       显眼的 "401"，只有"工具没反应"；
    ③ token 一旦出现在日志/漂移信息里就等于没有 —— 这套用例**专门断言它不出现在
       任何对外文字里**（describe / diff / --check 输出）。
  所以这里既跑真函数（临时目录 + `MCP_TOKEN_FILE` 覆盖，**绝不碰仓库里的真 token**），
  也用假 QwenPaw 跑一遍 `mcp_sync` 的漂移检测与回改。

覆盖：
  ⓪ 改过的 .py 都能被 Python 3.11 语法解析（盒子是 3.11；本地 3.13 会放过 3.12 语法）
  ① token 不可用（缺失/空/不可读/非法 UTF-8）= 拒绝，且**读/校验不创建/不修改文件**
  ② `ensure_token()`：生成/0600/幂等，合法已有 token 不重写，状态文字不带 token
  ③ 有文件时 `check()`：无头/错头 False、对头 True、头名大小写不敏感、值大小写敏感
  ④ `mcp_sync`：token 不可用时 HTTP 前失败不清 header；合法 token 派生 + diff/apply
  ⑤ `console.py`：`/mcp` 路由里先鉴权（在 `mcp_actions.handle` 之前）、401、先读 body
  ⑥ `service.sh`：`ensure_mcp_token` 在 `start_console` 之前，缺失/失败非零不启控制台
  ⑦ 真实本地 HTTP：token 不可用 401；合法临时 token 只读 tools/list 200 且工具表一致

用法：python selftest_mcp_auth.py      （rc=0 全过；不连盒子、不碰 QwenPaw）
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

HERE = ROOT
BAR = "=" * 72

# ★ 临时 token 文件：**必须在 import mcp_auth 之前**设好环境变量（路径在导入时定型，
#   见 mcp_auth 顶部注释）。这样整套用例都不会碰仓库里/盒子上真正在用的 token。
_TMP = Path(tempfile.mkdtemp(prefix="mcp_auth_selftest_"))
TOKEN_PATH = _TMP / ".mcp_token"
os.environ["MCP_TOKEN_FILE"] = str(TOKEN_PATH)
# ★ 批次 7：写认证也隔离到临时路径（不碰真实 config token）。
WRITE_TOKEN_PATH = _TMP / ".console_write_token"
os.environ["WRITE_TOKEN_FILE"] = str(WRITE_TOKEN_PATH)

import mcp_auth as A                      # noqa: E402  （要在设完环境变量之后）
import mcp_sync as S                      # noqa: E402
import mcp_actions as M                   # noqa: E402


class Checker:
    """与其它 selftest 同款：逐条 PASS/FAIL，最后给计数与 rc。"""

    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def ok(self, cond, label: str, extra: str = "") -> None:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def eq(self, got, want, label: str, extra: str = "") -> None:
        self.ok(got == want, label,
                extra or f"得到 {got!r}，期望 {want!r}")

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


def rm_token() -> None:
    """删掉临时 token 文件（每个用例自己摆现场）。"""
    try:
        TOKEN_PATH.unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------------------
# ⓪ 盒子是 Python 3.11：改过的 .py 必须能被 3.11 语法解析
# ---------------------------------------------------------------------------
def test_py311_syntax(c: Checker) -> None:
    print(BAR); print("⓪ 改过的 .py 都能被 Python 3.11 解析（盒子是 3.11）"); print(BAR)
    files = ["mcp_auth.py", "console.py", "mcp_sync.py", "selftest_mcp_auth.py"]
    for name in files:
        p = (TEST_DIR if name.startswith("selftest_") else APP_DIR) / name
        try:
            ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 11))
            c.ok(True, f"{name} 通过 3.11 语法检查")
        except SyntaxError as exc:
            # ★ 本地 3.13 能过、盒子 3.11 才炸的那类（f-string 跨行等）就靠这条挡住
            c.ok(False, f"{name} 通过 3.11 语法检查", f"{exc.msg}（第 {exc.lineno} 行）")


# ---------------------------------------------------------------------------
# ① token 不可用（缺失/空/不可读/非法 UTF-8）= fail-closed，check 拒绝且无写副作用
# ---------------------------------------------------------------------------
def test_no_token(c: Checker) -> None:
    print(BAR); print("① token 不可用 → fail-closed；check 拒绝、读/校验不创建/不修改文件"); print(BAR)
    rm_token()
    before = sorted(p.name for p in _TMP.iterdir())
    c.eq(A.read_token(), "", "read_token() 在没有文件时返回空串")
    c.ok(A.check({}) is False, "★ token 缺失 → check({}) = False（fail-closed，不再开放）")
    c.ok(A.check({"X-Lab-Token": "随便什么"}) is False,
         "★ token 缺失 → 任意 token 头也拒绝")
    c.ok(A.check(None) is False, "token 缺失 → headers=None 也拒绝（不抛异常）")

    # ★ 读的人（console / mcp_sync）**不许顺手建文件**，也不许留临时文件：
    #   一建就等于"手工跑一次核对就悄悄启用了鉴权"，而 QwenPaw 还没同步。
    A.read_token(); A.check({})
    c.ok(not TOKEN_PATH.exists(), "★ 只是读/校验 → 不会创建 token 文件（无副作用）")
    c.ok(sorted(p.name for p in _TMP.iterdir()) == before,
         "读/校验没有留下临时文件或改动目录")
    desc = A.describe()
    c.ok("fail-closed" in desc.lower(), "★ describe() 明确 fail-closed", desc)
    c.ok("拒绝" in desc, "★ describe() 说清会拒绝请求", desc)
    c.ok(str(TOKEN_PATH) in desc, "describe() 说清用的是哪个文件（排查时最省时间）", desc)

    # --- 空文件（含纯空白）---
    for label, content in (("空文件", ""), ("纯空白文件", "  \n\t\n")):
        TOKEN_PATH.write_text(content, encoding="utf-8")
        raw = TOKEN_PATH.read_bytes()
        mtime = TOKEN_PATH.stat().st_mtime_ns
        listing = sorted(p.name for p in _TMP.iterdir())
        c.ok(A.check({"X-Lab-Token": "anything"}) is False,
             f"★ {label} → check 带任意头也拒绝")
        c.ok(A.check({}) is False, f"★ {label} → check 无头也拒绝")
        A.read_token(); A.check({"X-Lab-Token": "anything"})
        c.eq(TOKEN_PATH.read_bytes(), raw, f"{label}：校验后字节不变")
        c.eq(TOKEN_PATH.stat().st_mtime_ns, mtime, f"{label}：校验后 mtime 不变")
        c.eq(sorted(p.name for p in _TMP.iterdir()), listing,
             f"{label}：校验后目录内容不变（没有改写/临时文件）")
        d = A.describe()
        c.ok("fail-closed" in d.lower() and "拒绝" in d,
             f"{label}：describe 明确 fail-closed", d)

    # --- 非法 UTF-8 ---
    bad_bytes = b"\xff\xfeINVALID_SECRET_BYTES\x80"
    TOKEN_PATH.write_bytes(bad_bytes)
    mtime = TOKEN_PATH.stat().st_mtime_ns
    listing = sorted(p.name for p in _TMP.iterdir())
    c.ok(A.check({"X-Lab-Token": "anything"}) is False, "★ 非法 UTF-8 → check 拒绝")
    c.ok(A.check({}) is False, "★ 非法 UTF-8 → check 无头也拒绝")
    A.read_token(); A.check({"X-Lab-Token": "anything"})
    c.eq(TOKEN_PATH.read_bytes(), bad_bytes, "非法 UTF-8：校验后字节不变（没被替换/重写）")
    c.eq(TOKEN_PATH.stat().st_mtime_ns, mtime, "非法 UTF-8：校验后 mtime 不变")
    c.eq(sorted(p.name for p in _TMP.iterdir()), listing,
         "非法 UTF-8：校验后目录内容不变")
    d = A.describe()
    c.ok("fail-closed" in d.lower() and "拒绝" in d,
         "非法 UTF-8：describe 明确 fail-closed", d)
    c.ok("INVALID_SECRET_BYTES" not in d, "★ describe 不泄露文件里的坏内容", d)

    # --- 不可读（路径是目录 → OSError；跨平台稳定，不依赖 chmod/root）---
    TOKEN_PATH.unlink()
    bad_dir = _TMP / "token_as_unreadable_dir"
    bad_dir.mkdir()
    orig_file = A.TOKEN_FILE
    try:
        A.TOKEN_FILE = bad_dir
        c.ok(A.check({"X-Lab-Token": "anything"}) is False,
             "★ token 不可读（读取失败）→ check 拒绝")
        c.ok(A.check({}) is False, "★ token 不可读 → check 无头也拒绝")
        A.read_token(); A.check({})
        c.eq(list(bad_dir.iterdir()), [], "不可读路径：校验没有创建/写入任何文件")
        d = A.describe()
        c.ok("fail-closed" in d.lower() and "拒绝" in d,
             "不可读：describe 明确 fail-closed", d)
    finally:
        A.TOKEN_FILE = orig_file
        shutil.rmtree(bad_dir, ignore_errors=True)
    c.ok(not TOKEN_PATH.exists(), "不可读用例结束后没有凭空创建 token 文件")


# ---------------------------------------------------------------------------
# ② ensure_token()：创建 / 权限 / 幂等 / 不打印 token
# ---------------------------------------------------------------------------
def test_ensure_token(c: Checker) -> None:
    print(BAR); print("② ensure_token()：生成、0600、幂等、状态文字不带 token"); print(BAR)
    rm_token()
    tok = A.ensure_token()
    c.ok(bool(tok) and len(tok) >= 32,
         "生成非空 token（token_urlsafe(32) ≈ 43 字符）", f"len={len(tok)}")
    c.ok(TOKEN_PATH.exists(), "token 文件已创建")
    raw = TOKEN_PATH.read_text(encoding="utf-8")
    c.eq(raw.strip(), tok, "文件内容就是返回的 token")
    c.eq(raw, tok + "\n", "文件末尾只有一个换行（没有多余空白，手抄也不容易错）")
    c.ok(tok.isascii(), "token 是纯 ASCII（HTTP 头里只能这样）", repr(tok[:8]))

    if os.name == "posix":
        mode = TOKEN_PATH.stat().st_mode & 0o777
        # ★ 0600 = 只有属主能读。盒子是和别人共用的机器，600 是这条的底线。
        c.eq(oct(mode), oct(0o600), "POSIX：token 文件权限 0600")
    else:
        print("  SKIP  POSIX：token 文件权限 0600（Windows 上 chmod 基本无效）")

    mtime = TOKEN_PATH.stat().st_mtime_ns
    tok2 = A.ensure_token()
    c.eq(tok2, tok, "★★ 再次调用返回同一个值（不重写 —— 重写会把正在用的口令换掉）")
    c.eq(TOKEN_PATH.read_text(encoding="utf-8"), raw, "文件字节没变")
    c.eq(TOKEN_PATH.stat().st_mtime_ns, mtime, "★ 合法已有 token 不重写/不轮换（mtime 不变）")
    c.ok(tok not in A.describe(), "★★ describe() 不含 token 本身", A.describe())
    c.ok("已启用" in A.describe(), "describe() 说“已启用”", A.describe())
    c.ok("fail-closed" in A.describe().lower(),
         "★ describe() 在启用态也明确 fail-closed", A.describe())
    c.eq(A.read_token(), tok, "read_token() 读到同一份")


# ---------------------------------------------------------------------------
# ③ 有 token 时的 check()
# ---------------------------------------------------------------------------
def test_check_with_token(c: Checker) -> None:
    print(BAR); print("③ 有 token 时 check()：无头/错头拒绝，对头放行，头名大小写不敏感"); print(BAR)
    import io
    from http.client import parse_headers

    tok = A.ensure_token()
    c.ok(A.check({}) is False, "没有 header → False")
    c.ok(A.check({"X-Lab-Token": ""}) is False, "空 header → False")
    c.ok(A.check({"X-Lab-Token": "wrong"}) is False, "错 header → False")
    c.ok(A.check({"X-Lab-Token": tok}) is True, "正确 header → True")
    c.ok(A.check({"x-lab-token": tok}) is True,
         "普通 dict 用小写头名也认（按 HTTP 规则大小写不敏感）")
    c.ok(A.check({"X-LAB-TOKEN": tok}) is True, "全大写头名也认")

    # 真实形状：BaseHTTPRequestHandler.headers 是 HTTPMessage（这里用官方解析器造一份）
    msg = parse_headers(io.BytesIO(("x-lab-token: " + tok + "\r\n\r\n").encode("latin-1")))
    c.ok(A.check(msg) is True, "★ HTTPMessage（真机形状）小写头名 → True")
    msg2 = parse_headers(io.BytesIO(("X-Lab-Token: " + tok + "\r\n\r\n").encode("latin-1")))
    c.ok(A.check(msg2) is True, "HTTPMessage 规范头名 → True")

    c.ok(A.check({"X-Lab-Token": "  " + tok + "  "}) is True,
         "头值前后空白容忍（HTTP 库有时会留空格）")
    # ★ 值本身大小写敏感：token_urlsafe 有大写，`==` 换成 lower() 之类的"宽容"就错了
    if tok.lower() != tok:
        c.ok(A.check({"X-Lab-Token": tok.lower()}) is False,
             "★ 值的**大小写**敏感（不许做 lower() 之类的宽容）")
    else:
        c.ok(A.check({"X-Lab-Token": tok.upper()}) is False, "★ 值的大小写敏感")
    # 非 ASCII / 畸形字节：要判不通过，不能把 TypeError 抛给 MCP 客户端
    c.ok(A.check({"X-Lab-Token": "口令"}) is False, "非 ASCII 头值 → False（不抛异常）")
    c.ok(A.check({"X-Lab-Token": "\udcff\udcfe"}) is False,
         "★ 代理对/坏字节（latin-1 上来的原形）→ False，不抛 TypeError")
    c.ok(A.check("not-a-header-object") is False, "headers 形状不认识 → False（不抛）")


# ---------------------------------------------------------------------------
# ④ mcp_sync：headers 从 token 派生；diff 能报漂移；apply 能改回来 / 回滚清掉
# ---------------------------------------------------------------------------
class FakePaw:
    """假 QwenPaw：只实现 mcp_sync 用到的那五个接口（形状照真服务端/现有用例）。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[tuple[str, str]] = []
        self.client = {"key": S.CLIENT_KEY, "name": S.CLIENT_NAME, "description": "",
                       "enabled": True, "transport": "streamable_http", "url": S.DEFAULT_URL,
                       "tools": M.tool_names(), "http_timeout": 20}
        self.policy = {"default_effect": "deny", "client_overrides": [],
                       "tool_defaults": M.policy_tool_defaults(), "tool_overrides": []}

        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"      # 简单：不处理 keep-alive

            def log_message(self, *a):
                pass

            def _send(self, obj, code=200):
                b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads((self.rfile.read(n) or b"{}").decode("utf-8"))

            def do_GET(self):
                with fake.lock:
                    fake.requests.append(("GET", self.path))
                if self.path == "/api/mcp":
                    self._send([fake.client])
                elif self.path == "/api/mcp/" + S.CLIENT_KEY:
                    self._send(fake.client)
                elif self.path == "/api/mcp/policy/" + S.CLIENT_KEY:
                    self._send(fake.policy)
                elif self.path == "/api/mcp/tools/" + S.CLIENT_KEY:
                    wl = fake.client.get("tools")
                    self._send([{"name": t["name"], "description": "", "input_schema": {},
                                 "enabled": (wl is None or t["name"] in wl)}
                                for t in M.TOOLS])
                else:
                    self._send({"detail": "not found"}, 404)

            def do_PUT(self):
                b = self._body()
                with fake.lock:
                    fake.requests.append(("PUT", self.path))
                if self.path == "/api/mcp/" + S.CLIENT_KEY:
                    with fake.lock:
                        # 形状照真服务端：**平铺**的更新请求，缺的字段保持原样；
                        # headers 显式给了 {} 就是"清空"（回滚要能生效）。
                        fake.client.update(b)
                    self._send(fake.client)
                elif self.path == "/api/mcp/policy/" + S.CLIENT_KEY:
                    with fake.lock:
                        fake.policy = b
                    self._send(b)
                else:
                    self._send({"detail": "not found"}, 404)

            def do_POST(self):
                b = self._body()
                with fake.lock:
                    fake.requests.append(("POST", self.path))
                if self.path == "/api/mcp":
                    with fake.lock:
                        fake.client = {"key": b["client_key"], **b["client"]}
                    self._send(fake.client, 201)
                else:
                    self._send({"detail": "not found"}, 404)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def test_mcp_sync_headers(c: Checker) -> None:
    print(BAR); print("④ mcp_sync：headers 随 token 派生；diff 报漂移；apply 同步/回滚"); print(BAR)
    fake = FakePaw()
    try:
        # --- 有合法 token：期望带 X-Lab-Token；双方已同步时无漂移 ---
        tok = A.ensure_token()
        fake.client["headers"] = {A.HEADER: tok}
        c.eq(S.expected_client().get("headers"), {A.HEADER: tok},
             "★ 有 token → expected headers 带 X-Lab-Token")
        c.eq(S.diff(fake.base), [], "合法 token + QwenPaw 已带同一 header → 没有漂移")
        fake.client["headers"] = {}
        bad = S.diff(fake.base)
        c.ok(any("headers" in b for b in bad),
             "★★ token 有了、QwenPaw 还没带 ⇒ diff 报 headers 漂移", str(bad)[:160])
        c.ok(all(tok not in b for b in bad),
             "★★ 漂移信息里**不含 token 本身**（只露头名）", str(bad)[:160])
        c.ok(all("***" in b for b in bad if "headers" in b),
             "打码用的是 ***（不是把值原样写出来）", str(bad)[:160])

        S.apply(fake.base, settle_tries=4, settle_wait=0.02)
        c.eq(fake.client.get("headers"), {A.HEADER: tok},
             "★★ --apply 把 X-Lab-Token 写进 QwenPaw 的注册", str(fake.client.get("headers"))[:40])
        c.eq(S.diff(fake.base), [], "★ 下发后核对：一致")

        # ★ 真机 QwenPaw 读回时会把 token 中间打码（长度不变，中间变 *）：
        #   逐字比较会永远报漂移、--apply 也永远收敛不了（2026-10-29 踩到）。
        fake.client["headers"] = {
            A.HEADER: tok[:4] + "*" * max(0, len(tok) - 8) + tok[-4:]
        }
        c.eq(S.diff(fake.base), [],
             "★★ 读回值中间打码（前后可见、长度一致）不算漂移")
        fake.client["headers"] = {A.HEADER: "***"}
        c.eq(S.diff(fake.base), [],
             "★ 全掩码只确认“有这个头”，按匹配处理（真实 token 由工具调用兜底）")
        # 必须真的改变字符：原随机字符恰好是 Z 时，固定替换为 Z 不构成漂移。
        changed = "Y" if tok[-5] == "Z" else "Z"
        fake.client["headers"] = {
            A.HEADER: tok[:4] + "*" * max(0, len(tok) - 9) + changed + tok[-4:]
        }
        c.ok(any("headers" in b for b in S.diff(fake.base)),
             "★ 打码但可见字符变了，仍然必须报漂移")

        # ★ 对面把头名规范化成小写时**不许**报永远消不掉的假漂移
        fake.client["headers"] = {A.HEADER.lower(): tok}
        c.eq(S.diff(fake.base), [],
             "★★ 头名大小写不同不算漂移（HTTP 头名本来不区分大小写）")
        fake.client["headers"] = {A.HEADER: tok + "x"}
        c.ok(any("headers" in b for b in S.diff(fake.base)),
             "★★ 但**值**变了必须报漂移（token 大小写/内容都是敏感的）")
        fake.client["headers"] = {A.HEADER: tok}
        # token 缺失/不可用时的 fail-closed 行为见 ④b（绝不 PUT / 清空旧头）。
    finally:
        fake.close()
        rm_token()


# ---------------------------------------------------------------------------
# ④b mcp_sync fail-closed：token 不可用时任何 HTTP 之前失败，不清空旧 header
# ---------------------------------------------------------------------------
def test_mcp_sync_fail_closed(c: Checker) -> None:
    print(BAR); print("④b mcp_sync：token 不可用 → HTTP 前失败，不 PUT、不清空 QwenPaw 已有 header"); print(BAR)
    import contextlib
    import io

    def _err(fn):
        try:
            fn()
        except Exception as exc:      # noqa: BLE001
            return exc
        return None

    fake = FakePaw()
    try:
        rm_token()
        tok = A.ensure_token()
        fake.client["headers"] = {A.HEADER: tok}
        c.eq(S.diff(fake.base), [], "合法 token + 已有 header → 一致（基线）")
        fake.requests.clear()

        # --- 临时移走 token 文件：所有入口都必须在发 HTTP 前失败，且不动 FakePaw ---
        moved = TOKEN_PATH.with_name(TOKEN_PATH.name + ".moved")
        if moved.exists():
            moved.unlink()
        TOKEN_PATH.rename(moved)
        try:
            exc = _err(S.expected_client)
            c.ok(exc is not None,
                 "★ token 缺失 → expected_client 失败（不再派生 headers={}）")
            c.eq(fake.requests, [], "expected_client 不访问 HTTP")

            exc_diff = _err(lambda: S.diff(fake.base))
            c.ok(exc_diff is not None, "★★ token 缺失 → diff 失败（不返回假漂移清单）")
            c.eq(fake.requests, [], "★★ diff 在任何 HTTP 请求前失败")
            c.ok(exc_diff is not None and tok not in str(exc_diff),
                 "diff 错误不含 token")

            exc_apply = _err(lambda: S.apply(fake.base, settle_tries=2, settle_wait=0.01))
            c.ok(exc_apply is not None, "★★ token 缺失 → apply 失败")
            c.eq(fake.requests, [], "★★ apply 在任何 HTTP 请求前失败（不 GET/PUT）")
            c.eq(fake.client.get("headers"), {A.HEADER: tok},
                 "★★ apply 没清空/修改 QwenPaw 已有的 header")
            c.ok(exc_apply is not None and tok not in str(exc_apply),
                 "apply 错误不含 token")

            for argv in (["--base", fake.base, "--check"],
                         ["--base", fake.base, "--apply"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    rc = S.main(argv)
                text = out.getvalue()
                c.ok(rc != 0, f"★ CLI {argv[-1]} token 缺失 → 非零 rc",
                     f"rc={rc} out={text[:200]}")
                c.eq(fake.requests, [], f"★ CLI {argv[-1]} 未发任何 HTTP 请求")
                c.ok(tok not in text, f"CLI {argv[-1]} 错误不含 token", text[:200])
                c.eq(fake.client.get("headers"), {A.HEADER: tok},
                     f"CLI {argv[-1]} 没动 FakePaw header")
        finally:
            if moved.exists():
                moved.replace(TOKEN_PATH)

        # --- 恢复 token：核对恢复一致，header 仍完整 ---
        c.eq(S.diff(fake.base), [], "★★ token 恢复后核对恢复一致（无残留漂移）")
        c.eq(fake.client.get("headers"), {A.HEADER: tok},
             "恢复 token 后 QwenPaw header 仍是原 token")

        # --- 非法 UTF-8：CLI 报错不含文件原始内容，且仍不发 HTTP / 不改 FakePaw ---
        fake.requests.clear()
        TOKEN_PATH.write_bytes(b"\xff\xfeSECRET_MARK_SHOULD_NOT_LEAK\x80")
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = S.main(["--base", fake.base, "--apply"])
            text = out.getvalue()
            c.ok(rc != 0, "★ 非法 UTF-8 token → CLI --apply 非零 rc",
                 f"rc={rc} out={text[:200]}")
            c.eq(fake.requests, [], "★ 非法 UTF-8 token → 仍不发任何 HTTP 请求")
            c.ok("SECRET_MARK_SHOULD_NOT_LEAK" not in text,
                 "★★ 错误信息不含 token/文件原始内容", text[:200])
            c.eq(fake.client.get("headers"), {A.HEADER: tok},
                 "非法 UTF-8 时也没动 FakePaw header")
        finally:
            rm_token()
    finally:
        fake.close()
        rm_token()


# ---------------------------------------------------------------------------
# ⑤ console.py 的接线（只做静态断言：不为一条 401 起整个控制台）
# ---------------------------------------------------------------------------
_SRC = ""          # console.py 原文（ast.get_source_segment 需要它）


def test_console_wiring(c: Checker) -> None:
    print(BAR); print("⑤ console.py：/mcp 路由先鉴权（在 mcp_actions.handle 之前）→ 401"); print(BAR)
    global _SRC
    src = (APP_DIR / "console.py").read_text(encoding="utf-8")
    _SRC = src
    tree = ast.parse(src)

    imports = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    c.ok("mcp_auth" in imports, "console.py 顶层 import mcp_auth")

    mcp_fn = next((n for n in ast.walk(tree)
                   if isinstance(n, ast.FunctionDef) and n.name == "_mcp"), None)
    c.ok(mcp_fn is not None, "找到 Handler._mcp（/mcp 的处理体）")
    if mcp_fn is None:
        return

    def calls_in(node, owner: str, attr: str) -> list:
        """`node` 里的 `<owner>.<attr>(…)` 调用（按行号）——**只看代码，不被注释干扰**。"""
        out = []
        for x in ast.walk(node):
            if (isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute)
                    and x.func.attr == attr and isinstance(x.func.value, ast.Name)
                    and x.func.value.id == owner):
                out.append(x)
        return sorted(out, key=lambda x: (x.lineno, x.col_offset))

    chk = calls_in(mcp_fn, "mcp_auth", "check")
    c.ok(len(chk) == 1, "★ _mcp 里调用一次 mcp_auth.check(self.headers)", f"{len(chk)} 次")
    handle = calls_in(mcp_fn, "mcp_actions", "handle")
    c.ok(len(handle) == 1, "_mcp 里调用一次 mcp_actions.handle", f"{len(handle)} 次")
    if chk and handle:
        c.ok((chk[0].lineno) < (handle[0].lineno),
             "★★ 鉴权在 mcp_actions.handle **之前**（先放进去再查等于没查）",
             f"check@{chk[0].lineno} handle@{handle[0].lineno}")
    loads = calls_in(mcp_fn, "json", "loads")
    if chk and loads:
        # ★ 鉴权必须在**解析请求体之前**：否则"发一段垃圾就能试出对方在不在"
        c.ok(chk[0].lineno < loads[0].lineno,
             "★ 鉴权在 json.loads（解析请求体）之前",
             f"check@{chk[0].lineno} loads@{loads[0].lineno}")

    # 闸门是 if 语句，且分支里：①先读 body ②回 401 + {"error":"unauthorized"}
    guard = None
    for node in ast.walk(mcp_fn):
        if isinstance(node, ast.If):
            seg = ast.get_source_segment(_SRC, node.test) or ""
            if "mcp_auth.check" in seg:
                guard = node
                break
    c.ok(guard is not None, "★ 闸门是 if not mcp_auth.check(...)")
    if guard is None:
        return
    body_src = "\n".join(ast.get_source_segment(_SRC, st) or "" for st in guard.body)
    i_read = body_src.find("self.rfile.read")
    i_401 = body_src.find("401")
    c.ok(i_401 != -1 and '{"error": "unauthorized"}' in body_src,
         "不通过时回 401 + {\"error\": \"unauthorized\"}", body_src[:200])
    # ★ 先读掉 body 再回 401：不读就把连接关掉，客户端只会看到"连接被重置"
    c.ok(i_read != -1 and i_read < i_401,
         "★★ 先读掉请求体再回 401（避免客户端只看到连接被重置）", body_src[:200])
    c.ok(guard.lineno > mcp_fn.body[0].lineno,
         "闸门在方法体里（不是在类/模块级）")

    # /mcp 确实路由到 _mcp（别改了一个没人调的方法）
    post = next((n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == "do_POST"), None)
    post_src = ast.get_source_segment(_SRC, post) if post else ""
    c.ok(bool(post_src) and 'u0.path == "/mcp"' in post_src and "self._mcp()" in post_src,
         "★ do_POST 的 /mcp 分支就是调 _mcp()")
    c.ok(post_src.find('u0.path == "/mcp"') < post_src.find("self._mcp()"),
         "/mcp 分支里先判路径再调用")


# ---------------------------------------------------------------------------
# ⑥ service.sh 的接线（静态：绝不执行它 —— 它会真去起采集/控制台）
# ---------------------------------------------------------------------------
def test_service_sh(c: Checker) -> None:
    print(BAR); print("⑥ service.sh：启动控制台前 ensure token；缺失/失败 → 非零且不启动控制台"); print(BAR)
    import shlex
    raw = (SCRIPTS_DIR / "service.sh").read_bytes()
    text = raw.decode("utf-8", "replace")

    c.ok(b"\r" not in raw, "★ service.sh 是 LF 行尾（CRLF 的 .sh 会安静地崩）")
    c.ok("ensure_mcp_token()" in text, "定义了 ensure_mcp_token")
    c.ok("mcp_auth.ensure_token()" in text, "调用 mcp_auth.ensure_token()（不是 read_token）")

    # ★ 调用点必须在 `if start_console` 之前（console 一跑起来 /mcp 就可能被调）
    call_m = re.search(r"\n    (?:if ! )?ensure_mcp_token\b", text)
    call = call_m.start() if call_m else -1
    cue = text.find("if start_console")
    c.ok(call != -1, "在 start() 里（4 空格缩进）调用 ensure_mcp_token", f"call={call}")
    c.ok(call != -1 and cue != -1 and call < cue,
         "★★ 顺序：ensure_mcp_token 在 start_console **之前**", f"call={call} start_console={cue}")

    # ★ 新契约：start() 必须检查 ensure 失败并返回非零，且在 start_console 之前；
    #   同时保留 `if start_console; then` 与后台收敛顺序（selftest_agent_config 契约）。
    sm = re.search(r"\nstart\(\) \{\n(.*?)\n\}", text, re.S)
    c.ok(sm is not None, "能取出 start() 函数体")
    sbody = sm.group(1) if sm else ""
    gm = re.search(r"if\s+!\s*ensure_mcp_token\b.*?\n    fi", sbody, re.S)
    c.ok(gm is not None, "★★ start() 判断 `if ! ensure_mcp_token`（失败不再继续）")
    c.ok(gm is not None and "return 1" in gm.group(0),
         "★★ ensure 失败 → 返回非零（不启动控制台）", gm.group(0)[:200] if gm else sbody[:200])
    c.ok(gm is not None and sbody.find("if start_console") != -1
         and gm.end() < sbody.find("if start_console"),
         "★★ ensure 失败分支在 start_console 之前", "")
    c.ok(re.search(r"if start_console; then\n.*?start_agent_config_sync.*?\n    fi",
                   sbody, re.S) is not None,
         "★ 保留 `if start_console; then … start_agent_config_sync … fi` 顺序")

    # ★ 函数体语义：失败返回非零（不是只警告 return 0）
    m = re.search(r"ensure_mcp_token\(\) \{(.*?)\n\}", text, re.S)
    c.ok(m is not None, "能取出 ensure_mcp_token 的函数体")
    if m:
        fb = m.group(1)
        c.ok("return 1" in fb, "★ 失败分支 return 1（非零）", fb[-200:])
        c.ok("return 0" in fb, "★ 成功分支仍 return 0", fb[-200:])
        c.ok("cd \"$APP\"" in fb, "在 $APP 下跑（python -c 的 sys.path[0] 是当前目录）")
        c.ok("describe()" in fb, "顺带打印状态（只说启用/不可用，不打印 token）")

    # ★ 真取出 ensure_mcp_token，在临时 APP 下执行（不执行 service.sh start）：
    #   缺 mcp_auth.py / ensure 抛异常都必须 rc != 0；成功路径 rc = 0 且真调用 ensure_token。
    bash_exe = shutil.which("bash") or "bash"
    py_exe = Path(sys.executable).as_posix()
    if os.name == "nt" and len(py_exe) >= 2 and py_exe[1] == ":":
        py_exe = "/" + py_exe[0].lower() + py_exe[2:]      # Git Bash 认 /c/...

    def _run_ensure(app: Path, env: dict | None = None) -> tuple[int, str]:
        if m is None:
            return -1, ""
        # 临时目录放在仓库 TMP 下，用相对路径 `app` + 相对脚本名；
        # 必须显式指定 Git Bash（Windows Python 直接搜 "bash" 可能落到 WSL bash）。
        script = (
            "set -u\n"
            "APP=app\n"
            f"PY={shlex.quote(py_exe)}\n"
            + m.group(0) + "\n"
            + "ensure_mcp_token\nrc=$?\nprintf 'RC=%s\\n' \"$rc\"\n"
        )
        e = dict(os.environ)
        e.update(env or {})
        sp = app.parent / "_run_ensure.sh"
        sp.write_text(script, encoding="utf-8", newline="\n")
        p = subprocess.run([bash_exe, "_run_ensure.sh"], cwd=str(app.parent),
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=e, timeout=60)
        out = (p.stdout or "") + (p.stderr or "")
        rmm = re.search(r"(?m)^RC=(\d+)\s*$", out)
        return (int(rmm.group(1)) if rmm else p.returncode), out

    with tempfile.TemporaryDirectory(prefix="mcp_ensure_sh_", dir=TMP,
                                     ignore_cleanup_errors=True) as td:
        app = Path(td) / "app"
        app.mkdir()
        rc, out = _run_ensure(app)
        c.ok(rc != 0, "★★ mcp_auth.py 缺失 → ensure_mcp_token 返回非零", f"rc={rc} out={out[-300:]}")

        (app / "mcp_auth.py").write_text(
            "def ensure_token():\n    raise RuntimeError('boom')\n"
            "def describe():\n    return 'should-not-print'\n", encoding="utf-8")
        rc, out = _run_ensure(app)
        c.ok(rc != 0, "★★ ensure_token 失败 → ensure_mcp_token 返回非零", f"rc={rc} out={out[-300:]}")
        c.ok("should-not-print" not in out, "失败时不会继续打印 describe", out[-300:])

        marker = Path(td) / "order.txt"
        (app / "mcp_auth.py").write_text(
            "import os\n"
            "def ensure_token():\n"
            "    open(os.environ['ORDER_FILE'], 'a', encoding='utf-8').write('ensure\\n')\n"
            "    return 'fake-token'\n"
            "def describe():\n"
            "    return 'MCP 共享 token：已启用（fail-closed）'\n", encoding="utf-8")
        rc, out = _run_ensure(app, env={"ORDER_FILE": str(marker)})
        c.ok(rc == 0, "★ ensure 成功 → ensure_mcp_token 返回 0", f"rc={rc} out={out[-300:]}")
        c.ok(marker.exists() and "ensure" in marker.read_text(encoding="utf-8"),
             "★ 成功路径真的调用了 mcp_auth.ensure_token()")
        c.ok("fake-token" not in out, "★ 成功路径输出不泄露 token")

    # bash -n（语法检查；没 bash 就 SKIP —— Windows 上 Git Bash 一般有）
    bash = shutil.which("bash")
    if not bash:
        print("  SKIP  bash -n（这台机器没有 bash）")
        return
    p = subprocess.run([bash, "-n", str(SCRIPTS_DIR / "service.sh")],
                       capture_output=True, text=True)
    c.ok(p.returncode == 0, "bash -n service.sh 通过", (p.stderr or "")[:200])


# ---------------------------------------------------------------------------
# ⑦ 真实本地 HTTP：/mcp 在 token 不可用时 401；合法临时 token 才放行 tools/list
# ---------------------------------------------------------------------------
def test_real_http_auth(c: Checker) -> None:
    print(BAR); print("⑦ 真实本地 HTTP：/mcp token 不可用 → 401；合法临时 token → 只读 tools/list 200"); print(BAR)
    import socket
    import time
    import urllib.error
    import urllib.request

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    root = Path(tempfile.mkdtemp(prefix="mcp_http_", dir=TMP))
    data = root / "data"
    share = root / "share"
    data.mkdir()
    share.mkdir()
    proc = None

    def post(headers: dict | None = None) -> tuple[int, str]:
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        rq = urllib.request.Request(
            base + "/mcp", data=json.dumps(msg).encode("utf-8"),
            headers=h, method="POST")
        try:
            with urllib.request.urlopen(rq, timeout=20) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    try:
        rm_token()
        env = dict(os.environ, MCP_TOKEN_FILE=str(TOKEN_PATH),
                   WRITE_TOKEN_FILE=str(WRITE_TOKEN_PATH),
                   PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen(
            [sys.executable, str(APP_DIR / "console.py"),
             "--data-dir", str(data.resolve()), "--share-dir", str(share.resolve()),
             "--host", "127.0.0.1", "--port", str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        up = False
        for _ in range(60):
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(base + "/health", timeout=1) as r:
                    if r.status == 200:
                        up = True
                        break
            except Exception:
                pass
            time.sleep(0.2)
        if not up:
            c.ok(False, "控制台子进程起不来")
            return

        # --- token 缺失：无头 / 任意头都 401，且不创建 token 文件 ---
        code, _ = post()
        c.eq(code, 401, "★★ token 缺失 → POST /mcp 无头 401")
        code, _ = post({A.HEADER: "arbitrary"})
        c.eq(code, 401, "★★ token 缺失 → POST /mcp 任意头 401")
        code, _ = post({"X-Other": "anything"})
        c.eq(code, 401, "★★ token 缺失 → POST /mcp 无关头也 401")
        c.ok(not TOKEN_PATH.exists(), "★ HTTP 校验没有创建 token 文件")

        # --- 空文件 / 非法 UTF-8：同样 401，文件不被改写 ---
        TOKEN_PATH.write_text("", encoding="utf-8")
        code, _ = post()
        c.eq(code, 401, "★ 空 token 文件 → POST /mcp 401")
        code, _ = post({A.HEADER: "arbitrary"})
        c.eq(code, 401, "★ 空 token 文件 + 任意头 → 401")
        c.eq(TOKEN_PATH.read_bytes(), b"", "空 token 文件校验后字节不变")

        bad = b"\xff\xfeINVALID_HTTP_TOKEN\x80"
        TOKEN_PATH.write_bytes(bad)
        code, _ = post()
        c.eq(code, 401, "★ 非法 UTF-8 token → POST /mcp 401")
        code, _ = post({A.HEADER: "arbitrary"})
        c.eq(code, 401, "★ 非法 UTF-8 token + 任意头 → 401")
        c.eq(TOKEN_PATH.read_bytes(), bad, "非法 UTF-8 token 校验后字节不变")

        # --- 合法临时 token：无头/错头 401，正确头 tools/list 200 且工具表一致 ---
        rm_token()
        tok = A.ensure_token()
        code, _ = post()
        c.eq(code, 401, "★★ 合法 token → POST /mcp 无头仍 401")
        code, _ = post({A.HEADER: "wrong"})
        c.eq(code, 401, "★ 合法 token → 错误 X-Lab-Token 401")
        code, body = post({A.HEADER: tok})
        c.eq(code, 200, "★★ 合法临时 token + 正确 X-Lab-Token → tools/list 200")
        try:
            names = [t.get("name") for t in
                     ((json.loads(body).get("result") or {}).get("tools") or [])]
        except (ValueError, TypeError):
            names = []
        c.eq(names, M.tool_names(),
             "★★ tools/list 工具名与顺序 == mcp_actions.tool_names()")
        c.eq(len(names), len(M.tool_names()),
             "★★ tools/list 工具数 == mcp_actions.tool_names() 数量")
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
        rm_token()
        shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    c = Checker()
    print(BAR)
    print("MCP 共享 token（mcp_auth + console /mcp + mcp_sync + service.sh）")
    print(f"临时 token 文件：{TOKEN_PATH}")
    print(BAR)
    c.eq(str(A.TOKEN_FILE), str(TOKEN_PATH),
         "★ MCP_TOKEN_FILE 生效（用例只用临时路径，不碰真 token）")
    try:
        test_py311_syntax(c)
        test_no_token(c)
        test_ensure_token(c)
        test_check_with_token(c)
        test_mcp_sync_headers(c)
        test_mcp_sync_fail_closed(c)
        test_console_wiring(c)
        test_service_sh(c)
        test_real_http_auth(c)
    finally:
        rm_token()
        shutil.rmtree(_TMP, ignore_errors=True)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
