#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent_health.py 的离线测试：起假 QwenPaw + 假模型服务，**不连真机、不碰容器**。

覆盖的故障类型（每一类都是真机上出现过或最可能出现的）：
  · 全绿 → rc=0（并核对探针请求体真的照契约发）
  · 版本不是 2.2.x / 版本字段缺失 → rc=1
  · max_tokens 缺失 / 超 8192 / enable_thinking 不是 true → rc=1
  · MCP 工具列表 502 / 缺一个工具 / 有但未启用 → rc=1
  · 探针 finish_reason=length + 一长串 "!" → rc=1 且提示重建 qwen36 容器
  · 探针正常答话但不调工具 → rc=1（证明这一项不是"看到响应就算过"）
  · --skip-probe 真的**不请求**模型（去数模型服务收到的请求数，不是看输出里有没有字）
  · 连不上 → rc=1、逐项 FAIL、不抛 traceback

为什么用 subprocess 跑真 CLI：退出码与 `PASS/FAIL <层名>：…` 的输出格式本身就是契约，
演示前是照这个输出判断"哪一层坏了"的。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

HERE = ROOT
SCRIPT = APP_DIR / "agent_health.py"
MODEL = "Qwen3.6-35B-A3B-W4A8"
OTHER_MODEL = "Qwen3.8-27B-AWQ-INT4"      # 旧模型，用它证明"优先选 35B"不是碰巧
BASE_URL = ""                              # main() 起完服务后填
_MISSING = object()


# ---------------------------------------------------------------------------
# 假服务：同一端口上既扮 QwenPaw（/api/**）又扮模型（/v1/**）
# ---------------------------------------------------------------------------
def fresh_state() -> dict:
    """每个场景一份全新状态（互不影响）。"""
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
        # 35B 排在后面：默认应选它（按名字偏好），而不是第一个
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
    }


class Fake(BaseHTTPRequestHandler):
    """只实现 agent_health 用到的那五个接口（形状照真服务端）。"""
    state: dict = {}

    def log_message(self, *a):      # 别往测试输出里掺访问日志
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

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
        self._send(s["completion"])


# ---------------------------------------------------------------------------
# 跑真 CLI
# ---------------------------------------------------------------------------
def run_cli(base: str, *args: str) -> tuple[int, str, str]:
    """跑 agent_health.py，返回 (rc, stdout, stderr)。

    PYTHONIOENCODING=utf-8：Windows 上子进程默认按 cp936 写中文，父进程按 UTF-8 读
    会变成乱码 —— 那样断言"输出里有某一层失败"就成了假红/假绿。
    """
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--base", base, "--model-base", base, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180, cwd=str(HERE), env=env)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def scenario(*, args: tuple[str, ...] = (), mutate=None, base: str | None = None):
    """装好状态 → 跑一次 CLI。返回 (rc, 全部输出, stdout, 状态)。"""
    state = fresh_state()
    if mutate:
        mutate(state)
    Fake.state = state
    rc, out, err = run_cli(base or BASE_URL, *args)
    return rc, out + err, out, state


def fail_line(text: str, name: str) -> str:
    """取「FAIL <层名>：…」那一行（断言必须落在失败行上，别被别处的字样蒙过）。"""
    for ln in text.splitlines():
        if ln.startswith("FAIL") and name in ln:
            return ln
    return ""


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


BAR = "=" * 78


# ---------------------------------------------------------------------------
# 场景
# ---------------------------------------------------------------------------
def check_all_green(c: Checker) -> None:
    print(BAR); print("① 全绿：五道检查都过，rc=0"); print(BAR)
    rc, out, _stdout, st = scenario()
    c.ok(rc == 0, "全绿 → rc=0", f"rc={rc}｜{out[-300:]}")
    for line in ("PASS 版本：", "PASS 生效模型：", "PASS 模型参数：",
                 "PASS MCP 工具：", "PASS 工具调用探针："):
        c.ok(line in out, f"★ 输出有「{line}」这一行", out)
    c.ok("通过 5 项，失败 0 项" in out,
         "★ 末尾总结是「通过 5 项，失败 0 项」（少跑任何一项都会红）", out[-300:])
    c.ok(st["chat_calls"] == 1, "探针真的发了 1 次 /v1/chat/completions",
         str(st["chat_calls"]))
    body = st["last_body"] or {}
    tools = body.get("tools") or []
    c.ok(body.get("tool_choice") == "auto" and body.get("max_tokens") == 1024
         and body.get("temperature") == 0
         and tools and tools[0].get("function", {}).get("name") == "lab_cell_summary",
         "★ 探针请求体照契约（tools / tool_choice=auto / max_tokens=1024 / temperature=0）",
         str(body)[:240])
    c.ok(body.get("messages") == [{"role": "user",
                                   "content": "请调用 lab_cell_summary 工具查询 10-1 的容量保持率，不要直接回答。"}],
         "★ 探针消息是必须查数据的问题（不能用‘你好’，否则不调工具也会被误判）",
         str(body.get("messages")))
    c.ok(body.get("model") == MODEL,
         "★ 默认优先选 id 含 Qwen3.6-35B 的模型（不是列表里第一个）", str(body.get("model")))


def check_version(c: Checker) -> None:
    print(BAR); print("② 版本不对 / 字段缺失 → rc=1"); print(BAR)
    rc, out, _o, _s = scenario(mutate=lambda s: s.update(version={"version": "2.1.0"}))
    c.ok(rc == 1, "版本 2.1.0 → rc=1", f"rc={rc}｜{out[-300:]}")
    c.ok("2.1.0" in fail_line(out, "版本"),
         "★ 失败行点名现在的版本号", fail_line(out, "版本"))
    rc, out, _o, _s = scenario(mutate=lambda s: s.update(version={}))
    c.ok(rc == 1 and "version" in fail_line(out, "版本"),
         "版本字段缺失 → rc=1 且说清缺 version", fail_line(out, "版本"))


def check_model_kwargs(c: Checker) -> None:
    print(BAR); print("③ 模型参数：熔断 / 思考参数"); print(BAR)
    rc, out, _o, _s = scenario(
        mutate=lambda s: s["models"][0]["extra_models"][0]["generate_kwargs"].pop("max_tokens"))
    c.ok(rc == 1, "max_tokens 缺失 → rc=1", f"rc={rc}｜{out[-300:]}")
    c.ok("max_tokens" in fail_line(out, "模型参数"),
         "★ 失败行点名 max_tokens（熔断）", fail_line(out, "模型参数"))

    rc, out, _o, _s = scenario(
        mutate=lambda s: s["models"][0]["extra_models"][0]["generate_kwargs"]
        .update(max_tokens=16384))
    c.ok(rc == 1 and "max_tokens=16384" in fail_line(out, "模型参数"),
         "max_tokens=16384（超 8192）→ rc=1 并报出该值", fail_line(out, "模型参数"))

    def thinking_off(s):
        s["models"][0]["extra_models"][0]["generate_kwargs"]["extra_body"][
            "chat_template_kwargs"]["enable_thinking"] = False
    rc, out, _o, _s = scenario(mutate=thinking_off)
    c.ok(rc == 1 and "enable_thinking" in fail_line(out, "模型参数"),
         "enable_thinking=false → rc=1（当前要求开启 Qwen3.6 思考）",
         fail_line(out, "模型参数"))

    rc, out, _o, _s = scenario(
        mutate=lambda s: s["models"][0]["extra_models"][0].pop("generate_kwargs"))
    c.ok(rc == 1 and "generate_kwargs" in fail_line(out, "模型参数"),
         "generate_kwargs 整个丢了 → rc=1（容器重建后最常见）", fail_line(out, "模型参数"))


def check_agents(c: Checker) -> None:
    print(BAR); print("④ 找不到 agent / active_model 空 → 两项各自报失败"); print(BAR)
    rc, out, _o, _s = scenario(
        mutate=lambda s: s.update(agents=[{"id": "other",
                                           "active_model": {"provider_id": "x", "model": "y"}}]))
    c.ok(rc == 1, "没有 id=default 的 agent → rc=1", f"rc={rc}")
    c.ok("other" in fail_line(out, "生效模型"), "★ 失败行列出实际有哪些 agent",
         fail_line(out, "生效模型"))
    c.ok("上一步没拿到生效模型" in fail_line(out, "模型参数"),
         "★ 第二项不会被跳过：它自己报「上一步没拿到生效模型」",
         fail_line(out, "模型参数"))


def check_mcp(c: Checker) -> None:
    print(BAR); print("⑤ MCP 工具：502 / 缺一个 / 未启用"); print(BAR)
    rc, out, _o, _s = scenario(mutate=lambda s: s.update(tools_code=502))
    c.ok(rc == 1 and "502" in fail_line(out, "MCP 工具"),
         "工具列表 502 → rc=1 并报 HTTP 502", fail_line(out, "MCP 工具"))

    rc, out, _o, _s = scenario(
        mutate=lambda s: s.update(tools=[t for t in s["tools"]
                                         if t["name"] != "lab_cell_summary"]))
    line = fail_line(out, "MCP 工具")
    c.ok(rc == 1 and "lab_cell_summary" in line,
         "★ 缺一个必需工具 → rc=1 且点名缺的那个（断在失败行上，不被探针里的同名字样蒙过）",
         line)

    def disable_one(s):
        s["tools"][0]["enabled"] = False
    rc, out, _o, _s = scenario(mutate=disable_one)
    line = fail_line(out, "MCP 工具")
    c.ok(rc == 1 and "未启用" in line and "lab_list_datasets" in line,
         "工具在但 enabled=false → rc=1 且说「有但未启用」", line)


def check_probe(c: Checker) -> None:
    print(BAR); print("⑥ 探针：退化 / 正常答话但不调工具"); print(BAR)
    degenerate = {"choices": [{"finish_reason": "length",
                               "message": {"role": "assistant", "content": "!" * 80}}]}
    rc, out, _o, _s = scenario(
        mutate=lambda s: s.update(completion=degenerate))
    line = fail_line(out, "工具调用探针")
    c.ok(rc == 1, "finish_reason=length + 一长串 ! → rc=1", f"rc={rc}")
    c.ok("退化" in line and "qwen36" in line,
         "★★ 失败行明确提示「模型工具调用路径退化，需重建 qwen36 容器」", line)

    polite = {"choices": [{"finish_reason": "stop",
                           "message": {"role": "assistant", "content": "你好！有什么可以帮你？"}}]}
    rc, out, _o, _s = scenario(mutate=lambda s: s.update(completion=polite))
    line = fail_line(out, "工具调用探针")
    c.ok(rc == 1 and "没走工具调用路径" in line,
         "★ 正常答话但不调工具 → rc=1（这一项不是「有响应就算过」）", line)


def check_skip_probe(c: Checker) -> None:
    print(BAR); print("⑦ --skip-probe：不打扰模型也能过"); print(BAR)
    rc, out, _o, st = scenario(args=("--skip-probe",))
    c.ok(rc == 0, "--skip-probe 其余正常 → rc=0", f"rc={rc}｜{out[-300:]}")
    c.ok("通过 4 项，失败 0 项" in out,
         "★ 总结是 4 项（跳过的那项不计数、也不冒充通过）", out[-300:])
    c.ok("SKIP 工具调用探针：" in out and "PASS 工具调用探针" not in out,
         "★ 输出里是 SKIP 那一行，没有 PASS 探针", out)
    c.ok(st["chat_calls"] == 0,
         "★★ 模型服务收到的请求数真的是 0（不是只在输出上不写）", str(st["chat_calls"]))


def check_json_and_model(c: Checker) -> None:
    print(BAR); print("⑧ --json 与 --model"); print(BAR)
    rc, _out, stdout, _s = scenario(args=("--json",))
    try:
        doc = json.loads(stdout)
    except ValueError:
        doc = None
    c.ok(rc == 0 and isinstance(doc, dict) and doc.get("ok") is True,
         "全绿 --json → rc=0，stdout 是合法 JSON 且 ok=true",
         (stdout or "")[:200])
    names = [x.get("name") for x in (doc or {}).get("checks") or []]
    c.ok(names == ["版本", "生效模型", "模型参数", "MCP 工具", "工具调用探针"],
         "★ JSON 里五道检查齐全且顺序固定", str(names))

    rc, _out, stdout, _s = scenario(args=("--json",),
                                    mutate=lambda s: s.update(version={"version": "1.0.0"}))
    try:
        bad = json.loads(stdout)
    except ValueError:
        bad = {}
    ver = next((x for x in bad.get("checks") or [] if x.get("name") == "版本"), {})
    c.ok(rc == 1 and bad.get("ok") is False and ver.get("ok") is False,
         "失败 --json → rc=1、ok=false、版本项 ok=false",
         str(bad)[:200])

    rc, _out, _std, st = scenario(args=("--model", OTHER_MODEL))
    c.ok(rc == 0 and (st["last_body"] or {}).get("model") == OTHER_MODEL,
         "--model 指定哪个就用哪个", str((st["last_body"] or {}).get("model")))


def check_dead(c: Checker) -> None:
    print(BAR); print("⑨ 连不上：说人话、不抛 traceback"); print(BAR)
    rc, out, _o, _s = scenario(base="http://127.0.0.1:1")
    c.ok(rc == 1, "连不上 → rc=1", f"rc={rc}")
    c.ok("连不上" in fail_line(out, "版本"), "★ 失败行写「连不上」+ 地址",
         fail_line(out, "版本"))
    c.ok("Traceback" not in out, "★ 没有 traceback（体检工具自己不许崩）", out[-300:])
    c.ok(out.count("FAIL ") >= 5,
         "★ 五道检查各自报一行（不是第一项失败就停）", str(out.count("FAIL ")))


def check_required_tools(c: Checker) -> None:
    print(BAR); print("⑩ 必需工具名：来自工具表，导不进来才回退"); print(BAR)
    import agent_health
    import mcp_actions
    c.ok(agent_health.required_tools() == [str(n) for n in mcp_actions.tool_names()],
         "★ 必需工具名就是 mcp_actions.tool_names()（唯一真相在代码里）",
         str(agent_health.required_tools()))
    saved = sys.modules.get("mcp_actions", _MISSING)
    sys.modules["mcp_actions"] = None          # 让 import 抛 ImportError
    try:
        got = agent_health.required_tools()
    finally:
        if saved is _MISSING:
            sys.modules.pop("mcp_actions", None)
        else:
            sys.modules["mcp_actions"] = saved
    c.ok(got == list(agent_health.FALLBACK_TOOLS),
         "mcp_actions 导不进来 → 回退三个名字（体检工具要坏了也能说话）", str(got))
    c.ok(agent_health.degenerate_text("!" * 20)
         and not agent_health.degenerate_text("你好，我在。"),
         "退化判据：一长串 ! 判退化、正常中文不判（与 agent_client 同口径）")


def main() -> int:
    global BASE_URL
    if not SCRIPT.exists():
        print(f"缺文件：{SCRIPT}")
        return 1
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)      # 随机空闲端口，不占真机
    BASE_URL = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(BAR)
    print(f"agent_health.py 离线测试（假 QwenPaw + 假模型：{BASE_URL}）")
    print(BAR)
    c = Checker()
    try:
        check_all_green(c)
        check_version(c)
        check_model_kwargs(c)
        check_agents(c)
        check_mcp(c)
        check_probe(c)
        check_skip_probe(c)
        check_json_and_model(c)
        check_dead(c)
        check_required_tools(c)
    finally:
        srv.shutdown()
        srv.server_close()
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
