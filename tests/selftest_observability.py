#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可观测性自测：助手健康接口（`GET /ai/agent/health`）+ 首页状态提示。

为什么单独一套（不塞进 selftest_ui_ai）：
  · 它要起**假 QwenPaw**（/api/version、/api/agents、/api/models、/api/mcp/tools）
    和**假模型服务**（/v1/models、/v1/chat/completions），验证的是"接口形状 +
    会不会误打扰模型"，与页面结构是两件事；
  · 它必须能证明**默认不跑模型探针**（去数模型服务收到的请求数，而不是看输出
    里有没有字）—— 探针会占住模型唯一的执行槽，页面刷新绝不能触发它。

覆盖：
  ① 适配层全绿：四项配置检查通过、默认 chat_calls=0
  ② 各失败场景：版本不对 / max_tokens 缺失 / MCP 502 / 缺工具 / 连不上
  ③ `?deep=1`：tool_calls → 过；退化 → 失败；慢响应 → 短超时就报失败
  ④ 真起 console 子进程打路由：200 + JSON（失败/连不上也不 500）
  ⑤ 首页静态：`#aihealth` 元素、HOME_CSS 样式、JS 只 fetch 一次且不带 deep
  ⑥ 自证：`agent_health` 的模块级超时在快照后原样还原

    python selftest_observability.py

★ 不连盒子、不碰 QwenPaw/容器：假服务全在本机 127.0.0.1 的临时端口上。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import agent_health
import chat_routes

# ★ 批次 7：写认证用独立临时 token（必须在 import console 之前定型）。
_WRITE_TOKEN_DIR = Path(tempfile.mkdtemp(prefix="observability_write_token_", dir=TMP))
_WRITE_TOKEN_PATH = _WRITE_TOKEN_DIR / ".console_write_token"
_WRITE_TOKEN = "observability-test-token-0123456789"
_WRITE_TOKEN_PATH.write_text(_WRITE_TOKEN + "\n", encoding="utf-8")
os.environ["WRITE_TOKEN_FILE"] = str(_WRITE_TOKEN_PATH)

import console
import ui_ai

HERE = ROOT
MODEL = "Qwen3.6-35B-A3B-W4A8"
OTHER_MODEL = "Qwen3.8-27B-AWQ-INT4"
BAR = "=" * 72

_ORIG_HTTP_TIMEOUT = agent_health.HTTP_TIMEOUT
_ORIG_PROBE_TIMEOUT = agent_health.PROBE_TIMEOUT
_ORIG_BASE = chat_routes.AGENT_HEALTH_BASE
_ORIG_MODEL_BASE = chat_routes.AGENT_HEALTH_MODEL_BASE


# ---------------------------------------------------------------------------
# 假服务：同一端口既扮 QwenPaw（/api/**）又扮模型（/v1/**）
#   形状照真服务端（与 selftest_agent_health 的夹具同一口径，不另造一套）。
# ---------------------------------------------------------------------------
def fresh_state() -> dict:
    return {
        "version": {"version": "2.2.3"},
        "version_code": 200,
        "agents": [{"id": "default",
                    "active_model": {"provider_id": "openai-custom", "model": MODEL}}],
        "models": [{"id": "openai-custom",
                    "extra_models": [{"id": MODEL,
                                      "generate_kwargs": {
                                          "extra_body": {"chat_template_kwargs":
                                                         {"enable_thinking": True}},
                                          "temperature": 0.2,
                                          "max_tokens": 1024}}]}],
        "tools": [{"name": n, "description": "", "input_schema": {}, "enabled": True}
                  for n in ("lab_list_datasets", "lab_query_datasets",
                            "lab_cycle_metrics", "lab_cell_summary",
                            "lab_request_report", "lab_facts_lookup")],
        "tools_code": 200,
        "model_ids": [OTHER_MODEL, MODEL],
        "completion": {"choices": [{"finish_reason": "tool_calls",
                                    "message": {"role": "assistant", "content": None,
                                                "tool_calls": [
                                                    {"id": "call_1", "type": "function",
                                                     "function": {
                                                         "name": "lab_cell_summary",
                                                         "arguments": '{"channel":"10-1"}'}}]}}]},
        "chat_calls": 0,
        "last_body": None,
        "slow_s": 0.0,          # >0 时在 chat/completions 上睡这么久（验短超时）
    }


class Fake(BaseHTTPRequestHandler):
    """只实现体检用到的那几个接口；**不实现任何写操作**。"""

    state: dict = {}

    def log_message(self, *a):        # 别往测试输出里掺访问日志
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # 客户端超时后会先断开；服务端再写就是 BrokenPipe —— 这不是测试失败
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_GET(self):
        s = Fake.state
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/version":
            self._send(s["version"] if s["version_code"] == 200
                       else {"detail": "内部错误"}, s["version_code"])
        elif path == "/api/agents":
            self._send(s["agents"])
        elif path == "/api/models":
            self._send(s["models"])
        elif path == "/api/mcp/tools/lab-actions":
            self._send(s["tools"] if s["tools_code"] == 200
                       else {"detail": "bad gateway"}, s["tools_code"])
        elif path == "/v1/models":
            self._send({"object": "list", "data": [{"id": i} for i in s["model_ids"]]})
        else:
            self._send({"detail": "not found"}, 404)

    def do_POST(self):
        s = Fake.state
        path = urllib.parse.urlsplit(self.path).path
        if path != "/v1/chat/completions":
            self._send({"detail": "not found"}, 404)
            return
        n = int(self.headers.get("Content-Length") or 0)
        s["last_body"] = json.loads((self.rfile.read(n) or b"{}").decode("utf-8"))
        s["chat_calls"] += 1
        if s["slow_s"]:
            time.sleep(float(s["slow_s"]))
        self._send(s["completion"])


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_fake(port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Fake)
    srv.daemon_threads = True            # 慢响应用例留下的线程不阻塞退出
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------------------------------------------------------------------
# Checker（与项目其它自测同一口径：PASS/FAIL 计数 + rc）
# ---------------------------------------------------------------------------
class Checker:
    def __init__(self) -> None:
        self.passed, self.failed = 0, []

    def ok(self, cond, label, extra=""):
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


# ---------------------------------------------------------------------------
# 适配层快照（进程内调用，不走 HTTP）
# ---------------------------------------------------------------------------
def snapshot(base: str, deep: bool = False, model_base: str | None = None) -> dict:
    chat_routes.AGENT_HEALTH_BASE = base
    chat_routes.AGENT_HEALTH_MODEL_BASE = model_base or base
    return console.agent_health_snapshot(deep=deep)


def names_of(res: dict) -> list:
    return [c.get("name") for c in res.get("checks") or []]


def detail_of(res: dict, name: str) -> str:
    for c in res.get("checks") or []:
        if c.get("name") == name:
            return str(c.get("detail") or "")
    return ""


# ---------------------------------------------------------------------------
# ① 全绿 + 默认不打扰模型
# ---------------------------------------------------------------------------
def check_green(c: Checker, base: str) -> None:
    print(BAR); print("① 全绿：四项配置都过，默认不跑模型探针"); print(BAR)
    st = fresh_state()
    Fake.state = st
    res = snapshot(base)
    c.ok(res.get("ok") is True, "ok=true", json.dumps(res, ensure_ascii=False)[:300])
    c.ok(res.get("failed") == [], "failed 是空列表", str(res.get("failed")))
    c.ok(names_of(res) == ["版本", "生效模型", "模型参数", "MCP 工具"],
         "四项配置检查齐全且顺序固定", str(names_of(res)))
    c.ok(all(set(ch) == {"name", "ok", "detail"} for ch in res["checks"]),
         "每项恰好 {name, ok, detail}（页面只认这三个字段）", str(res["checks"][:1]))
    c.ok(all(ch["ok"] is True for ch in res["checks"]), "每一项都 ok=true")
    c.ok(res.get("deep") is False and res.get("unreachable") is False,
         "deep=false、unreachable=false", str(res.get("deep")))
    _ts = str(res.get("generated_at") or "")
    c.ok(len(_ts) == 19 and _ts[4] == "-" and _ts[10] == " " and "T" not in _ts,
         "generated_at 是 YYYY-MM-DD HH:MM:SS（页面不用 ISO 的 T）", _ts)
    c.ok(st["chat_calls"] == 0,
         "★★ 默认**一次都没有**请求 /v1/chat/completions（不是只在输出上不写）",
         str(st["chat_calls"]))
    # 连查几次也不能"漏跑"到模型上（页面刷新是只读的）
    snapshot(base); snapshot(base)
    c.ok(Fake.state["chat_calls"] == 0,
         "连查三次，模型服务收到的请求数仍是 0", str(Fake.state["chat_calls"]))
    c.ok(agent_health.HTTP_TIMEOUT == _ORIG_HTTP_TIMEOUT
         and agent_health.PROBE_TIMEOUT == _ORIG_PROBE_TIMEOUT,
         "★ 适配层只在调用期间换短超时，模块默认值原样还原",
         f"HTTP={agent_health.HTTP_TIMEOUT}")
    c.ok(console.HEALTH_HTTP_TIMEOUT * 4 + console.HEALTH_PROBE_TIMEOUT <= 5.0,
         "★★ 最坏预算 ≤ 5 秒（4 项配置 + 深探针的算术钉在代码里）",
         f"{console.HEALTH_HTTP_TIMEOUT}×4 + {console.HEALTH_PROBE_TIMEOUT}")


# ---------------------------------------------------------------------------
# ② 失败场景
# ---------------------------------------------------------------------------
def check_failures(c: Checker, base: str) -> None:
    print(BAR); print("② 失败场景：ok=false 且 failed 点名正确的层"); print(BAR)

    st = fresh_state(); st["version"] = {"version": "2.1.0"}
    Fake.state = st
    res = snapshot(base)
    c.ok(res.get("ok") is False and res.get("failed") == ["版本"],
         "版本 2.1.0 → ok=false，failed=[版本]", str(res.get("failed")))
    c.ok("2.1.0" in detail_of(res, "版本"), "失败详情写出现在是什么版本",
         detail_of(res, "版本"))
    c.ok(res.get("unreachable") is False,
         "★ 版本不对 ≠ 不可达（页面应说「助手配置异常」，不是「助手不可达」）")

    st = fresh_state()
    st["models"][0]["extra_models"][0]["generate_kwargs"].pop("max_tokens")
    Fake.state = st
    res = snapshot(base)
    c.ok(res.get("ok") is False and res.get("failed") == ["模型参数"],
         "max_tokens 缺失 → ok=false，failed=[模型参数]", str(res.get("failed")))
    c.ok("max_tokens" in detail_of(res, "模型参数"),
         "失败详情点名 max_tokens（熔断没了）", detail_of(res, "模型参数"))

    st = fresh_state(); st["tools_code"] = 502
    Fake.state = st
    res = snapshot(base)
    c.ok(res.get("ok") is False and res.get("failed") == ["MCP 工具"],
         "MCP 工具接口 502 → ok=false，failed=[MCP 工具]", str(res.get("failed")))
    c.ok("502" in detail_of(res, "MCP 工具"), "失败详情带 HTTP 502（这是线索）",
         detail_of(res, "MCP 工具"))

    st = fresh_state()
    st["tools"] = [t for t in st["tools"] if t["name"] != "lab_cell_summary"]
    Fake.state = st
    res = snapshot(base)
    c.ok(res.get("ok") is False and res.get("failed") == ["MCP 工具"],
         "缺一个必需工具 → failed=[MCP 工具]", str(res.get("failed")))
    c.ok("lab_cell_summary" in detail_of(res, "MCP 工具"),
         "★ 失败详情点名缺的那个工具", detail_of(res, "MCP 工具"))
    c.ok(len(res.get("failed") or []) == 1 and res["failed"][0] == "MCP 工具",
         "★ 只有 MCP 这一项失败（页面据此显示「MCP 未同步」）",
         str(res.get("failed")))

    # 连不上：用本机一个**没人监听**的端口（不碰盒子）
    dead = f"http://127.0.0.1:{free_port()}"
    res = snapshot(dead)
    c.ok(res.get("ok") is False, "连不上 → ok=false（不抛 500）", "")
    c.ok(res.get("unreachable") is True,
         "★★ unreachable=true（页面显示「助手不可达」而不是列四行配置错误）", "")
    c.ok("版本" in (res.get("failed") or []) and "连不上" in detail_of(res, "版本"),
         "失败详情写「连不上」+ 地址", detail_of(res, "版本"))
    c.ok(len(res.get("checks") or []) == 4,
         "四项各报一行（第一项失败就停 = 看不出哪几层坏了）",
         str(len(res.get("checks") or [])))

    # 并发上限：上一次体检还没结束 → 短等后如实说"忙"，不把请求排在后面
    console.HEALTH_LOCK.acquire()
    try:
        t0 = time.time()
        busy = snapshot(base)
        elapsed = time.time() - t0
    finally:
        console.HEALTH_LOCK.release()
    c.ok(busy.get("ok") is False and busy.get("failed") == ["体检"],
         "★ 上一次体检未结束 → ok=false、failed=[体检]", str(busy.get("failed")))
    c.ok(elapsed < 2.5, "★★ 忙的时候也很快返回（实测 %.2fs），不排队" % elapsed,
         f"{elapsed:.2f}s")

    # 体检契约变了（一项都不返回）→ 绝不能因为"没有失败项"就说正常
    _saved_run = agent_health.run_checks
    agent_health.run_checks = lambda **kw: {"ok": True, "checks": []}
    try:
        broken = snapshot(base)
    finally:
        agent_health.run_checks = _saved_run
    c.ok(broken.get("ok") is False and broken.get("failed") == ["体检"],
         "★ 体检一项都没返回 → ok=false、failed=[体检]（不冒充正常）",
         str(broken.get("failed")))


# ---------------------------------------------------------------------------
# ③ ?deep=1：才真的请求模型，且必须短超时
# ---------------------------------------------------------------------------
def check_deep(c: Checker, base: str) -> None:
    print(BAR); print("③ deep=1：工具探针（正常 / 退化 / 超时）"); print(BAR)

    st = fresh_state()
    Fake.state = st
    res = snapshot(base, deep=True)
    c.ok(res.get("ok") is True and res.get("failed") == [],
         "tool_calls 正常 → ok=true", json.dumps(res, ensure_ascii=False)[:300])
    c.ok(names_of(res) == ["版本", "生效模型", "模型参数", "MCP 工具", "工具调用探针"],
         "★ deep=1 才多出「工具调用探针」这一项", str(names_of(res)))
    c.ok(res.get("deep") is True, "返回里 deep=true（调用方能分清查了什么）")
    c.ok(st["chat_calls"] == 1, "模型服务真的收到 1 次请求", str(st["chat_calls"]))
    body = st["last_body"] or {}
    c.ok(body.get("tool_choice") == "auto" and body.get("max_tokens") == 1024,
         "探针请求体照契约（tool_choice=auto / max_tokens=1024）", str(body)[:200])
    c.ok(agent_health.HTTP_TIMEOUT == _ORIG_HTTP_TIMEOUT
         and agent_health.PROBE_TIMEOUT == _ORIG_PROBE_TIMEOUT,
         "deep 结束后模块超时也还原", f"PROBE={agent_health.PROBE_TIMEOUT}")

    st = fresh_state()
    st["completion"] = {"choices": [{"finish_reason": "length",
                                     "message": {"role": "assistant",
                                                 "content": "!" * 80}}]}
    Fake.state = st
    res = snapshot(base, deep=True)
    c.ok(res.get("ok") is False and res.get("failed") == ["工具调用探针"],
         "退化（length + 一长串 !）→ failed=[工具调用探针]", str(res.get("failed")))
    c.ok("退化" in detail_of(res, "工具调用探针")
         and "qwen36" in detail_of(res, "工具调用探针"),
         "★ 失败详情直接给处置（重建 qwen36 容器），不用人去猜",
         detail_of(res, "工具调用探针"))
    c.ok(st["chat_calls"] == 1, "退化场景也只请求 1 次（不重试轰炸模型）",
         str(st["chat_calls"]))

    # 慢响应：模型 2.5 秒不应答 → 探针 2 秒就放弃，页面不能挂着
    st = fresh_state(); st["slow_s"] = 2.5
    Fake.state = st
    t0 = time.time()
    res = snapshot(base, deep=True)
    elapsed = time.time() - t0
    c.ok(res.get("ok") is False and res.get("failed") == ["工具调用探针"],
         "★ 慢模型 → 超时即 ok=false（不是一直等）", str(res.get("failed")))
    c.ok(elapsed < 5.0, "★★ 一次 deep 体检在短预算内返回（实测 %.2fs）" % elapsed,
         f"{elapsed:.2f}s")
    c.ok("连不上" in detail_of(res, "工具调用探针"),
         "超时的详情写「连不上 …超时」，不抛 traceback",
         detail_of(res, "工具调用探针"))


# ---------------------------------------------------------------------------
# ④ 真起 console 子进程：路由形状 + 失败也是 200
# ---------------------------------------------------------------------------
def get_json(url: str) -> tuple[int, dict, str]:
    # ★ 批次 7：deep=1 等写操作需要写 token；GET 带上不影响默认只读路由。
    req = urllib.request.Request(
        url, headers={"X-Lab-Write-Token": _WRITE_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode("utf-8", "replace")
            code = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        code = e.code
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = {}
    return code, doc, raw


def wait_up(base: str, proc) -> bool:
    for _ in range(60):
        if proc.poll() is not None:
            return False
        try:
            if get_json(base + "/health")[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def start_console(port: int, qwen_base: str, token_path: Path, data_dir: Path):
    """起一个 console 子进程。

    ★ `MCP_TOKEN_FILE` 指向一个**不存在**的临时文件：盒子上 `~/batterylab/.mcp_token`
      是真的，测试进程若继承它，`/mcp` 会要求口令；这里显式隔离，和本机/盒子上
      "未启用鉴权"的行为一致。**不创建**该文件（创建就等于悄悄启用鉴权）。
    """
    env = dict(os.environ)
    env.update({
        "MCP_TOKEN_FILE": str(token_path),
        "WRITE_TOKEN_FILE": str(_WRITE_TOKEN_PATH),
        "AGENT_HEALTH_BASE": qwen_base,
        "AGENT_HEALTH_MODEL_BASE": qwen_base,
        "PYTHONIOENCODING": "utf-8",
    })
    return subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"), "--data-dir", str(data_dir.resolve()),
         "--port", str(port)],
        cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=env)


def stop_console(proc) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        proc.kill()


def check_route(c: Checker, qwen_base: str, data_dir: Path) -> None:
    print(BAR); print("④ 路由 GET /ai/agent/health（真起 console 子进程）"); print(BAR)
    token = (data_dir / "_mcp_token_never_created").resolve()
    try:
        token.unlink()
    except FileNotFoundError:
        pass
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_console(port, qwen_base, token, data_dir)
    try:
        if not wait_up(base, proc):
            c.ok(False, "console 子进程起不来", "")
            return
        st = fresh_state()
        Fake.state = st

        code, doc, raw = get_json(base + "/ai/agent/health")
        c.ok(code == 200, "默认请求返回 200", str(code))
        c.ok(doc.get("ok") is True and doc.get("failed") == [],
             "默认请求 ok=true、failed=[]", raw[:250])
        c.ok(names_of(doc) == ["版本", "生效模型", "模型参数", "MCP 工具"],
             "默认只查四项配置（探针不出现）", str(names_of(doc)))
        c.ok("generated_at" in doc and "checks" in doc and "failed" in doc,
             "响应带 ok/checks/failed/generated_at", str(sorted(doc)))
        c.ok(st["chat_calls"] == 0,
             "★★ 页面默认请求**没有**碰模型（chat_calls=0）", str(st["chat_calls"]))

        code2, doc2, raw2 = get_json(base + "/ai/agent/health?deep=1")
        c.ok(code2 == 200 and doc2.get("ok") is True
             and "工具调用探针" in names_of(doc2),
             "?deep=1 才跑探针且 ok=true", raw2[:250])
        c.ok(st["chat_calls"] == 1, "?deep=1 真的请求了 1 次模型", str(st["chat_calls"]))

        # 失败场景：仍是 200 + ok=false（页面能显示原因，不会白屏）
        st["version"] = {"version": "2.1.0"}
        code3, doc3, raw3 = get_json(base + "/ai/agent/health")
        c.ok(code3 == 200, "★ 配置异常仍返回 200（不是 500）", str(code3))
        c.ok(doc3.get("ok") is False and doc3.get("failed") == ["版本"],
             "配置异常 → ok=false、failed=[版本]", raw3[:200])

        st2 = fresh_state()
        st2["tools"] = [t for t in st2["tools"] if t["name"] != "lab_cell_summary"]
        Fake.state = st2
        _code, doc4, raw4 = get_json(base + "/ai/agent/health")
        c.ok(doc4.get("failed") == ["MCP 工具"],
             "★ 只剩 MCP 没同步时 failed 只有这一项（页面显示「MCP 未同步」）",
             raw4[:200])

        c.ok(not token.exists(),
             "★ 测试用的 token 文件没有被创建（鉴权保持未启用，不污染环境）", "")
    finally:
        stop_console(proc)

    # 连不上 QwenPaw 的 console：200 + ok=false + unreachable
    dead = f"http://127.0.0.1:{free_port()}"
    port2 = free_port(); base2 = f"http://127.0.0.1:{port2}"
    proc2 = start_console(port2, dead, token, data_dir)
    try:
        if not wait_up(base2, proc2):
            c.ok(False, "第二个 console 子进程起不来", "")
            return
        t0 = time.time()
        code, doc, raw = get_json(base2 + "/ai/agent/health")
        elapsed = time.time() - t0
        c.ok(code == 200, "★★ 连不上 QwenPaw 也返回 200（页面能显示「助手不可达」）",
             str(code))
        c.ok(doc.get("ok") is False and doc.get("unreachable") is True,
             "ok=false 且 unreachable=true", raw[:250])
        c.ok(elapsed < 6.0, "默认接口在短预算内返回（实测 %.2fs）" % elapsed,
             f"{elapsed:.2f}s")
    finally:
        stop_console(proc2)


# ---------------------------------------------------------------------------
# ⑤ 首页静态：元素 / 样式 / 一次性 fetch
# ---------------------------------------------------------------------------
def check_home(c: Checker) -> None:
    print(BAR); print("⑤ 首页状态提示：元素 / 样式 / 只查一次"); print(BAR)
    home = ui_ai.render_ai_home(TMP / "console_data",
                                TMP / "console_share").decode("utf-8")
    body = home[home.index("<body"):]
    js = ui_ai.home_js()
    css = ui_ai.HOME_CSS

    # 元素：空壳 + 默认 hidden（服务端不猜状态）
    c.ok("id='aihealth'" in body, "★ body 里有 #aihealth", "")
    _el = body.split("id='aihealth'", 1)[1].split(">", 1)[0]
    c.ok("class='aihealth'" in body and " role='status'" in _el
         and "aria-live='polite'" in _el,
         "状态元素带 role=status / aria-live（读屏也能知道）", _el[:160])
    c.ok(" hidden" in _el, "★ 默认 hidden（fetch 回来之前不冒充状态）", _el[:120])
    c.ok(body.index("aihero") < body.index("id='aihealth'")
         < body.index("id='aigq'"),
         "★ 位置：标题下方、输入框上方（不新增导航、不改现有布局）", "")

    # 样式只在 HOME_CSS
    c.ok(".aihealth{" in css and ".aihealth[hidden]{display:none}" in css,
         "★ HOME_CSS 有 .aihealth 基础样式与 hidden 兜底", "")
    c.ok(all(f".aihealth.{k}" in css for k in ("ok", "warn", "bad")),
         "★ 三种状态各有配色类（正常/提示/异常）", "")
    c.ok("<div class='aihealth'" not in home.split("</head>", 1)[0],
         "状态元素在 <body>（不是误塞进 head）", "")

    # JS：一次 fetch、无 deep、无轮询
    c.ok(js.count("fetch('/ai/agent/health')") == 1,
         "★ 首页只 fetch 一次 /ai/agent/health", str(js.count("fetch('/ai/agent/health')")))
    c.ok("deep=1" not in js and "?deep" not in js,
         "★★ JS 里没有 deep（工具探针只给运维命令行，不由页面触发）", "")
    c.ok("bad[0] === '体检'" in js,
         "★ 「体检」忙/内部失败 → 显示「助手状态未知」（不误报配置异常）", "")
    c.ok(js.count("aiHealthCheck(") == 2,
         "★ aiHealthCheck 只定义一次、只在加载时调用一次（没有轮询）",
         str(js.count("aiHealthCheck(")))
    _fn = js.split("function aiHealthCheck(){", 1)[-1].split("\n}", 1)[0]
    c.ok("setInterval" not in _fn, "★★ 状态检查函数里没有 setInterval（不轮询）", "")

    # 四句话都在（需求里点名的四种状态）
    for _txt in ("助手正常", "助手配置异常：", "助手不可达", "MCP 未同步",
                 "助手状态未知"):
        c.ok(_txt in js, f"状态文案「{_txt}」在 JS 里", "")
    c.ok("HTTPError" not in js and "URLError" not in js,
         "★ 页面文案里没有 HTTPError/URLError 这类程序词", "")


# ---------------------------------------------------------------------------
# ⑥ 自证：打扫干净（模块常量、console 全局）
# ---------------------------------------------------------------------------
def check_cleanup(c: Checker) -> None:
    print(BAR); print("⑥ 自证：本套测试没有把进程状态改坏"); print(BAR)
    c.ok(agent_health.HTTP_TIMEOUT == _ORIG_HTTP_TIMEOUT,
         "agent_health.HTTP_TIMEOUT 仍是原值", str(agent_health.HTTP_TIMEOUT))
    c.ok(agent_health.PROBE_TIMEOUT == _ORIG_PROBE_TIMEOUT,
         "agent_health.PROBE_TIMEOUT 仍是原值", str(agent_health.PROBE_TIMEOUT))
    # 自证断言真的会红：拿一个必然不成立的条件喂 Checker，它必须记一笔失败。
    # ★ 把这段的打印收走：故意失败的那行不该出现在测试输出里（会被误读成真失败）。
    import contextlib
    import io
    _saved = io.StringIO()
    probe = Checker()
    with contextlib.redirect_stdout(_saved):
        probe.ok(1 == 2, "（自证用，故意失败）")
        probe.ok(1 == 1, "（自证用，故意通过）")
    c.ok(len(probe.failed) == 1 and probe.passed == 1,
         "★ Checker 真能把失败记下来（否则上面全是永远绿的摆设）",
         f"passed={probe.passed}, failed={len(probe.failed)}")


def main() -> int:
    if not (APP_DIR / "console.py").exists():
        print("缺 console.py（本测试要在仓库目录里跑）")
        return 2
    # ★ 用系统临时目录（不往仓库里散测试产物）；跑完删掉。
    data_dir = Path(tempfile.mkdtemp(prefix="observability_test_"))
    token = data_dir / "_mcp_token_never_created"
    try:
        token.unlink()
    except FileNotFoundError:
        pass

    port = free_port()
    srv = start_fake(port)
    base = f"http://127.0.0.1:{port}"
    c = Checker()
    try:
        check_green(c, base)
        check_failures(c, base)
        check_deep(c, base)
        check_route(c, base, data_dir)
        check_home(c)
        check_cleanup(c)
    finally:
        srv.shutdown()
        srv.server_close()
        chat_routes.AGENT_HEALTH_BASE = _ORIG_BASE
        chat_routes.AGENT_HEALTH_MODEL_BASE = _ORIG_MODEL_BASE
        agent_health.HTTP_TIMEOUT = _ORIG_HTTP_TIMEOUT
        agent_health.PROBE_TIMEOUT = _ORIG_PROBE_TIMEOUT
        shutil.rmtree(data_dir, ignore_errors=True)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
