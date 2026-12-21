#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 QwenPaw 的模型级配置收敛到期望值：**关思考 + max_tokens 熔断 + 显式上下文窗口**。

为什么要有它（两条都是 2026-10-26 的真事故，而且都属于"从结果上看不出来"的那类）：

  · `enable_thinking` 没关 ⇒ 推理预算全烧在思考上，正文 `content` 为空
    （实测同一道题：开思考 2 分 58 秒 / 0 字符，关思考 4865 字符）。
  · `max_tokens` 没压 ⇒ 模型退化（重复同一个 token）时会一路跑到 65k 上下文；
    vLLM 是 `--max-num-seqs 1`（只有一条执行槽），一条退化请求就把整个系统占死
    约 20 分钟（19:27 起的报告一直停在"撰写 21 段正文"，页面全是感叹号）。

`max_input_length` 必须**显式**写 131072 且让服务端标成 configured=True：QwenPaw 的
`resolve_context_window` 优先级是 显式值 > 自动探测 > provider 值 > 静态目录 > 128k，
静态目录里有 `("qwen3.8", 1_000_000)`；值等于默认 131072 但 configured=False 时，
会被目录覆盖成 1M（vLLM 实际只开 131072，超长上下文直接撞 400）。

这两项都是 **QwenPaw 的运行时配置**，不在我们仓库里：容器重建、盒子重启、有人手工点过，
都可能回到默认值。所以 `service.sh start` 之后会在**后台**收敛一次（见 service.sh 的
startup_sync）；本脚本只做四件事：读 → 比 →（--apply 时）写 → 再读校验。
它不认识报告、不碰容器、不碰采集，只调 QwenPaw 的配置 HTTP 接口。

读法（AGENTS 记的口径，2026-10-26 回读验证过）：
    GET /api/agents → id == "default" 的助手的 active_model（形如 provider_id/model_id）
    GET /api/models → provider（openai-custom）的 extra_models[] 里 id == model_id 的那一项
                      → 它的 generate_kwargs / config_overrides
写法：
    PUT /api/models/<provider>/models/<model_id>/config
    body = {"generate_kwargs": {…}, "config_overrides": ["generate_kwargs"],
            "max_input_length": 131072}
    ★ `max_input_length` 放在**顶层**（不是 generate_kwargs 里）；回读要看
      `max_input_length_configured` 是否为 true，只看数值会被默认值骗过去。

⚠ 两个读法上的坑（都踩过，别改回去）：
  ① provider 顶层也有一个 `generate_kwargs` 槽位（一直是 `{}`）——**别盯错层**，
     要看 `extra_models[]` 里那一项的；
  ② catalog 里那种字段叫 `effective_value`，读 `value` 会误报成"没设置"。

用法::

    python3 模型运维/模型参数同步.py --check                   # 只核对（默认行为）
    python3 模型运维/模型参数同步.py --apply                   # 下发期望值并回读校验
    python3 模型运维/模型参数同步.py --apply --wait-seconds 60  # 启动收敛：等它就绪
    python3 模型运维/模型参数同步.py --json                    # 结构化结果（给程序读）

退出码：0 = 一致 / 已生效；1 = 有漂移，或下发后回读仍不一致；
        2 = 读不到 / 连不上 / 下发被拒（HTTP 4xx-5xx 会把响应体原文打出来）。
        错误一律说人话，不抛 traceback。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# 期望值 —— **唯一出处**
#
# 为什么写成模块常量而不是散在比较/下发两处：
#   这里是"配置该是什么"的唯一定义。比较（--check）与下发（--apply）都从这几个数
#   推出来，改一处就全改 —— 否则会出现"检查说漂移、下发却写回旧值"这种自相矛盾，
#   而且从日志上看不出来谁对。
# ---------------------------------------------------------------------------
MAX_TOKENS = 4096          # 退化熔断上限：Qwen4 思考模式下 1024 会截断正文，放宽到 4096
MAX_INPUT_LENGTH = 102400  # 与 Qwen4 vLLM --max-model-len 对齐，压缩点 0.8×=81920
THINKING = True            # 开启 Qwen4 思考：reasoning_content 返回思考过程，正文仍正常输出
REASONING_EFFORT = "low"   # 日常问答默认低思考强度；支持 off/low/high/xhigh（请求级切换，无需重启 vLLM）
TEMPERATURE = 0.2          # 与现场实测一致（2026-10-26 回读值）
OVERRIDE_KEY = "generate_kwargs"
EXPECTED_CONFIG_OVERRIDES = [OVERRIDE_KEY]

# ---------------------------------------------------------------------------
# 地址与接口形状
# ---------------------------------------------------------------------------
DEFAULT_BASE = "http://127.0.0.1:8088"   # QwenPaw（不是 vLLM 的 12345）
PROVIDER_ID = "openai-custom"            # 真正生效的 provider（不是 qwenpaw-local）
AGENT_ID = "default"                     # /api/agents 里认这个助手
HTTP_TIMEOUT = 10.0                      # ★ 短超时：后台收敛不许把 start 拖住

# 重试节奏：--wait-seconds 期间"每 2 秒一次"（规范要求）；测试会把它调成 0 跑快
RETRY_EVERY = 2.0
# 下发后等它落地再回读（mcp_sync 的实测教训：PUT 返回 200、紧接着回读**还是旧值**）
VERIFY_TRIES = 5
VERIFY_WAIT = 0.5


class SyncError(RuntimeError):
    """能直接给人看的错误。main 会把它变成一句中文 + rc=2，绝不把 traceback 抛给用户。

    `reads` / `waited_s` 只是诊断（超时到底试了几次、等了多久）—— 写进 --json 与日志，
    排查"启动收敛为什么没成"时省一轮猜测。
    """

    def __init__(self, message: str, reads: int = 0, waited_s: float = 0.0):
        super().__init__(message)
        self.reads = reads
        self.waited_s = waited_s


# ---------------------------------------------------------------------------
# 期望值的两个视图（都从上面的常量推，别在这里写死数字）
# ---------------------------------------------------------------------------
def expected_generate_kwargs() -> dict:
    """期望的模型级 generate_kwargs —— 三项全从常量来。"""
    return {
        "extra_body": {"chat_template_kwargs": {
            "enable_thinking": THINKING,
            "reasoning_effort": REASONING_EFFORT,
        }},
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
    }


def expected_put_body() -> dict:
    """PUT 的 body 形状（照 AGENTS 记的接口；顶层三个键）。"""
    return {
        "generate_kwargs": expected_generate_kwargs(),
        "config_overrides": list(EXPECTED_CONFIG_OVERRIDES),
        "max_input_length": MAX_INPUT_LENGTH,
    }


# ---------------------------------------------------------------------------
# HTTP（只用标准库；错误一律转成人话）
# ---------------------------------------------------------------------------
def _request(base: str, path: str, method: str = "GET", body: dict | None = None,
             timeout: float = HTTP_TIMEOUT):
    url = base.rstrip("/") + path
    data = (json.dumps(body, ensure_ascii=False).encode("utf-8")
            if body is not None else None)
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        # ★ 400/422 必须把响应体原文打出来：接口形状一变，只报"失败"等于没说
        detail = ""
        try:
            detail = (exc.read() or b"").decode("utf-8", "replace").strip()
        except Exception:                                   # noqa: BLE001
            pass                                            # 连错误体都读不出来也不许抛
        detail = " ".join(detail.split())[:400]
        raise SyncError(f"{method} {path} 返回 HTTP {exc.code}"
                        + (f"：{detail}" if detail else "")) from None
    except urllib.error.URLError as exc:
        raise SyncError(f"连不上 {base}（{exc.reason}）") from None
    except (TimeoutError, OSError) as exc:
        raise SyncError(f"{method} {path} 超时或断开"
                        f"（{type(exc).__name__}: {exc}）") from None
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise SyncError(f"{method} {path} 返回的不是 JSON"
                        f"（前 120 字：{raw[:120]!r}）") from None


# ---------------------------------------------------------------------------
# 读当前值
# ---------------------------------------------------------------------------
_MISSING = object()


def _dig(obj, *keys):
    """安全地往下取（任一层不是 dict 或没有这个键 → _MISSING）。"""
    cur = obj
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return _MISSING
        cur = cur[key]
    return cur


def _show(value) -> str:
    """给人/给日志看的写法（缺失看得出来是缺失，false/False 统一成 JSON 写法）。"""
    if value is _MISSING:
        return "（缺失）"
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(value)


def _jsonable(value):
    """把内部 _MISSING 变成 None（--json 必须可序列化；缺失与 null 在输出里同形）。"""
    return None if value is _MISSING else value


def _as_list(raw, keys: tuple[str, ...]) -> list:
    """接口偶尔会包一层（{"agents": [...]}）；两种形状都认，认不出来就当空列表。"""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in keys:
            if isinstance(raw.get(key), list):
                return raw[key]
    return []


def split_active(active: str) -> tuple[str, str]:
    """`openai-custom/Qwen3.8-27B-AWQ-INT4` → ('openai-custom', 'Qwen3.8-27B-AWQ-INT4')。

    为什么按**第一个**斜杠切：model_id 自己可能带斜杠（如 `Qwen/Qwen2.5-7B`），
    而 provider_id 是我们认识的短名。没有斜杠就按默认 provider 认。
    """
    if "/" in active:
        provider, model = active.split("/", 1)
        if provider and model:
            return provider, model
    return PROVIDER_ID, active


def read_state(base: str) -> dict:
    """读一次"期望值要对标的那份现状"（读不到就抛 SyncError，说清是哪一步）。"""
    agents = _as_list(_request(base, "/api/agents"), ("agents", "items", "data"))
    agent = next((a for a in agents
                  if isinstance(a, dict) and a.get("id") == AGENT_ID), None)
    if agent is None:
        raise SyncError(f"QwenPaw 的 /api/agents 里没有 id={AGENT_ID!r} 的助手"
                        f"（它返回了 {len(agents)} 个）")
    raw_active = agent.get("active_model")
    if isinstance(raw_active, dict):
        # 防御：接口万一改版成对象形状，也别把整段收敛直接搞挂（认得出就继续）
        provider_part = raw_active.get("provider_id") or raw_active.get("provider")
        model_part = (raw_active.get("model_id") or raw_active.get("model")
                      or raw_active.get("id"))
        raw_active = (f"{provider_part}/{model_part}"
                      if provider_part and model_part else "")
    active = str(raw_active or "").strip()
    if not active:
        raise SyncError(f"助手 {AGENT_ID!r} 还没挂模型（active_model 为空）"
                        "—— 模型服务起来了吗？")
    provider_id, model_id = split_active(active)

    providers = _as_list(_request(base, "/api/models"), ("providers", "items", "data"))
    provider = next((p for p in providers
                     if isinstance(p, dict) and p.get("id") == provider_id), None)
    if provider is None:
        ids = [p.get("id") for p in providers if isinstance(p, dict)]
        raise SyncError(f"/api/models 里没有 provider {provider_id!r}（在服：{ids}）")
    # ★ 只看 extra_models[] 里那一项：provider 顶层那个 generate_kwargs 一直是 {}
    models = provider.get("extra_models")
    if not isinstance(models, list):
        models = provider.get("models") if isinstance(provider.get("models"), list) else []
    item = next((m for m in models
                 if isinstance(m, dict) and m.get("id") == model_id), None)
    if item is None:
        ids = [m.get("id") for m in models if isinstance(m, dict)]
        raise SyncError(f"provider {provider_id!r} 的 extra_models 里没有 {model_id!r}"
                        f"（在服：{ids}）")
    gk = item.get("generate_kwargs")
    if gk is None:
        gk = {}
    elif not isinstance(gk, dict):
        raise SyncError(f"模型 {model_id!r} 的 generate_kwargs 不是对象"
                        f"（是 {type(gk).__name__}）—— 接口形状变了？")
    return {
        "agent_id": AGENT_ID,
        "active_model": active,
        "provider_id": provider_id,
        "model_id": model_id,
        "generate_kwargs": gk,
        "config_overrides": item.get("config_overrides"),
        # ★ 这两项在模型条目顶层；缺失用 _MISSING 标出来（configured 必须是 True）
        "max_input_length": item.get("max_input_length", _MISSING),
        "max_input_length_configured": item.get("max_input_length_configured", _MISSING),
    }


def read_state_with_wait(base: str, wait_seconds: float) -> tuple[dict, int, float]:
    """读现状；`wait_seconds > 0` 时每 RETRY_EVERY 秒重试（启动时 QwenPaw 可能还没起来）。

    返回 (state, 读的次数, 等了多久)。
    """
    started = time.monotonic()
    reads = 0
    while True:
        reads += 1
        try:
            return read_state(base), reads, time.monotonic() - started
        except SyncError as exc:
            waited = time.monotonic() - started
            if wait_seconds <= 0:
                # 不等待也带上诊断（原来是几次就是几次，不假装 0）
                raise SyncError(str(exc), reads=reads, waited_s=waited) from None
            if waited >= wait_seconds:
                raise SyncError(f"等了 {waited:.0f} 秒仍读不到配置"
                                f"（最后一次：{exc}）",
                                reads=reads, waited_s=waited) from None
            # 进度写 stderr：--json 的 stdout 必须只有那一个 JSON 对象
            print(f"… 第 {reads} 次读失败（{exc}），{RETRY_EVERY:g} 秒后重试",
                  file=sys.stderr)
            time.sleep(min(RETRY_EVERY, max(wait_seconds - waited, 0.0)))


# ---------------------------------------------------------------------------
# 比较 / 下发
# ---------------------------------------------------------------------------
def drift_items(state: dict) -> list[str]:
    """逐项比较，返回漂移清单（空 = 一致）。每条都说得清"哪一项、现在是什么、该是什么"。

    ★ 只看这五个契约项。服务端可能补别的键（不影响行为），不因为它们报红 ——
      否则盒子上一有版本差异就永远是红的，人就学会不看它了。
    """
    gk = state.get("generate_kwargs") or {}
    bad: list[str] = []

    got = _dig(gk, "max_tokens")
    if not (isinstance(got, int) and not isinstance(got, bool) and got == MAX_TOKENS):
        bad.append(f"generate_kwargs.max_tokens：现在是 {_show(got)}，应为 {MAX_TOKENS}"
                   "（退化熔断；没有它一条退化请求会占满唯一执行槽约 20 分钟）")

    got = _dig(gk, "extra_body", "chat_template_kwargs", "enable_thinking")
    if got is not THINKING:      # 只认真正的 bool：缺失/字符串都算漂移
        bad.append("generate_kwargs.extra_body.chat_template_kwargs.enable_thinking："
                   f"现在是 {_show(got)}，应为 {_show(THINKING)}")

    got = _dig(gk, "extra_body", "chat_template_kwargs", "reasoning_effort")
    if got != REASONING_EFFORT:
        bad.append("generate_kwargs.extra_body.chat_template_kwargs.reasoning_effort："
                   f"现在是 {_show(got)}，应为 {_show(REASONING_EFFORT)}"
                   "（思考强度：off/low/high/xhigh）")

    got = _dig(gk, "temperature")
    ok_temp = (isinstance(got, (int, float)) and not isinstance(got, bool)
               and abs(float(got) - TEMPERATURE) < 1e-6)
    if not ok_temp:
        bad.append(f"generate_kwargs.temperature：现在是 {_show(got)}，"
                   f"应为 {_show(TEMPERATURE)}")

    # ★ 值对还不够：configured=False 时会被 qwen3.8 静态目录的 1M 覆盖（真实根因）。
    got = state.get("max_input_length", _MISSING)
    configured = state.get("max_input_length_configured", _MISSING)
    ok_len = (isinstance(got, int) and not isinstance(got, bool)
              and got == MAX_INPUT_LENGTH)
    if not ok_len or configured is not True:
        bad.append(f"max_input_length：现在是 {_show(got)} / configured={_show(configured)}，"
                   f"应为 {MAX_INPUT_LENGTH} 且显式配置"
                   "（不显式会被 qwen3.8 目录的 1M 覆盖）")

    got = state.get("config_overrides")
    if not isinstance(got, list) or OVERRIDE_KEY not in got:
        bad.append(f"config_overrides：现在是 {_show(got)}，应包含 {OVERRIDE_KEY!r}"
                   "（不列出来的话它可能不生效）")
    return bad


def apply_expected(base: str, state: dict) -> dict:
    """把期望值 PUT 上去，然后**重新 GET 读回**校验（不一致就如实返回，不假装成功）。"""
    provider = urllib.parse.quote(state["provider_id"], safe="")
    model = urllib.parse.quote(state["model_id"], safe="")
    path = f"/api/models/{provider}/models/{model}/config"
    put_response = _request(base, path, "PUT", expected_put_body())

    # ★ 回读也重试：PUT 之后它可能要落地；期间 QwenPaw 也可能正好在重载
    after = None
    last_read_error = None
    drift = drift_items(state)
    for attempt in range(max(1, VERIFY_TRIES)):
        if attempt:
            time.sleep(VERIFY_WAIT)
        try:
            after = read_state(base)
        except SyncError as exc:
            last_read_error = exc
            continue
        last_read_error = None
        drift = drift_items(after)
        if not drift:
            break
    if after is None:
        raise SyncError(f"PUT 已发出，但回读校验读不到配置"
                        f"（最后一次：{last_read_error}）") from None
    return {"path": path, "put_response": put_response, "after": after, "drift": drift}


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
def _expected_brief() -> str:
    return (f"max_tokens={MAX_TOKENS} / enable_thinking={_show(THINKING)} / "
            f"reasoning_effort={_show(REASONING_EFFORT)} / "
            f"temperature={_show(TEMPERATURE)} / "
            f"max_input_length={MAX_INPUT_LENGTH}（显式配置）/ "
            f"config_overrides 含 {OVERRIDE_KEY!r}")


def _actual_brief(state: dict) -> str:
    gk = state.get("generate_kwargs") or {}
    # ★ 这里先算好再拼：盒子是 Python 3.11，f-string 里跨行的表达式
    #   （PEP 701）在 3.11 会直接 SyntaxError —— 本地 3.13 能过，最容易漏。
    thinking = _show(_dig(gk, "extra_body", "chat_template_kwargs", "enable_thinking"))
    effort = _show(_dig(gk, "extra_body", "chat_template_kwargs", "reasoning_effort"))
    return (f"max_tokens={_show(_dig(gk, 'max_tokens'))} / "
            f"enable_thinking={thinking} / "
            f"reasoning_effort={effort} / "
            f"temperature={_show(_dig(gk, 'temperature'))} / "
            f"max_input_length={_show(state.get('max_input_length', _MISSING))} / "
            f"configured={_show(state.get('max_input_length_configured', _MISSING))} / "
            f"config_overrides={_show(state.get('config_overrides'))}")


def _actual_view(state: dict) -> dict:
    """--json 里的 actual：generate_kwargs + 三个顶层契约项（缺失 → null）。"""
    return {
        "generate_kwargs": state.get("generate_kwargs") or {},
        "config_overrides": state.get("config_overrides"),
        "max_input_length": _jsonable(state.get("max_input_length", _MISSING)),
        "max_input_length_configured": _jsonable(
            state.get("max_input_length_configured", _MISSING)),
    }


def _print_head(base: str, state: dict) -> None:
    print(f"QwenPaw：{base}")
    print(f"生效模型：{state['provider_id']}/{state['model_id']}"
          f"（助手 {AGENT_ID} 的 active_model = {state['active_model']}）")
    print(f"期望值（本文件顶部常量，唯一出处）：{_expected_brief()}")


def _print_drift(drift: list[str], hint: str = "") -> None:
    if not drift:
        print(f"✅ 一致：思考开关/强度 + max_tokens 熔断 + 显式 {MAX_INPUT_LENGTH} 上下文窗口都在位")
        return
    print(f"❌ 有 {len(drift)} 处漂移" + (f"（{hint}）" if hint else "") + "：")
    for item in drift:
        print("   · " + item)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="把 QwenPaw 的模型级 generate_kwargs 收敛到期望值"
                    "（关思考 + max_tokens 熔断）")
    ap.add_argument("--base", default=DEFAULT_BASE,
                    help=f"QwenPaw 地址（默认 {DEFAULT_BASE}）")
    ap.add_argument("--apply", action="store_true",
                    help="把期望值 PUT 上去并回读校验（默认只核对）")
    ap.add_argument("--check", action="store_true", help="只核对（默认行为）")
    ap.add_argument("--wait-seconds", type=float, default=0.0,
                    help="启动时 QwenPaw 可能还没就绪：在这个时间内每 2 秒重试读"
                         "（默认 0 = 不等待）")
    ap.add_argument("--json", action="store_true", help="输出结构化 JSON（给程序读）")
    args = ap.parse_args(argv)

    result = {
        "ok": False,
        "action": "apply" if args.apply else "check",
        "base": args.base,
        "agent_id": AGENT_ID,
        "active_model": None,
        "provider_id": None,
        "model_id": None,
        "expected": expected_put_body(),
        "actual": None,
        "drift": [],
        "applied": False,
        "put_path": None,
        "verify_drift": [],
        "reads": 0,
        "waited_s": 0.0,
        "error": None,
    }

    # ① 读（--wait-seconds 内重试；超时 rc=2，不是 "漂移"）
    try:
        state, reads, waited = read_state_with_wait(args.base, args.wait_seconds)
    except SyncError as exc:
        result["error"] = str(exc)
        result["reads"] = getattr(exc, "reads", 0)
        result["waited_s"] = round(getattr(exc, "waited_s", 0.0), 2)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"❌ {exc}")
            print(f"   （QwenPaw 没起来 / 端口不对时用 --base 指过去；默认 {DEFAULT_BASE}）")
        return 2

    result.update({
        "active_model": state["active_model"],
        "provider_id": state["provider_id"],
        "model_id": state["model_id"],
        "actual": _actual_view(state),
        "drift": drift_items(state),
        "reads": reads,
        "waited_s": round(waited, 2),
    })

    # ② --check：只读
    if not args.apply:
        result["ok"] = not result["drift"]
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_head(args.base, state)
            print(f"当前值：{_actual_brief(state)}")
            _print_drift(result["drift"], "跑 --apply 可改回来")
        return 0 if result["ok"] else 1

    # ③ --apply：下发 → 回读校验
    try:
        done = apply_expected(args.base, state)
    except SyncError as exc:
        result["error"] = str(exc)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_head(args.base, state)
            print(f"当前值：{_actual_brief(state)}")
            _print_drift(result["drift"])
            print(f"❌ 下发或回读失败：{exc}")
        return 2

    result.update({
        "applied": True,
        "put_path": done["path"],
        "actual": _actual_view(done["after"]),
        "verify_drift": done["drift"],
        "ok": not done["drift"],
    })
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_head(args.base, state)
        print(f"下发：PUT {done['path']}")
        print(f"回读：{_actual_brief(done['after'])}")
        if result["ok"]:
            print("✅ 已生效：回读逐项与期望一致")
        else:
            _print_drift(done["drift"], "下发后回读仍不一致 —— 接口可能没接受这几个键"
                                        f"（响应：{_show(done.get('put_response'))}）")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
