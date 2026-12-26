from __future__ import annotations

from pathlib import Path

from ui.css import HOME_CSS
from ui.qa_css import CHAT_P2_CSS
from ui.qa_js import home_js
from ui.shell import BRAND, SUB, _c, _esc, _icon, shell

import report_datasets

# ============================================================================
# ② 内容常量与聊天契约：界面上"说什么"全集中在这一块（改一处即全改）
# ============================================================================

# ---- 动作登记表：首页卡片、聊天提示、导航都从这里生成（改一处即全改）----
#   href：给首页**卡片**与聊天回话的**动作按钮**接线。
#   ★ 首页那四张卡**故意不渲染成链接**（走 onclick / 纯 div），免得出现死链；
#     而聊天回话按契约会把动作渲染成 <a href>。
#   ★ report→'#pick'（不是 /ai/run）：聊天里"生成报告"要先带用户**确认四个通道**，
#     锚点触发前端 aiOpen() 打开选通道浮层；裸 GET /ai/run 是空参、永远"准备中"。
#     reports→/reports 这条路由已落地。
ACTIONS = [
    {"id": "report", "title": "生成 SOH 分析报告",
     "desc": "选择设备与具体数据集 → 计算指标 → 大模型撰写判断 → 校验 → 生成完整报告。约 1~2 分钟，过程可见。",
     "href": "/neware/reports/new", "primary": True},
    {"id": "data", "title": "电池数据总览",
     "desc": "逐圈曲线、容量与库伦效率", "href": "/neware/datasets/neware"},
    {"id": "live", "title": "运行台",
     "desc": "八通道实时看板", "href": "/neware/devices/bts"},
    {"id": "reports", "title": "历史报告",
     "desc": "打开或下载最近生成的报告", "href": "/neware/reports"},
]

# 展示名只说人话，但每个都必须对应一件真事。


# ---------------------------------------------------------------------------
# 聊天契约（★ 整套设计里最重要的"缝"）
#
#   返回结构固定：{"text": 一段话, "actions": [{"id","title","desc","href"}, …]}
#   今天 = 关键词指路（**不做任何数据判断**，所以回话里一个数字都没有）；
#   将来把这个函数换成 agent 调用即可 —— 只要还返回这个结构，
#   ui_ai 之外（含所有前端 JS）一行都不用改。
# ---------------------------------------------------------------------------
_CHAT_HINT = ("我只能做这几件事（都是真能做的）：生成 SOH 分析报告、看电池数据、"
              "去运行台看实时状态、找历史报告。点一个试试。")
_CHAT_SAY = {
    "report": "好，我先带你确认四个通道，然后开始跑分析。",
    "data": "带你看已采集的数据：逐圈曲线、容量与库伦效率都在里面。",
    "live": "带你看正在跑的通道：拉到第几行、最近更新什么时候。",
    "reports": "带你看已经出过的报告，可以打开也可以下载。",
}
# ★ 规则**先到先得**（命中即返回），所以顺序是有意的、别随手调：
#   1) reports 排第一：「上次的报告在哪」「有哪些报告」「报告在哪」里都含「报告」，
#      而用户真正想去的是"找历史报告"那一页 —— 这是最容易被抢的一类说法。
#   2) report 只认"要生成"的动词，**不再**只凭「报告」二字（否则"看报告"会被引去生成）。
#   3) live 排在 data 前面：「查看测试」「查看进度」里既有 live 的词又有 data 的「查看」，
#      而"在跑 / 在测"比"查看"明确得多。
# ⚠ 已知权衡（宁可落到"我能做这几件事"那句菜单，也不猜错）：关键词路由天生分不清
#   「历史曲线 / 下载曲线 / 上次生成的数据」这类"要数据却被弱词（历史/下载/上次）抢走"的情况。
#   真要把这些分开得做带权重的语义匹配 —— 那正是将来 agent 该干的活。
_RULES = (
    ("reports", ("下载", "历史", "上次", "之前", "有哪些报告", "报告在哪", "看报告",
                 "查看报告", "找报告", "最近报告")),
    ("report", ("生成", "出一份", "跑一份", "做一份", "出报告", "重新生成", "分析报告")),
    ("live", ("在跑", "在测", "进行中", "进度", "测试", "运行台")),
    ("data", ("数据", "曲线", "容量", "效率", "查看")),
)


def _action_of(aid: str) -> dict:
    """从登记表里取一条动作、脱成纯数据（只留契约里的四个字段）。"""
    a = next((x for x in ACTIONS if x["id"] == aid), None)
    if a is None:
        raise ValueError(f"登记表里没有 id={aid!r} 的动作")
    return {"id": a["id"], "title": a["title"], "desc": a["desc"], "href": a["href"]}


def chat_actions() -> list[dict]:
    """聊天回话里能带的动作（契约形状）—— **只给"指路"用**。

    ★ 关键边界：接上 agent 之后，这些动作**仍然由我们自己给、前端当普通链接走**，
      agent 一个字都决定不了（更不能让它去执行任何事）。见 agent_client.py 的说明。
    """
    return [_action_of(a["id"]) for a in ACTIONS]


def chat_reply(text: str) -> dict:
    """★ 契约：{"text": str, "actions": [{id,title,desc,href} …]}（见上面那块注释）。

    今天只做"关键词指路"：命中哪个动作就把话说向它、并把那条动作交出去；
    一个字都没命中（含空输入）就把全部动作摆出来当菜单。
    **这里绝不算任何数据** —— 回话里连一个阿拉伯数字都不会有（测试钉死这条）。
    """
    q = (text or "").strip()
    for aid, keys in _RULES:
        if any(k in q for k in keys):
            return {"text": _CHAT_SAY[aid], "actions": [_action_of(aid)]}
    return {"text": _CHAT_HINT, "actions": [_action_of(a["id"]) for a in ACTIONS]}


def actions_for_text(text: str) -> list[dict]:
    """**照着一句话**（agent 的回答）挑出该给的动作 —— 只挑它真的指到的那些。

    ★ 为什么要有这个（用户 2026-10-16 指出）：agent 那条路原来**无条件把四条动作全给出去**，
      于是回答下面又出现四个按钮，和页面上"快捷操作"那四张卡**一模一样** —— 重复。
      现在按同一张关键词表 `_RULES` 从**回答正文**里认，认到才给：
        · 答完就没下文了（"10-1 跑了 104 圈"）→ 一条都不给；
        · 回答里让你"去数据页看逐圈曲线" → 给「电池数据总览」；
        · 让你"点生成 SOH 分析报告" → 给「生成 SOH 分析报告」。
    ★ 顺序按登记表 `ACTIONS`（稳定），**不是**按 `_RULES` 的优先级 —— 那是给"猜问题"用的。
    ⚠ 权衡：关键词匹配天生会有"答里提到某词但并没让你去那一页"的误给（比如答案里出现"容量"）。
      宁可多给一条相关的，也不要漏掉真正的指路 —— 但**绝不再"全给四条"**。
    """
    t = text or ""
    # ★ 先摘掉"数据说明"里的词，再拿去匹配（2026-10-16 用户截图里看到的误伤：
    #   回答里的「测试编号 282」含"测试"⇒ 冒出一个「进行中的测试」按钮，可它并不是在指路）。
    import re as _re
    t = _re.sub(r"测试编号\s*[0-9A-Za-z\-]+", " ", t)
    t = _re.sub(r"第\s*\d+\s*圈", " ", t)
    hit = {aid for aid, keys in _RULES if any(k in t for k in keys)}
    return [_action_of(a["id"]) for a in ACTIONS if a["id"] in hit]












# ============================================================================
# ⑦ 页面函数（每页一个，签名统一 (root, share_dir)；后面各页连在这后面）
#   页面专用的私有小件（图标/卡片/JS）也放这一区块里，跟用它的页面挨着。
# ============================================================================


def _card_body(a: dict, primary: bool, can_run: bool = True) -> str:
    """一张快捷操作卡。primary=True 是那张"一大三小"里的大卡。

    ★ 卡片一律从 ACTIONS 生成（标题/说明只有一处出处）；
      data-action 让测试能精确断言"哪四条动作被渲染出来了"。
    ★ can_run=False（没有任何可选通道）时主卡按钮渲染成 **disabled** 并说实话 ——
      否则按钮点下去 aiOpen() 找不到浮层、当场静默抛 TypeError（那正是"盒子上还没采到数据"的真实路径）。
    """
    cls = "aicardmain" if primary else "aicard"
    head = (f"<div class='aicardh'><span class='aiico'>{_icon(a['id'])}</span>"
            f"<b>{_esc(a['title'])}</b></div>")
    body = f"<div class='aicardd'>{_esc(a['desc'])}</div>"
    if not primary:
        # ★ 三张小卡是**真入口**（用户 2026-10-15：顶部导航取消，靠这三张卡进出）——
        #   必须是 <a>，不是看着像按钮的死 div。目标地址来自 ACTIONS（唯一出处）。
        return (f"<a class='{cls}' data-action='{_esc(a['id'])}' href='{_esc(a['href'])}'>"
                f"<div class='aicardtop'>{head}{body}</div></a>")
    if can_run:
        btn = (f"<a class='aibtn' href='{_esc(a['href'])}'>去生成报告</a>")
    else:
        btn = ("<button type='button' class='aibtn' disabled "
               "title='还没有采集到任何数据，无法开始分析'"
               ">暂无数据，无法开始</button>")
    return (f"<div class='{cls}' data-action='{_esc(a['id'])}'>"
            f"<div class='aicardtop'>{head}{body}</div>{btn}</div>")


# 每个角色下拉的默认通道（口径与已移除的旧报告卡片一致：对① 长循环 10-1/10-2，
# 对② 倍率 10-3/10-4）。数据里没有这个通道时不加 selected —— 浏览器会回落显示第一项，
# 于是四个下拉**可能默认重复**；两道闸（前端去重 + 服务端去重）会拦住它。
DEFAULT_PICK = {"a": "10-1", "b": "10-2", "c": "10-3", "d": "10-4"}
_ROLE_LABEL = {"a": "长循环 · 实验样", "b": "长循环 · 对比样",
               "c": "倍率 · 实验样", "d": "倍率 · 对比样"}


def pick_panel(root: Path) -> str:
    """选通道浮层：四个下拉、默认值已填、默认收起。

    ★ 这是"先确认再开跑"的那一步（用户选的方案 B）：点主卡 → 浮层 → 开始分析。
      下拉里的通道全部来自**真实数据集**（load_manifest + short_channel），
      数据集为空就整块不渲染（返回 ""），免得给一个选不出东西的空浮层。
    """
    c = _c()
    chans = sorted({c.short_channel(str(r.get("channel") or "")) for r in c.load_manifest(root)}
                   - {""})
    if not chans:
        return ""

    def opts(want: str) -> str:
        return "".join(
            f"<option value='{_esc(x)}'{' selected' if x == want else ''}>{_esc(x)}</option>"
            for x in chans)

    rows = "".join(
        f"<label class='aipk'>{_esc(_ROLE_LABEL[k])}"
        f"<select id='pick_{k}'>{opts(DEFAULT_PICK[k])}</select></label>"
        for k in ("a", "b", "c", "d"))
    return (f"<div class='aimask' id='aimask'>"
            f"<div class='aidlg' role='dialog' aria-label='确认这次对比的四个通道'>"
            f"<h3>确认这次对比的四个通道</h3>"
            f"<div class='airows'>{rows}</div>"
            f"<div class='aifoot'>"
            f"<button type='button' class='ghost' onclick='aiClose()'>先不跑</button>"
            f"<button type='button' onclick='aiStart()'>开始分析</button></div>"
            f"<div class='aimsg2' id='aimsg2'></div></div></div>")


def render_ai_home(root: Path, share_dir) -> bytes:
    """对话式首页。

    ★ 所有页面函数统一用 (root, share_dir) 签名，便于路由统一分派；
      share_dir 这个参数暂时用不到，**不是漏删的**，别删。
    """
    primary = next((a for a in ACTIONS if a.get("primary")), None)
    if primary is None:
        raise ValueError("ACTIONS 里没有任何一条标 primary=True：首页需要那张大卡，"
                         "请先在 ②内容常量 里指定")
    smalls = [a for a in ACTIONS if not a.get("primary")]
    # ★ 浮层有没有内容 == 有没有可选通道 == 能不能开跑。算一次、两处共用
    #   （不能再"卡片按钮无条件可点、浮层却可能是空串" —— 点下去会静默抛 TypeError）。
    _panel = ""
    try:
        _can_report = any(x.get("selectable") for x in report_datasets.device_cards(root))
    except Exception:  # noqa: BLE001
        _can_report = False
    body = (
        # ★ P2：左侧会话面板 + 右侧聊天主区。主区里的 ID/顺序/文案保持原样，只加外壳。
        f"<div class='aichat'>"
        f"<aside class='aisessions' id='aisessions'>"
        f"<div class='aisess-head'><b>会话</b>"
        f"<button type='button' id='aisessnew'>＋ 新建</button></div>"
        f"<input id='aisessq' type='search' placeholder='搜索会话…'>"
        f"<div id='aisesslist'></div></aside>"
        f"<main class='aimain'>"
        f"<div class='aihero'><h1>{_esc(BRAND)}</h1>"
        f"<p class='sub'>{_esc(SUB)}</p></div>"
        # ★ 助手状态：一行小字，标题与输入框之间（不占导航、不抢注意力）。
        #   服务端只放空壳（hidden），内容由 home_js 的 aiHealthCheck() 一次性拉取。
        f"<div class='aihealth' id='aihealth' role='status' aria-live='polite' hidden></div>"
        # ★ P2 批 2：上下文环空壳（默认 hidden；每次 done 由 aiCtxSet() 刷新，
        #   拿不到就写「上下文：未知」—— 不猜百分比）。
        f"<div class='aictx' id='aictx' hidden></div>"
        f"<div class='aigq'>"
        # ★ 语音输入：话筒在输入框**之前**（默认 hidden —— 非安全上下文由 aiRecHint() 保持隐藏）
        f"<button id='aimic' type='button' title='语音输入' aria-label='语音输入' hidden>"
        f"<svg viewBox='0 0 24 24' width='18' height='18' fill='none' stroke='currentColor'"
        f" stroke-width='2' stroke-linecap='round'>"
        f"<path d='M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z'/>"
        f"<path d='M5 11a7 7 0 0 0 14 0M12 18v3'/></svg></button>"
        f"<input id='aigq' type='text' autocomplete='off' "
        f"placeholder='请输入您的问题或指令…'>"
        # ★ 录不了音时**如实说**（不假装麦克风能用）；安全上下文下这句话一直藏着
        f"<span id='aimichint' class='muted' hidden>语音输入需要 HTTPS 或在本机打开</span>"
        f"<button id='aisend' type='button' title='发送' onclick='aiAsk()'>➤</button></div>"
        f"<div class='aiqtip'>提示：可以输入“生成 SOH 分析报告”、“查看电池数据”…"
        f"　<a href='#' id='ainew' onclick='aiNewChat();return false;'>开始新对话</a></div>"
        # ★ 回话区紧挨着输入框（用户 2026-10-16 指出：原来排在"快捷操作"**下面**，
        #   回答看着像那四张卡的脚注）。顺序：输入框 → 回话 → 快捷操作。
        f"<div class='aimsg' id='aimsg'></div>"
        # ★ 待确认条：助手"请求生成报告"时出现（服务端只放空壳，内容由 JS 拉 /ai/pending 填）
        f"<div class='aiconfirm' id='aiconfirm' hidden></div>"
        # ★ 快捷操作整块（标题 + 卡）包一层：**一开始聊就把它们收起来** ——
        #   否则那四张卡与回答下边的指路按钮重复（同一次反馈里的第 2 条）。
        f"<div id='aiquick'><div class='aisec-t'>快捷操作</div>"
        f"<div class='aicards'>{_card_body(primary, True, _can_report)}"
        f"<div class='aiside3'>{''.join(_card_body(a, False) for a in smalls)}</div>"
        f"</div></div>"
        f"{_panel}"
        # ★ 录音条（固定在页面底部）：服务端只放空壳，显示/收起与内容全由 home_js 控制。
        #   录到的声音**不下发到服务端以外的地方**，转出的文字只填进输入框（不自动发送）。
        f"<div id='airec' hidden role='dialog' aria-label='语音输入'>"
        f"<div class='airechead'><b>正在听…</b><span id='airectime'>0.0 秒</span></div>"
        f"<canvas id='aiwave' height='64'></canvas>"
        f"<p id='airecmsg' class='muted' role='status' aria-live='polite'></p>"
        f"<div class='airecbtns'>"
        f"<button id='aireccancel' type='button' class='btn ghost'>取消</button>"
        f"<button id='airecstop' type='button' class='btn'>结束</button>"
        f"</div></div>"
        f"</main></div>"
        f"<script>{home_js()}</script>")
    return shell(root, BRAND, "/neware", body, extra_css=HOME_CSS + CHAT_P2_CSS)
