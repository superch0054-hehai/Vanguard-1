#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 分析外壳与两页：对话式首页 /ai、分析进度页 /ai/run、报告页 /reports。

为什么单独一个文件：console.py 已近 1500 行，而这几页是一块独立的新界面。
拆开之后"改首页"碰不到报告/数据逻辑，自检也能分别钉住。

★ 只读：本模块不写数据、不碰测试机。
★ 契约化：聊天只走 chat_reply()；将来换成 agent 调用，本模块之外一行都不用改。
★ 不自 import console：由 console.py 调 bind() 把自己递进来
  （否则 console 以 __main__ 运行时会被重复导入成两份，见计划"文件结构"一节）。

★ 文件结构（从上到下，改哪块找哪块）：
  ① 依赖注入     ② 内容常量 + 聊天契约（"说什么"全在这）   ③ 模块表
  ④ 外壳样式与外壳 HTML   ⑤ 通用 helper
  ⑥ 各页样式（每页一段）  ⑦ 页面函数（每页一个，连成一片）
  这样后面加进度页 / 报告页时，各自往 ⑥⑦ 各加一段即可，不会再撞成一锅。
"""
import html
from pathlib import Path


# ============================================================================
# ① 依赖注入：console 模块由 console.py 调 bind() 递进来（本模块绝不 import console）
# ============================================================================
_C = None            # console 模块对象，由 bind() 注入


def bind(mod) -> None:
    """由 console.py（或测试）调用，注入 console 模块。"""
    global _C
    _C = mod


def _c():
    if _C is None:
        raise RuntimeError("ui_ai 未 bind()：应由 console.py 或测试先调用 ui_ai.bind(console)")
    return _C


# ============================================================================
# ② 内容常量与聊天契约：界面上"说什么"全集中在这一块（改一处即全改）
# ============================================================================
BRAND = "河海电池智能分析平台"
SUB = "从测试数据到分析报告，一次点完"
NAV = [("分析", "/ai"), ("数据", "/"), ("报告", "/reports")]

# ---- 动作登记表：首页卡片、聊天提示、导航都从这里生成（改一处即全改）----
#   href：给首页**卡片**与聊天回话的**动作按钮**接线。
#   ★ 首页那四张卡**故意不渲染成链接**（走 onclick / 纯 div），免得出现死链；
#     而聊天回话按契约会把动作渲染成 <a href>。report→/ai/run 已由 Task 5 落地；
#     reports→/reports 这条路由要 Task 10 才加，此刻点下去会 404 —— 属实现期临时状态，
#     部署在 Task 11，不影响演示。
ACTIONS = [
    {"id": "report", "title": "生成 SOH 分析报告",
     "desc": "读取最新数据 → 计算指标 → 大模型撰写判断 → 校验 → 生成完整报告。约 1 分半，过程可见。",
     "href": "/ai/run", "primary": True},
    {"id": "data", "title": "电池数据总览",
     "desc": "逐圈曲线、容量与库伦效率", "href": "/"},
    {"id": "live", "title": "进行中的测试",
     "desc": "哪些通道在跑、已采多少", "href": "/#live"},
    {"id": "reports", "title": "历史报告",
     "desc": "打开或下载最近生成的报告", "href": "/reports"},
]

# 展示名只说人话，但每个都必须对应一件真事。
# 键 = console.REPORT_STAGES 里的**日志标记串**；值 = 界面上说给人听的名字。
# 用"标记→名字"的字典（而不是按位置 zip），是因为插/删一步时名字会静默错配。
MODULE_BY_MARK = {
    "✓ 报告工程已同步": "环境自检 · 工程同步",
    "── ① 重建任务包": "数据解析 · 计算指标",
    "── ① 程序段按最新数据重填": "段落按最新数据重填",
    "── ② AI 撰写判断类章节": "大模型撰写判断正文",
    "── ③④ 校验": "自动校验 · 回灌重写",
    "── ⑤ 渲染": "渲染报告",
    "── ③ 验收闸门": "验收 · 成品自检",
}


# ---------------------------------------------------------------------------
# 聊天契约（★ 整套设计里最重要的"缝"）
#
#   返回结构固定：{"text": 一段话, "actions": [{"id","title","desc","href"}, …]}
#   今天 = 关键词指路（**不做任何数据判断**，所以回话里一个数字都没有）；
#   将来把这个函数换成 agent 调用即可 —— 只要还返回这个结构，
#   ui_ai 之外（含所有前端 JS）一行都不用改。
# ---------------------------------------------------------------------------
_CHAT_HINT = ("我只能做这几件事（都是真能做的）：生成 SOH 分析报告、看电池数据、"
              "看进行中的测试、找历史报告。点一个试试。")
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
    ("live", ("在跑", "在测", "进行中", "进度", "测试")),
    ("data", ("数据", "曲线", "容量", "效率", "查看")),
)


def _action_of(aid: str) -> dict:
    """从登记表里取一条动作、脱成纯数据（只留契约里的四个字段）。"""
    a = next((x for x in ACTIONS if x["id"] == aid), None)
    if a is None:
        raise ValueError(f"登记表里没有 id={aid!r} 的动作")
    return {"id": a["id"], "title": a["title"], "desc": a["desc"], "href": a["href"]}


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


# ============================================================================
# ③ 模块表：把 console.REPORT_STAGES 的日志标记翻成人话
# ============================================================================
def modules() -> list[tuple[str, str]]:
    """[(日志标记, 展示名)] —— 标记直接取自 console.REPORT_STAGES（单一出处）。

    名字按**标记**查表：多了/少了/改了标记都会当场 ValueError，不会静默配错。
    """
    real = [m for m, _ in _c().REPORT_STAGES]
    missing = [m for m in real if m not in MODULE_BY_MARK]
    extra = [m for m in MODULE_BY_MARK if m not in real]
    if missing or extra:
        raise ValueError(f"模块名与 REPORT_STAGES 对不上：缺名字 {missing}；多出来的键 {extra}")
    return [(m, MODULE_BY_MARK[m]) for m in real]


# ============================================================================
# ④ 外壳样式与外壳 HTML
#   SHELL_CSS 只放**外壳级**样式（页头/页脚/水印/基础排版/页底色变量）。
#   页面专属样式放 ⑥（HOME_CSS …），由 shell(..., extra_css=…) 拼在外壳之后。
# ============================================================================
SHELL_CSS = """
/* 配色沿用河海校徽蓝（#0D71AD，取自 assets/生成校徽.py 取样）。
   结构学参考截图：无边框淡灰卡、大圆角、圆形图标；颜色是自家的。
   --fg = 正文色；--ink = 标题墨色。浅色下两者不同（正文近黑、标题是深蓝墨）；
   深色下同为浅色。★ 不要改名：测试与设计文档都引用 --ink。 */
:root{--bg:#f7fbfe;--panel:#fff;--fg:#1b2430;--mut:#7d8b99;--line:#e3eef7;
      --ok:#1a7f37;--warn:#9a6700;--bad:#b42318;
      --accent:#0d71ad;--accent2:#3aa8dd;--tint:#eef7fd;--ink:#0b2d45;
      --seal:url("__SEAL__");}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
     font:15px/1.65 ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wm{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.05;
    background:var(--seal) center/620px no-repeat}
.ail{position:relative;z-index:1;max-width:1080px;margin:0 auto;padding:0 24px 40px}
.aitop{display:flex;align-items:center;justify-content:space-between;gap:16px;
       padding:14px 0 12px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.aiside{display:flex;align-items:center;gap:10px}
.aiside .seal{width:30px;height:30px;border-radius:8px;
              background:var(--seal) center/contain no-repeat}
.aiside b{font-size:15.5px;color:var(--ink)}
.ainav{display:flex;gap:20px;font-size:14px}
.ainav a{color:var(--mut);text-decoration:none;padding-bottom:13px;border-bottom:2px solid transparent}
.ainav a.on{color:var(--accent);font-weight:600;border-bottom-color:var(--accent)}
.aihint{display:flex;align-items:center;gap:7px;font-size:12.5px;color:var(--mut)}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--ok)}
.dot.warn{background:var(--warn)} .dot.bad{background:var(--bad)}
.aimain{padding-top:22px}
footer{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
       margin-top:40px;padding-top:14px;border-top:1px solid var(--line);
       color:var(--mut);font-size:12.5px}
a{color:var(--accent)}
/* 深色：整页底色与文字（**外壳级**，与页面无关）。
   页面专属的深色覆盖在各页样式 ⑥ 里（如首页的卡片/按钮）。 */
@media (prefers-color-scheme:dark){
  :root{--bg:#11161d;--panel:#171e27;--fg:#eef2f7;--mut:#9aa7b6;--line:#28323e;
        --ok:#3fb950;--warn:#d29922;--bad:#f85149;--accent:#6cb6e0;--tint:#16222e;
        --ink:#eef2f7}
  .wm{opacity:.10}
}
"""

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{css}</style></head>
<body><div class="wm" aria-hidden="true"></div>
<div class="ail">
{top}
<div class="aimain">{body}</div>
<footer><span>河海大学 · 电池实验室</span>
<span>{BRAND} · 只读界面</span></footer>
</div></body></html>
"""


# ============================================================================
# ⑤ 通用 helper
# ============================================================================
def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def top_bar(root: Path, active: str) -> str:
    """页头。右侧放两项**真信息**：服务心跳 + 数据截至时间（没有登录，就不放"个人中心"）。"""
    c = _c()
    st = c.load_status(root)
    age_txt, age_cls = c.latest_status_age(st)
    cls = {"ok": "", "warn": " warn", "bad": " bad"}.get(age_cls, "")
    nav = "".join(
        "<a href='{}'{}>{}</a>".format(
            _esc(href), " class='on'" if href == active else "", _esc(label))
        for label, href in NAV)
    return (f"<div class='aitop'><div class='aiside'>"
            f"<div class='seal' role='img' aria-label='河海大学校徽'></div>"
            f"<b>{_esc(BRAND)}</b></div>"
            f"<nav class='ainav'>{nav}</nav>"
            f"<div class='aihint'><span class='dot{cls}'></span>"
            f"<span>服务 {_esc(age_txt)}</span>"
            f"<span>数据截至 {_esc(st.get('updated_at') or '—')}</span></div></div>")


def shell(root: Path, title: str, active: str, body: str, extra_css: str = "") -> bytes:
    """所有页面统一入口：外壳 + 页头（页头由这里拼，避免两处传 active 写岔）。

    extra_css：该页专属样式（见 ⑥），拼在外壳样式**之后**再整体渲染；
    首页传 HOME_CSS。默认空串 = 只要外壳样式。
    """
    css = (SHELL_CSS + extra_css).replace("__SEAL__", _c().seal_uri())
    return PAGE.format(title=_esc(title), css=css, top=top_bar(root, active),
                       body=body, BRAND=_esc(BRAND)).encode("utf-8")


# ============================================================================
# ⑥ 各页样式（每页一段；后面进度页 / 报告页各自往这里加自己的）
# ============================================================================
HOME_CSS = """
/* ---- 首页 /ai ---- */
.aihero{text-align:center;padding:34px 0 6px}
.aihero h1{margin:0 0 6px;font-size:30px;letter-spacing:.5px;color:var(--ink)}
.aihero .sub{color:var(--mut);margin:0}
.aigq{display:flex;gap:8px;max-width:760px;margin:18px auto 0}
.aigq input{flex:1;border:1px solid #dceaf5;background:#fff;border-radius:999px;
            padding:11px 18px;font:inherit;font-size:14px;color:var(--fg)}
.aigq input:focus{outline:none;border-color:var(--accent)}
.aigq button{width:42px;height:42px;border-radius:50%;border:0;background:var(--accent);
             color:#fff;font-size:16px;cursor:pointer;flex:0 0 auto}
.aigq button:hover{filter:brightness(1.08)}
.aiqtip{text-align:center;color:var(--mut);font-size:12.5px;margin:9px 0 0}
.aisec-t{text-align:center;font-size:14px;font-weight:700;color:var(--ink);margin:26px 0 12px}
.aicards{display:grid;grid-template-columns:1.15fr 1fr;gap:10px;align-items:start}
.aiside3{display:grid;gap:10px}
.aicardmain{background:linear-gradient(150deg,#e6f3fc,#f2f9fe);border:1px solid #cfe6f6;
            border-radius:14px;padding:16px;display:flex;flex-direction:column;
            justify-content:space-between}
.aicard{background:var(--tint);border-radius:14px;padding:11px 13px}
.aicardh{display:flex;align-items:center;gap:9px}
.aicardh b{font-size:13px;color:var(--ink)}
.aicardmain .aicardh b{font-size:15px}
.aiico{width:26px;height:26px;border-radius:8px;background:#dceafa;color:var(--accent);
       display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto}
.aicardd{font-size:12px;color:var(--mut);margin-top:6px;line-height:1.6}
.aicardmain .aicardd{font-size:12.5px;color:#5f7285}
.aibtn{margin-top:12px;background:var(--accent);color:#fff;border:0;border-radius:9px;
       padding:8px;font:inherit;font-size:13px;font-weight:600;cursor:pointer}
.aimsg{text-align:center;color:var(--mut);font-size:13px;margin-top:10px;min-height:1.2em}
/* ---- 输入框聊天的回话（.aido 动作按钮 / .aians 回话文字）---- */
.aians{font-size:14px;color:var(--fg);min-height:1.4em;margin-top:8px}
.aido{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin-top:10px}
.aibtn2{border:1px solid var(--accent);border-radius:8px;padding:6px 12px;
        font-size:13px;text-decoration:none}
.aibtn2:hover{background:var(--tint)}
/* ---- 选通道浮层（点主卡「开始分析」弹出）：先确认四个通道，再开跑 ---- */
.aimask{position:fixed;inset:0;z-index:40;background:rgba(11,45,69,.38);
        display:none;align-items:center;justify-content:center;padding:20px}
.aidlg{background:var(--panel);border-radius:14px;padding:18px 20px;
       width:min(440px,100%);box-shadow:0 18px 50px rgba(11,45,69,.28)}
.aidlg h3{margin:0 0 12px;font-size:16px;color:var(--ink)}
.airows{display:grid;gap:9px}
.aipk{display:flex;align-items:center;justify-content:space-between;gap:10px;
      font-size:13.5px;color:var(--fg)}
.aipk select{font:inherit;font-size:13.5px;padding:5px 8px;border-radius:8px;
             border:1px solid var(--line);background:var(--tint);
             color:var(--fg);min-width:108px}
.aifoot{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
.aifoot button{border:0;border-radius:9px;padding:8px 15px;font:inherit;
               font-size:13px;font-weight:600;cursor:pointer}
.aifoot .ghost{background:transparent;color:var(--mut);border:1px solid var(--line)}
.aifoot button:not(.ghost){background:var(--accent);color:#fff}
.aimsg2{color:var(--bad);font-size:12.5px;margin-top:8px;min-height:1.1em}
@media (max-width:640px){.aicards{grid-template-columns:1fr}}
/* 深色下首页专属覆盖（整页底色在外壳 ④，这里只改卡片/输入框/按钮/浮层） */
@media (prefers-color-scheme:dark){
  .aicardmain{background:linear-gradient(150deg,#16222e,#1b2733);border-color:#243444}
  .aicardmain .aicardd{color:#9aa7b6}
  .aiico{background:#1c2b3a}
  .aigq input{background:#171e27;border-color:#28323e;color:var(--fg)}
  .aigq button,.aibtn{color:#0b1a24}
  .aidlg{box-shadow:0 18px 50px rgba(0,0,0,.55)}
  .aifoot button:not(.ghost){color:#0b1a24}
  .aipk select{background:#1c2b3a;border-color:#28323e}
}
"""


# ============================================================================
# ⑦ 页面函数（每页一个，签名统一 (root, share_dir)；后面各页连在这后面）
#   页面专用的私有小件（图标/卡片/JS）也放这一区块里，跟用它的页面挨着。
# ============================================================================
# 图标查表：action id → 线性 SVG 的**内层**（stroke 走 currentColor）。
# 与 ACTIONS 一一对应；未知 id 当场 ValueError，绝不静默出一张空图标。
_ICON_SVG = {
    "report": "<path d='M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z'/>"
              "<path d='M14 3v5h5'/><path d='M9 13h6M9 17h4'/>",
    "data": "<path d='M4 19V5'/><path d='M4 19h16'/><path d='M7 15l4-4 3 3 5-6'/>",
    "live": "<path d='M3 12h4l2-5 3 10 2.5-5H21'/>",
    "reports": "<circle cx='12' cy='12' r='8'/><path d='M12 8v4l3 2'/>",
}


def _icon(action_id: str) -> str:
    """线性 SVG 图标（stroke 走 currentColor）。未知 action id → ValueError（不静默降级）。"""
    try:
        p = _ICON_SVG[action_id]
    except KeyError:
        raise ValueError(f"没有为 action id={action_id!r} 定义图标；"
                         f"可选 {sorted(_ICON_SVG)}") from None
    return ("<svg viewBox='0 0 24 24' width='16' height='16' fill='none' "
            "stroke='currentColor' stroke-width='1.8' stroke-linecap='round' "
            f"stroke-linejoin='round' aria-hidden='true'>{p}</svg>")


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
    btn = ""
    if primary:
        if can_run:
            btn = "<button type='button' class='aibtn' onclick='aiPick()'>开始分析</button>"
        else:
            btn = ("<button type='button' class='aibtn' disabled "
                   "title='还没有采集到任何数据，无法开始分析'"
                   ">暂无数据，无法开始</button>")
    return f"<div class='{cls}' data-action='{_esc(a['id'])}'>{head}{body}{btn}</div>"


# 每个角色下拉的默认通道（与 console.ROLE_DEFAULTS 同一口径：对① 长循环 10-1/10-2，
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
    return (f"<div class='aimask' id='aimask' style='display:none'>"
            f"<div class='aidlg' role='dialog' aria-label='确认这次对比的四个通道'>"
            f"<h3>确认这次对比的四个通道</h3>"
            f"<div class='airows'>{rows}</div>"
            f"<div class='aifoot'>"
            f"<button type='button' class='ghost' onclick='aiClose()'>先不跑</button>"
            f"<button type='button' onclick='aiStart()'>开始分析</button></div>"
            f"<div class='aimsg2' id='aimsg2'></div></div></div>")


def home_js() -> str:
    """首页的一点点交互。

    ★ aiAsk() 真的去调 GET /ai/chat（Task 4 接上）—— 契约只在 ui_ai.chat_reply()，
      前端只认 {"text", "actions"} 这个结构：回话按帧逐字吐、动作渲染成可点链接。
      界面**不猜也不编**（本地不做任何判断），答什么全由服务端给。
    ★ aiPick() 打开**选通道浮层**（Task 5 接上）：点主卡「开始分析」→ 确认四个通道
      → aiStart() 才 POST /ai/run 真起任务。前端这两条校验（都要选、不许重复）只是
      "早说一句"；**真正的把关在服务端**（report_start 同样拒绝空/重复通道）。

    ⚠ 将来要往这段 <script> 里插任何**动态值**（通道名、用户输入等）**必须走
      json.dumps(...) 再嵌入，绝不能 f-string 直接拼** —— 否则就是 XSS。
    """
    return """
function aiPick(){ aiOpen(); }
function aiOpen(){
  var m = document.getElementById('aimask');
  if (!m){ var t = document.getElementById('aimsg');
           if (t) t.textContent = '还没有采集到任何数据，无法开始分析。'; return; }
  m.style.display = 'flex';
}
function aiClose(){ var m = document.getElementById('aimask'); if (m) m.style.display = 'none'; }
function aiStart(){
  var q = {}, roles = ['a','b','c','d'];
  roles.forEach(function(k){ var s = document.getElementById('pick_' + k);
                             q[k] = s ? s.value : ''; });
  var m = document.getElementById('aimsg2'), all = roles.map(function(k){ return q[k]; });
  if (!m) return;                       /* 浮层不在（没有数据）就不该走到这 */
  if (all.some(function(x){ return !x; })){ m.textContent = '四个通道都要选'; return; }
  if (new Set(all).size !== 4){ m.textContent = '四个通道必须各不相同'; return; }
  m.textContent = '正在开始…';
  fetch('/ai/run?a=' + encodeURIComponent(q.a) + '&b=' + encodeURIComponent(q.b)
        + '&c=' + encodeURIComponent(q.c) + '&d=' + encodeURIComponent(q.d), {method:'POST'})
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){
      m.textContent = d.msg;
      if (d.ok){
        location.href = '/ai/run?a=' + encodeURIComponent(q.a) + '&b=' + encodeURIComponent(q.b)
                      + '&c=' + encodeURIComponent(q.c) + '&d=' + encodeURIComponent(q.d);
      }
    })
    .catch(function(e){ m.textContent = '起不来：' + e; });
}
function aiEsc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
                  .replace(/>/g,'&gt;').replace(/"/g,'&quot;')
                  .replace(/'/g,'&#39;');
}
var AIA_T = null, AIA_PEND = '';
/* ★ 只在加载时采样一次：会话中途改系统设置不生效 —— 可接受，不值得为它挂 media 监听。 */
var AIA_REDUCED = !!(window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
function aiStopTyping(){ if (AIA_T){ clearInterval(AIA_T); AIA_T = null; } AIA_PEND = ''; }
function aiAsk(){
  var el = document.getElementById('aigq'), m = document.getElementById('aimsg');
  var q = (el.value || '').trim();
  if (!q) return;
  aiStopTyping();
  m.innerHTML = "<div class='aido' id='aido'></div><div class='aians' id='aians'>…</div>";
  fetch('/ai/chat?q=' + encodeURIComponent(q))
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){ aiSay(d); })
    .catch(function(e){ document.getElementById('aians').textContent = '问不了，稍后再试'; });
}
function aiSay(d){
  aiStopTyping();
  var box = document.getElementById('aians');
  var acts = (d.actions || []).map(function(a){
    return "<a class='aibtn2' href='" + aiEsc(a.href) + "'>" + aiEsc(a.title) + "</a>";
  }).join('');
  document.getElementById('aido').innerHTML = acts;
  var txt = d.text || '';
  if (AIA_REDUCED){ box.textContent = txt; return; }
  AIA_PEND = txt; box.textContent = '';
  AIA_T = setInterval(aiType, 24);
}
function aiType(){
  var box = document.getElementById('aians');
  var n = Math.max(1, Math.ceil(AIA_PEND.length / 24));
  box.textContent += AIA_PEND.slice(0, n);
  AIA_PEND = AIA_PEND.slice(n);
  if (!AIA_PEND){ clearInterval(AIA_T); AIA_T = null; }
}
"""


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
    _panel = pick_panel(root)
    body = (
        f"<div class='aihero'><h1>{_esc(BRAND)}</h1>"
        f"<p class='sub'>{_esc(SUB)}</p></div>"
        f"<div class='aigq'><input id='aigq' type='text' autocomplete='off' "
        f"placeholder='请输入您的问题或指令…'>"
        f"<button id='aisend' type='button' title='发送' onclick='aiAsk()'>➤</button></div>"
        f"<div class='aiqtip'>提示：可以输入“生成 SOH 分析报告”、“查看电池数据”…</div>"
        f"<div class='aisec-t'>快捷操作</div>"
        f"<div class='aicards'>{_card_body(primary, True, bool(_panel))}"
        f"<div class='aiside3'>{''.join(_card_body(a, False) for a in smalls)}</div>"
        f"</div>"
        f"<div class='aimsg' id='aimsg'></div>"
        f"{_panel}"
        f"<script>{home_js()}</script>")
    return shell(root, BRAND, "/ai", body, extra_css=HOME_CSS)


# ---------------------------------------------------------------------------
# 分析进度页 /ai/run
#   ★ 本任务（Task 5）只给**骨架**：标题 + 本次对比的那几颗通道。
#     模块条、实时日志、思考过程、完成后的报告链接都在 Task 6 填。
# ---------------------------------------------------------------------------
def render_ai_run(root: Path, share_dir, query: dict) -> bytes:
    """分析进度页。骨架：标题 + 本次对比（谁 vs 谁）。"""
    chs = [query.get(k, "") for k in ("a", "b", "c", "d")]
    shown = " vs ".join(_esc(x) for x in chs if x)
    body = (f"<h1>电芯 SOH 分析进度</h1>"
            f"<div class='airunsum'>本次对比：{shown}</div>")
    return shell(root, "电芯 SOH 分析进度", "/ai", body)
