#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui_ai.py 的离线测试。复用 selftest_console 的 Checker 与相对路径常量。"""
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import console
import ui_ai
from selftest_console import (Checker, DATA, SHARE, free_port, get,
                              make_fake_data, make_fake_share)

BAR = "=" * 66


def _dark_blocks(css: str) -> str:
    """取出所有 `@media (prefers-color-scheme:dark){…}` 的**块内**内容（大括号配对）。

    ★ 必须收进块内再断言：以前是从标记之后一直扫到整段尾部（含 <body>），
      那样子样 `--bg`/`--ink` 就算被挪到 media 块外也照样绿。
    """
    marker = "@media (prefers-color-scheme:dark)"
    out, i = [], 0
    while True:
        k = css.find(marker, i)
        if k < 0:
            return "".join(out)
        j = k + len(marker)          # 指向 '{'
        depth = 0
        while j < len(css):
            if css[j] == "{":
                depth += 1
            elif css[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out.append(css[k + len(marker) + 1:j])
        i = j + 1


def start_server(port: int):
    # ★ 传**绝对路径**：真机上 --share-dir 就是绝对路径，而假入口脚本是被 bash 直接执行的，
    #   相对路径（且带反斜杠）在 Git-Bash 下找不到文件 —— 用绝对路径才与真机同形。
    return subprocess.Popen(
        [sys.executable, "console.py", "--data-dir", str(DATA.resolve()),
         "--share-dir", str(SHARE.resolve()), "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_up(base: str) -> bool:
    for _ in range(50):
        try:
            if get(base + "/health")[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


# ---------------------------------------------------------------------------
# 假入口脚本：让 POST /ai/run 能**真跑完**，而完全不碰真机。
#
# report_start() 会去 share_dir 找 `换通道出报告.sh` 并执行它。我们在**测试夹具**里
# 放一个同名脚本，只 echo 出真实的阶段标记就退出 —— 于是：
#   · 起任务、状态机、阶段推进、日志轮询、取消 —— 全都能真测；
#   · 一次都不会 ssh、不会调模型、不会覆盖报告产物。
# ⚠ 标记串必须与 console.REPORT_STAGES 对得上（否则阶段推进测不出来）——
#   所以标记**直接从 console.REPORT_STAGES 生成**，不再手抄第三份副本（抄三份必漂移）。
# ---------------------------------------------------------------------------
# ★ 哨兵：假脚本**被执行过**才会 touch 出这个文件。放在夹具目录里（不放仓库根），
#   用来直接回答"这次非法请求到底有没有把进程起起来" —— 光看状态是看不出来的
#   （假脚本毫秒级跑完，真起了也会很快变成 done，那种断言等于没测）。
SENTINEL = (SHARE / "换通道出报告.sh.ran").resolve()


def add_fake_entry(delay: float = 0.0) -> None:
    """写假入口脚本。delay>0 时**分段 sleep**，让任务撑住够久（Task 9「跑到一半取消」要用）。

    ★ 分段而不是一次 sleep：这样中间会持续吐阶段标记，进度能真推进。
    """
    SHARE.mkdir(parents=True, exist_ok=True)
    SENTINEL.unlink(missing_ok=True)      # 每次都从"没跑过"干净开始
    marks = [m for m, _ in console.REPORT_STAGES]
    lines = ["#!/bin/sh", f"touch '{SENTINEL}'"]     # ★ 脚本一开头就留痕（Task 9 靠它）
    step = (delay / max(1, len(marks))) if delay else 0.0
    for mk in marks:
        lines.append(f"echo '{mk}'")
        if step:
            lines.append(f"sleep {step:.2f}")
    lines.append("exit 0")
    (SHARE / "换通道出报告.sh").write_text("\n".join(lines) + "\n", encoding="utf-8")


# report_paths() = data_dir.parent / "logs" —— 从 DATA 推，别再依赖"CWD 恰好在仓库根"
# （start_server 传的是绝对 --data-dir，相对路径 logs/… 只在 CWD 巧合时才指同一个文件）。
_LOGS = DATA.resolve().parent


def _clear_report_state() -> None:
    """清掉报告任务的 logs/。

    ★ 不清的话，上一次跑剩的 state（done）会让"没起进程"这类断言**先天为真**；
      而假脚本毫秒级跑完，真起了也会立刻变 done —— 一样测不出来。
    ★ 带重试：刚判完 done 时子进程可能还攥着日志（Windows 会 PermissionError）。
      重试用尽也只是留着文件继续跑 —— 让断言红，不要让整套测试崩。
    """
    for name in ("报告生成.log", "报告生成.json"):
        p = _LOGS / "logs" / name
        for _ in range(20):
            if not p.exists():
                break
            try:
                p.unlink()
                break
            except OSError:
                time.sleep(0.1)


def post(url: str) -> tuple[int, str]:
    """POST 一个小工具（起任务用；注意本文件里**只有**它会产生副作用）。"""
    req = urllib.request.Request(url, method="POST", data=b"")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _json_of(s: str):
    """解析失败返回 None —— 让断言红，而不是把整套测试打崩（接口退回 HTML 时）。"""
    try:
        return json.loads(s)
    except ValueError:
        return None


def test_shell() -> int:
    c = Checker()
    print(BAR); print("① 统一外壳"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    c.ok(home.startswith("<!doctype html>"), "整页 HTML（不是片段）")
    c.ok(ui_ai.BRAND in home, f"页头有平台名 {ui_ai.BRAND}")
    for label, _ in ui_ai.NAV:
        c.ok(label in home, f"导航项「{label}」在页头")
    c.ok(home.count("data:image/png;base64,") == 1, "★ 校徽整页只内嵌一份")
    c.ok("个人中心" not in home, "★ 没有假「个人中心」")
    c.ok("<footer" in home and "河海大学" in home, "页脚仍在")
    # 没 bind() 时必须明确报错，而不是到渲染时才莫名其妙地崩
    saved, ui_ai._C = ui_ai._C, None
    try:
        try:
            ui_ai.render_ai_home(DATA, None); c.ok(False, "没 bind 却没报错")
        except RuntimeError:
            c.ok(True, "★ 没 bind() → 当场 RuntimeError")
    finally:
        ui_ai._C = saved
    c.ok(ui_ai._esc("<b>&'") == "&lt;b&gt;&amp;&#x27;", "★ _esc 转义 < & '")
    # ★ extra_css 真的生效：页面专属 CSS 被拼到外壳样式之后带上
    _probe = ui_ai.shell(DATA, "t", "/ai", "<p>x</p>",
                         extra_css="<style>.zz-probe{color:red}</style>").decode("utf-8")
    c.ok(".zz-probe{color:red}" in _probe and "</html>" in _probe,
         "★ shell(extra_css=…) 真的把页面专属 CSS 带上了")
    return c.report()


def test_modules() -> int:
    c = Checker()
    print(BAR); print("② 模块表与真实阶段一一对应"); print(BAR)
    mods = ui_ai.modules()
    real = [m for m, _ in console.REPORT_STAGES]
    c.ok([m for m, _ in mods] == real, "★ 标记逐个来自 REPORT_STAGES 且顺序一致", str(mods))
    # ★ 钉住具体映射：错配时这两条会当场红（旧写法是恒真的，等于没测）
    c.ok(dict(mods).get("✓ 报告工程已同步") == "环境自检 · 工程同步",
         "第一条：工程同步 → 环境自检 · 工程同步")
    c.ok(dict(mods).get("── ② AI 撰写判断类章节") == "大模型撰写判断正文",
         "大模型那一步的名字钉住了")
    c.ok(len(mods) == len(real), f"模块数一致（{len(mods)}）")
    # ★ 标记对不上时必须当场报错，不许静默
    old = console.REPORT_STAGES
    try:
        console.REPORT_STAGES = old + [("── ⑨ 新加的一步", "某步")]
        try:
            ui_ai.modules(); c.ok(False, "插了一步却没报错（应当 ValueError）")
        except ValueError:
            c.ok(True, "★ 插了一步 → 当场 ValueError（不会静默配错）")
    finally:
        console.REPORT_STAGES = old
    return c.report()


def test_routes() -> int:
    c = Checker()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("③ 路由：/ai 通了吗"); print(BAR)
        code, home = get(base + "/ai")
        c.ok(code == 200, "/ai 返回 200", str(code))
        c.ok(ui_ai.BRAND in home, "/ai 页头有平台名")
        c.ok("快捷操作" in home and 'data-action=' in home,
             "/ai 真的渲染了 ui_ai 的首页（不是 404 兜底页）")
        code2, home2 = get(base + "/")
        c.ok(code2 == 200 and "27-188-10-1" in home2, "旧的 / 没被弄坏（数据集仍列出来）")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_home() -> int:
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("④ 对话式首页"); print(BAR)
    c.ok(f"<h1>{ui_ai.BRAND}</h1>" in home, "★ 大标题里就是平台名（不是别处碰巧有）")
    c.ok(ui_ai.SUB in home, "有一句平台定位")
    c.ok("id='aigq'" in home and "请输入您的问题或指令" in home, "有输入框 + 提示语")
    c.ok("id='aisend'" in home and "➤" in home and "border-radius:50%" in home,
         "发送按钮在（圆形 + ➤）")
    c.ok("快捷操作" in home, "有「快捷操作」区")
    for a in ui_ai.ACTIONS:
        c.ok(a["title"] in home, f"卡片「{a['title']}」在首页")
        c.ok(f"data-action='{a['id']}'" in home, f"卡片带 data-action='{a['id']}'")
    c.ok(home.count("data-action=") == len(ui_ai.ACTIONS),
         f"卡片数 == ACTIONS 条数（{len(ui_ai.ACTIONS)}）")
    # 计数必须带引号收口：CSS 里也有 `.aicardmain`/`.aicard` 选择器，
    # 直接数裸串会恒 >1（所以一律数 `class='…'`）。
    c.ok(home.count("class='aicardmain'") == 1, "★ 主卡只有一张（一大三小）")
    c.ok(home.count("class='aicard'") == len(ui_ai.ACTIONS) - 1, "★ 三张小卡")
    c.ok("开始分析" in home, "主卡有「开始分析」按钮")
    c.ok("#0f1720" not in home, "★ 首页没有黑底")
    c.ok("stroke='currentColor'" in home and "aiico" in home,
         "★ 线性 SVG 图标（stroke 走 currentColor）+ 圆角方形浅底 .aiico")
    c.ok("border-radius:8px" in home, "图标底是圆角方形（不是圆点）")
    # ⚠ 一定要在 <body> 之后取值：CSS 在 <head>，而选择器名里就有 .aihero/.aiqtip，
    #   在整页上 index() 会先命中 CSS，顺序断言永远不可能成立（踩过一次）。
    _body = home[home.index("<body"):]
    _idx = [_body.index(x) for x in ("aihero", "id='aigq'", "aiqtip", "快捷操作",
                                     "class='aicardmain'")]
    c.ok(_idx == sorted(_idx),
         "★ 页面顺序：大标题 → 输入框 → 提示 → 快捷操作 → 卡片", str(_idx))
    _dark = _dark_blocks(home)
    c.ok("--bg:" in _dark and "--ink:" in _dark,
         "★ 深色模式给了整页底色与标题墨色（否则标题在白底上变白、看不见）")
    c.ok(home.count("#0b2d45") == 1,
         "★ 标题色只在 :root 里定义一次，其余一律 var(--ink)", str(home.count("#0b2d45")))
    return c.report()


def test_chat_contract() -> int:
    """★ 契约组：换 agent 后**这组必须继续全绿**（它只验结构，不验今天怎么指路）。"""
    c = Checker()
    print(BAR); print("⑤ 聊天契约（结构，换 agent 也不许变）"); print(BAR)
    ids = {a["id"] for a in ui_ai.ACTIONS}
    for q in ("生成一份报告", "看看电池数据", "哪些通道在跑", "上次的报告在哪",
              "最新的数据怎么样", "报告在哪", "查看测试", "随便聊聊", "", "   ",
              "asdf123"):
        r = ui_ai.chat_reply(q)
        c.ok(isinstance(r, dict) and set(r) == {"text", "actions"},
             f"「{q}」返回结构恰好 {{text, actions}}",
             str(set(r) if isinstance(r, dict) else r))
        c.ok(isinstance(r["text"], str) and r["text"], f"「{q}」text 是非空字符串")
        c.ok(all(set(a) == {"id", "title", "desc", "href"} for a in r["actions"]),
             f"「{q}」每个动作字段恰好 {{id,title,desc,href}}")
        c.ok({a["id"] for a in r["actions"]} <= ids,
             f"「{q}」动作 id 全在 ACTIONS 登记表里")
    # ★ 自洽性：防将来随手改串（少一个 id = chat_reply 当场 KeyError → 路由 500）
    c.ok({aid for aid, _ in ui_ai._RULES} <= ids,
         "★ _RULES 里的每个 id 都在 ACTIONS 登记表里")
    c.ok(set(ui_ai._CHAT_SAY) == {aid for aid, _ in ui_ai._RULES},
         "★ _CHAT_SAY 与 _RULES 一一对应（少一个就是 KeyError/500）")
    return c.report()


def test_chat_routing() -> int:
    """★ 当前实现组：验**这个关键词路由器**的行为。
    换 agent 后**这一组应当整组重写或删除**（那时"指路规则"不存在了）。"""
    c = Checker()
    print(BAR); print("⑥ 关键词指路（当前实现，换 agent 后重写）"); print(BAR)
    for q, want in (("生成一份报告", "report"), ("看看电池数据", "data"),
                    ("哪些通道在跑", "live"), ("上次的报告在哪", "reports"),
                    ("最新的数据怎么样", "data"),      # 歧义：不许被「报告」抢
                    ("报告在哪", "reports"),           # ★ 结构性反转：看报告 ≠ 生成报告
                    ("有哪些报告", "reports"),
                    ("查看报告", "reports"),
                    ("查看测试", "live"),              # ★ 「查看」不许抢 live
                    ("查看进行中的测试", "live"),
                    ("在跑的数据", "live")):
        r = ui_ai.chat_reply(q)
        c.ok(want in [a["id"] for a in r["actions"]], f"「{q}」指向 {want}")
        c.ok(len(r["actions"]) == 1, f"「{q}」命中后只给 1 个动作（不是一堆）")
    r0 = ui_ai.chat_reply("")
    c.ok(len(r0["actions"]) == len(ui_ai.ACTIONS), "空输入 → 给出全部动作")
    for q in ("生成一份报告", "电池状态好不好", "随便聊聊", "", "   ", "asdf123"):
        t = ui_ai.chat_reply(q)["text"]
        c.ok(re.search(r"\d", t) is None,
             f"★「{q}」的回话里没有任何数字（结构上不可能编数据结论）", t)
        c.ok(t and len(t) < 120, f"「{q}」回话是一句话，不是一篇文章")
    return c.report()


def test_chat_wired() -> int:
    """首页输入框必须真的接上 /ai/chat，且 Task 3 的过渡实现已被换掉。"""
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("⑦ 首页输入框接上聊天"); print(BAR)
    c.ok("fetch('/ai/chat?q='" in home, "★ 输入框真的去调 /ai/chat")
    c.ok("（问答接口由后面的任务接上）" not in home,
         "★ Task 3 的过渡文案已经消失（不许把过渡态忘在原地）")
    c.ok("\"<a class='aibtn2' href='\" +" in home,
         "★ 动作真的被拼成 <a class='aibtn2' href=…>（不是只存在字面量）")
    c.ok("aiEsc(" in home, "回话文本插入 DOM 前过了转义（防注入）")
    c.ok("aiStopTyping(" in home, "★ 发送/回话前都清旧定时器（连点两次不叠字）")
    c.ok("encodeURIComponent" in home, "参数做了 URL 编码")
    return c.report()


def test_pick_panel() -> int:
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("⑧ 选通道浮层"); print(BAR)
    c.ok(home.count("id='pick_") == 4, "★ 四个通道下拉（a/b/c/d）", str(home.count("id='pick_")))
    for role in ("a", "b", "c", "d"):
        c.ok(f"id='pick_{role}'" in home, f"下拉 {role} 在")
    c.ok("value='10-1' selected" in home, "★ 默认值已填好并选中（10-1）")
    # ⚠ 不能用裸 "display:none"：CSS 的 .aimask 里也有这一串，那样等于恒真。
    #   要钉的是**行内**那一条（浮层默认收起）。
    c.ok("id='aimask' style='display:none'" in home, "★ 浮层默认收起（不挡首页）")
    c.ok("fetch('/ai/run?" in home and "method:'POST'" in home, "★ 确认后真的 POST /ai/run")
    c.ok("四个通道必须各不相同" in home, "前端有「不许重复」提示")
    c.ok("暂无数据，无法开始" not in home, "★ 有数据时不显示「暂无数据」")
    # ★ 别用裸 "aiOpen()" —— `function aiOpen()` 的定义里也有这串，等于恒真。
    #   要钉的是"主卡按钮真的接到打开浮层"这条**接线**。
    c.ok("onclick='aiPick()'" in home and "function aiPick()" in home,
         "★ 主卡按钮接线在（onclick='aiPick()' + 函数真存在）")
    c.ok(re.search(r"function aiPick\(\)\s*\{\s*aiOpen\(\)", home) is not None,
         "★ aiPick() 的函数体里确实调了 aiOpen()（钉住接线本身）")
    c.ok("由 Task 5 接上" not in home, "★ Task 3/4 留下的过渡注释已消失")
    return c.report()


def test_pick_panel_empty() -> int:
    """数据为空时：主卡按钮必须是 disabled 的，且不许出现浮层（否则点下去抛 TypeError）。"""
    c = Checker(); print(BAR); print("⑩ 没有数据时的选通道浮层"); print(BAR)
    empty = Path("_console_test_empty")
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir(parents=True)
    try:
        home = ui_ai.render_ai_home(empty, SHARE).decode("utf-8")
        c.ok("暂无数据，无法开始" in home, "★ 主卡按钮变成 disabled 的那句实话")
        c.ok("class='aibtn' disabled" in home, "按钮真的 disabled（精确属性串）")
        # ⚠ 不能断言裸 "开始分析" —— 那个 disabled 按钮的 title 里就写着"…无法开始分析"。
        #   要钉的是**按钮标签**（也就是那个会调 aiPick() 的可点按钮）不存在。
        c.ok(">开始分析</button>" not in home and "onclick='aiPick()'" not in home,
             "★ 没有任何可点的「开始分析」按钮（死按钮不存在）")
        c.ok("id='aimask'" not in home, "没有通道就不渲染浮层（少一块 DOM）")
        # ⚠ 不能断言裸 "if (!m)" —— aiStart() 里也有一个同样的守卫，那样等于没测 aiOpen。
        #   把 aiOpen 的函数体切出来再查（`\n}` 收口：内层大括号都是缩进的）。
        _aiopen = re.search(r"function aiOpen\(\)\s*\{(.*?)\n\}", home, re.S)
        c.ok(_aiopen is not None and "if (!m)" in _aiopen.group(1),
             "★ aiOpen() 的函数体里有 null 兜底（别处再调也不会抛 TypeError）")
    finally:
        shutil.rmtree(empty, ignore_errors=True)
    return c.report()


def test_run_start() -> int:
    """真起一次任务 —— 跑的是**假入口脚本**，不碰真机。"""
    c = Checker()
    add_fake_entry()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("⑨ 起任务（跑假脚本）/ 服务端校验"); print(BAR)
        code, body = get(base + "/ai/run?a=10-1&b=10-2&c=10-3&d=10-4")
        c.ok(code == 200 and "电芯 SOH 分析进度" in body, "/ai/run 页面 200 且有标题", str(code))
        c.ok("本次对比：10-1 vs 10-2 vs 10-3 vs 10-4" in body,
             "本次对比的四个通道都写出来了（顺序也对）")
        # ① 服务端不许信任前端：三种非法输入都必须拒绝，且**一个进程都不许起**。
        #    ★ 先把上一次的 logs/ 清掉，再把"起没起进程"交给哨兵文件回答 ——
        #      只看 status.state 是测不出来的（陈旧 state 或"已经跑完"都会让它恒真）。
        _clear_report_state()
        _c1, js1 = post(base + "/ai/run?a=&b=&c=&d=")
        c.ok(_json_of(js1) is not None and _json_of(js1).get("ok") is False,
             "★ 空通道被服务端拒绝", js1)
        _c1b, js1b = post(base + "/ai/run?a=10-1&b=10-1&c=10-3&d=10-4")
        c.ok(_json_of(js1b) is not None and _json_of(js1b).get("ok") is False,
             "★ 重复通道被拒绝", js1b)
        _c1c, js1c = post(base + "/ai/run?a=10-1&b=10-2&c=10-3")
        c.ok(_json_of(js1c) is not None and _json_of(js1c).get("ok") is False,
             "★ c/d 只给一个也被拒绝", js1c)
        st0 = _json_of(get(base + "/report/status")[1])
        c.ok(st0 is not None and st0.get("state") == "idle",
             "★ 三次非法请求后状态仍是 idle（没有任务被起）",
             str(st0.get("state") if st0 else st0))
        # ★ 哨兵给一小段有界等待：脚本是异步起的，若真被起了它会在此窗口内 touch 出来。
        #   （不等就查，等于"永远看不到哨兵"——那条断言又会变成恒真。）
        for _ in range(10):
            if SENTINEL.exists():
                break
            time.sleep(0.2)
        c.ok(not SENTINEL.exists(), "★ 非法请求时假脚本一次都没被执行（哨兵不存在）")
        # ② 合法四通道 → 真起（假脚本秒完）
        _clear_report_state(); add_fake_entry()
        _c3, js3 = post(base + "/ai/run?a=10-1&b=10-2&c=10-3&d=10-4")
        d3 = _json_of(js3)
        c.ok(d3 is not None and d3.get("ok") is True, "★ 合法四通道 → 起任务成功", js3)
        st = {}
        for _ in range(60):
            st = _json_of(get(base + "/report/status?since=0")[1]) or {}
            if st.get("state") != "running":
                break
            time.sleep(0.2)
        c.ok(st.get("state") == "done", f"★ 假任务跑完（state={st.get('state')}）", str(st.get("state")))
        c.ok(st.get("stage") == len(console.REPORT_STAGES) - 1,
             f"★ 阶段推进到最后一格（stage={st.get('stage')}）", str(st.get("stage")))
        c.ok(st.get("report") is True, "★ 产物出现（报告链接会亮）")
        c.ok(SENTINEL.exists(), "★ 合法请求真的把假脚本执行了（哨兵在）")
        # ③ 老式两通道调用（只给 a/b）仍必须合法 —— 新校验别把老流程误伤
        _clear_report_state(); add_fake_entry()
        _c4, js4 = post(base + "/ai/run?a=10-1&b=10-2")
        d4 = _json_of(js4)
        c.ok(d4 is not None and d4.get("ok") is True,
             "★ 只给 a/b 的老式两通道调用仍然合法", js4)
        st4 = {}
        for _ in range(60):
            st4 = _json_of(get(base + "/report/status?since=0")[1]) or {}
            if st4.get("state") != "running":
                break
            time.sleep(0.2)
        c.ok(st4.get("state") == "done" and SENTINEL.exists(),
             f"★ 老流程真的跑起来了（state={st4.get('state')} · 哨兵在）",
             str(st4.get("state")))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_run_page() -> int:
    """★ 分析进度页：模块条 / 浅色时间线 / 真实轮询 / 逐字吐 / 贴底 / 完成态。

    只验**页面结构**（渲染出的 HTML），不跑任务 —— 那是 ⑨ 的活。
    ⚠ 属性串一律单引号（本文件 HTML 属性风格）；数元素只数**带引号的完整属性串**
      （CSS 在 <head>，裸串 .aimod/.aitl 会先命中样式块，那样等于恒真）。
    """
    c = Checker()
    html = ui_ai.render_ai_run(DATA, SHARE,
                               {"a": "10-1", "b": "10-2", "c": "10-3", "d": "10-4"}
                               ).decode("utf-8")
    print(BAR); print("⑪ 进度页：模块条 / 时间线 / 轮询 / 贴底"); print(BAR)
    mods = ui_ai.modules()
    c.ok(html.count("class='aimod'") + html.count("class='aimod ") == len(mods),
         f"★ 模块节点恰好 {len(mods)} 个", str(html.count("class='aimod'")))
    for _mk, name in mods:
        c.ok(name in html, f"模块「{name}」在模块条里")
    c.ok(html.count("id='sec") == len(mods), "★ 七个分析段都渲染了", str(html.count("id='sec")))
    c.ok(html.count("id='out") == len(mods), "★ 每段一个产出容器")
    c.ok("class='aitl'" in html, "思考过程用浅色时间线容器")
    c.ok("#0f1720" not in html, "★ 绝不用黑底（用户明确要求）")
    c.ok("id='aibar'" in html and "id='aipct'" in html, "总进度条 + 百分比在")
    c.ok("role='progressbar'" in html, "进度条有无障碍语义")
    c.ok("id='ainow'" in html, "有「正在分析：××模块」")
    c.ok("取消任务" in html and "disabled" in html, "取消按钮在（本任务先 disabled，Task 9 接通）")
    c.ok("暂停" not in html and "继续" not in html, "★ 没有暂停/继续（用户拍板只留取消）")
    c.ok("/report/status?since=" in html, "★ 进度与日志来自真实的 /report/status")
    c.ok("function aiPush(" in html and "function aiTyping(" in html, "★ 逐字吐")
    c.ok("prefers-reduced-motion" in html and "AIRUN_REDUCED" in html, "尊重「减少动态效果」")
    c.ok("function aiStick(" in html and "回到最新" in html, "★ 自动贴底 + 上翻时浮出「回到最新」")
    # ★ 回归（真机上踩到过）：页面自己在长 → 程序化滚动落在旧布局的半路上，
    #   那一下的 scroll 事件被误判成"用户往上翻" → 贴底被永久关掉（实测卡在 74/364）。
    #   所以：滚到哪儿要记下来（AIRUN_AT），自己滚的那一下必须跳过。
    c.ok("AIRUN_AT" in html and "Math.abs(y - AIRUN_AT) < 4" in html,
         "★ 自己滚的那一下不算「用户往上翻」（贴底不会被页面自己踢掉）")
    c.ok("var AIMODS = " in html, "模块表以 JSON 嵌进页面（供逐行归段）")
    c.ok("</script" not in html.split("var AIMODS")[-1][:4000], "★ AIMODS 里不含裸的 </script（防脚本注入/截断）")
    # ★ 完成态：两个入口复用既有 /report/file（下载加 dl=1），不许另起一套 URL
    # ⚠ 不能断言 `&dl=1`：JS 里 href 属性按 HTML 规矩写成 `&amp;dl=1`（那串里没有 `&dl`）。
    c.ok("'/report/file?a='" in html and "dl=1" in html,
         "★ 完成后的「打开/下载」复用 /report/file（下载走 dl=1）")
    c.ok("打开报告" in html and "下载报告" in html, "两个按钮的字都在（完成任务后浮出）")
    c.ok("id='ailink'" in html, "有承接报告链接的容器")
    # ★ 失败/取消必须大声说，不许静默当成功（需求第八条）
    c.ok("出错了" in html and "已取消" in html, "★ 失败/取消有明确文案")
    c.ok("id='aijump'" in html and "function aiJump(" in html, "「回到最新」按钮接线在")
    return c.report()


def test_run_page_aimods() -> int:
    """★ 嵌进页面的模块表必须与 ui_ai.modules() 逐项一致（唯一出处的回归闸）。"""
    c = Checker()
    html = ui_ai.render_ai_run(DATA, SHARE, {"a": "10-1", "b": "10-2"}).decode("utf-8")
    print(BAR); print("⑫ 模块表嵌入（唯一出处）"); print(BAR)
    m = re.search(r"var AIMODS = (\[.*?\]);", html, re.S)
    c.ok(m is not None, "★ 页面里有 AIMODS 定义")
    if m:
        got = json.loads(m.group(1))
        want = [{"mark": mk, "name": nm} for mk, nm in ui_ai.modules()]
        c.ok(got == want, "★ AIMODS 与 modules() 完全一致", json.dumps(got, ensure_ascii=False)[:200])
    return c.report()


if __name__ == "__main__":
    # ★ 夹具由本文件自己造：selftest_console.py 的 make_fake_data / make_fake_share 会写
    #   _console_test_data 与 _console_test_share。不自己造的话，在干净检出上单独跑本文件
    #   会因为"一个数据集都没有"而假红（盒子上的 glob 顺序恰好排在 selftest_console 后面才没露馅）。
    make_fake_data()
    make_fake_share()
    rc = (test_shell() | test_modules() | test_routes() | test_home()
          | test_chat_contract() | test_chat_routing() | test_chat_wired()
          | test_pick_panel() | test_pick_panel_empty() | test_run_start()
          | test_run_page() | test_run_page_aimods())
    raise SystemExit(rc)
