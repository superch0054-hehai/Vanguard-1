#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui_ai.py 的离线测试。复用 selftest_console 的 Checker 与相对路径常量。"""
import re
import subprocess
import sys
import time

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
    return subprocess.Popen(
        [sys.executable, "console.py", "--data-dir", str(DATA),
         "--share-dir", str(SHARE), "--port", str(port)],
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


if __name__ == "__main__":
    # ★ 夹具由本文件自己造：selftest_console.py 的 make_fake_data / make_fake_share 会写
    #   _console_test_data 与 _console_test_share。不自己造的话，在干净检出上单独跑本文件
    #   会因为"一个数据集都没有"而假红（盒子上的 glob 顺序恰好排在 selftest_console 后面才没露馅）。
    make_fake_data()
    make_fake_share()
    rc = (test_shell() | test_modules() | test_routes() | test_home()
          | test_chat_contract() | test_chat_routing() | test_chat_wired())
    raise SystemExit(rc)
