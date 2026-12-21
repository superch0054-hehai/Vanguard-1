#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模型参数收敛（`模型运维/模型参数同步.py`）+ service.sh 启动收敛的离线测试。

为什么必须有它：那份配置是 QwenPaw 的**运行时状态**，丢了的症状是"对话满屏感叹号、
报告卡 20 分钟"—— 看到这些症状没人会想到"某个字段被重置了"。而收敛脚本自己再错一次
（读错层、PUT 形状不对、把失败当成功），症状一模一样、只是永远不会好。所以：

  · 用**假 QwenPaw**（stdlib http.server，形状照 AGENTS 记的真机口径）端到端跑
    `--check` / `--apply` / `--wait-seconds` / `--json`；
  · `service.sh` **只读文件做静态断言**（绝不执行它 —— 它会真的去起采集/控制台）。

    python3 selftest_agent_config.py
"""

import contextlib
import copy
import importlib.util
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

HERE = ROOT
SYNC_PY = MODEL_OPS_DIR / "模型参数同步.py"
SERVICE_SH = SCRIPTS_DIR / "service.sh"
BAR = "=" * 66

# 假服务的模型身份（真机就是这个；别改成一串占位符 —— 用例要照真机形状写）
PROVIDER = "openai-custom"
MODEL_ID = "Qwen4-35B-A3B-W4A8-E8H8"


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
            print("  失败：" + f)
        return 1 if self.failed else 0


# ---------------------------------------------------------------------------
# 把被测脚本当模块加载（目录名是中文，不能直接 import；同时不留 __pycache__）
# ---------------------------------------------------------------------------
def load_sync_module():
    spec = importlib.util.spec_from_file_location("model_param_sync_under_test", SYNC_PY)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"加载不了 {SYNC_PY}")
    mod = importlib.util.module_from_spec(spec)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    return mod


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass        # 不往测试输出里喷 traceback（连接被我们故意打断时会走到这）


class FakePaw:
    """假 QwenPaw：只实现本脚本用到的三个接口，形状照真机（AGENTS 记的口径）。

    ★ 两个"照抄真机"的细节（编形状会让用例全绿而真机坏）：
      ① provider 顶层也有一个 `generate_kwargs`，而且一直是 `{}`；
         真正的值在 `extra_models[]` 那一项里 —— 读错层必须被用例抓住；
      ② `active_model` 是 `provider_id/model_id` 一整串（要按第一个斜杠切）。
      ③ `max_input_length` / `max_input_length_configured` 也在 `extra_models[]`
         那一项里；PUT 顶层带 max_input_length 时服务端把 configured 标成 true。
    """

    def __init__(self, ms):
        self.ms = ms
        self.lock = threading.Lock()
        self.reset()
        self.srv = _QuietServer(("127.0.0.1", 0), self._make_handler())
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    # ---- 每个用例前重置（不用重起服务器） ----
    def reset(self, gk=None, overrides=None, active_model=None,
              fail_agents=0, put_status=200, ignore_put=False,
              max_input_length=102400, max_input_length_configured=True):
        with self.lock:
            self.gk = copy.deepcopy(gk if gk is not None
                                    else self.ms.expected_generate_kwargs())
            self.overrides = (list(self.ms.EXPECTED_CONFIG_OVERRIDES)
                              if overrides is None else list(overrides))
            self.active_model = (f"{PROVIDER}/{MODEL_ID}" if active_model is None
                                 else active_model)
            self.fail_agents = fail_agents    # 前 N 次 GET /api/agents 返 500
            self.put_status = put_status      # 非 200 = 下发被拒（422/400 那种）
            self.ignore_put = ignore_put      # 收下 PUT 但不生效（模拟"读回不一致"）
            # ★ 真实根因：值 102400 但 configured=False 时会被 qwen3.8 的 1M 目录覆盖
            self.max_input_length = max_input_length
            self.max_input_length_configured = max_input_length_configured
            self.puts: list[dict] = []
            self.agents_gets = 0
            self.models_gets = 0

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    # ---- 路由 ----
    def _make_handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"     # 简单：不用处理 keep-alive

            def log_message(self, *args):
                pass

            def _send(self, obj, code=200):
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                return json.loads(raw.decode("utf-8")) if raw.strip() else {}

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/api/agents":
                    with fake.lock:
                        fake.agents_gets += 1
                        if fake.fail_agents > 0:
                            fake.fail_agents -= 1
                            self._send({"detail": "still starting up"}, 500)
                            return
                        self._send([
                            {"id": "default", "name": "默认助手",
                             "active_model": fake.active_model},
                            {"id": "other", "name": "另一个助手", "active_model": ""},
                        ])
                elif path == "/api/models":
                    with fake.lock:
                        fake.models_gets += 1
                        # ★ provider 顶层这个槽位一直是 {}：读它就等于没读到
                        self._send([{
                            "id": PROVIDER, "name": "本地模型",
                            "generate_kwargs": {},
                            "extra_models": [{
                                "id": MODEL_ID,
                                "generate_kwargs": copy.deepcopy(fake.gk),
                                "config_overrides": list(fake.overrides),
                                "max_input_length": fake.max_input_length,
                                "max_input_length_configured":
                                    fake.max_input_length_configured,
                            }],
                        }])
                else:
                    self._send({"detail": "not found"}, 404)

            def do_PUT(self):
                path = self.path.split("?", 1)[0]
                body = self._body()
                expected = f"/api/models/{PROVIDER}/models/{MODEL_ID}/config"
                if path != expected:
                    self._send({"detail": "not found", "path": path}, 404)
                    return
                with fake.lock:
                    fake.puts.append(body)
                    if fake.put_status != 200:
                        self._send({"detail": "invalid generate_kwargs",
                                    "errors": ["max_tokens out of range"]},
                                   fake.put_status)
                        return
                    if not fake.ignore_put:
                        fake.gk = copy.deepcopy(body.get("generate_kwargs") or {})
                        fake.overrides = list(body.get("config_overrides") or [])
                        # 真实接口：顶层带了 max_input_length 才会标 configured=True
                        if "max_input_length" in body:
                            fake.max_input_length = body["max_input_length"]
                            fake.max_input_length_configured = True
                    self._send({"ok": True})

        return Handler


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def run_sync(ms, *args):
    """在进程内跑 main()，stdout / stderr 分开收（--json 时要单独看 stdout）。"""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ms.main(list(args))
    return rc, out.getvalue(), err.getvalue()


def drift_lines(text: str) -> list[str]:
    """取输出里"   · …"那几行（逐项漂移）。"""
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith("·")]


def closed_port() -> int:
    """挑一个刚释放的端口（连上去会立刻被拒）—— 用它模拟"QwenPaw 没起来"。"""
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


# ---------------------------------------------------------------------------
# ① 期望值是模块常量（单一出处）
# ---------------------------------------------------------------------------
def test_constants(c: Checker, ms) -> None:
    print(BAR); print("① 期望值写成模块常量（单一出处）"); print(BAR)
    c.ok(ms.MAX_TOKENS == 4096, "max_tokens = 4096（思考模式防截断）", str(ms.MAX_TOKENS))
    c.ok(ms.MAX_INPUT_LENGTH == 102400,
         "max_input_length = 102400（与 vLLM --max-model-len 对齐）",
         str(ms.MAX_INPUT_LENGTH))
    c.ok(ms.THINKING is True, "enable_thinking = true（开启 Qwen4 思考）", repr(ms.THINKING))
    c.ok(ms.REASONING_EFFORT == "low", "reasoning_effort = low", repr(ms.REASONING_EFFORT))
    c.ok(ms.TEMPERATURE == 0.2, "temperature = 0.2", repr(ms.TEMPERATURE))
    c.ok(ms.EXPECTED_CONFIG_OVERRIDES == ["generate_kwargs"],
         "config_overrides 含 generate_kwargs", str(ms.EXPECTED_CONFIG_OVERRIDES))

    body = ms.expected_put_body()
    c.ok(set(body) == {"generate_kwargs", "config_overrides", "max_input_length"},
         "★ PUT body 顶层三个键（形状照 AGENTS 记的接口）", str(list(body)))
    c.ok(body.get("generate_kwargs") == {
        "extra_body": {"chat_template_kwargs": {
            "enable_thinking": True, "reasoning_effort": "low"}},
        "temperature": 0.2, "max_tokens": 4096},
        "PUT body 的 generate_kwargs 就是期望值", str(body.get("generate_kwargs")))
    c.ok(body.get("max_input_length") == 102400,
         "★ PUT body 顶层带 max_input_length=102400（显式压过 qwen3.8 的 1M 目录）",
         str(body.get("max_input_length")))
    c.ok("max_input_length=102400" in ms._expected_brief(),
         "★ 期望值简述里写了 max_input_length", ms._expected_brief())

    # ★ 单一出处的反证：改常量 → 下发值与比较都跟着变。
    #   如果期望值散落在别处（第二份写死的 1024），这两条会当场红。
    old = ms.MAX_TOKENS
    try:
        ms.MAX_TOKENS = 777
        c.ok(ms.expected_generate_kwargs()["max_tokens"] == 777,
             "★ 改常量 MAX_TOKENS → 下发值跟着变（没有第二份写死的数）",
             str(ms.expected_generate_kwargs()))
        state = {
            "generate_kwargs": {
                "max_tokens": 4096,
                "temperature": ms.TEMPERATURE,
                "extra_body": {"chat_template_kwargs": {
                    "enable_thinking": ms.THINKING,
                    "reasoning_effort": ms.REASONING_EFFORT}},
            },
            "config_overrides": ["generate_kwargs"],
            "max_input_length": ms.MAX_INPUT_LENGTH,
            "max_input_length_configured": True,
        }
        bad = ms.drift_items(state)
        c.ok(len(bad) == 1 and "777" in bad[0],
             "★ 改常量 → 比较也认新值（否则检查与下发会自相矛盾）", str(bad))
        brief = ms._actual_brief(state)
        c.ok("max_input_length=102400" in brief and "configured=true" in brief,
             "★ 当前值简述里写了 max_input_length / configured", brief)
    finally:
        ms.MAX_TOKENS = old


# ---------------------------------------------------------------------------
# ② --check：一致 + 四种漂移
# ---------------------------------------------------------------------------
def test_check(c: Checker, ms, fake: FakePaw) -> None:
    print(BAR); print("② --check：一致全绿 / 每种漂移都说得清"); print(BAR)

    fake.reset()
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 0, "全部一致 → rc=0", out[-200:])
    c.ok("一致" in out, "输出里说清一致")
    c.ok(fake.puts == [], "★ --check 一个写请求都不发（只读）")
    c.ok("max_tokens=4096" in out and "enable_thinking=true" in out
         and "reasoning_effort" in out and "low" in out,
         "★ 读的是 extra_models[] 那一项（provider 顶层那个 {} 不算数）", out[-240:])

    # ① max_tokens 漂移（退化熔断没了 —— 2026-10-26 那条占槽 20 分钟的事故）
    gk = ms.expected_generate_kwargs()
    gk["max_tokens"] = 2048
    fake.reset(gk=gk)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1, "max_tokens=2048 → rc=1", out[-160:])
    lines = drift_lines(out)
    c.ok(any("max_tokens" in x and "2048" in x and "4096" in x for x in lines),
         "★ 逐项打印，且写出「现在 / 应为」两个值", str(lines))

    # ② 思考没开（被改成 false）
    gk = ms.expected_generate_kwargs()
    gk["extra_body"]["chat_template_kwargs"]["enable_thinking"] = False
    fake.reset(gk=gk)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1, "enable_thinking=false → rc=1", out[-160:])
    c.ok(any("enable_thinking" in x for x in drift_lines(out)),
         "★ 指出的是 enable_thinking 这一项", str(drift_lines(out)))

    # ②' reasoning_effort 漂移（不是 low）
    gk = ms.expected_generate_kwargs()
    gk["extra_body"]["chat_template_kwargs"]["reasoning_effort"] = "high"
    fake.reset(gk=gk)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1 and any("reasoning_effort" in x and "high" in x and "low" in x
                         for x in drift_lines(out)),
         "reasoning_effort=high → rc=1 且指出应为 low", out[-200:])

    # ③ temperature 漂移
    gk = ms.expected_generate_kwargs()
    gk["temperature"] = 0.9
    fake.reset(gk=gk)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1, "temperature=0.9 → rc=1", out[-160:])
    c.ok(any("temperature" in x and "0.9" in x for x in drift_lines(out)),
         "★ temperature 的现在值写出来了", str(drift_lines(out)))

    # ④ config_overrides 里没列 generate_kwargs（列不出来它可能不生效）
    fake.reset(overrides=[])
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1, "config_overrides=[] → rc=1", out[-160:])
    c.ok(any("config_overrides" in x and "generate_kwargs" in x
             for x in drift_lines(out)),
         "★ 指出 config_overrides 缺 generate_kwargs", str(drift_lines(out)))

    # ⑤ 真实根因：值对但 configured=False → 漂移（会被 qwen3.8 目录的 1M 覆盖）
    fake.reset(max_input_length=102400, max_input_length_configured=False)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1, "max_input_length=102400 但 configured=False → rc=1", out[-200:])
    _lines = drift_lines(out)
    c.ok(any("max_input_length" in x and "102400" in x and "configured=false" in x
             and "1M" in x for x in _lines),
         "★ 说清「值虽对但没显式配置，会被 qwen3.8 目录的 1M 覆盖」", str(_lines))

    fake.reset(max_input_length=1_000_000, max_input_length_configured=True)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1, "max_input_length=1000000 → rc=1", out[-200:])
    _lines = drift_lines(out)
    c.ok(any("max_input_length" in x and "1000000" in x and "102400" in x
             for x in _lines),
         "★ 目录覆盖成 1M 时打印「现在 / 应为」", str(_lines))

    fake.reset(max_input_length=102400, max_input_length_configured=True)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 0, "max_input_length=102400 且 configured=True → rc=0", out[-160:])
    c.ok(not any("max_input_length" in x for x in drift_lines(out)),
         "★ 值对且显式配置 → 不再报这一项", str(drift_lines(out)))

    # ⑥ 这些键全缺 → 三项都报（不许静默当一致）
    fake.reset(gk={}, overrides=["generate_kwargs"])
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 1 and len(drift_lines(out)) == 4,
         "★ generate_kwargs 为空 → max_tokens/思考/思考强度/temperature 四项都报", str(drift_lines(out)))


# ---------------------------------------------------------------------------
# ③ --apply：PUT 形状 + 回读校验
# ---------------------------------------------------------------------------
def test_apply(c: Checker, ms, fake: FakePaw) -> None:
    print(BAR); print("③ --apply：PUT body 形状 + PUT 后重新 GET 校验"); print(BAR)

    gk = ms.expected_generate_kwargs()
    gk["max_tokens"] = 2048
    gk["temperature"] = 0.9
    gk["extra_body"]["chat_template_kwargs"]["reasoning_effort"] = "high"
    fake.reset(gk=gk, overrides=[],
               max_input_length=1_000_000, max_input_length_configured=False)

    rc, out, _ = run_sync(ms, "--base", fake.base, "--apply")
    c.ok(rc == 0, "下发后回读一致 → rc=0", out[-280:])
    c.ok(len(fake.puts) == 1, "只发了一次 PUT", str(len(fake.puts)))

    body = fake.puts[0] if fake.puts else {}
    c.ok(body.get("generate_kwargs") == ms.expected_generate_kwargs(),
         "★ PUT body 的 generate_kwargs 是期望值（含 extra_body 关思考）",
         str(body.get("generate_kwargs")))
    c.ok(body.get("config_overrides") == ["generate_kwargs"],
         "★ PUT body 的 config_overrides = ['generate_kwargs']",
         str(body.get("config_overrides")))
    c.ok(body.get("max_input_length") == 102400,
         "★ PUT body 顶层带 max_input_length=102400", str(body.get("max_input_length")))
    c.ok(fake.gk == ms.expected_generate_kwargs(),
         "服务端收到的就是期望值（不是夹带了别的键）", str(fake.gk))
    c.ok(fake.overrides == ["generate_kwargs"],
         "服务端收到的 config_overrides 也对了", str(fake.overrides))
    c.ok(fake.max_input_length == 102400 and fake.max_input_length_configured is True,
         "★ 回读：max_input_length=102400 且 configured=True（收敛成功）",
         f"{fake.max_input_length}/{fake.max_input_length_configured}")
    c.ok("configured=true" in out,
         "★ 回读输出里写明 configured=true（不是只看数值）", out[-320:])
    c.ok(f"PUT /api/models/{PROVIDER}/models/{MODEL_ID}/config" in out,
         "下发路径与 AGENTS 记的一致", out[-320:])
    c.ok("已生效" in out, "输出里说了已生效")
    c.ok(fake.models_gets >= 2,
         "★ PUT 之后**重新 GET 读回**校验（不是只看 PUT 的返回值）",
         str(fake.models_gets))


# ---------------------------------------------------------------------------
# ④ --apply 后读回不一致 → rc=1
# ---------------------------------------------------------------------------
def test_apply_mismatch(c: Checker, ms, fake: FakePaw) -> None:
    print(BAR); print("④ --apply 后读回不一致 → rc=1（不假装成功）"); print(BAR)

    fake.reset(gk={"max_tokens": 2048}, overrides=[], ignore_put=True)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--apply")
    c.ok(rc == 1, "★ rc=1（接口没坏、是配置没落地 —— 不能报 2 更不能报 0）", out[-260:])
    c.ok(len(fake.puts) == 1, "PUT 确实发过（不是没试就放弃）", str(len(fake.puts)))
    c.ok("回读仍不一致" in out, "输出里说清了「下发后回读仍不一致」", out[-300:])
    c.ok(any("max_tokens" in x for x in drift_lines(out)),
         "★ 不一致的项逐条列出来（人照着就能修）", str(drift_lines(out))[-200:])


# ---------------------------------------------------------------------------
# ⑤ --wait-seconds：QwenPaw 起得比我们晚
# ---------------------------------------------------------------------------
def test_wait(c: Checker, ms, fake: FakePaw) -> None:
    print(BAR); print("⑤ --wait-seconds：前两次 500、第三次成功 → rc=0"); print(BAR)

    fake.reset(fail_agents=2)
    t0 = time.monotonic()
    rc, out, err = run_sync(ms, "--base", fake.base, "--check", "--wait-seconds", "2")
    elapsed = time.monotonic() - t0
    c.ok(rc == 0, "★ 等到第三次读成功 → rc=0", (out + err)[-240:])
    c.ok(fake.agents_gets == 3,
         "★ 正好读了 3 次 /api/agents（两次 500 + 一次成功）", str(fake.agents_gets))
    c.ok(elapsed < 1.5,
         "★ 重试间隔可注入（测试里调成 0.01 秒，不是真睡 2 秒×2）",
         f"{elapsed:.2f}s")

    # 窗口内一直读不到 → 失败（不是无限重试）
    fake.reset(fail_agents=10 ** 9)
    t0 = time.monotonic()
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check",
                          "--wait-seconds", "0.6", "--json")
    elapsed = time.monotonic() - t0
    c.ok(rc == 2, "★ 窗口内一直读不到 → rc=2（超时是失败，不是「漂移」）", out[-240:])
    obj = json.loads(out)
    c.ok("等了" in (obj.get("error") or ""),
         "错误里说了等了多久 + 最后一次错在哪", str(obj)[:240])
    c.ok(obj["reads"] >= 2 and obj["waited_s"] >= 0.5,
         "★ 超时也报「读了几次 / 等了多久」（排查时不用猜）", str(obj)[:200])
    c.ok(elapsed < 3.0, "没有无限重试（约 0.6 秒的窗口）", f"{elapsed:.2f}s")


# ---------------------------------------------------------------------------
# ⑥ --json：给程序读
# ---------------------------------------------------------------------------
def test_json(c: Checker, ms, fake: FakePaw) -> None:
    print(BAR); print("⑥ --json：结构化结果（stdout 只有那一个对象）"); print(BAR)

    fake.reset()
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check", "--json")
    c.ok(rc == 0, "一致 → rc=0", out[-160:])
    try:
        obj = json.loads(out)
        parsed = True
    except json.JSONDecodeError as exc:
        obj, parsed = None, False
        c.ok(False, "★ --json 的 stdout 就是纯 JSON（没有混人话）", str(exc))
    if parsed:
        c.ok(True, "★ --json 的 stdout 就是纯 JSON（没有混人话）")
        c.ok(obj["ok"] is True and obj["drift"] == [],
             "ok / drift 与实际情况一致", str(obj)[:200])
        c.ok(obj["provider_id"] == PROVIDER and obj["model_id"] == MODEL_ID,
             "结果里带上 provider / model（排查与合并都认这两项）", str(obj)[:200])
        c.ok(obj["actual"]["max_input_length"] == 102400
             and obj["actual"]["max_input_length_configured"] is True,
             "★ actual 里带 max_input_length / configured（回读口径可程序化消费）",
             str(obj.get("actual"))[:200])
        c.ok(obj["action"] == "check", "action=check", str(obj.get("action")))

    # 漂移时：ok=false，逐项在 drift 里
    fake.reset(gk={"max_tokens": 1}, overrides=[])
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check", "--json")
    c.ok(rc == 1, "漂移 → rc=1", out[-160:])
    obj = json.loads(out)
    c.ok(obj["ok"] is False and len(obj["drift"]) >= 2,
         "★ 漂移逐项在 drift 里（程序能直接消费）", str(obj["drift"]))

    # apply 时：applied=true / verify_drift 空
    fake.reset(gk={"max_tokens": 8}, overrides=[])
    rc, out, _ = run_sync(ms, "--base", fake.base, "--apply", "--json")
    obj = json.loads(out)
    c.ok(rc == 0 and obj["applied"] is True and obj["verify_drift"] == [],
         "★ --apply --json：applied=true / verify_drift 空", str(obj)[:220])

    # 连不上时也要结构化（调用方不必解析人话）
    rc, out, _ = run_sync(ms, "--base",
                          f"http://127.0.0.1:{closed_port()}", "--check", "--json")
    c.ok(rc == 2, "连不上 → rc=2", out[-160:])
    obj = json.loads(out)
    c.ok(obj["ok"] is False and bool(obj["error"]),
         "★ 错误也在 JSON 里（error 非空，不是抛异常）", str(obj)[:200])


# ---------------------------------------------------------------------------
# ⑦ 错误一律人话；HTTP 4xx 打印响应体
# ---------------------------------------------------------------------------
def test_errors(c: Checker, ms, fake: FakePaw) -> None:
    print(BAR); print("⑦ 错误说人话（无 traceback）；HTTP 4xx 打印响应体原文"); print(BAR)

    rc, out, _ = run_sync(ms, "--base",
                          f"http://127.0.0.1:{closed_port()}", "--check")
    c.ok(rc == 2, "连不上 → rc=2", out[-160:])
    c.ok("连不上" in out, "说清是连不上", out[-160:])
    c.ok("Traceback" not in out, "★ 没有 traceback", out[-160:])

    # active_model 空着（模型还没挂上）—— 别写成"漂移"
    fake.reset(active_model="")
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 2, "active_model 为空 → rc=2", out[-160:])
    c.ok("active_model" in out, "说清是 active_model 空着", out[-160:])

    # 防御：接口哪天把 active_model 改成对象形状，认得出来就别把收敛搞挂
    fake.reset(active_model={"provider_id": PROVIDER, "model_id": MODEL_ID})
    rc, out, _ = run_sync(ms, "--base", fake.base, "--check")
    c.ok(rc == 0, "active_model 是对象形状也认得出 provider/model（防御）", out[-200:])

    # 下发被拒（422）：必须把响应体原文打出来 —— 接口形状变了要知道变了哪
    fake.reset(gk={"max_tokens": 2}, overrides=[], put_status=422)
    rc, out, _ = run_sync(ms, "--base", fake.base, "--apply")
    c.ok(rc == 2, "PUT 422 → rc=2（不静默成功）", out[-240:])
    c.ok("HTTP 422" in out, "输出了 HTTP 422", out[-260:])
    c.ok("invalid generate_kwargs" in out,
         "★ 打印了响应体原文（否则只知道「没成」，不知道「为什么」）", out[-260:])
    c.ok("Traceback" not in out, "★ 没有 traceback", out[-200:])


def _sync_inside_console_guard(text: str) -> bool:
    """`start_agent_config_sync` 是不是写在 `if start_console; then … fi` 里面。

    不用一行正则：中间允许有注释行，但不许跨过那个 `fi`（跨过了就等于"控制台失败也收敛"）。
    """
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if re.match(r"\s*if\s+start_console\b", ln):
            for nxt in lines[i + 1:]:
                s = nxt.strip()
                if s == "fi":
                    return False
                if s == "start_agent_config_sync":
                    return True
            return False
    return False


# ---------------------------------------------------------------------------
# ⑧ service.sh：静态检查（只读文件，绝不执行）
# ---------------------------------------------------------------------------
def test_service_sh(c: Checker) -> None:
    print(BAR); print("⑧ service.sh：后台收敛调用 + pidfile 防重（只读文件）"); print(BAR)

    raw = SERVICE_SH.read_bytes()
    text = raw.decode("utf-8")

    c.ok(b"\r\n" not in raw, "★ service.sh 是 LF 行尾（CRLF 的 .sh 会安静地崩）",
         "CRLF %d 处" % raw.count(b"\r\n"))
    c.ok(text.startswith("#!/usr/bin/env bash"), "shebang 还在（没被写坏）")

    # 变量与路径
    c.ok('STARTUP_SYNC_PIDFILE="$RUNTIME/run/startup_sync.pid"' in text,
         "pidfile = $RUNTIME/run/startup_sync.pid（防重就是靠它）")
    c.ok('STARTUP_SYNC_LOG="$RUNTIME/logs/startup_sync.log"' in text,
         "输出追加到 $RUNTIME/logs/startup_sync.log")

    # 两段收敛动作
    c.ok(re.search(r'"\$PY"\s+"\$APP/mcp_sync\.py"\s+--apply', text) is not None,
         "第一段：mcp_sync.py --apply（工具注册 / 白名单 / 策略）")
    c.ok("-ge \"$STARTUP_SYNC_WAIT\"" in text and "sleep 2" in text,
         "mcp_sync 失败按 STARTUP_SYNC_WAIT 重试、间隔 2 秒")
    c.ok(re.search(r'"\$PY"\s+"\$MODEL_OPS/模型参数同步\.py"\s+--apply', text) is not None,
         "第二段：model_ops/模型参数同步.py --apply")
    c.ok('--wait-seconds "$STARTUP_SYNC_WAIT"' in text,
         "模型参数同步带 --wait-seconds（QwenPaw 可能还没起来）")

    # 后台、不阻塞
    launch = [ln for ln in text.splitlines() if "setsid" in ln and "_startup_sync" in ln]
    c.ok(len(launch) == 1, "★ 启动收敛是一行后台调用（好审、好静态检查）",
         str(launch)[:200])
    line = launch[0] if launch else ""
    c.ok("nohup" in line, "nohup（SSH 断了也不受影响）")
    c.ok(line.rstrip().endswith("&"),
         "★ 末尾是 & —— 后台运行，绝不阻塞 start", line[-50:])
    c.ok('>> "$STARTUP_SYNC_LOG" 2>&1 < /dev/null' in line,
         "stdout/stderr 全进日志、stdin 断开（后台进程的标准三件套）")

    # 防重
    c.ok("startup_sync_running()" in text, "有 startup_sync_running（防重判据）")
    c.ok("if startup_sync_running; then" in text,
         "★ 已在跑就跳过（restart 不会叠两个收敛进程）")
    c.ok("kill -0" in text, "判活用 kill -0（不按名字批量匹配）")

    # 时机与入口
    c.ok(_sync_inside_console_guard(text),
         "★ 收敛在 start_console 成功之后才起（控制台优先）")
    c.ok("_startup_sync) startup_sync_body ;;" in text,
         "内部命令 _startup_sync 有分支（后台进程就是这么进来的）")

    # 现有命令没被动过
    for cmd in ("start)", "stop)", "restart)", "status)", "log)", "tail)", "web)"):
        c.ok(cmd in text, "case 分支 %s 还在（没动现有行为）" % cmd)
    c.ok('echo "用法：$0 {start|stop|restart|status|log|tail|web}"' in text,
         "用法行没变（不新增对外命令）")

    # 语法（只解析、不执行）
    bash = shutil.which("bash")
    if bash:
        p = subprocess.run([bash, "-n", str(SERVICE_SH)],
                           capture_output=True, text=True)
        c.ok(p.returncode == 0, "bash -n 语法通过", (p.stderr or "")[-200:])
    else:
        print("  SKIP  bash 不在，语法检查跳过（盒子上会真跑）")

    # 被测脚本本身
    c.ok(SYNC_PY.exists(), "模型运维/模型参数同步.py 存在")
    try:
        compile(SYNC_PY.read_text(encoding="utf-8"), str(SYNC_PY), "exec")
        c.ok(True, "同步脚本能编译（语法）")
    except SyntaxError as exc:
        c.ok(False, "同步脚本能编译（语法）", str(exc))


def main() -> int:
    c = Checker()
    if not SYNC_PY.exists():
        c.ok(False, f"缺少 {SYNC_PY}")
        return c.report()
    ms = load_sync_module()

    # ★ 重试节奏调短：生产是"每 2 秒"，测试不必真等（也就验证了"可注入"）
    old_every, old_verify = ms.RETRY_EVERY, ms.VERIFY_WAIT
    ms.RETRY_EVERY, ms.VERIFY_WAIT = 0.01, 0.0
    fake = FakePaw(ms)
    try:
        # ★ 每段单独兜异常：被测代码写坏了要变成一条 FAIL，别把整套测试带崩
        #   （崩了的话后面几十条断言全不跑，看日志的人还以为"只坏了一点"）。
        sections = (
            ("① 常量", lambda: test_constants(c, ms)),
            ("② --check", lambda: test_check(c, ms, fake)),
            ("③ --apply", lambda: test_apply(c, ms, fake)),
            ("④ 回读不一致", lambda: test_apply_mismatch(c, ms, fake)),
            ("⑤ --wait-seconds", lambda: test_wait(c, ms, fake)),
            ("⑥ --json", lambda: test_json(c, ms, fake)),
            ("⑦ 错误", lambda: test_errors(c, ms, fake)),
            ("⑧ service.sh", lambda: test_service_sh(c)),
        )
        for title, fn in sections:
            try:
                fn()
            except Exception as exc:                          # noqa: BLE001
                c.ok(False, f"{title} 段抛异常（应该只打印 FAIL，不该崩测试）",
                     f"{type(exc).__name__}: {exc}")
    finally:
        ms.RETRY_EVERY, ms.VERIFY_WAIT = old_every, old_verify
        fake.close()
    print()
    print(BAR); print("验证："); print(BAR)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
