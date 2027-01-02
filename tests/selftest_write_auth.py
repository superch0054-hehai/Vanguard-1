#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批次 7：写操作认证 / 路径输入校验 / 高风险 fail-closed 自测。

覆盖 R1–R4 / R6：
  - write_auth 模块 fail-closed、ensure_token、describe、header/HMAC cookie、同源证明
  - console /write 解锁/锁定/status；所有写路由 401 矩阵且无副作用；/mcp 不变
  - service.sh ensure_write_token 顺序与失败不启动控制台
  - 报告通道格式/find_report/report_start/archive/report/start 路由校验
  - startstop stepFile/backupDir 拒绝 `..` 路径段
  - /export what 白名单、/report/status since 非法归 0
  - /ai/ask、/ai/sessions 长度校验 400 固定 JSON 且无写入/不调 agent
  - 真实 HTTP：cookie 解锁后写接口可用；无同源/跨站 cookie 拒绝

★ 只用临时目录/临时 token；**绝不创建/修改真实 config token**。
★ 旧实现红测：write_auth 模块不存在只记业务 FAIL（不 ImportError 崩溃），
  其余路由/路径断言直接跑旧 console 得到真实业务失败。

用法：python tests/selftest_write_auth.py
"""
from __future__ import annotations

import ast
import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

BAR = "=" * 72

# ★ 临时 token 文件必须在 import console / write_auth 之前定型。
_TMP = Path(tempfile.mkdtemp(prefix="write_auth_selftest_"))
TOKEN_PATH = _TMP / ".console_write_token"
MCP_TOKEN_PATH = _TMP / ".mcp_token"
MCP_TOKEN = "mcp-test-token-0123456789abcdef"
MCP_TOKEN_PATH.write_text(MCP_TOKEN + "\n", encoding="utf-8")
os.environ["WRITE_TOKEN_FILE"] = str(TOKEN_PATH)
os.environ["MCP_TOKEN_FILE"] = str(MCP_TOKEN_PATH)

# ★ 新模块存在性检测写成业务断言：旧实现下不能让整套测试 ImportError 崩掉。
_WA_IMPORT_ERROR = ""
try:
    import write_auth as WA                     # noqa: E402
except Exception as exc:                        # noqa: BLE001
    WA = None
    _WA_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"

import console                                # noqa: E402
import chat_routes                            # noqa: E402
import reports_service                        # noqa: E402
import startstop_queue                        # noqa: E402
import mcp_actions                            # noqa: E402
from ui import layout as ui_layout            # noqa: E402
import ui.shell as ui_shell                   # noqa: E402

WRITE_HEADER = "X-Lab-Write-Token"
UNLOCK_FAIL_MSG = "写操作口令不正确，或写认证不可用。"
UNAUTH_JSON = {"ok": False, "msg": "写操作未解锁：请先打开 /write 输入写操作口令。"}
SESSION_SALT = "console-write-session-v1"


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
    try:
        if TOKEN_PATH.is_dir():
            shutil.rmtree(TOKEN_PATH, ignore_errors=True)
        else:
            TOKEN_PATH.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        shutil.rmtree(TOKEN_PATH, ignore_errors=True)


def set_token(text: str | bytes = "write-test-token-0123456789abcdef") -> str:
    rm_token()
    if isinstance(text, bytes):
        TOKEN_PATH.write_bytes(text)
        return ""
    TOKEN_PATH.write_text(text, encoding="utf-8")
    return text.strip()


def expected_cookie(token: str) -> str:
    return hmac.new(token.encode("utf-8"), SESSION_SALT.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# ① write_auth 模块：缺失/空/不可读/非法 UTF-8 fail-closed
# ---------------------------------------------------------------------------
def test_module_fail_closed(c: Checker) -> None:
    print(BAR); print("① write_auth：token 不可用 fail-closed（缺失/空/不可读/非法 UTF-8）"); print(BAR)
    if WA is None:
        c.ok(False, "★ app/write_auth.py 存在且可导入", _WA_IMPORT_ERROR)
        return
    c.ok(True, "★ app/write_auth.py 存在且可导入")

    rm_token()
    before = sorted(p.name for p in _TMP.iterdir())
    c.eq(WA.read_token(), "", "缺失 → read_token() 为空串")
    c.ok(WA.check({}) is False, "★ 缺失 → check({}) = False（fail-closed）")
    c.ok(WA.check({WRITE_HEADER: "任意值"}) is False, "缺失 → 任意 header 也拒绝")
    c.ok(WA.check(None) is False, "缺失 → headers=None 也拒绝（不抛异常）")
    try:
        WA.require_token()
        raised = False
    except WA.TokenUnavailable:
        raised = True
    c.ok(raised, "★ 缺失 → require_token() 抛 TokenUnavailable")
    WA.read_token(); WA.check({})
    c.eq(sorted(p.name for p in _TMP.iterdir()), before,
         "★ 读/校验不会创建文件或留临时文件")

    for label, raw in (("空文件", b""), ("纯空白", b"  \n\t "),
                       ("非法 UTF-8", b"\xff\xfeBAD_TOKEN\x80")):
        TOKEN_PATH.write_bytes(raw)
        c.eq(WA.read_token(), "", f"{label} → read_token() 空串")
        c.ok(WA.check({WRITE_HEADER: "any"}) is False, f"★ {label} → check 拒绝")
        try:
            WA.require_token()
            raised = False
        except WA.TokenUnavailable:
            raised = True
        c.ok(raised, f"{label} → require_token() 抛 TokenUnavailable")
        c.eq(TOKEN_PATH.read_bytes(), raw, f"{label} → 校验不改写文件")

    # 不可读：用目录占住 token 路径（跨平台稳定触发 OSError）
    rm_token()
    TOKEN_PATH.mkdir()
    try:
        c.eq(WA.read_token(), "", "不可读（目录占位）→ read_token() 空串")
        c.ok(WA.check({WRITE_HEADER: "any"}) is False, "★ 不可读 → check 拒绝")
        try:
            WA.require_token()
            raised = False
        except WA.TokenUnavailable:
            raised = True
        c.ok(raised, "不可读 → require_token() 抛 TokenUnavailable")
    finally:
        rm_token()


# ---------------------------------------------------------------------------
# ② ensure_token / describe / CLI
# ---------------------------------------------------------------------------
def test_ensure_and_describe(c: Checker) -> None:
    print(BAR); print("② write_auth.ensure_token / describe / CLI"); print(BAR)
    if WA is None:
        c.ok(False, "★ app/write_auth.py 存在且可导入（ensure_token 用例前置）",
             _WA_IMPORT_ERROR)
        return
    c.eq(str(Path(WA.TOKEN_FILE)), str(TOKEN_PATH),
         "★ WRITE_TOKEN_FILE 环境变量在导入时生效（只碰临时路径）")

    rm_token()
    tok = WA.ensure_token()
    c.ok(isinstance(tok, str) and len(tok) >= 16, "ensure_token 生成非空 token")
    c.ok(TOKEN_PATH.is_file(), "ensure_token 创建 token 文件")
    c.eq(WA.read_token(), tok, "创建后 read_token 读回同一 token")
    c.ok(not list(_TMP.glob(".console_write_token.tmp*")), "不残留临时文件")
    if os.name != "nt":
        c.eq(WA.TOKEN_FILE.stat().st_mode & 0o777, 0o600, "token 文件权限 0600")
    else:
        c.ok(TOKEN_PATH.is_file(), "token 文件存在（Windows 忽略 0600 位）")

    before = TOKEN_PATH.read_bytes()
    again = WA.ensure_token()
    c.eq(again, tok, "已有合法 token → ensure_token 返回同一值")
    c.eq(TOKEN_PATH.read_bytes(), before, "★ 已有合法 token 不被重写")

    TOKEN_PATH.write_bytes(b"")
    tok2 = WA.ensure_token()
    c.ok(bool(tok2) and WA.read_token() == tok2, "★ 空文件 → 原子替换为合法 token")
    TOKEN_PATH.write_bytes(b"\xff\xfeBAD\x80")
    tok3 = WA.ensure_token()
    c.ok(bool(tok3) and WA.read_token() == tok3, "★ 非法 UTF-8 → 原子替换为合法 token")

    desc = WA.describe()
    c.ok("已启用" in desc and tok3 not in desc,
         "★ describe 报已启用且不含 token", desc[:160])
    rm_token()
    desc2 = WA.describe()
    c.ok("不可用" in desc2 and "fail-closed" in desc2,
         "★ 缺失时 describe 报不可用/fail-closed", desc2[:160])
    tok4 = WA.ensure_token()
    desc3 = WA.describe()
    c.ok(tok4 not in desc3 and "已启用" in desc3,
         "★ 有 token 时 describe 也不泄露 token")

    # CLI --status / --ensure（子进程，临时 WRITE_TOKEN_FILE）
    env = dict(os.environ, WRITE_TOKEN_FILE=str(TOKEN_PATH),
               PYTHONIOENCODING="utf-8")
    rm_token()
    p = subprocess.run([sys.executable, str(APP_DIR / "write_auth.py"), "--status"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=60)
    out = (p.stdout or "") + (p.stderr or "")
    c.eq(p.returncode, 0, "--status 返回 0")
    c.ok("不可用" in out and "fail-closed" in out, "--status 报不可用", out[-200:])
    c.ok(not TOKEN_PATH.exists(), "★ --status 不创建 token 文件")

    p2 = subprocess.run([sys.executable, str(APP_DIR / "write_auth.py"), "--ensure"],
                        capture_output=True, text=True, encoding="utf-8",
                        errors="replace", env=env, timeout=60)
    out2 = (p2.stdout or "") + (p2.stderr or "")
    cli_tok = WA.read_token()
    c.eq(p2.returncode, 0, "--ensure 返回 0")
    c.ok(bool(cli_tok) and TOKEN_PATH.is_file(), "--ensure 创建 token 文件")
    c.ok(cli_tok not in out2 and "已启用" in out2,
         "★ --ensure 输出只报状态、不打印 token", out2[-200:])


# ---------------------------------------------------------------------------
# ③ check：header / HMAC cookie / 同源证明
# ---------------------------------------------------------------------------
def test_check_header_cookie(c: Checker) -> None:
    print(BAR); print("③ write_auth.check：常量时间 header / HMAC cookie / 同源证明"); print(BAR)
    if WA is None:
        c.ok(False, "★ app/write_auth.py 存在且可导入（check 用例前置）",
             _WA_IMPORT_ERROR)
        return
    tok = set_token("check-token-0123456789abcdef")
    c.ok(WA.check({WRITE_HEADER: tok}) is True, "正确 header → True")
    c.ok(WA.check({WRITE_HEADER: "wrong"}) is False, "错误 header → False")
    c.ok(WA.check({WRITE_HEADER: ""}) is False, "空 header → False")
    c.ok(WA.check({WRITE_HEADER.lower(): tok}) is True,
         "header 名大小写不敏感")
    c.ok(WA.check({WRITE_HEADER: tok.upper()}) is False,
         "★ header 值大小写敏感")
    c.ok(WA.check({WRITE_HEADER: "  " + tok + "  "}) is True,
         "header 值首尾空白被 strip")
    c.ok(WA.check({WRITE_HEADER: "非ASCII"}) is False,
         "非 ASCII header 值 → False（不抛异常）")
    c.ok(WA.check({WRITE_HEADER: "\udcff\udcfe"}) is False,
         "surrogate 头值 → False（不抛异常）")

    cookie = expected_cookie(tok)
    host = "127.0.0.1:8090"
    base = {"Host": host}
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}"}) is False,
         "★★ 只有 cookie、无同源证明 → False")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Origin": "http://127.0.0.1:8090"}) is True,
         "★ cookie + Origin 同源 → True")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Referer": "http://127.0.0.1:8090/write"}) is True,
         "★ cookie + Referer 同源 → True")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Sec-Fetch-Site": "same-origin"}) is True,
         "★ cookie + Sec-Fetch-Site: same-origin → True")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Origin": "http://evil.example"}) is False,
         "★★ cookie + 跨站 Origin → False")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Referer": "http://evil.example/x"}) is False,
         "★ cookie + 跨站 Referer → False")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Origin": "http://127.0.0.1:8090",
                   "Sec-Fetch-Site": "cross-site"}) is True,
         "cookie + 同源 Origin 仍通过（Origin 匹配是充分证明）")
    c.ok(WA.check({**base, "Cookie": f"lab_write={cookie}",
                   "Origin": "http://evil.example",
                   "Sec-Fetch-Site": "same-origin"}) is False,
         "★★ 跨站 Origin 与 same-origin 同时出现 → 拒绝")
    c.ok(WA.check({**base, "Cookie": f"other=1; lab_write={cookie}; x=2",
                   "Sec-Fetch-Site": "same-origin"}) is True,
         "cookie 头里有多个 cookie 也能解析 lab_write")
    c.ok(WA.check({**base, "Cookie": f"lab_write={'0' * 64}",
                   "Sec-Fetch-Site": "same-origin"}) is False,
         "错误 cookie 值 → False")
    c.ok(WA.check({**base, "Cookie": f"lab_write={tok}",
                   "Sec-Fetch-Site": "same-origin"}) is False,
         "★★ cookie 里放原始 token → False（只认 HMAC 派生值）")
    c.ok(WA.check({"Cookie": f"lab_write={cookie}",
                   "Origin": "http://127.0.0.1:8090"}) is False,
         "缺 Host 头时 cookie 同源证明无法成立 → False")
    tm = re.search(r"\bCOOKIE_NAME\s*=\s*['\"]lab_write['\"]",
                   (APP_DIR / "write_auth.py").read_text(encoding="utf-8"))
    c.ok(tm is not None, "write_auth 使用 cookie 名 lab_write")


# ---------------------------------------------------------------------------
# ④ service.sh：ensure_write_token 位于 ensure_mcp_token 之后、start_console 之前
# ---------------------------------------------------------------------------
def test_service_sh(c: Checker) -> None:
    print(BAR); print("④ service.sh：写 token 缺失/失败非零且不启动控制台"); print(BAR)
    import shlex
    raw = (SCRIPTS_DIR / "service.sh").read_bytes()
    text = raw.decode("utf-8", "replace")
    c.ok(b"\r" not in raw, "service.sh 是 LF 行尾")
    c.ok("ensure_write_token()" in text, "定义了 ensure_write_token")
    c.ok("write_auth.ensure_token()" in text,
         "调用 write_auth.ensure_token()（不是 read_token）")

    mcp_call = re.search(r"\n    (?:if ! )?ensure_mcp_token\b", text)
    wr_call = re.search(r"\n    (?:if ! )?ensure_write_token\b", text)
    start_console_at = text.find("if start_console")
    c.ok(mcp_call is not None and wr_call is not None,
         "start() 里调用了 ensure_mcp_token 与 ensure_write_token")
    c.ok(mcp_call is not None and wr_call is not None
         and mcp_call.start() < wr_call.start(),
         "★★ 顺序：ensure_write_token 在 ensure_mcp_token 之后",
         f"mcp={mcp_call.start() if mcp_call else -1} wr={wr_call.start() if wr_call else -1}")
    c.ok(wr_call is not None and start_console_at != -1
         and wr_call.start() < start_console_at,
         "★★ 顺序：ensure_write_token 在 start_console 之前")

    sm = re.search(r"\nstart\(\) \{\n(.*?)\n\}", text, re.S)
    c.ok(sm is not None, "能取出 start() 函数体")
    sbody = sm.group(1) if sm else ""
    gm = re.search(r"if\s+!\s*ensure_write_token\b.*?\n    fi", sbody, re.S)
    c.ok(gm is not None, "★★ start() 判断 `if ! ensure_write_token`")
    c.ok(gm is not None and "return 1" in gm.group(0),
         "★★ ensure_write_token 失败 → 返回非零（不启动控制台）",
         gm.group(0)[:200] if gm else sbody[:200])
    c.ok(gm is not None and sbody.find("if start_console") != -1
         and gm.end() < sbody.find("if start_console"),
         "★★ 写 token 失败分支在 start_console 之前")

    m = re.search(r"ensure_write_token\(\) \{(.*?)\n\}", text, re.S)
    c.ok(m is not None, "能取出 ensure_write_token 函数体")
    if m is None:
        return
    fb = m.group(1)
    c.ok("return 1" in fb, "失败分支 return 1（非零）", fb[-200:])
    c.ok("return 0" in fb, "成功分支仍 return 0", fb[-200:])
    c.ok('cd "$APP"' in fb, "在 $APP 下跑（python -c 的 sys.path[0] 是当前目录）")
    c.ok("describe()" in fb, "顺带打印状态（只说启用/不可用，不打印 token）")

    bash_exe = shutil.which("bash") or "bash"
    py_exe = Path(sys.executable).as_posix()
    if os.name == "nt" and len(py_exe) >= 2 and py_exe[1] == ":":
        py_exe = "/" + py_exe[0].lower() + py_exe[2:]

    def _run_ensure(app: Path, env: dict | None = None) -> tuple[int, str]:
        script = (
            "set -u\n"
            "APP=app\n"
            f"PY={shlex.quote(py_exe)}\n"
            + m.group(0) + "\n"
            + "ensure_write_token\nrc=$?\nprintf 'RC=%s\\n' \"$rc\"\n"
        )
        e = dict(os.environ)
        e.update(env or {})
        sp = app.parent / "_run_write_ensure.sh"
        sp.write_text(script, encoding="utf-8", newline="\n")
        p = subprocess.run([bash_exe, "_run_write_ensure.sh"], cwd=str(app.parent),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=e, timeout=60)
        out = (p.stdout or "") + (p.stderr or "")
        rmm = re.search(r"(?m)^RC=(\d+)\s*$", out)
        return (int(rmm.group(1)) if rmm else p.returncode), out

    with tempfile.TemporaryDirectory(prefix="write_ensure_sh_", dir=TMP,
                                     ignore_cleanup_errors=True) as td:
        app = Path(td) / "app"
        app.mkdir()
        rc, out = _run_ensure(app)
        c.ok(rc != 0, "★★ write_auth.py 缺失 → ensure_write_token 返回非零",
             f"rc={rc} out={out[-300:]}")

        (app / "write_auth.py").write_text(
            "def ensure_token():\n    raise RuntimeError('boom')\n"
            "def describe():\n    return 'should-not-print'\n", encoding="utf-8")
        rc, out = _run_ensure(app)
        c.ok(rc != 0, "★★ ensure_token 失败 → ensure_write_token 返回非零",
             f"rc={rc} out={out[-300:]}")
        c.ok("should-not-print" not in out, "失败时不会继续打印 describe", out[-300:])

        marker = Path(td) / "order.txt"
        (app / "write_auth.py").write_text(
            "import os\n"
            "def ensure_token():\n"
            "    open(os.environ['ORDER_FILE'], 'a', encoding='utf-8').write('ensure\\n')\n"
            "    return 'fake-write-token'\n"
            "def describe():\n"
            "    return '写操作 token：已启用（fail-closed）'\n", encoding="utf-8")
        rc, out = _run_ensure(app, env={"ORDER_FILE": str(marker)})
        c.ok(rc == 0, "★ ensure 成功 → ensure_write_token 返回 0",
             f"rc={rc} out={out[-300:]}")
        c.ok(marker.exists() and "ensure" in marker.read_text(encoding="utf-8"),
             "★ 成功路径真的调用了 write_auth.ensure_token()")
        c.ok("fake-write-token" not in out, "★ 成功路径输出不泄露 token")

    if shutil.which("bash"):
        p = subprocess.run([shutil.which("bash"), "-n", str(SCRIPTS_DIR / "service.sh")],
                           capture_output=True, text=True)
        c.ok(p.returncode == 0, "bash -n service.sh 通过", (p.stderr or "")[:200])


# ---------------------------------------------------------------------------
# ⑤ UI：layout 顶栏与 ui.shell topbar 加 /write 链接
# ---------------------------------------------------------------------------
def test_ui_links(c: Checker) -> None:
    print(BAR); print("⑤ UI：顶栏 / topbar 增加 /write 链接"); print(BAR)
    root = _TMP / "ui_root"
    root.mkdir(exist_ok=True)
    page = ui_layout.page(root, "测试页", "<p>x</p>", "/neware").decode("utf-8")
    c.ok('href="/write"' in page, "★ ui/layout.py 顶栏包含 /write 链接")
    c.ok('href="/today"' in page and 'href="/neware/ai"' in page
         and 'href="/neware/reports"' in page,
         "工作台、智能问答和既有报告入口仍在")
    try:
        tb = ui_shell.top_bar(root, "/neware")
        c.ok("/write" in tb, "★ ui/shell.py topbar 包含 /write 链接")
        c.ok("famlink" not in tb, "shell topbar 未混入家族侧栏链接")
    except Exception as exc:                     # noqa: BLE001
        c.ok(False, "★ ui/shell.py topbar 可渲染且包含 /write 链接",
             f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# ⑥ 报告路径/通道校验（reports_service）
# ---------------------------------------------------------------------------
def _write_manifest(data: Path, channels: list[str]) -> None:
    data.mkdir(parents=True, exist_ok=True)
    lines = []
    for i, ch in enumerate(channels):
        tid = str(100 + i)
        if ".." not in ch and "/" not in ch and "\\" not in ch:
            (data / f"channel={ch}" / f"testid={tid}").mkdir(parents=True, exist_ok=True)
        lines.append(json.dumps({
            "key": f"{ch}|{tid}", "channel": ch, "devtype": 27, "devid": 188,
            "testid": tid, "barcode": f"B{i}",
            "collected_at": "2026-12-16T00:00:00",
            "upload_complete": True,
            "dir": f"channel={ch}/testid={tid}",
            "soh": {"available": True, "cycle_count": 10},
        }, ensure_ascii=False))
    (data / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _fake_report_script(share: Path, sentinel: Path) -> None:
    share.mkdir(parents=True, exist_ok=True)
    sentinel.unlink(missing_ok=True)
    p = share / "换通道出报告.sh"
    p.write_text("#!/bin/sh\ntouch '" + str(sentinel).replace("'", "'\\''")
                 + "'\necho '✓ 报告工程已同步'\nexit 0\n", encoding="utf-8")
    try:
        os.chmod(p, 0o755)
    except OSError:
        pass


def test_reports_validation(c: Checker) -> None:
    print(BAR); print("⑥ reports_service：通道格式 / find_report / report_start / archive"); print(BAR)
    root = Path(tempfile.mkdtemp(prefix="wa_reports_", dir=_TMP))
    data = root / "data"
    _write_manifest(data, ["27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4"])
    share = root / "share"
    (share / "报告任务").mkdir(parents=True)
    (share / "报告任务-正式数据集").mkdir(parents=True)
    exact = share / "报告任务" / "SOH分析报告_10-1_vs_10-2.html"
    exact.write_text("<html>exact</html>", encoding="utf-8")

    got = reports_service.find_report(share, "10-1", "10-2")
    c.ok(got is not None and got.resolve() == exact.resolve(),
         "合法通道 find_report 命中精确报告")
    fallback = reports_service.find_report(share, "10-5", "10-6")
    c.ok(fallback is not None and fallback.resolve() == exact.resolve(),
         "★ 合法通道但无精确文件 → 保留既有最新回退契约")
    for bad in ("../evil", "10-1/..", "10-1&x", "10-1 ", "10-1\x01", ""):
        c.ok(reports_service.find_report(share, bad, "10-2") is None,
             f"★ find_report 非法 a={bad!r} → None（不回退最新）")
    c.ok(reports_service.find_report(share, "10-1", "../b") is None,
         "★ find_report 非法 b → None")
    c.ok(reports_service.find_report(share, "10-1", "10-2", "../x") is None,
         "★★ find_report 非法 c → None（旧实现会回退最新）")
    c.ok(reports_service.find_report(share, "10-1", "10-2", "10-3", "10-4\\..") is None,
         "★ find_report 非法 d → None")

    # validate_report_choice：认具体 dataset_id，拒绝纯通道名/不存在的数据集
    weird_data = root / "data_weird"
    _write_manifest(weird_data, ["27-188-10-1", "27-188-10-2", "bad/chan"])
    ds1 = "neware_bts_188:27-188-10-1:100"
    ds2 = "neware_bts_188:27-188-10-2:101"
    ok, msg = reports_service.validate_report_choice(weird_data, ds1, ds2)
    c.ok(ok is True, "validate_report_choice 合法 dataset_id 通过")
    ok2, msg2 = reports_service.validate_report_choice(weird_data, "10-1", "10-2")
    c.ok(ok2 is False and "dataset_id" in msg2,
         "★★ validate_report_choice 拒绝只给通道名（必须选具体数据集）",
         f"{ok2}｜{msg2[:100]}")
    ok3, msg3 = reports_service.validate_report_choice(
        weird_data, "neware_bts_188:27-188-10-1:999", ds2)
    c.ok(ok3 is False and "不存在" in msg3,
         "★★ validate_report_choice 拒绝不存在的数据集", f"{ok3}｜{msg3[:100]}")

    # report_start：非法格式必须在 archive / 起进程之前拒绝
    share2 = root / "share2"
    sentinel = share2 / "ran.sentinel"
    _fake_report_script(share2, sentinel)
    okb, msgb = reports_service.report_start(data, share2, "../evil", ds2)
    c.ok(okb is False, "★★ report_start 拒绝非法 dataset_id（不起任务）",
         f"{okb}｜{msgb[:120]}")
    time.sleep(0.4)
    c.ok(not sentinel.exists(), "★★ report_start 非法输入未执行入口脚本（哨兵不存在）")
    c.ok(reports_service.report_state(data).get("state") != "running",
         "report_start 非法输入未写 running 状态")

    # archive_existing_reports：合法归档；非法通道返回空且不能穿越到共享目录外
    share3 = root / "share3"
    (share3 / "报告任务").mkdir(parents=True)
    (share3 / "报告任务-正式数据集").mkdir(parents=True)
    canonical = share3 / "报告任务" / "SOH分析报告_10-1_vs_10-2.html"
    canonical.write_text("<html>ok</html>", encoding="utf-8")
    made = reports_service.archive_existing_reports(share3, "10-1", "10-2")
    c.ok(len(made) == 1 and made[0].is_file(), "合法通道 archive_existing_reports 正常归档")
    # 构造旧实现可能穿越到的文件：share4/evil_vs_10-2.html
    share4 = root / "share4"
    (share4 / "报告任务" / "SOH分析报告_x").mkdir(parents=True)
    (share4 / "报告任务-正式数据集").mkdir(parents=True)
    (share4 / "evil_vs_10-2.html").write_text("<html>outside</html>", encoding="utf-8")
    before_files = sorted(p.relative_to(share4).as_posix()
                          for p in share4.rglob("*") if p.is_file())
    made2 = reports_service.archive_existing_reports(share4, "x/../../evil", "10-2")
    after_files = sorted(p.relative_to(share4).as_posix()
                         for p in share4.rglob("*") if p.is_file())
    c.ok(made2 == [], "★★ archive_existing_reports 拒绝非法通道（返回空列表）",
         str(made2))
    c.ok(before_files == after_files, "非法 archive 不复制/不新增文件")


# ---------------------------------------------------------------------------
# ⑦ startstop_queue：stepFile / backupDir 拒绝任何 `..` 路径段
# ---------------------------------------------------------------------------
def test_startstop_validation(c: Checker) -> None:
    print(BAR); print("⑦ startstop_queue：stepFile/backupDir 拒绝 `..` 路径段"); print(BAR)
    base = {
        "channel": startstop_queue.CHANNELS[0],
        "action": "start",
        "confirm": True,
        "confirmChannel": startstop_queue.CHANNELS[0],
        "stepFile": r"D:\Program Files\NEWARE\BTSClient80\StepManager\Template\x.xml",
        "barcode": "B-CELL-001",
        "backupDir": r"D:\Program Files\NEWARE\Backups\run1",
        "fileType": "nda",
    }
    try:
        req = startstop_queue.validate_request(dict(base))
        c.ok(req.get("stepFile") == base["stepFile"]
             and req.get("backupDir") == base["backupDir"],
             "合法 Windows 路径仍通过校验")
    except Exception as exc:                     # noqa: BLE001
        c.ok(False, "合法 Windows 路径仍通过校验", f"{type(exc).__name__}: {exc}")

    # 合法路径里含 `..` 字符但不是独立路径段（如 v1..2）必须保留
    dotted = dict(base, stepFile=r"D:\Program Files\NEWARE\v1..2\step.xml",
                  backupDir=r"D:\Program Files\NEWARE\run..1")
    try:
        startstop_queue.validate_request(dotted)
        c.ok(True, "路径段含 v1..2 / run..1（非 `..` 段）不被误杀")
    except Exception as exc:                     # noqa: BLE001
        c.ok(False, "路径段含 v1..2 / run..1（非 `..` 段）不被误杀",
             f"{type(exc).__name__}: {exc}")

    for bad_step in (
        r"D:\Program Files\NEWARE\..\Windows\System32\x.xml",
        r"D:\NEWARE\a\..\b\x.xml",
        r"D:\NEWARE\a\..\..\x.xml",
    ):
        try:
            startstop_queue.validate_request(dict(base, stepFile=bad_step))
            c.ok(False, f"★★ stepFile 含 `..` 段必须拒绝：{bad_step}")
        except startstop_queue.StartStopError:
            c.ok(True, f"★★ stepFile 含 `..` 段被拒绝：{bad_step}")

    for bad_dir in (
        r"D:\Program Files\NEWARE\Backups\..\evil",
        r"D:\Backups\a\..\b",
        r"D:\..",
    ):
        try:
            startstop_queue.validate_request(dict(base, backupDir=bad_dir))
            c.ok(False, f"★★ backupDir 含 `..` 段必须拒绝：{bad_dir}")
        except startstop_queue.StartStopError:
            c.ok(True, f"★★ backupDir 含 `..` 段被拒绝：{bad_dir}")


# ---------------------------------------------------------------------------
# ⑧ 真实 HTTP：解锁/锁定/认证矩阵/长度校验/真实写接口
# ---------------------------------------------------------------------------
def _http(port: int, method: str, path: str, body: bytes | None = None,
          headers: dict | None = None, timeout: float = 20):
    """返回 (status, lower_headers, raw_body, raw_header_list)；连接异常 status=0。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    hdrs = dict(headers or {})
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        pairs = resp.getheaders()
        low = {}
        for k, v in pairs:
            low.setdefault(k.lower(), []).append(v)
        return resp.status, low, raw, pairs
    except Exception as exc:                     # noqa: BLE001
        return 0, {"_error": [f"{type(exc).__name__}: {exc}"]}, b"", []
    finally:
        try:
            conn.close()
        except Exception:                        # noqa: BLE001
            pass


def _json_of(raw: bytes) -> dict | None:
    try:
        obj = json.loads(raw.decode("utf-8", "replace"))
        return obj if isinstance(obj, dict) else None
    except Exception:                            # noqa: BLE001
        return None


def _set_cookie(low: dict) -> str:
    vals = low.get("set-cookie") or []
    return vals[0] if vals else ""


def _header_raw_only(port: int, method: str, path: str,
                     headers: dict, timeout: float = 10) -> tuple[int, bytes]:
    """只发请求头、不发 body（用于声明超长 Content-Length）。"""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        lines = [f"{method} {path} HTTP/1.1",
                 f"Host: 127.0.0.1:{port}",
                 "Connection: close"]
        lines += [f"{k}: {v}" for k, v in headers.items()]
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        chunks = []
        while True:
            part = s.recv(4096)
            if not part:
                break
            chunks.append(part)
    raw = b"".join(chunks)
    m = re.match(rb"HTTP/1\.[01] (\d{3})", raw)
    return (int(m.group(1)) if m else 0), raw


class ConsoleProc:
    def __init__(self, root: Path, proc: subprocess.Popen, port: int, base: str):
        self.root = root
        self.proc = proc
        self.port = port
        self.base = base

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def _start_console(root: Path) -> ConsoleProc:
    data = root / "data"
    share = root / "share"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env.update({
        "WRITE_TOKEN_FILE": str(TOKEN_PATH),
        "MCP_TOKEN_FILE": str(MCP_TOKEN_PATH),
        "AGENT_BASE": "http://127.0.0.1:9",
        "AGENT_HEALTH_BASE": "http://127.0.0.1:9",
        "AGENT_HEALTH_MODEL_BASE": "http://127.0.0.1:9",
        "BATTERYLAB_LOGS_DIR": str(root / "logs"),
        "PYTHONIOENCODING": "utf-8",
    })
    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"),
         "--data-dir", str(data.resolve()), "--share-dir", str(share.resolve()),
         "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    up = False
    for _ in range(80):
        if proc.poll() is not None:
            break
        try:
            st, _h, _b, _p = _http(port, "GET", "/health", timeout=2)
            if st == 200:
                up = True
                break
        except Exception:                        # noqa: BLE001
            pass
        time.sleep(0.2)
    if not up:
        proc.terminate()
        raise RuntimeError("控制台子进程起不来")
    return ConsoleProc(root, proc, port, base)


def test_http_suite(c: Checker) -> None:
    print(BAR); print("⑧ 真实 HTTP：/write 解锁/锁定/status、401 矩阵、长度校验、真实写接口"); print(BAR)
    root = Path(tempfile.mkdtemp(prefix="wa_http_", dir=_TMP))
    data = root / "data"
    share = root / "share"
    _write_manifest(data, ["27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4"])
    sentinel = share / "ran.sentinel"
    _fake_report_script(share, sentinel)
    tok = set_token("http-write-token-0123456789abcdef")
    cookie_val = expected_cookie(tok)
    api = None
    try:
        api = _start_console(root)
        port = api.port
        chat_dir = root / "chat_sessions"

        # ---- /write/status 与 /write 页面 ----
        st, low, raw, _ = _http(port, "GET", "/write/status")
        obj = _json_of(raw) or {}
        c.ok(st == 200 and obj.get("available") is True and obj.get("unlocked") is False,
             "GET /write/status → available=true, unlocked=false", raw[:120])
        c.ok(tok not in raw.decode("utf-8", "replace")
             and str(TOKEN_PATH) not in raw.decode("utf-8", "replace"),
             "★ /write/status 不泄露 token 或路径")

        st, low, raw, _ = _http(port, "GET", "/write", headers={
            "Cookie": f"lab_write={cookie_val}",
            "Origin": f"http://127.0.0.1:{port}",
        })
        html = raw.decode("utf-8", "replace")
        c.ok(st == 200 and "form" in html and 'name="token"' in html
             and "/write/unlock" in html,
             "GET /write 返回含 token 表单的 HTML", html[:120])
        c.ok(tok not in html, "★ /write 页面不含 token")
        c.ok("已解锁" in html, "GET /write（合法 cookie+同源）显示已解锁", html[:200])
        st, low, raw, _ = _http(port, "GET", "/write")
        html2 = raw.decode("utf-8", "replace")
        c.ok(st == 200 and "未解锁" in html2, "GET /write 未认证显示未解锁", html2[:200])

        # ---- 解锁失败：401 固定 JSON 且不设 cookie ----
        bad_data = urllib.parse.urlencode({"token": "wrong-token"}).encode("utf-8")
        st, low, raw, _ = _http(port, "POST", "/write/unlock", body=bad_data, headers={
            "Content-Type": "application/x-www-form-urlencoded"})
        obj = _json_of(raw) or {}
        c.ok(st == 401 and obj.get("ok") is False
             and obj.get("msg") == UNLOCK_FAIL_MSG,
             "★ 错误口令（form）→ 401 固定 JSON", raw[:160])
        c.eq(_set_cookie(low), "", "错误口令不设 cookie")

        st, low, raw, _ = _http(
            port, "POST", "/write/unlock",
            body=json.dumps({"token": "wrong"}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        obj = _json_of(raw) or {}
        c.ok(st == 401 and obj.get("ok") is False
             and obj.get("msg") == UNLOCK_FAIL_MSG,
             "★ 错误口令（JSON）→ 401 固定 JSON", raw[:160])
        c.eq(_set_cookie(low), "", "错误口令（JSON）不设 cookie")

        # body > 8KB：413/400 且不解析
        st, raw = _header_raw_only(
            port, "POST", "/write/unlock",
            {"Content-Type": "application/json", "Content-Length": "9000"})
        c.ok(st in (400, 413), "★ /write/unlock body > 8KB → 413/400", f"status={st}")
        c.ok(len(raw) > 0, "超限响应有固定响应体")

        # ---- fail-closed：token 缺失/空/非法 UTF-8 ----
        rm_token()
        st, low, raw, _ = _http(port, "GET", "/write/status")
        obj = _json_of(raw) or {}
        c.ok(st == 200 and obj.get("available") is False and obj.get("unlocked") is False,
             "★ 写 token 缺失 → /write/status available=false", raw[:120])
        try:
            body = urllib.parse.urlencode({"token": tok}).encode("utf-8")
            st, low, raw, _ = _http(port, "POST", "/write/unlock", body=body, headers={
                "Content-Type": "application/x-www-form-urlencoded"})
            c.ok(st == 401 and _set_cookie(low) == "",
                 "★ token 缺失 → 解锁失败 401 且不设 cookie", f"{st} {raw[:100]}")
            st, low, raw, _ = _http(port, "POST", "/ai/sessions",
                                    body=b'{"question":"x"}',
                                    headers={"Content-Type": "application/json",
                                             WRITE_HEADER: tok})
            c.ok(st == 401 and _json_of(raw) == UNAUTH_JSON,
                 "★ token 缺失 → 带旧 header 的写请求仍 401 固定 JSON", raw[:140])
            c.ok(not TOKEN_PATH.exists(), "★★ 校验/解锁不会创建 token 文件")
            c.ok(not chat_dir.exists(), "认证失败无会话副作用")
        finally:
            set_token(tok)

        TOKEN_PATH.write_text("", encoding="utf-8")
        st, low, raw, _ = _http(port, "GET", "/write/status")
        c.ok(st == 200 and (_json_of(raw) or {}).get("available") is False,
             "★ 空 token 文件 → available=false", raw[:100])
        st, low, raw, _ = _http(port, "POST", "/ai/sessions", body=b"{}",
                                headers={"Content-Type": "application/json",
                                         WRITE_HEADER: tok})
        c.ok(st == 401, "★ 空 token 文件 → 写请求 401")
        c.eq(TOKEN_PATH.read_bytes(), b"", "空 token 文件不被改写")

        bad_raw = b"\xff\xfeBAD_WRITE_TOKEN\x80"
        TOKEN_PATH.write_bytes(bad_raw)
        st, low, raw, _ = _http(port, "POST", "/ai/sessions", body=b"{}",
                                headers={"Content-Type": "application/json",
                                         WRITE_HEADER: tok})
        c.ok(st == 401, "★ 非法 UTF-8 token 文件 → 写请求 401")
        c.eq(TOKEN_PATH.read_bytes(), bad_raw, "非法 UTF-8 token 文件不被改写")
        set_token(tok)

        # ---- 未授权 401 矩阵：所有写路由 + ai.ask + deep health ----
        # 先验证 /report/start 路由确实走 manifest 校验（带合法写认证）
        protect_headers = {WRITE_HEADER: tok}
        report_before = sorted(p.relative_to(root).as_posix()
                               for p in root.rglob("*") if p.is_file())
        st, low, raw, _ = _http(
            port, "POST",
            "/report/start?ds_a=neware_bts_188:27-188-10-1:999&ds_b=neware_bts_188:27-188-10-2:101",
            body=b"", headers=protect_headers)
        obj = _json_of(raw) or {}
        time.sleep(0.4)
        c.ok(st == 200 and obj.get("ok") is False and "不存在" in str(obj.get("msg") or ""),
             "★ POST /report/start 先走 validate_report_choice（不存在的数据集被拒）",
             raw[:180])
        c.ok(not sentinel.exists(), "★ /report/start 被拒后入口脚本未被执行")
        c.ok(reports_service.report_state(data).get("state") != "running",
             "★ /report/start 被拒后没有 running 状态")

        matrix = [
            ("POST", "/neware/grid/api/control",
             b'{"channel":"27-188-10-1","action":"stop","confirm":true}', "application/json"),
            ("POST", "/neware/grid/api/startstop",
             b'{"channel":"27-188-10-1","action":"stop","confirm":true}', "application/json"),
            ("POST", "/refresh", b"", None),
            ("POST", "/ai/asr", b"", "audio/wav"),
            ("POST", "/ai/sessions", b'{"question":"q"}', "application/json"),
            ("POST", "/ai/sessions/rename", b'{"sid":"x","title":"t"}', "application/json"),
            ("POST", "/ai/sessions/delete", b'{"sid":"x"}', "application/json"),
            ("POST", "/ai/run?a=10-1&b=10-2&c=10-3&d=10-4", b"", None),
            ("POST", "/ai/report-approve", b"", None),
            ("POST", "/ai/report-reject", b"", None),
            ("POST", "/ai/cancel", b"", None),
            ("POST", "/report/start?a=10-1&b=10-2", b"", None),
            ("POST", "/donghua/preview", b"name=x", "application/x-www-form-urlencoded"),
            ("POST", "/donghua/build", b"name=x", "application/x-www-form-urlencoded"),
            ("POST", console.DH_WORK_PREFIX + "/start", b"dataset_id=x",
             "application/x-www-form-urlencoded"),
            ("POST", console.DH_API_PREFIX + "jobs", b"{}", "application/json"),
            ("DELETE", console.DH_API_PREFIX + "jobs/1", b"", None),
            ("DELETE", "/whatever", b"", None),
            ("GET", "/ai/ask?q=hello", b"", None),
            ("GET", "/ai/agent/health?deep=1", b"", None),
        ]
        for method, path, body, ctype in matrix:
            hdrs = {}
            if ctype:
                hdrs["Content-Type"] = ctype
            st, low, raw, _ = _http(port, method, path, body=body if method != "GET" else None,
                                    headers=hdrs)
            obj = _json_of(raw)
            c.ok(st == 401 and obj == UNAUTH_JSON,
                 f"★★ {method} {path} 未解锁 → 401 固定 JSON",
                 f"status={st} body={raw[:120]!r}")

        # 无副作用：没有会话/队列/报告状态/脚本哨兵
        c.ok(not chat_dir.exists(), "★★ 未授权写请求没有创建 chat_sessions")
        c.ok(not sentinel.exists(), "★★ 未授权写请求没有执行报告入口脚本")
        c.ok(not (root / "logs" / "报告生成.json").exists(),
             "★★ 未授权写请求没有写报告状态")
        c.ok(reports_service.report_state(data).get("state") != "running",
             "★★ 未授权写请求没有启动报告任务")

        # 豁免路由与 GET 不变
        st, low, raw, _ = _http(port, "POST", "/neware/grid/api/channels/10-1",
                                body=b"{}", headers={"Content-Type": "application/json"})
        c.ok(st == 404, "★ /neware/grid/api/channels/* 仍免认证 404（不是 401）",
             f"status={st} body={raw[:100]!r}")
        st, low, raw, _ = _http(port, "GET", "/ai/agent/health")
        c.ok(st == 200 and (_json_of(raw) or {}).get("deep") is False,
             "GET /ai/agent/health（非 deep）不需要写认证", f"status={st} {raw[:100]!r}")
        st, low, raw, _ = _http(port, "GET", "/health")
        c.ok(st == 200, "GET /health 不需要写认证")

        # /mcp 保持自己的 token 机制（不被写认证拦截）
        mcp_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        st, low, raw, _ = _http(port, "POST", "/mcp", body=mcp_body,
                                headers={"Content-Type": "application/json"})
        c.ok(st == 401 and (_json_of(raw) or {}).get("error") == "unauthorized",
             "★ /mcp 无 MCP token → 401 unauthorized（与写认证无关）", raw[:100])
        st, low, raw, _ = _http(port, "POST", "/mcp", body=mcp_body,
                                headers={"Content-Type": "application/json",
                                         "X-Lab-Token": MCP_TOKEN})
        obj = _json_of(raw) or {}
        names = [t.get("name") for t in
                 ((obj.get("result") or {}).get("tools") or [])]
        c.ok(st == 200 and names == mcp_actions.tool_names() and len(names) == 6,
             "★★ /mcp 合法 MCP token → 200 且 6 工具不变", f"status={st} {names}")

        # ---- /ai/ask + /ai/sessions 长度校验（带合法 header）----
        def session_files() -> list[str]:
            if not chat_dir.is_dir():
                return []
            return sorted(p.name for p in chat_dir.iterdir())

        files_before = session_files()
        st, low, raw, _ = _http(port, "GET",
                                "/ai/ask?q=" + urllib.parse.quote("x" * 8001),
                                headers=protect_headers)
        obj = _json_of(raw) or {}
        c.ok(st == 400 and obj.get("ok") is False and "8000" in str(obj.get("error") or ""),
             "★ GET /ai/ask q>8000 → 400 固定 JSON", f"status={st} {raw[:120]!r}")
        st, low, raw, _ = _http(
            port, "GET",
            "/ai/ask?q=hi&device=" + urllib.parse.quote("d" * 129),
            headers=protect_headers)
        obj = _json_of(raw) or {}
        c.ok(st == 400 and obj.get("ok") is False and "128" in str(obj.get("error") or ""),
             "★ GET /ai/ask device>128 → 400 固定 JSON", f"status={st} {raw[:120]!r}")
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "x" * 8001}).encode(),
            headers={"Content-Type": "application/json", **protect_headers})
        obj = _json_of(raw) or {}
        c.ok(st == 400 and obj.get("ok") is False and "8000" in str(obj.get("error") or ""),
             "★ POST /ai/sessions question>8000 → 400 固定 JSON", f"status={st} {raw[:120]!r}")
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"device": "d" * 129}).encode(),
            headers={"Content-Type": "application/json", **protect_headers})
        obj = _json_of(raw) or {}
        c.ok(st == 400 and obj.get("ok") is False and "128" in str(obj.get("error") or ""),
             "★ POST /ai/sessions device>128 → 400 固定 JSON", f"status={st} {raw[:120]!r}")
        c.eq(session_files(), files_before,
             "★★ 长度超限不写会话文件")

        # 边界值：question=8000 / device=128 接受（通过 header 认证）
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "x" * 8000, "device": "d" * 128}).encode(),
            headers={"Content-Type": "application/json", **protect_headers})
        obj = _json_of(raw) or {}
        sid = obj.get("sid") or ""
        c.ok(st == 200 and obj.get("ok") is True and bool(sid),
             "★ question=8000 / device=128 边界值接受", f"status={st} {raw[:120]!r}")

        # rename title > 200 拒绝且不改文件
        if sid:
            sess_file = chat_dir / (sid + ".jsonl")
            before_bytes = sess_file.read_bytes() if sess_file.exists() else b""
            st, low, raw, _ = _http(
                port, "POST", "/ai/sessions/rename",
                body=json.dumps({"sid": sid, "title": "t" * 201}).encode(),
                headers={"Content-Type": "application/json", **protect_headers})
            obj = _json_of(raw) or {}
            c.ok(st == 400 and obj.get("ok") is False and "200" in str(obj.get("error") or ""),
                 "★ POST /ai/sessions/rename title>200 → 400 固定 JSON",
                 f"status={st} {raw[:120]!r}")
            after_bytes = sess_file.read_bytes() if sess_file.exists() else b""
            c.eq(after_bytes, before_bytes, "★ title 超限不改写会话文件")
            st, low, raw, _ = _http(
                port, "POST", "/ai/sessions/rename",
                body=json.dumps({"sid": sid, "title": "t" * 200}).encode(),
                headers={"Content-Type": "application/json", **protect_headers})
            c.ok(st == 200 and (_json_of(raw) or {}).get("ok") is True,
                 "title=200 边界值接受", f"status={st} {raw[:120]!r}")

        # ---- /export what 白名单与 /report/status?since 非法归 0 ----
        st, low, raw, _ = _http(
            port, "GET",
            "/export?channel=27-188-10-1&testid=100&what=xml")
        body_txt = raw.decode("utf-8", "replace")
        c.ok(st == 400 and "csv" in body_txt and "svg" in body_txt,
             "★★ /export?what=xml → 400 固定文案（只允许 csv/svg）",
             f"status={st} body={body_txt[:160]!r}")
        st, low, raw, _ = _http(
            port, "GET", "/export?channel=nope&testid=1&what=exe")
        c.ok(st == 400, "★ /export 非法 what 在查 manifest/桶之前就 400",
             f"status={st} body={raw[:120]!r}")

        st, low, raw, _ = _http(port, "GET", "/report/status?since=notanumber")
        obj = _json_of(raw)
        c.ok(st == 200 and obj is not None and obj.get("n") == 0,
             "★★ /report/status?since=notanumber → 200 且 since 归 0（不 500）",
             f"status={st} body={raw[:140]!r}")
        st, low, raw, _ = _http(port, "GET", "/report/status?since=-5")
        obj = _json_of(raw)
        c.ok(st == 200 and obj is not None and obj.get("n") >= 0,
             "/report/status?since=-5 归 0/非负（不 500）",
             f"status={st} body={raw[:140]!r}")

        # ---- 解锁成功：cookie 属性 + HMAC 派生 + 真实写接口 ----
        form = urllib.parse.urlencode({"token": tok}).encode("utf-8")
        st, low, raw, _ = _http(port, "POST", "/write/unlock", body=form, headers={
            "Content-Type": "application/x-www-form-urlencoded"})
        sc = _set_cookie(low)
        c.ok(st == 303 and low.get("location", [""])[0] == "/write",
             "★ form 解锁成功 → 303 Location /write",
             f"status={st} location={low.get('location')}")
        c.ok("lab_write=" + cookie_val in sc,
             "★★ Set-Cookie lab_write 值为 HMAC-SHA256(token, salt) hex",
             sc[:160])
        c.ok("HttpOnly" in sc and "SameSite=Strict" in sc and "Path=/" in sc,
             "★★ cookie 属性包含 HttpOnly; SameSite=Strict; Path=/", sc[:180])
        c.ok(tok not in sc, "★★ Set-Cookie 不含原始 token")

        st, low, raw, _ = _http(
            port, "POST", "/write/unlock",
            body=json.dumps({"token": tok}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        obj = _json_of(raw) or {}
        sc2 = _set_cookie(low)
        c.ok(st == 200 and obj.get("ok") is True and ("lab_write=" + cookie_val) in sc2,
             "★ JSON 解锁成功 → 200 {ok:true} + Set-Cookie", raw[:120])

        # cookie+同源证明可写；无同源/跨站 cookie 拒绝
        same_origin_headers = {
            "Cookie": f"lab_write={cookie_val}",
            "Origin": f"http://127.0.0.1:{port}",
            "Content-Type": "application/json",
        }
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "cookie 同源写入"}).encode(),
            headers=same_origin_headers)
        obj = _json_of(raw) or {}
        c.ok(st == 200 and obj.get("ok") is True,
             "★★ cookie + 同源 Origin 解锁后真实写接口可用",
             f"status={st} {raw[:140]!r}")
        sid_cookie = obj.get("sid") or ""

        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "no origin"}).encode(),
            headers={"Cookie": f"lab_write={cookie_val}",
                     "Content-Type": "application/json"})
        c.ok(st == 401 and _json_of(raw) == UNAUTH_JSON,
             "★★ cookie 无同源证明 → 401 固定 JSON", f"status={st} {raw[:120]!r}")
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "cross"}).encode(),
            headers={"Cookie": f"lab_write={cookie_val}",
                     "Origin": "http://evil.example",
                     "Content-Type": "application/json"})
        c.ok(st == 401 and _json_of(raw) == UNAUTH_JSON,
             "★★ 跨站 Origin + cookie → 401 固定 JSON", f"status={st} {raw[:120]!r}")
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "fetch same origin"}).encode(),
            headers={"Cookie": f"lab_write={cookie_val}",
                     "Sec-Fetch-Site": "same-origin",
                     "Content-Type": "application/json"})
        c.ok(st == 200 and (_json_of(raw) or {}).get("ok") is True,
             "★ cookie + Sec-Fetch-Site same-origin 可写",
             f"status={st} {raw[:120]!r}")
        st, low, raw, _ = _http(
            port, "POST", "/ai/sessions",
            body=json.dumps({"question": "referer"}).encode(),
            headers={"Cookie": f"lab_write={cookie_val}",
                     "Referer": f"http://127.0.0.1:{port}/write",
                     "Content-Type": "application/json"})
        c.ok(st == 200 and (_json_of(raw) or {}).get("ok") is True,
             "★ cookie + 同源 Referer 可写", f"status={st} {raw[:120]!r}")

        if sid_cookie:
            st, low, raw, _ = _http(
                port, "POST", "/ai/sessions/delete",
                body=json.dumps({"sid": sid_cookie}).encode(),
                headers=same_origin_headers)
            c.ok(st == 200 and (_json_of(raw) or {}).get("ok") is True,
                 "cookie 解锁后可删除会话", f"status={st} {raw[:120]!r}")

        # 锁定：清除 cookie，303 → /write
        st, low, raw, _ = _http(port, "POST", "/write/lock")
        sc3 = _set_cookie(low)
        c.ok(st == 303 and low.get("location", [""])[0] == "/write",
             "POST /write/lock → 303 Location /write",
             f"status={st} location={low.get('location')}")
        c.ok("lab_write=" in sc3 and "Max-Age=0" in sc3
             and "HttpOnly" in sc3 and "SameSite=Strict" in sc3 and "Path=/" in sc3,
             "★ /write/lock 清除 cookie（空值 + Max-Age=0 + 属性）", sc3[:180])
        c.ok(tok not in sc3, "lock Set-Cookie 不含 token")
    finally:
        if api is not None:
            api.stop()
        set_token("cleanup")


def main() -> int:
    c = Checker()
    print(BAR)
    print("批次7：写操作认证 / 路径输入校验 / 高风险 fail-closed")
    print(f"临时 token 文件：{TOKEN_PATH}")
    print(BAR)
    try:
        test_module_fail_closed(c)
        test_ensure_and_describe(c)
        test_check_header_cookie(c)
        test_service_sh(c)
        test_ui_links(c)
        test_reports_validation(c)
        test_startstop_validation(c)
        test_http_suite(c)
    finally:
        rm_token()
        shutil.rmtree(_TMP, ignore_errors=True)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
