#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「我们的工具表」同步/核对到 QwenPaw —— **权限的唯一真相在代码里，这里只做派生**。

为什么需要它：同一个"有哪些工具、哪个能调"**曾经散在三处**（都实测踩过）：

| 落点 | 在哪 | 手写会怎么漂 |
|---|---|---|
| ① 工具实现 + 白名单 | 代码 `mcp_actions.TOOLS`（本仓库） | ——**这是唯一真相** |
| ② 注册时的 `tools:[…]` | QwenPaw 客户端配置 | 加了个工具忘了重新注册 ⇒ agent 看不到它（**从日志上看不出来**） |
| ③ 驱动策略 `tool_defaults` | QwenPaw 的 policy | 只读工具忘了 allow ⇒ 默认 deny ⇒ 调不到；反过来给危险工具 allow ⇒ 少一道闸 |

`lab-actions` 这个客户端就是"我们的工具服务"在它那边的名字（`client_key`）。

用法（盒子上跑，或本地跑但指定 `--base`）::

    python3 mcp_sync.py --check            # 只核对，有漂移就 rc=1 并说清哪一项
    python3 mcp_sync.py --apply            # 按代码把 ②③ 改回来（可逆）

★ 它**不认识任何工具**、也不执行任何动作：名字、只读与否、要 allow 还是 ask 全部由
  `mcp_actions` 推出来（`tool_names()` / `policy_tool_defaults()`）。新增工具时只要改那两处
  （工具表 + 实现），然后 `--apply` 一次 —— 这就是"配置单一数据源"的落地。
★ **不碰模型容器**：只调 QwenPaw 的 HTTP 配置接口（`:8088/api/mcp…`）。
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import mcp_actions
import mcp_auth          # 可选共享 token：token 存在时我们的注册要带 X-Lab-Token 头

CLIENT_KEY = "lab-actions"
CLIENT_NAME = "电池平台动作"
DEFAULT_BASE = "http://127.0.0.1:8088"
# 我们服务自己的地址（容器要从它的网络里能连到；实测容器 → 盒子 8091 可通）
# ★ 用 8091 而不是 8090：8090 现在可能是 HTTPS（语音输入要在安全上下文里给麦克风），
#   而 QwenPaw 的 streamable_http 客户端按明文 HTTP 连；8091 是 console 的固定明文入口。
DEFAULT_URL = "http://10.201.9.180:8091/mcp"
HTTP_TIMEOUT = 20


# ---------------------------------------------------------------------------
# 期望值：**全部从代码推**，这里一个工具名都不许写死
# ---------------------------------------------------------------------------
def expected_client() -> dict:
    """期望的客户端配置。`headers` 也从**唯一真相**派生（token 文件），不手写第二份。

    ★ token 不可用（缺失/空/不可读/非法 UTF-8）→ fail-closed：`_expected_headers()`
      抛 `mcp_auth.TokenUnavailable`，在任何 HTTP 请求前失败；**绝不下发
      `headers: {}` 清空 QwenPaw 已有 header**。
    ★ **这里绝不创建 token**（`require_token()` 只读）：手工跑一次 `--check` 不该
      产生"悄悄启用了鉴权"的副作用 —— 创建只在 `service.sh` 里做。
    """
    return {
        "name": CLIENT_NAME,
        "description": "河海电池平台控制台暴露的动作工具（当前只有只读查询）",
        "enabled": True,
        "transport": "streamable_http",
        "url": DEFAULT_URL,
        "tools": mcp_actions.tool_names(),
        "headers": _expected_headers(),
        "http_timeout": HTTP_TIMEOUT,
    }


def _expected_headers() -> dict:
    """合法 token → 带 `X-Lab-Token`；不可用 → fail-closed 抛错（不清空旧头）。"""
    tok = mcp_auth.require_token()
    return {mcp_auth.HEADER: tok}


def _norm_headers(h) -> dict:
    """把头名归一成小写再比。

    ★ HTTP 的头名**本来就不区分大小写**；QwenPaw 那边如果把它规范化成
      `x-lab-token`，逐字比较就会报"永远消不掉的漂移"，`--apply` 也永远收敛不了
      （正是本项目最怕的那类假红：看着像坏了、其实数据是对的）。值仍然逐字比较
      —— token 本身是大小写敏感的。
    """
    if not isinstance(h, dict):
        return {}
    return {str(k).lower(): v for k, v in h.items()}


def _header_value_matches(got, want) -> bool:
    """比较一个 header 值：**QwenPaw 读回时会把 token 中间打码成 `****`**。

    实测 `GET /api/mcp/...` 返回的头值形如 `_x****…qhh4`（长度不变，中间变星号）。
    如果逐字比较，`--check` 会永远报“headers 漂移”，`--apply` 也永远收敛不了
    （2026-10-29 真机踩到）。规则：
      · 完全相同 → True；
      · 值里含 `*`/`…` 且长度一致 → 只比**没被打码的位置**；
      · 整个值都是掩码（`***`）→ 只能确认“有这个头”，按匹配处理
        （真实 token 是否一致由 agent 工具调用/健康探针兜底）。
    """
    if got == want:
        return True
    if not isinstance(got, str) or not isinstance(want, str):
        return False
    mask_chars = set("*…")
    if got and set(got) <= mask_chars:
        return bool(want)
    if len(got) != len(want) or not any(ch in mask_chars for ch in got):
        return False
    return all(g in mask_chars or g == w for g, w in zip(got, want))


def _headers_match(got_h, want_h) -> bool:
    """头名归一 + 值按“可打码”规则比较（见 `_header_value_matches`）。"""
    g, w = _norm_headers(got_h), _norm_headers(want_h)
    if set(g) != set(w):
        return False
    return all(_header_value_matches(g[k], w[k]) for k in w)


def _mask_headers(h) -> str:
    """漂移信息里**只露头名、不露值** —— token 一个字都不许出现在日志/终端上。"""
    if not isinstance(h, dict):
        return repr(h)
    return "{" + ", ".join(f"{k!r}: '***'" for k in sorted(h)) + "}"


def expected_policy() -> dict:
    """默认 deny + 逐个工具按代码里的注解推 allow/ask（只读→allow，其余→ask）。"""
    return {"default_effect": "deny",
            "client_overrides": [],
            "tool_defaults": mcp_actions.policy_tool_defaults(),
            "tool_overrides": []}


# ---------------------------------------------------------------------------
# QwenPaw 的配置接口（只这四个，都是配置，不是"操作"）
# ---------------------------------------------------------------------------
def _req(base: str, path: str, method: str = "GET", body: dict | None = None, timeout: int = 20):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    rq = urllib.request.Request(base.rstrip("/") + path, data=data, method=method,
                                headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    return json.loads(raw) if raw.strip() else {}


def get_clients(base: str) -> list[dict]:
    return _req(base, "/api/mcp")


def get_client(base: str, key: str = CLIENT_KEY) -> dict | None:
    """取我们那个客户端（不在就 None）。★ 列表接口不保证带 tools，所以另外单独取一次。"""
    for c in get_clients(base):
        if c.get("key") == key:
            try:
                full = _req(base, "/api/mcp/" + key)
                if isinstance(full, dict) and full.get("key"):
                    return full
            except urllib.error.HTTPError:
                pass
            return c
    return None


def get_policy(base: str, key: str = CLIENT_KEY) -> dict:
    return _req(base, "/api/mcp/policy/" + key)


def get_enabled_tools(base: str, key: str = CLIENT_KEY) -> list[dict]:
    """它那边**真的加载了**哪些工具（`enabled` 由注册时的 tools 白名单决定）。"""
    return _req(base, "/api/mcp/tools/" + key)


# ---------------------------------------------------------------------------
# 核对 / 下发
# ---------------------------------------------------------------------------
def diff(base: str) -> list[str]:
    """返回漂移清单（空 = 一致）。每条都说得清"哪一项、现在是什么、该是什么"。"""
    exp_c, exp_p = expected_client(), expected_policy()
    bad: list[str] = []
    cur = get_client(base)
    if cur is None:
        return [f"QwenPaw 里没有客户端 {CLIENT_KEY!r}（该注册还没做 / 被删了）"]
    for k in ("name", "transport", "url", "enabled"):
        if cur.get(k) != exp_c[k]:
            bad.append(f"客户端 {k}：现在是 {cur.get(k)!r}，应为 {exp_c[k]!r}")
    got_tools = cur.get("tools")
    if got_tools != exp_c["tools"]:
        bad.append(f"注册的 tools 白名单：现在是 {got_tools!r}，应为 {exp_c['tools']!r}")
    # ★ headers 漂移 = 鉴权那一条链断在这里：token 文件有了、QwenPaw 还在空手调
    #   ⇒ 我们回 401 ⇒ agent "调不到工具"（而两边日志都没有"401"这种显眼字样）。
    #   比较时把值打码：漂移信息会出现在终端/日志/交接记录里，token 不能跟着走。
    cur_headers = cur.get("headers")
    if not _headers_match(cur_headers, exp_c["headers"]):
        bad.append(f"客户端 headers：现在是 {_mask_headers(cur_headers)}，"
                   f"应为 {_mask_headers(exp_c['headers'])}"
                   "（token 文件与 QwenPaw 的注册必须同步；跑 --apply 即可）")
    try:
        pol = get_policy(base)
    except urllib.error.HTTPError as e:
        bad.append(f"读不到策略（HTTP {e.code}）")
        pol = None
    if pol is not None:
        if pol.get("default_effect") != exp_p["default_effect"]:
            bad.append(f"策略 default_effect：现在是 {pol.get('default_effect')!r}，"
                       f"应为 {exp_p['default_effect']!r}")
        cur_td = sorted(pol.get("tool_defaults") or [],
                        key=lambda x: str(x.get("tool_name")))
        exp_td = sorted(exp_p["tool_defaults"], key=lambda x: str(x.get("tool_name")))
        if cur_td != exp_td:
            bad.append(f"策略 tool_defaults：现在是 {cur_td!r}，应为 {exp_td!r}")
    # ★ 它那边"加载了哪些"是我们最该看的结果：不在这里暴露就等于没接上
    try:
        live = [{"tool_name": t.get("name"), "effect": "allow" if t.get("enabled") else "deny"}
                for t in get_enabled_tools(base)]
    except urllib.error.HTTPError as e:
        bad.append(f"列不出工具（HTTP {e.code}）—— 我们的 /mcp 服务可能没在跑")
        live = None
    if live is not None:
        want = sorted(exp_p["tool_defaults"], key=lambda x: str(x.get("tool_name")))
        if sorted(live, key=lambda x: str(x.get("tool_name"))) != want:
            bad.append(f"它实际加载的工具：现在是 {live!r}，应为 {want!r}")
    return bad


def apply(base: str, settle_tries: int = 8, settle_wait: float = 0.5) -> list[str]:
    """按代码把配置改回来（可逆：只动这一个客户端 + 它的策略）。

    ★ 下发之后**要等它落地再回读**：QwenPaw 的配置写入/重载不是瞬时的 ——
      实测（2026-10-16）PUT 返回 200、紧接着回读**还是旧值**，于是 `--apply` 自己报了
      "还有漂移"（假警报，看着像没生效）。等一会儿再读就对了。
    ★ body 就是 `expected_client()` 整份（含 `headers`）。token 不可用时
      `expected_client()` 会在任何 HTTP 请求前抛错（fail-closed），
      **不会下发 `headers: {}` 把 QwenPaw 的旧 header 清掉**。
    """
    exp_c, exp_p = expected_client(), expected_policy()
    done: list[str] = []
    cur = get_client(base)
    if cur is None:
        _req(base, "/api/mcp", "POST", {"client_key": CLIENT_KEY, "client": exp_c})
        done.append(f"注册客户端 {CLIENT_KEY}")
    else:
        # ★ 更新接口的 body 是**平铺**的 MCPClientUpdateRequest（不是包一层 client）——
        #   实测：`PUT /api/mcp/{key}` 直接收 {name, url, tools, …}。
        _req(base, "/api/mcp/" + CLIENT_KEY, "PUT", dict(exp_c))
        done.append(f"更新客户端 {CLIENT_KEY}（name/url/tools 白名单/headers 等）")
    # ★ 顺序有关系：**先改客户端（工具白名单）再下发策略**。而且改完客户端要稍等一下 ——
    #   实测（2026-10-16）：客户端一更新会触发它那边重新构建驱动，**把我刚写进去的策略覆盖回旧的**
    #   （表现：白名单有 3 个工具、策略里只有 2 个；再 PUT 一次就对了）。所以下面会重试一次。
    time.sleep(settle_wait)
    _req(base, "/api/mcp/policy/" + CLIENT_KEY, "PUT", exp_p)
    done.append("下发策略（默认 deny + 按工具表推 allow/ask）")

    def _settled() -> bool:
        for _ in range(max(1, settle_tries)):      # 等它落地（读得到一致就早点收工）
            time.sleep(settle_wait)
            try:
                if not diff(base):
                    return True
            except (urllib.error.URLError, OSError, ValueError):
                pass
        return False

    if not _settled():
        # 再补一次策略（多半是被那次重建盖掉了）；仍不一致也**如实说**，不假装成功
        _req(base, "/api/mcp/policy/" + CLIENT_KEY, "PUT", exp_p)
        if _settled():
            done.append("策略被它那边的重建盖掉过一次，已补发")
        else:
            done.append("⚠ 下发后仍不一致 —— 请看下面的核对结果")
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把我们的工具表同步/核对到 QwenPaw")
    ap.add_argument("--base", default=DEFAULT_BASE, help=f"QwenPaw 地址（默认 {DEFAULT_BASE}）")
    ap.add_argument("--apply", action="store_true", help="按代码改回来（不只是核对）")
    ap.add_argument("--check", action="store_true", help="只核对（默认行为）")
    args = ap.parse_args(argv)

    print(f"代码里的工具（唯一真相）：{mcp_actions.tool_names()}")
    print(f"按代码推出来的策略    ：{mcp_actions.policy_tool_defaults()}")
    if args.apply:
        try:
            for line in apply(args.base):
                print("  ✅ " + line)
        except mcp_auth.TokenUnavailable as exc:
            print(f"  ❌ token 不可用（fail-closed）：{exc}")
            return 2
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"  ❌ 下发失败：{type(exc).__name__}: {exc}")
            return 2
    try:
        bad = diff(args.base)
    except mcp_auth.TokenUnavailable as exc:
        print(f"❌ token 不可用（fail-closed）：{exc}")
        return 2
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"❌ 连不上 QwenPaw（{args.base}）：{type(exc).__name__}: {exc}")
        return 2
    if not bad:
        print("✅ 一致：它那边的注册、白名单、策略与我们代码里的工具表逐项相符")
        return 0
    print(f"❌ 有 {len(bad)} 处漂移（跑 --apply 可改回来）：")
    for b in bad:
        print("   · " + b)
    return 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
