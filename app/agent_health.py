#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 链路体检 —— 一条命令说清「哪一层坏了」。

    python agent_health.py                    # 盒子本机（QwenPaw 8088 / 模型 12345）
    python agent_health.py --base http://10.201.9.180:8088 \
                           --model-base http://10.201.9.180:12345
    python agent_health.py --skip-probe       # 不打扰模型，只查配置
    python agent_health.py --json             # 结构化结果（给脚本/巡检用）

为什么要有它（每一条都是真机上踩过的）：
  · **关思考 / max_tokens 熔断**在 QwenPaw 的**模型级 `generate_kwargs`** 里，不是代码；
    容器重建后可能丢 —— 丢了的表现是一条退化请求吐 `!` 到 65k 上下文，把
    `--max-num-seqs 1` 的唯一执行槽占半小时，报告也一起卡住（2026-10-26）。
  · **工具白名单**只认 QwenPaw 那次注册的值：少一个工具，agent 就「看不到」它，
    而对话上只表现为"答得不全"，**从结果上看不出来**。
  · **带 tools 的请求退化**（2026-10-27）：模型容器运行态坏了时，同一句"你好"
    不带 tools 正常、带 tools 就吐一长串 `!`。探针这一项专门抓它，并直接指向
    「重建 qwen36 容器」这条处置。

五道检查（各自独立报 PASS/FAIL，失败那行写清缺什么）：
  ① 版本          GET /api/version            必须是 2.2.x
  ② 生效模型      GET /api/agents             default agent 的 active_model
  ③ 模型参数      GET /api/models             max_tokens 熔断 / 关思考 / temperature
  ④ MCP 工具      GET /api/mcp/tools/<key>    必需工具都在且 enabled
  ⑤ 工具调用探针  POST <model>/v1/chat/completions
                                              带 tools 必须走 tool_calls（--skip-probe 可跳）

★ 只读：全是 GET + 一次无副作用的 chat/completions 探针；不写任何配置、不碰容器。
退出码：0 = 全过；1 = 有必检项失败。连不上/超时都变成 FAIL 的一行话，不抛 traceback。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:8088"
DEFAULT_MODEL_BASE = "http://127.0.0.1:12345"
HTTP_TIMEOUT = 8          # 配置接口是本机/局域网；慢成这样已经算坏了
PROBE_TIMEOUT = 60        # 探针要让模型真生成一次（预热后通常 1~3 秒，留足余量）
CLIENT_KEY = "lab-actions"
PREFERRED_MODEL_HINT = ("Qwen4-35B", "Qwen3.6-35B")
MAX_TOKENS_CAP = 8192
VALID_REASONING_EFFORTS = ("off", "low", "high", "xhigh")
REQUIRED_VERSION = (2, 2)                 # major=2 且 minor>=2
DEGEN_PREFIX_CHARS = 12                   # 开头这么多个非空白字符全是标点 → 判退化

# mcp_actions 导不进来时才用它（**正常路径永远以代码里的工具表为准**）
FALLBACK_TOOLS = ("lab_list_datasets", "lab_cell_summary", "lab_request_report")

T_VERSION = "版本"
T_AGENTS = "生效模型"
T_MODEL = "模型参数"
T_MCP = "MCP 工具"
T_PROBE = "工具调用探针"


class HealthError(Exception):
    """给人看的一句话（哪一层、缺什么）。由检查函数抛出，run_checks 转成 FAIL。"""


# ---------------------------------------------------------------------------
# HTTP：短超时 + 异常一律转成一句话（体检工具自己绝不许抛 traceback）
# ---------------------------------------------------------------------------
def fetch_json(url: str, timeout: float, body: dict | None = None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status = getattr(r, "status", 200)
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        # 把服务端的报错片段带上：502/500 时这一句就是线索
        try:
            snippet = exc.read()[:200].decode("utf-8", "replace").strip()
        except Exception:                                      # noqa: BLE001
            snippet = ""
        raise HealthError(f"HTTP {exc.code}"
                          f"（{url}{'：' + snippet if snippet else ''}）") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise HealthError(f"连不上 {url}（{type(exc).__name__}: {reason}）") from None
    if status != 200:
        raise HealthError(f"HTTP {status}（{url}）")
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError as exc:
        raise HealthError(f"{url} 返回的不是 JSON（{exc}）") from None


def _dig(obj, *keys):
    """按路径取嵌套字段（任何一层不是 dict 就 None，不抛异常）。"""
    cur = obj
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _first(d, *keys):
    """取第一个非空字段（不同服务端版本对同一语义用过不同名字）。"""
    for key in keys:
        if isinstance(d, dict) and d.get(key) not in (None, ""):
            return d[key]
    return None


def _entity_list(doc, wrapper_keys: tuple[str, ...], hint_keys: tuple[str, ...]) -> list:
    """列表接口可能直接给数组、也可能包一层（providers/items/data…），都认。"""
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict):
        for key in wrapper_keys:
            if isinstance(doc.get(key), list):
                return doc[key]
        vals = [v for v in doc.values()
                if isinstance(v, dict) and any(k in v for k in hint_keys)]
        if vals:
            return vals
    raise HealthError(f"返回的形状不认识（{type(doc).__name__}），没法核对")


# ---------------------------------------------------------------------------
# ① 版本：QwenPaw 2.2.x（我们踩过的会话 409、MCP 工具列表等都按这个版本的口径写的）
# ---------------------------------------------------------------------------
_VERSION_RE = re.compile(r"^[vV]?(\d+)\.(\d+)(?:\.(\d+))?")


def _check_version(ctx: dict) -> dict:
    doc = fetch_json(ctx["base"] + "/api/version", HTTP_TIMEOUT)
    ver = str(_dig(doc, "version") or "").strip() if isinstance(doc, dict) else ""
    if not ver:
        raise HealthError(f"/api/version 里没有 version 字段（拿到的是 {str(doc)[:120]}）")
    m = _VERSION_RE.match(ver)
    if m is None:
        raise HealthError(f"版本号 {ver!r} 认不出来（要形如 2.2.3）")
    major, minor = int(m.group(1)), int(m.group(2))
    if (major, minor) < REQUIRED_VERSION:
        raise HealthError(f"{ver} 不满足 2.2.x（major=2 且 minor>=2）")
    return {"name": T_VERSION, "ok": True, "detail": f"{ver}（要求 2.2.x）"}


# ---------------------------------------------------------------------------
# ② 生效模型：default agent 的 active_model（**provider_id 不是猜的，是它自己报的**）
# ---------------------------------------------------------------------------
def _check_agents(ctx: dict) -> dict:
    doc = fetch_json(ctx["base"] + "/api/agents", HTTP_TIMEOUT)
    rows = _entity_list(doc, ("agents", "items", "data"), ("id", "active_model"))
    agent_id = ctx["agent"]
    agent = next((a for a in rows
                  if isinstance(a, dict) and str(a.get("id")) == agent_id), None)
    if agent is None:
        known = [str(a.get("id")) for a in rows if isinstance(a, dict)]
        raise HealthError(f"没有 id={agent_id} 的 agent"
                          f"（现有：{'、'.join(known) if known else '一个都没有'}）")
    active = agent.get("active_model")
    if not isinstance(active, dict):
        raise HealthError(f"agent {agent_id} 没有 active_model（对话会没有模型可用）")
    provider = str(_first(active, "provider_id") or "")
    model = str(_first(active, "model") or "")
    if not provider or not model:
        raise HealthError(f"agent {agent_id} 的 active_model 不完整："
                          f"provider_id={provider or '空'}，model={model or '空'}")
    # 交给下一项用：模型参数要按「它实际在用的那一份」核对
    ctx["provider"], ctx["model_id"] = provider, model
    return {"name": T_AGENTS, "ok": True, "detail": f"{agent_id} 在跑 {provider} / {model}"}


# ---------------------------------------------------------------------------
# ③ 模型参数：关思考 + max_tokens 熔断 + temperature（容器重建后最容易丢的三样）
# ---------------------------------------------------------------------------
def _check_model_config(ctx: dict) -> dict:
    provider_id, model_id = ctx.get("provider") or "", ctx.get("model_id") or ""
    if not provider_id or not model_id:
        raise HealthError("上一步没拿到生效模型（active_model 是空的），无法核对模型参数")
    doc = fetch_json(ctx["base"] + "/api/models", HTTP_TIMEOUT)
    providers = _entity_list(doc, ("providers", "items", "data", "models"),
                             ("id", "provider_id", "extra_models"))
    provider = next((p for p in providers if isinstance(p, dict)
                     and str(_first(p, "id", "provider_id", "name")) == provider_id), None)
    if provider is None:
        raise HealthError(f"/api/models 里没有 provider {provider_id}"
                          f"（生效模型指向它，但模型目录里没有）")
    models = provider.get("extra_models")
    if not isinstance(models, list):
        raise HealthError(f"provider {provider_id} 没有 extra_models 列表，核对不了模型参数")
    entry = next((m for m in models if isinstance(m, dict)
                  and str(_first(m, "id", "name")) == model_id), None)
    if entry is None:
        known = [str(_first(m, "id", "name")) for m in models if isinstance(m, dict)]
        raise HealthError(f"provider {provider_id} 的 extra_models 里没有 {model_id}"
                          f"（在的：{'、'.join(known) if known else '一个都没有'}）")

    gk = entry.get("generate_kwargs")
    if not isinstance(gk, dict):
        # generate_kwargs 整个丢了 = 关思考与熔断都没了，退化请求会占满执行槽
        raise HealthError(f"{provider_id} / {model_id} 的模型条目里没有 generate_kwargs"
                          f"（关思考与 max_tokens 熔断都在这层，丢了会退化）")

    problems: list[str] = []
    mt = gk.get("max_tokens")
    if not isinstance(mt, int) or isinstance(mt, bool):
        problems.append("缺 max_tokens（熔断没了，退化请求会占满唯一的执行槽）")
    elif not (1 <= mt <= MAX_TOKENS_CAP):
        problems.append(f"max_tokens={mt} 不在 1~{MAX_TOKENS_CAP}"
                        f"（太小会截断正常回答，太大挡不住退化）")
    thinking = _dig(gk, "extra_body", "chat_template_kwargs", "enable_thinking")
    if thinking is not True:
        problems.append("extra_body.chat_template_kwargs.enable_thinking 不是 true"
                        f"（现在是 {thinking!r}；当前要求开启 Qwen4 思考）")
    effort = _dig(gk, "extra_body", "chat_template_kwargs", "reasoning_effort")
    if effort is not None and effort not in VALID_REASONING_EFFORTS:
        problems.append(f"extra_body.chat_template_kwargs.reasoning_effort={effort!r} 不合法"
                        f"（可选 {'/'.join(VALID_REASONING_EFFORTS)}）")
    temp = gk.get("temperature")
    if temp is None:
        problems.append("缺 temperature")
    if problems:
        raise HealthError(f"{provider_id} / {model_id}：" + "；".join(problems))

    return {"name": T_MODEL, "ok": True,
            "detail": (f"{provider_id} / {model_id}：max_tokens={mt}、"
                       f"enable_thinking=true、reasoning_effort={effort or 'default'}、"
                       f"temperature={temp}")}


# ---------------------------------------------------------------------------
# ④ MCP 工具：必需工具都在且 enabled（少一个 agent 就"看不到"，对话上看不出来）
# ---------------------------------------------------------------------------
def required_tools() -> list[str]:
    """必需工具名 —— **从工具表推**（唯一真相是 `mcp_actions.TOOLS`）。

    导不进来时回退三个名字：体检工具的价值在于"坏了也能说话"，
    不能因为同一目录的模块坏了就整条命令用不了。
    """
    try:
        import mcp_actions
        names = [str(n) for n in mcp_actions.tool_names() if n]
        if names:
            return names
    except Exception:                                          # noqa: BLE001
        pass
    return list(FALLBACK_TOOLS)


def _check_mcp(ctx: dict) -> dict:
    doc = fetch_json(f"{ctx['base']}/api/mcp/tools/{CLIENT_KEY}", HTTP_TIMEOUT)
    rows = _entity_list(doc, ("tools", "items", "data"), ("name", "enabled"))
    loaded = {str(t.get("name")): t.get("enabled")
              for t in rows if isinstance(t, dict) and t.get("name")}
    need = required_tools()
    missing = [n for n in need if n not in loaded]
    disabled = [n for n in need if n in loaded and loaded[n] is not True]
    if missing or disabled:
        parts = []
        if missing:
            parts.append("QwenPaw 没加载：" + "、".join(missing)
                         + "（注册白名单里没有它，agent 看不到这个工具）")
        if disabled:
            parts.append("有但未启用：" + "、".join(disabled) + "（tools 白名单没列它）")
        raise HealthError("；".join(parts))
    return {"name": T_MCP, "ok": True,
            "detail": "、".join(need) + " 全部已启用"}


# ---------------------------------------------------------------------------
# ⑤ 工具调用探针：带 tools 的一次最小请求 —— 必须走 tool_calls
#
# 这是唯一"真的跑一下模型"的检查：配置全对、但容器运行态坏了（2026-10-27）
# 只有它能抓到 —— 那种状态下不带 tools 的请求仍正常，配置接口也一切正常。
# ---------------------------------------------------------------------------
def _is_punct(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat.startswith("P") or cat.startswith("S")


def degenerate_text(text: str) -> bool:
    """开头足够长且全是标点/符号 → 退化（如 "！！！！…"）。与 agent_client 同一判据。"""
    s = "".join(ch for ch in str(text or "") if not ch.isspace())
    if len(s) < DEGEN_PREFIX_CHARS:
        return False
    return all(_is_punct(ch) for ch in s[:DEGEN_PREFIX_CHARS])


PROBE_TOOL = {
    "type": "function",
    "function": {
        "name": "lab_cell_summary",
        "description": "看电芯摘要",
        "parameters": {"type": "object",
                       "properties": {"channel": {"type": "string"}},
                       "required": ["channel"]},
    },
}


def _check_probe(ctx: dict) -> dict:
    doc = fetch_json(ctx["model_base"] + "/v1/models", HTTP_TIMEOUT)
    rows = _dig(doc, "data")
    if not isinstance(rows, list):
        raise HealthError(f"/v1/models 返回的形状不认识（{type(doc).__name__}）")
    ids = [str(m.get("id")) for m in rows if isinstance(m, dict) and m.get("id")]
    if not ids:
        raise HealthError("/v1/models 里一个模型都没有（vLLM 没起来？）")

    wanted = ctx["model"]
    if wanted:
        if wanted not in ids:
            raise HealthError(f"指定的模型 {wanted} 不在服务端列表里"
                              f"（在服务：{'、'.join(ids)}）")
        model = wanted
    else:
        # 优先 35B：盒子上服务的就是它；换回 27B 时这条也会回落到第一个
        model = next((i for i in ids
                      if any(h.lower() in i.lower() for h in PREFERRED_MODEL_HINT)), ids[0])

    body = {
        "model": model,
        # ★ 不能用“你好”当探针：模型本来就可以不调工具，会把正常回答误判成
        #   “工具路径坏了”。这里用一句**必须查数据**的问题，并要求真的发起工具调用。
        "messages": [{"role": "user",
                      "content": "请调用 lab_cell_summary 工具查询 10-1 的容量保持率，不要直接回答。"}],
        "max_tokens": 64,
        "temperature": 0,
        "tools": [PROBE_TOOL],
        "tool_choice": "auto",
    }
    reply = fetch_json(ctx["model_base"] + "/v1/chat/completions", PROBE_TIMEOUT, body)
    choices = _dig(reply, "choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise HealthError(f"completions 返回里没有 choices（拿到的是 {str(reply)[:120]}）")
    ch = choices[0]
    msg = ch.get("message") if isinstance(ch.get("message"), dict) else {}
    calls = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
    reason = ch.get("finish_reason")
    content = str(msg.get("content") or "")

    if reason == "tool_calls" and calls:
        names = [str(_dig(c, "function", "name") or "?") for c in calls
                 if isinstance(c, dict)]
        return {"name": T_PROBE, "ok": True,
                "detail": f"{model}：finish_reason=tool_calls，调用 {'、'.join(names)}"}

    # 退化：吐满长度、或开头全是标点 —— 处置是重建模型容器（不是改网络/密钥）
    if reason == "length" or degenerate_text(content):
        raise HealthError(
            f"{model}：finish_reason={reason!r}，content={content[:40]!r} —— "
            f"模型工具调用路径退化，需重建 vllm4 容器"
            f"（bash ~/batterylab/model_ops/模型切换.sh to-35b）")
    raise HealthError(
        f"{model}：finish_reason={reason!r}、tool_calls={len(calls)} 个、"
        f"content={content[:60]!r} —— 带 tools 的请求没走工具调用路径")


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
CHECKS = (
    (T_VERSION, _check_version),
    (T_AGENTS, _check_agents),
    (T_MODEL, _check_model_config),
    (T_MCP, _check_mcp),
)


def _run_one(title: str, fn, ctx: dict) -> dict:
    try:
        return fn(ctx)
    except HealthError as exc:
        return {"name": title, "ok": False, "detail": str(exc)}
    except Exception as exc:                                   # noqa: BLE001
        # 体检工具自己绝不抛 traceback：任何意外都写成"这一项 FAIL"
        return {"name": title, "ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def run_checks(base: str = DEFAULT_BASE, model_base: str = DEFAULT_MODEL_BASE,
               agent: str = "default", model: str = "",
               skip_probe: bool = False) -> dict:
    base, model_base = base.rstrip("/"), model_base.rstrip("/")
    ctx = {"base": base, "model_base": model_base,
           "agent": agent or "default", "model": model or "",
           "provider": "", "model_id": ""}
    checks = [_run_one(title, fn, ctx) for title, fn in CHECKS]
    if skip_probe:
        checks.append({"name": T_PROBE, "ok": None, "skipped": True,
                       "detail": "已跳过（--skip-probe，没向模型发请求）"})
    else:
        checks.append(_run_one(T_PROBE, _check_probe, ctx))

    failed = [c for c in checks if c["ok"] is False]
    passed = [c for c in checks if c["ok"] is True]
    return {"ok": not failed, "passed": len(passed), "failed": len(failed),
            "base": base, "model_base": model_base, "agent": ctx["agent"],
            "model": ctx["model_id"] or ctx["model"], "checks": checks}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Agent 链路体检（QwenPaw 版本 / 生效模型 / 模型参数 / MCP 工具 / 工具调用探针）")
    ap.add_argument("--base", default=DEFAULT_BASE, help=f"QwenPaw 地址（默认 {DEFAULT_BASE}）")
    ap.add_argument("--model-base", default=DEFAULT_MODEL_BASE,
                    help=f"模型服务地址（默认 {DEFAULT_MODEL_BASE}）")
    ap.add_argument("--agent", default="default", help="查哪个 agent（默认 default）")
    ap.add_argument("--model", default="", help="探针用哪个模型（默认优先 35B）")
    ap.add_argument("--skip-probe", action="store_true", help="跳过工具调用探针（不打扰模型）")
    ap.add_argument("--json", action="store_true", help="输出结构化结果")
    args = ap.parse_args(argv)

    result = run_checks(args.base, args.model_base, args.agent, args.model,
                        args.skip_probe)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Agent 链路体检：QwenPaw {result['base']} ｜ 模型 {result['model_base']}")
        for c in result["checks"]:
            if c.get("skipped"):
                print(f"SKIP {c['name']}：{c['detail']}")
            else:
                print(f"{'PASS' if c['ok'] else 'FAIL'} {c['name']}：{c['detail']}")
        print()
        print(f"通过 {result['passed']} 项，失败 {result['failed']} 项")
        if not result["ok"]:
            bad = [c["name"] for c in result["checks"] if c["ok"] is False]
            print("哪一层坏了：" + "；".join(bad))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
