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
import json
import re
from pathlib import Path
import paths
from urllib.parse import quote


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

# 报告产物的两个落点（进行中那份 / 正式数据集那份）。
# ★ 唯一出处：报告页列文件（render_reports）与 console.find_report() 都按它找。
REPORT_DIRS = ("报告任务", "报告任务-正式数据集")

# ---- 动作登记表：首页卡片、聊天提示、导航都从这里生成（改一处即全改）----
#   href：给首页**卡片**与聊天回话的**动作按钮**接线。
#   ★ 首页那四张卡**故意不渲染成链接**（走 onclick / 纯 div），免得出现死链；
#     而聊天回话按契约会把动作渲染成 <a href>。
#   ★ report→'#pick'（不是 /ai/run）：聊天里"生成报告"要先带用户**确认四个通道**，
#     锚点触发前端 aiOpen() 打开选通道浮层；裸 GET /ai/run 是空参、永远"准备中"。
#     reports→/reports 这条路由已落地。
ACTIONS = [
    {"id": "report", "title": "生成 SOH 分析报告",
     "desc": "读取最新数据 → 计算指标 → 大模型撰写判断 → 校验 → 生成完整报告。约 1~2 分钟，过程可见。",
     "href": "#pick", "primary": True},
    {"id": "data", "title": "电池数据总览",
     "desc": "逐圈曲线、容量与库伦效率", "href": "/neware/datasets/neware"},
    {"id": "live", "title": "运行台",
     "desc": "八通道实时看板", "href": "/neware/devices/bts"},
    {"id": "reports", "title": "历史报告",
     "desc": "打开或下载最近生成的报告", "href": "/neware/reports"},
]

# 展示名只说人话，但每个都必须对应一件真事。
# 键 = console.REPORT_STAGES 里的**日志标记串**；值 = 界面上说给人听的名字。
# 用"标记→名字"的字典（而不是按位置 zip），是因为插/删一步时名字会静默错配。
MODULE_BY_MARK = {
    "✓ 报告工程已同步": "检查运行环境",
    "── ① 重建任务包": "读取数据 · 计算指标",
    "── ① 程序段按最新数据重填": "把最新数据填进报告",
    "── ② AI 撰写判断类章节": "大模型撰写分析结论",
    "── ③④ 校验": "自动检查 · 不合格重写",
    "── ⑤ 渲染": "生成报告",
    "── ③ 验收闸门": "最后验收",
}

# 「大模型撰写分析结论」是第几个模块（1-based）—— 进度页要在那一段里放"正在写"。
# ★ 位置与 MODULE_BY_MARK 的**顺序**绑定；有一条断言钉住"第 4 个名字里含'大模型'"，
#   顺序或名字变了会当场红（否则那块"正在写"会挂到别的段落上，而**从页面上看不出来**）。
AI_MODULE_NO = 4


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
.aiside .seal{width:30px;height:30px;border-radius:8px;display:inline-block;
              background:var(--seal) center/contain no-repeat}
.aiside b{font-size:15.5px;color:var(--ink)}
/* 平台名 + 校徽可点回首页；「← 返回」只在子页出现 */
.aibrand{display:inline-flex;align-items:center;gap:10px;text-decoration:none;
         color:inherit;border-radius:8px;padding:3px 6px;margin:-3px -6px}
.aibrand:hover{background:var(--tint)}
.aiback{color:var(--accent);text-decoration:none;font-size:13.5px;margin-right:6px}
.aiback:hover{text-decoration:underline}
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
<span>{BRAND}</span></footer>
</div></body></html>
"""


# ============================================================================
# ⑤ 通用 helper
# ============================================================================
def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def top_bar(root: Path, active: str) -> str:
    """页头：`[← 返回] 校徽 平台名` …… 右侧两项**真信息**：服务是否正常 + 数据到什么时候。

    ★ 平台名与校徽**可点**，回首页（`/ai`）——顶部那条导航取消了，页面之间的走动靠
      "首页那三张卡进、子页「← 返回」出"（用户 2026-10-15 拍板）。
    ★ `active` 现在只用来决定**要不要显示「← 返回」**（首页不显示）。
    ★ 时间一律 `YYYY-MM-DD HH:MM`（原来是 ISO 的 `2026-10-15T05:45:31`，机器味太重）。
    """
    c = _c()
    st = c.load_status(root)
    age_txt, age_cls = c.latest_status_age(st)
    cls = {"ok": "", "warn": " warn", "bad": " bad"}.get(age_cls, "")
    # ★ **三态说三样话**：原来不管多久都写"服务正常"，采集程序停了 5 小时就会显示
    #   "服务正常（5.2 小时前（服务可能已停）更新）"—— 红点配假话，终审抓到的。
    _age = age_txt.split("（")[0]                 # 去掉可能带的括注，这里自己说完整句
    if not st.get("updated_at"):
        _svc = "服务状态未知"
    else:
        _svc = {"ok": f"服务正常（{_age}更新）",
                "warn": f"服务更新有点慢（{_age}）",
                "bad": f"采集程序可能已停（{_age}）"}.get(age_cls, "服务状态未知")
    back = "" if active in ("/portal", "/neware", "/donghua") else "<a class='aiback' href='/'>← 返回</a>"
    _nw = active in ("/neware", "/ai", "/reports", "/dataset") or active.startswith("/neware/")
    _dh = active.startswith("/donghua")
    famtabs = (f"<span class='famtabs'>"
               f"<a class='famtab{' on' if _dh else ''}' href='/donghua'>东华</a>"
               f"<a class='famtab{' on' if _nw else ''}' href='/neware'>新威</a></span>")
    return (f"<div class='aitop'><div class='aiside'>{back}"
            f"<a class='aibrand' href='/' title='回到平台首页'>"
            f"<span class='seal' role='img' aria-label='河海大学校徽'></span>"
            f"<b>{_esc(BRAND)}</b></a>{famtabs}</div>"
            f"<div class='aihint'><span class='dot{cls}'></span>"
            f"<span>{_esc(_svc)}</span>"
            f"<span>数据截至 {_esc(human_ts(st.get('updated_at')))}</span></div></div>")


def human_ts(ts) -> str:
    """把 ISO 时间戳（`2026-10-15T05:45:31`）写成 `2026-10-15 05:45`；认不出就原样返回。

    ★ 页面上的时间一律走这里 —— ISO 那个 `T` 是给机器看的（用户 2026-10-15 指出的"机器味"）。
    """
    s = str(ts or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[10] in ("T", " "):
        return f"{s[:10]} {s[11:16]}"
    return s or "—"


def shell(root: Path, title: str, active: str, body: str, extra_css: str = "",
          with_sidebar: bool = True) -> bytes:
    """所有页面统一入口：外壳 + 页头（页头由这里拼，避免两处传 active 写岔）。

    extra_css：该页专属样式（见 ⑥），拼在外壳样式**之后**再整体渲染；
    首页传 HOME_CSS。默认空串 = 只要外壳样式。
    with_sidebar=False：任务页（如启动实验）不套 208px 家族侧栏。
    """
    fam = ""
    if with_sidebar and (active == "/neware" or active == "/ai" or active in ("/reports", "/dataset") or active.startswith("/neware/")):
        fam = "neware"
    elif with_sidebar and (active == "/donghua" or active.startswith("/donghua/")):
        fam = "donghua"
    css = (SHELL_CSS + FAMILY_CSS + extra_css).replace("__SEAL__", _c().seal_uri())
    if fam:
        body = (f"<div class='famwrap'><aside class='famside'>"
                f"<div class='famname'>{'新威' if fam == 'neware' else '东华'}</div>"
                f"{_family_links(fam, active)}</aside>"
                f"<main class='fammain'>{body}</main></div>")
    return PAGE.format(title=_esc(title), css=css, top=top_bar(root, active),
                       body=body, BRAND=_esc(BRAND)).encode("utf-8")


# 历史归档名：SOH分析报告_<通道串>_<YYYYmmdd_HHMMSS>[~N][-正式数据集].html
#   ★ `~N` 是"同一秒又归档了一次"的防覆盖后缀（见 console.archive_existing_reports）。
#   ★ 时间戳必须是 `8位日期_6位时间`：这是个足够强的形状，canonical 名（`_vs_` 分成
#     2~4 段）不会撞上它，也就不会把"当前那份"误判成归档。
_ARCHIVE_RE = re.compile(r"^SOH分析报告_(?P<sel>.+?)_(?P<ts>\d{8}_\d{6})(?:~\d+)?"
                         r"(?P<formal>-正式数据集)?\.html$")


def _is_report_archive(name: str) -> bool:
    """这个名字是不是**带时间戳的历史归档**？

    ★ 必须在拼链接之前分开判断：归档名里多出 `_20261029_143000` 两段，按 `_vs_`
      拆就变成"4 个通道"，服务端 find_report 找不到这个精确名 → 会**退最新一份**
      ⇒ 点历史那份却打开最新那份（正是这个功能要修的毛病）。所以归档只能按文件名直开。
    ★ 顺手挡掉路径分隔符：名字来自共享目录的文件名，但接口也只该接受 basename
      （`a/b_2026…html` 这种不该被生成"可打开"的链接）。
    """
    if not name or name != Path(name).name or "/" in name or "\\" in name:
        return False
    return bool(_ARCHIVE_RE.match(name))


def _report_link(name: str) -> str:
    """从产物文件名还原通道，拼出「打开」链接。

    文件名形如 SOH分析报告_10-1_vs_10-2[_vs_10-3_vs_10-4][-正式数据集].html；
    历史归档多一段 `_YYYYmmdd_HHMMSS`（见 console.archive_existing_reports）。

    ★ 正式数据集那份通常是**两通道**的，所以 2 段也要拼参数（服务端 a/b 必需）。
    ★ **归档走 `/report/raw?name=…` 直开**：时间戳没法当通道用，按通道拼只会打开错的报告。
    ★ 只有解析不出通道的**非归档名**才退回裸链 —— 那条路服务端会回落到"最新一份"，
      属于兜底而非正常路径（别把它当正常用法）。
    """
    if _is_report_archive(name):
        # quote(safe="") 把 `/ % & ? #` 全编码掉：链接里只剩安全字符，
        # 再经 _esc 落进 HTML 属性也不会提前闭合引号。
        return "/report/raw?name=" + _esc(quote(name, safe=""))
    stem = name[len("SOH分析报告_"):-len(".html")] if name.startswith("SOH分析报告_") else ""
    stem = stem.replace("-正式数据集", "")
    parts = [x for x in stem.split("_vs_") if x] if stem else []
    if not (2 <= len(parts) <= 4):
        return "/report/file"
    return "/report/file?" + "&amp;".join(f"{k}={_esc(v)}" for k, v in zip("abcd", parts))


def _mtime(p: Path) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


# ============================================================================
# ⑥ 各页样式（每页一段；后面进度页 / 报告页各自往这里加自己的）
# ============================================================================
HOME_CSS = """
/* ---- 首页 /ai ---- */
.aihero{text-align:center;padding:20px 0 4px}
.aihero h1{margin:0 0 6px;font-size:26px;letter-spacing:.4px;color:var(--ink)}
.aihero .sub{color:var(--mut);margin:0}
/* 助手健康：标题与输入框之间一小行（只查一次、不轮询）。
   ★ 默认 hidden —— 服务端不猜状态，等页面 fetch /ai/agent/health 回来再填。 */
.aihealth{text-align:center;font-size:12px;color:var(--mut);margin:7px auto 0;
          min-height:1.1em;letter-spacing:.2px}
.aihealth[hidden]{display:none}
.aihealth.ok{color:var(--ok)}
.aihealth.warn{color:var(--warn)}
.aihealth.bad{color:var(--bad)}
.aigq{display:flex;gap:8px;max-width:760px;margin:18px auto 0}
.aigq input{flex:1;border:1px solid #dceaf5;background:#fff;border-radius:999px;
            padding:11px 18px;font:inherit;font-size:14px;color:var(--fg)}
.aigq input:focus{outline:none;border-color:var(--accent)}
.aigq button{width:42px;height:42px;border-radius:50%;border:0;background:var(--accent);
             color:#fff;font-size:16px;cursor:pointer;flex:0 0 auto}
.aigq button:hover{filter:brightness(1.08)}
.aiqtip{text-align:center;color:var(--mut);font-size:12.5px;margin:9px 0 0}
.aisec-t{text-align:center;font-size:14px;font-weight:700;color:var(--ink);margin:26px 0 12px}
/* 一大三小：大卡**撑满整行**（按钮因此落到底部）、三张小卡保持内容高度。
   ⚠ 2026-10-15 真机截图才发现：原来写了 align-items:start，大卡只有 155px 而右列 240px
     → 大卡下方空着一块、左右不齐。这条只能靠肉眼看，静态断言看不出来。 */
.aicards{display:grid;grid-template-columns:1.15fr 1fr;gap:10px}
.aiside3{display:grid;gap:10px;align-content:start}
.aicardmain{background:linear-gradient(150deg,#e6f3fc,#f2f9fe);border:1px solid #cfe6f6;
            border-radius:14px;padding:16px;display:flex;flex-direction:column;
            justify-content:space-between}
/* 三张小卡是 <a>（真入口）：去掉下划线、继承文字色，悬停给一点反馈 */
.aicard{display:block;background:var(--tint);border-radius:14px;padding:11px 13px;
        text-decoration:none;color:inherit;transition:background .15s ease}
a.aicard:hover{background:#e2f0fa}
@media (prefers-color-scheme:dark){ a.aicard:hover{background:#1f2f3d} }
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
.aians{font-size:14px;color:var(--fg);min-height:1.4em;margin-top:8px;
        text-align:left;max-width:44em;margin-left:auto;margin-right:auto;line-height:1.75;
        white-space:pre-wrap}
.aido{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin-top:10px}
/* agent 不可用时那句如实说明（降级原因）—— 小字、居中，别抢正文的注意力 */
.aiwhy{font-size:12px;color:var(--warn);margin-top:6px;text-align:center;min-height:0}
.aiwhy:empty{display:none}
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
/* 待确认条（助手请求生成报告 → 等人点头）。不用"确认/取消"这种系统词，说人话。 */
.aiconfirm{max-width:44em;margin:12px auto 0;padding:12px 16px;border:1px solid var(--accent2);
           border-radius:10px;background:var(--tint);color:var(--fg);font-size:14px;
           display:flex;gap:12px;align-items:center;flex-wrap:wrap;justify-content:space-between}
.aiconfirm b{color:var(--ink)}
.aiconfirm .btns{display:flex;gap:8px}
.aiconfirm button{font:inherit;padding:7px 16px;border-radius:8px;cursor:pointer;
                  border:1px solid var(--accent);background:var(--accent);color:#fff}
.aiconfirm button.ghost{background:transparent;color:var(--accent)}
/* ★ 待确认条只在助手的请求到达时才显示。它是 flex 容器，会盖掉 hidden 属性带来的
   display:none —— 空壳会渲染成对话框下面一条蓝框长条（2026-10-26 截图发现）。 */
.aiconfirm[hidden],.aiconfirm:empty{display:none}
/* 对话框与「快捷操作」之间只用一根细线分隔（原来那里是一条空蓝框长条） */
#aiquick{border-top:1px solid var(--line);margin-top:18px}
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
  .airecbtns .btn{color:#0b1a24}
}
/* ---- 语音输入（话筒 + 底部录音条；2026-10-20）----
   ★ 话筒只在**安全上下文**（HTTPS / 本机）才显示：不满足时 JS 保持 hidden，
     并露出 #aimichint 那句提示（不假装能录）。
   ★ #aimic / #airec **都不写 display** —— 写了会盖掉浏览器对 hidden 属性的
     display:none（录音条就会一直挂在页面底部）。 */
.aigq #aimic{background:transparent;color:var(--mut);padding:0}
.aigq #aimic:hover{color:var(--accent);filter:none}
#aimichint{font-size:12px;color:var(--mut);align-self:center;max-width:14em;line-height:1.4}
#airec{position:fixed;left:0;right:0;bottom:0;z-index:60;background:var(--panel);
       border-top:1px solid var(--line);
       padding:14px 18px calc(14px + env(safe-area-inset-bottom));
       box-shadow:0 -10px 30px rgba(11,45,69,.12)}
.airechead{display:flex;align-items:baseline;justify-content:space-between;gap:12px;
           max-width:760px;margin:0 auto 8px}
.airechead b{font-size:14px;color:var(--ink)}
#airectime{font-size:12.5px;color:var(--mut)}
#aiwave{width:100%;height:64px;display:block;max-width:760px;margin:0 auto;
        border-radius:8px;background:var(--tint)}
#airecmsg{max-width:760px;margin:8px auto 0;font-size:12.5px;text-align:center;
          min-height:1.2em}
.airecbtns{display:flex;justify-content:flex-end;gap:8px;max-width:760px;margin:8px auto 0}
.airecbtns .btn{border:0;border-radius:9px;padding:8px 18px;font:inherit;font-size:13.5px;
                font-weight:600;cursor:pointer;background:var(--accent);color:#fff}
.airecbtns .btn.ghost{background:transparent;color:var(--mut);border:1px solid var(--line)}
/* 减少动态效果：波纹不再逐帧刷新（JS 里同样降到每 120ms 画一次） */
@media (prefers-reduced-motion:reduce){ #aiwave{transition:none;animation:none} }
"""

# 分析进度页 /ai/run 专属样式。
# ★ 全页**浅色**：用户明确要求"下面每个过程中的模块正在实时流式产出"，
#   而"思考过程"那块**绝不能用黑底**（终端那种黑框）。整页不许出现 #0f1720。
# ★ 进度条沿用 console.py 既有 .pwrap/.pbar/.ppct 的风格（外壳 ④ 里没有这三个类，
#   所以这里自带一份；类名与首页不冲突）。
RUN_CSS = """
/* ---- 分析进度页 /ai/run ---- */
.airunh{display:flex;align-items:baseline;justify-content:space-between;
        gap:14px;flex-wrap:wrap}
.airunh h1{margin:0;font-size:24px;color:var(--ink)}
.airunnow{font-size:13.5px;font-weight:600;color:var(--accent)}
.airunnow.bad{color:var(--bad)}
.airunsum{margin:6px 0 0;color:var(--mut);font-size:13px}
/* 总进度条：底槽 + 填充 + 百分比 + 取消按钮 */
.pwrap{display:flex;align-items:center;gap:10px;margin-top:14px}
.pbar{flex:1;height:10px;background:var(--line);border-radius:999px;overflow:hidden}
.pbar > i{display:block;height:100%;width:0;background:var(--accent);
          border-radius:999px;transition:width .35s ease}
/* 取消后进度条染红（JS 给 .pbar 加 .cancel）—— 与"失败/取消要大声"一致 */
.pbar.cancel > i{background:var(--bad)}
.ppct{flex:0 0 auto;min-width:48px;text-align:right;font-size:12.5px;color:var(--mut)}
.aicancel{flex:0 0 auto;border:1px solid var(--line);background:transparent;
          color:var(--mut);border-radius:9px;padding:6px 12px;font:inherit;font-size:12.5px}
.aicancel:disabled{opacity:.55;cursor:not-allowed}
/* 模块条：七个圆点横排，一条细线从后面穿过去 */
.aimods{position:relative;display:flex;justify-content:space-between;gap:6px;
        margin:24px 0 4px;padding:0 2px}
.aimods::before{content:'';position:absolute;left:6%;right:6%;top:11px;height:1px;
                background:var(--line)}
.aimod{position:relative;z-index:1;flex:1;display:flex;flex-direction:column;
       align-items:center;gap:5px;text-align:center}
.aimod i{width:22px;height:22px;border-radius:50%;background:#cbd6e2;color:#fff;
         font-style:normal;font-size:11px;line-height:1;display:flex;
         align-items:center;justify-content:center;border:2px solid var(--bg)}
.aimod span{font-size:10.5px;line-height:1.35;color:var(--mut);max-width:6.8em}
.aimod.done i{background:var(--ok)}
.aimod.done span{color:var(--fg)}
.aimod.on i{background:var(--accent);box-shadow:0 0 0 5px #dceefb}
.aimod.on span{color:var(--accent);font-weight:600}
/* 分模块的分析流：一段 = 这一模块的思考过程（时间线）+ 它真正的产出 */
.aisec{border:1px solid transparent;border-radius:12px;padding:0 10px 4px;margin-top:6px}
.aisec.open{border-color:var(--line);background:var(--panel)}
.aisec h4{margin:11px 0 5px;font-size:13.5px;color:var(--ink)}
/* 浅色时间线：白底 + 左侧一条细线，每行一个状态圆点 */
.aitl{position:relative;background:var(--panel);border-radius:10px;
      padding:5px 10px 5px 6px}
.aitl::before{content:'';position:absolute;left:12px;top:12px;bottom:12px;width:1px;
              background:var(--line)}
.ailn{position:relative;padding:3px 0 3px 20px}
.ailn + .ailn{border-top:1px solid #f1f6fa}
.ailn > span{position:absolute;left:6px;top:8px;width:12px;height:12px;border-radius:50%;
             background:#cbd6e2}
.ailn.ok > span{background:#1a7f37}
.ailn.warn > span{background:#9a6700}
.ailn.run > span{background:var(--accent)}
.ailn p{margin:0;font-size:12.5px;line-height:1.6;color:var(--fg);
        white-space:pre-wrap;word-break:break-word}
/* 产出容器：这一模块真正产出的东西（报告链接等留给后续任务往里放） */
.aiout:not(:empty){margin:6px 0 4px}
/* 四颗电芯关键指标表（进度页「数据解析 · 计算指标」那一段里长出来）。
   ★ 全浅色卡片：与整页一样白底 + 淡线，**绝不是黑底**（用户明确要求）。
   ★ 数字是服务端算好的真值，这里只管显示；逐格出现的错开量由 nth-child 决定。 */
.aimet{margin:8px 0 2px;background:var(--panel);border:1px solid var(--line);
       border-radius:12px;padding:10px 12px}
.aimet h5{margin:2px 0 8px;font-size:12.5px;font-weight:600;color:var(--ink)}
.aimett{width:100%;border-collapse:collapse;font-size:12.5px;
        border:1px solid var(--line);border-radius:9px;overflow:hidden}
.aimett th,.aimett td{padding:6px 9px;text-align:left;white-space:nowrap;
                      border-bottom:1px solid var(--line)}
.aimett tr:last-child th,.aimett tr:last-child td{border-bottom:0}
.aimett th{background:var(--tint);color:var(--mut);font-weight:600}
.aimett td{color:var(--fg);font-variant-numeric:tabular-nums}
.aimetnote{margin:8px 0 2px;font-size:11.5px;line-height:1.6;color:var(--mut)}
/* 逐格出现：JS 给 #aimet 加 .on，每列按序号轻微错开；数字本身一个字不动。 */
.aimet.on .aimett td{animation:aimetIn .26s ease both}
.aimet.on .aimett td:nth-child(2){animation-delay:.05s}
.aimet.on .aimett td:nth-child(3){animation-delay:.10s}
.aimet.on .aimett td:nth-child(4){animation-delay:.15s}
.aimet.on .aimett td:nth-child(5){animation-delay:.20s}
@keyframes aimetIn{from{opacity:0;transform:translateY(3px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.aimet.on .aimett td{animation:none}}
/* 报告图缩略图：跑到「数据解析 · 计算指标」那一步才**逐个**出现。
   ★ 页面只转发已经写出来的图（/ai/fig），不在这儿重画。
   ★ 图区一开始是空的（:empty 直接不占位），图是一张张长出来的。 */
.aifigs{display:flex;flex-wrap:wrap;gap:10px;margin:10px 0 2px}
/* 「正在写」：AI 那一步的正文尾巴。 ★ 不用等宽字体 —— 它是一段文章，不是代码。 */
.ailive{margin:10px 0 2px;background:var(--tint);border-left:3px solid var(--accent);
        border-radius:8px;padding:10px 13px;font-size:13px;line-height:1.75;color:var(--fg);
        white-space:pre-wrap;word-break:break-word}
.ailive[hidden]{display:none}
.aifigs:empty{display:none}
.aifigs figure{margin:0;background:var(--panel);border:1px solid var(--line);
               border-radius:10px;padding:8px;width:calc(50% - 5px);min-width:220px}
.aifigs img{display:block;width:100%;height:auto;border-radius:6px}
.aifigs figcaption{margin-top:5px;font-size:12px;color:var(--ink);text-align:center;
                   white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* 图区提示：还在按节拍往外放时露一行字（点一下可立刻铺完） */
.aifighint{font-size:11.5px;color:var(--mut);margin:4px 0 0}
.aifighint[hidden]{display:none}
/* 每步真实耗时 —— "0.2 秒"这种小数字本身就是"它有多快"的证据 */
.aimod em{font-style:normal;font-size:10px;color:var(--mut);margin-top:1px}
.airunspent{font-size:12.5px;color:var(--mut);margin-left:10px;font-variant-numeric:tabular-nums}
.aimod.done em{color:var(--ok)}
/* 完成时短促确认一下；当前那一步缓慢呼吸（reduced-motion 下都不做） */
@keyframes aipop{0%{transform:scale(.72)}60%{transform:scale(1.12)}100%{transform:scale(1)}}
@keyframes aibreathe{0%,100%{box-shadow:0 0 0 4px #dceefb}50%{box-shadow:0 0 0 8px #dceefb}}
.aimod.done i{animation:aipop .45s ease-out}
.aimod.on i{animation:aibreathe 1.8s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){.aimod.done i,.aimod.on i{animation:none}}
/* 只在用户**没有**勾"减少动态效果"时做淡入（勾了就直接摆上，不做动画）。 */
@media (prefers-reduced-motion:no-preference){
  .aifigs figure{animation:aifigIn .3s ease both}
}
@keyframes aifigIn{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
/* 完成后浮出的两个入口 */
.ailink{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.ailink:empty{display:none}
.ailink .btn{border:0;border-radius:9px;padding:8px 15px;font-size:13px;font-weight:600;
             text-decoration:none;background:var(--accent);color:#fff}
.ailink .btn.ghost{background:transparent;color:var(--accent);border:1px solid var(--accent)}
/* ★ 失败/取消要"大声"：一条红边横幅，不静默当成功 */
.aierr{margin-top:12px;padding:9px 12px;border-radius:10px;font-size:13px;
       color:var(--bad);background:rgba(180,35,24,.07);border:1px solid var(--bad)}
/* 「已等待模型」停滞提示：进程还在、日志却很久没更新（多半排在别人的模型请求后面）。
   ★ 单独一块，**不写进 #ainow** —— 那句是"当前阶段"，两者共用一个位置会互相盖掉。 */
.aistall{margin-top:12px;padding:9px 12px;border-radius:10px;font-size:13px;
         line-height:1.7;color:var(--warn);
         background:rgba(154,103,0,.08);border:1px solid var(--warn)}
.aistall[hidden]{display:none}
/* 「回到最新」浮标：默认不显示，用户往上翻时才浮出来 */
.aijump{position:fixed;right:24px;bottom:24px;z-index:30;display:none;
        border:1px solid var(--line);background:var(--panel);color:var(--accent);
        border-radius:999px;padding:8px 14px;font:inherit;font-size:12.5px;
        box-shadow:0 6px 18px rgba(11,45,69,.18);cursor:pointer}
.aijump:hover{filter:brightness(1.06)}
@media (prefers-reduced-motion:reduce){.pbar > i{transition:none}}
/* 深色下本页专属覆盖（整页底色在外壳 ④） */
@media (prefers-color-scheme:dark){
  .aimod i{color:#0b1a24;border-color:var(--bg)}
  .aimod.on i{box-shadow:0 0 0 5px #1c3b52}
  .ailn + .ailn{border-top-color:#1d2733}
  .ailink .btn{color:#0b1a24}
  .ailink .btn.ghost{color:var(--accent);background:transparent}
  .aijump{box-shadow:0 6px 18px rgba(0,0,0,.55)}
  .aierr{background:rgba(248,81,73,.10)}
  .aistall{background:rgba(210,153,34,.12)}
  .aimet{box-shadow:0 1px 2px rgba(0,0,0,.4)}
  .aimett th{color:#9aa7b6}
  .aifigs img{background:#0d141c}
}
"""

# 数据页 / 专属样式。
# ★ 这是"老页面套新外壳"：console.CSS 整份是**整页**样式（含 body / 页头 / 页脚 / 水印），
#   套进 ui_ai.shell 后不能整份搬 —— 整页底色/页头/页脚/水印都由外壳 ④ 管。
#   这里只补数据页正文真正用到的那几类（横幅 / 状态卡 / 表格 / 按钮 / 小字），
#   类名与老页面保持一致，于是正文可以**逐字保留**。
# ★ 不含 .log / .pbar 等旧报告卡片的东西 —— 那卡片已移除，全站不许再出现黑底。
DATA_CSS = """
/* ---- 数据页 / ---- */
.sub{color:var(--mut);font-size:13px;margin:0 0 4px}
h2{font-size:17px;margin:34px 0 12px;padding-left:11px;color:var(--ink);
   border-left:4px solid var(--accent);line-height:1.3}
.banner{background:var(--line);border-radius:8px;padding:10px 14px;
        font-size:13px;color:var(--mut);margin-bottom:18px}
.cards{display:flex;flex-wrap:wrap;gap:12px}
.card{flex:1 1 150px;background:var(--panel);border:1px solid var(--line);
      border-radius:12px;padding:14px 16px;box-shadow:0 1px 2px rgba(16,32,56,.05)}
.card .k{font-size:12px;color:var(--mut);letter-spacing:.04em}
.card .v{font-size:24px;font-weight:600;margin-top:4px}
.ok{color:var(--ok)} .warn{color:var(--warn)} .bad{color:var(--bad)}
/* ★ 表格样式与 REPORTS_CSS 里那份**故意重复**：每页样式自足、互不依赖，
   别抽公共常量（抽了就又变成"改一处漏一处"）。 */
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line)}
th{font-size:12px;color:var(--mut);font-weight:600;letter-spacing:.04em;
   background:var(--tint)}
tbody tr:hover td{background:var(--tint)}
code{background:var(--line);padding:2px 6px;border-radius:5px;font-size:13px}
button{font:inherit;padding:9px 16px;border-radius:8px;cursor:pointer;
       border:1px solid var(--accent);background:var(--accent);color:#fff}
button:hover:not(:disabled){filter:brightness(1.08)}
button:disabled{opacity:.45;cursor:default}
.muted{color:var(--mut);font-size:13px}
/* 深色下 --accent 是**浅**蓝，白字压上去看不清 —— 换成深色字 */
@media (prefers-color-scheme:dark){
  button{color:#0b1a24}
}
"""

# 数据集详情页 /dataset 专属样式。
# ★ 同样是"老页面套新外壳"（见上面 DATA_CSS 那段说明）：console.CSS 整份是**整页**样式，
#   不能整份搬（整页底色/页头/页脚/水印都由外壳 ④ 管）。
#   这里补的是 render_dataset() 正文**实际用到**的那几类 —— 逐条对着正文里的 class 清单
#   点过一遍：.sub / .muted / .banner（含 .warn）/ table(th,td) / code / h1 / h2 /
#   a.btn（含 .ghost）。正文**没用到**的一律不搬（.cards/.card/.k/.v/.panel/pre/button…）：
#   搬过来就是死代码，下次改样式还得先猜它是给谁用的。类名与老页面保持一致，
#   于是正文可以逐字保留（只改了页头那两行，见 console.render_dataset 的注释）。
DETAIL_CSS = """
/* ---- 数据集详情页 /dataset ---- */
h1{font-size:23px;margin:0 0 2px;color:var(--ink)}
h2{font-size:17px;margin:34px 0 12px;padding-left:11px;color:var(--ink);
   border-left:4px solid var(--accent);line-height:1.3}
.sub{color:var(--mut);font-size:13px;margin:0 0 4px}
.muted{color:var(--mut);font-size:13px}
.banner{background:var(--line);border-radius:8px;padding:10px 14px;
        font-size:13px;color:var(--mut);margin-bottom:18px}
/* 数据口径警告 —— 要比普通 banner 显眼，因为它标的是"这个数字别直接用"。
   文字用正常前景色（黄色正文对比度不够），靠左边框和底色提示。 */
.banner.warn{background:color-mix(in srgb, var(--warn) 12%, transparent);
             border-left:4px solid var(--warn);color:var(--fg);line-height:1.75}
.banner.warn b{color:var(--warn)}
/* ★ 表格/按钮样式与 DATA_CSS / REPORTS_CSS 里那份**故意重复**：每页样式自足、互不依赖，
   别抽公共常量（抽了就又变成"改一处漏一处"）。 */
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line)}
th{font-size:12px;color:var(--mut);font-weight:600;letter-spacing:.04em;
   background:var(--tint)}
tbody tr:hover td{background:var(--tint)}
code{background:var(--line);padding:2px 6px;border-radius:5px;font-size:13px}
a.btn{display:inline-block;padding:9px 16px;margin:0 10px 8px 0;border-radius:8px;
      border:1px solid var(--accent);background:var(--accent);color:#fff;
      text-decoration:none;font-size:14px}
a.btn:hover{text-decoration:none;filter:brightness(1.08)}
a.btn.ghost{background:transparent;color:var(--accent)}
/* 深色下 --accent 是**浅**蓝，白字压上去看不清 —— 换成深色字 */
@media (prefers-color-scheme:dark){
  a.btn{color:#0b1a24}
  a.btn.ghost{color:var(--accent);background:transparent}
}

/* ---- 数据集详情页 · 图表交互（2026-10-20 从 console 内联搬入） ---- */
.chart-panel {background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px;margin-top:12px;min-width:0}
.chart-toolbar {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:6px 0 14px}
.chart-toolbar button {font-size:13px;padding:7px 12px;background:var(--panel);color:var(--fg);border-color:var(--line)}
.chart-toolbar button:focus-visible {outline:3px solid var(--accent);outline-offset:3px}
.chart-toolbar button[aria-pressed="true"] {border-color:var(--accent);background:var(--tint)}
.chart-toolbar button[data-series][aria-pressed="false"] {opacity:.55;text-decoration:line-through}
.chart-dot {display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
.chart-title {display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.chart-title strong {font-size:15px}
.chart-canvas {height:390px;width:100%;min-width:0;overflow:hidden}
#ch-dcir {height:280px}
.chart-empty {padding:32px;text-align:center;border:1px dashed var(--line);border-radius:8px;color:var(--mut)}
@media(max-width:600px) {.chart-panel {padding:10px 4px} .chart-canvas {height:350px} .chart-title,.chart-toolbar {padding-left:8px;padding-right:8px}}
.dataset-table-scroll {overflow-x:auto;max-width:100%} .dataset-table-scroll table {min-width:680px}
"""

# 数据分析工作台 /neware/analysis 专属样式（2026-10-29 从预览页正式化）。
# ★ 这一页**套平台外壳**（208px 侧栏），所以控制面板只有 280px —— 不搬预览版那条
#   306px 独立 rail，否则页面里会有两条侧栏（正式化待办里明确否掉的做法）。
# ★ 所有选择器都挂在 `.analysis-page` 下：本段拼在外壳样式**之后**，写 body/全局规则
#   会连带改掉侧栏、页头和其它页（项目红线：样式只进 *_CSS，不写全局、不写内联 <style>）。
# ★ 颜色一律走外壳变量（--panel/--line/--fg/--mut/--accent/--tint），深色模式自动跟随；
#   半透明底色用 color-mix，避免写死一个浅色值在深色下变成一块白斑。
ANALYSIS_CSS = """
/* ---- 数据分析工作台 /neware/analysis ---- */
/* ★ 2026-10-29：平台已有 208px 导航侧栏，这里不再做第二条 280px 左栏；
   控制项收进页内顶部 .an-toolbar，整页单列、图表占满宽度。 */
.analysis-page{display:block}
.analysis-page .an-toolbar{background:var(--panel);border:1px solid var(--line);
  border-radius:14px;padding:12px 14px;margin:0 0 16px;display:flex;flex-wrap:wrap;
  gap:12px 20px;align-items:flex-start}
.analysis-page .an-tool{display:flex;flex-direction:column;gap:6px;min-width:0}
.analysis-page .an-tool-select{flex:2 1 340px}
.analysis-page .an-tool-range{flex:1 1 240px}
.analysis-page .an-tool-curves{flex:1 1 100%}
.analysis-page .an-tool-meta{flex:1 1 100%;display:flex;flex-wrap:wrap;align-items:baseline;
  gap:6px 16px;border-top:1px solid var(--line);padding-top:9px;margin-top:2px}
.analysis-page .an-form{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.analysis-page .an-field{flex:1 1 150px;display:flex;flex-direction:column;gap:4px}
.analysis-page .an-field label{display:flex;justify-content:space-between;align-items:center;
  color:var(--mut);font-size:11.5px}
.analysis-page .an-field label span{color:var(--mut);font-weight:400;opacity:.8}
.analysis-page .an-field select{width:100%;padding:8px 9px;border:1px solid var(--line);
  border-radius:9px;background:var(--panel);color:var(--fg);font:inherit;font-size:13px;
  outline:none}
.analysis-page .an-field select:focus{border-color:var(--accent);
  box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent)}
.analysis-page .an-field select:disabled{opacity:.55;cursor:not-allowed}
.analysis-page .an-ghost{border:1px solid var(--line);background:var(--panel);
  color:var(--mut);border-radius:8px;padding:7px 10px;font:inherit;font-size:12px;
  cursor:pointer;align-self:flex-end}
.analysis-page .an-ghost:hover{border-color:var(--accent);color:var(--accent)}
.analysis-page .an-curve-grid{display:flex;flex-wrap:wrap;gap:6px 18px;align-items:center}
.analysis-page .an-group{display:flex;flex-direction:column;gap:7px}
.analysis-page .an-group-title{font-size:10.5px;letter-spacing:.12em;text-transform:uppercase;
  color:var(--mut);font-weight:700}
.analysis-page .an-seg{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.analysis-page .an-seg button{border:1px solid var(--line);background:var(--panel);
  color:var(--mut);border-radius:8px;padding:7px 6px;font:inherit;font-size:11.5px;
  cursor:pointer}
.analysis-page .an-seg button:hover{border-color:var(--accent);color:var(--fg)}
.analysis-page .an-seg button.on{background:var(--tint);border-color:var(--accent);
  color:var(--accent);font-weight:650}
.analysis-page .an-custom{display:flex;align-items:center;gap:6px}
.analysis-page .an-custom[hidden]{display:none}
.analysis-page .an-custom input{width:0;flex:1;min-width:0;border:1px solid var(--line);
  border-radius:7px;padding:6px 7px;font:inherit;font-size:12px;
  background:var(--panel);color:var(--fg)}
.analysis-page .an-custom button{border:0;border-radius:7px;background:var(--tint);
  color:var(--accent);padding:6px 9px;font:inherit;font-size:11.5px;font-weight:650;
  cursor:pointer}
.analysis-page .an-range-note{color:var(--mut);font-size:11px;min-height:1.2em}
.analysis-page .an-check{display:flex;align-items:center;gap:7px;color:var(--fg);
  font-size:12.5px;cursor:pointer}
.analysis-page .an-check input{width:14px;height:14px;accent-color:var(--accent)}
.analysis-page .an-check-off{opacity:.55;cursor:default}
.analysis-page .an-note-muted{color:var(--mut);font-size:11.5px;padding-left:21px}
.analysis-page .an-tool-meta .an-meta-title{font-size:11px;font-weight:700;color:var(--mut)}
.analysis-page .an-tool-meta dl{display:flex;flex-wrap:wrap;align-items:baseline;
  gap:4px 14px;margin:0}
.analysis-page .an-tool-meta dt{color:var(--mut);font-size:11px}
.analysis-page .an-tool-meta dd{margin:0;color:var(--fg);font-size:11.5px;overflow-wrap:anywhere}
.analysis-page .an-main{min-width:0}
.analysis-page .an-head{padding:2px 2px 12px}
.analysis-page .an-head-row{display:flex;justify-content:space-between;align-items:flex-end;
  gap:16px;flex-wrap:wrap}
.analysis-page .an-head h1{margin:0;font-size:23px;color:var(--ink);letter-spacing:-.01em}
.analysis-page .an-sub{margin:6px 0 0;color:var(--mut);font-size:12.5px}
.analysis-page .an-head-side{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.analysis-page .an-link{font-size:12.5px;text-decoration:none}
.analysis-page .an-link:hover{text-decoration:underline}
.analysis-page .an-chip{display:inline-flex;align-items:center;border-radius:999px;
  font-size:11px;line-height:1;padding:6px 9px;border:1px solid var(--line);
  color:var(--mut);background:var(--panel);white-space:nowrap}
.analysis-page .an-chip.running{background:color-mix(in srgb, var(--ok) 14%, transparent);
  color:var(--ok);border-color:color-mix(in srgb, var(--ok) 35%, transparent)}
.analysis-page .an-chip.ended{background:var(--tint);color:var(--fg);
  border-color:var(--line)}
.analysis-page .an-chip.unknown{background:color-mix(in srgb, var(--warn) 14%, transparent);
  color:var(--warn);border-color:color-mix(in srgb, var(--warn) 35%, transparent)}
.analysis-page .an-notice{display:flex;flex-wrap:wrap;gap:6px 14px;
  border-left:3px solid var(--accent);background:var(--tint);color:var(--fg);
  border-radius:0 8px 8px 0;padding:9px 12px;font-size:12px;margin:0 0 14px}
.analysis-page .an-notice span::before{content:"·";margin-right:6px;color:var(--accent)}
.analysis-page .an-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));
  gap:10px;margin-bottom:16px}
.analysis-page .an-kpi{background:var(--panel);border:1px solid var(--line);
  border-radius:12px;padding:13px 14px;min-width:0;
  box-shadow:0 1px 2px rgba(16,32,56,.05)}
.analysis-page .an-kpi-k{font-size:11.5px;color:var(--mut)}
.analysis-page .an-kpi-v{font-size:23px;font-weight:750;letter-spacing:-.03em;margin-top:3px;
  color:var(--ink)}
.analysis-page .an-kpi-v span{font-size:12px;font-weight:600;color:var(--mut);
  margin-left:3px}
.analysis-page .an-kpi-s{font-size:11px;color:var(--mut);margin-top:4px;white-space:nowrap;
  overflow:hidden;text-overflow:ellipsis}
.analysis-page .an-kpi-ret .an-kpi-v{color:var(--accent)}
.analysis-page .an-kpi-ce .an-kpi-v{color:var(--ok)}
.analysis-page .an-kpi-dcir .an-kpi-v{color:var(--warn)}
.analysis-page .an-card{background:var(--panel);border:1px solid var(--line);
  border-radius:14px;padding:16px 18px 12px;margin-bottom:14px;
  box-shadow:0 1px 2px rgba(16,32,56,.05)}
.analysis-page .an-card-head{display:flex;justify-content:space-between;
  align-items:flex-start;gap:12px;flex-wrap:wrap}
.analysis-page .an-card-head h2{margin:0;padding:0;border:0;font-size:15px;
  color:var(--ink);letter-spacing:-.01em}
.analysis-page .an-card-head p{margin:4px 0 0;color:var(--mut);font-size:11.5px}
.analysis-page .an-tools{display:flex;align-items:center;gap:6px;flex-wrap:wrap;
  justify-content:flex-end}
.analysis-page .an-badge{display:inline-flex;align-items:center;border-radius:999px;
  background:var(--tint);color:var(--mut);border:1px solid var(--line);
  font-size:11px;line-height:1;padding:5px 8px;white-space:nowrap}
.analysis-page .an-badge-alt{color:var(--accent)}
.analysis-page .an-mini{border:1px solid var(--line);background:var(--panel);
  color:var(--mut);border-radius:7px;font:inherit;font-size:10.5px;padding:5px 8px;
  cursor:pointer}
.analysis-page .an-mini:hover{border-color:var(--accent);color:var(--accent)}
.analysis-page .an-card-note{margin:9px 0 0;color:var(--warn);font-size:11.5px}
.analysis-page .an-canvas{height:300px;width:100%;min-width:0}
.analysis-page .an-empty{height:200px;display:grid;place-items:center;color:var(--mut);
  border:1px dashed var(--line);border-radius:9px;background:var(--tint);
  font-size:12px;margin-top:10px;text-align:center;padding:12px}
.analysis-page .an-empty[hidden]{display:none}
.analysis-page .an-foot{color:var(--mut);font-size:11px;padding:8px 2px 0}
.analysis-page .an-empty-box{grid-column:1 / -1;background:var(--panel);
  border:1px solid var(--line);border-radius:16px;padding:30px 34px;max-width:520px;
  margin:24px auto;text-align:center;box-shadow:0 1px 2px rgba(16,32,56,.05)}
.analysis-page .an-empty-box h1{font-size:20px;margin:0 0 8px;color:var(--ink)}
.analysis-page .an-empty-box p{color:var(--mut);font-size:13px;margin:8px 0}
.analysis-page .an-btn{display:inline-block;padding:9px 16px;border-radius:8px;
  background:var(--accent);color:#fff;text-decoration:none;font-size:14px}
.analysis-page .an-btn:hover{text-decoration:none;filter:brightness(1.08)}
@media (prefers-color-scheme:dark){
  .analysis-page .an-btn{color:#0b1a24}
}
@media(max-width:1000px){
  /* 控制条自然换行：选择/范围各占一整行，曲线和来源继续往下排 */
  .analysis-page .an-tool-select,.analysis-page .an-tool-range{flex-basis:100%}
  .analysis-page .an-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:620px){
  .analysis-page .an-kpis{grid-template-columns:1fr}
  .analysis-page .an-card{padding:13px 12px 10px}
  .analysis-page .an-canvas{height:260px}
  .analysis-page .an-head-row{align-items:flex-start;flex-direction:column}
}
"""

# 报告页 /reports 专属样式：一张产物表 + 两个文字入口。
REPORTS_CSS = """
/* ---- 报告页 /reports ---- */
.airunsum{margin:6px 0 0;color:var(--mut);font-size:13px}
/* ★ 表格样式与 DATA_CSS 里那份**故意重复**：每页样式自足（见 DATA_CSS 的说明）。 */
table{width:100%;border-collapse:collapse;font-size:14px;margin-top:12px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line)}
th{font-size:12px;color:var(--mut);font-weight:600;letter-spacing:.04em;
   background:var(--tint)}
tbody tr:hover td{background:var(--tint)}
td:last-child{white-space:nowrap}
.muted{color:var(--mut);font-size:13px}
h1{font-size:23px;margin:0 0 2px;color:var(--ink)}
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
    if not primary:
        # ★ 三张小卡是**真入口**（用户 2026-10-15：顶部导航取消，靠这三张卡进出）——
        #   必须是 <a>，不是看着像按钮的死 div。目标地址来自 ACTIONS（唯一出处）。
        return (f"<a class='{cls}' data-action='{_esc(a['id'])}' href='{_esc(a['href'])}'>"
                f"<div class='aicardtop'>{head}{body}</div></a>")
    if can_run:
        btn = "<button type='button' class='aibtn' onclick='aiPick()'>开始分析</button>"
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
  var msg = document.getElementById('aimsg2');
  if (msg) msg.textContent = '';   /* ★ 清掉上一次启动留下的红字，不能当本次状态 */
  m.style.display = 'flex';
}
function aiClose(){
  var m = document.getElementById('aimask');
  if (m) m.style.display = 'none';
  var msg = document.getElementById('aimsg2'); if (msg) msg.textContent = '';
}
/* 进度页地址：两个入口（首页浮层 / 对话确认）**只在这里拼一次**。
   之前对话确认成功只跳 /ai/run（不带通道），进度页拿不到"本次对比"的四个通道。 */
function aiRunHref(v){
  var q = [];
  ['a','b','c','d'].forEach(function(k){
    if (v && v[k]) q.push(k + '=' + encodeURIComponent(v[k]));
  });
  return q.length ? ('/ai/run?' + q.join('&')) : '/ai/run';
}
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
      if (d.ok){
        /* 成功就直接进进度页；不要把“已开始”写进红色错误行（那是上一轮残留的来源） */
        m.textContent = '';
        /* 服务端把真正起跑的通道回给我们；老服务端没有就从 q 兜底 */
        location.href = aiRunHref(d.a ? d : q);
        return;
      }
      m.textContent = d.msg || '起不来';
    })
    .catch(function(e){ m.textContent = '起不来：' + e; });
}
function aiEsc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
                  .replace(/>/g,'&gt;').replace(/"/g,'&quot;')
                  .replace(/'/g,'&#39;');
}
/* ── 助手状态（只读、只查一次；**不轮询**）────────────────────────────────
   后端只查 QwenPaw 的配置（版本 / 生效模型 / 模型参数 / MCP 工具），
   不会让模型生成任何东西，连不上也只是 ok=false（页面照常能用）。
   ★ 工具调用探针只给运维命令行用 —— 它会真占一次模型执行槽，首页永不带。
   ★ 失败文案用人话：不把 HTTP 状态码之类的程序词摆到用户面前。 */
function aiHealthSet(cls, text){
  var el = document.getElementById('aihealth');
  if (!el) return;
  el.className = 'aihealth' + (cls ? ' ' + cls : '');
  el.textContent = text || '';
  el.hidden = !text;
}
function aiHealthCheck(){
  fetch('/ai/agent/health').then(function(r){
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(function(d){
    if (d && d.ok){ aiHealthSet('ok', '助手正常'); return; }
    var bad = (d && d.failed) || [];
    if (d && d.unreachable){ aiHealthSet('bad', '助手不可达'); return; }
    if (!bad.length){ aiHealthSet('', '助手状态未知'); return; }
    /* MCP 工具没同步是运维/注册问题，与模型配置坏掉分开说 */
    if (bad.length === 1 && bad[0] === 'MCP 工具'){
      aiHealthSet('warn', 'MCP 未同步'); return;
    }
    /* 「体检」不是配置层（例如上一次体检还没结束）—— 说"状态未知"比误报配置异常诚实 */
    if (bad.length === 1 && bad[0] === '体检'){
      aiHealthSet('', '助手状态未知'); return;
    }
    aiHealthSet('bad', '助手配置异常：' + bad.join('、'));
  }).catch(function(){ aiHealthSet('', '助手状态未知'); });
}
var AIA_T = null, AIA_PEND = '';
/* 首页一打开就盯着"有没有助手交过来的请求"、并绑好回车发送 */
try { aiConfirmPoll(); } catch (e) {}
try { aiBindEnter(); } catch (e) {}
try { aiHealthCheck(); } catch (e) {}
/* ★ 只在加载时采样一次：会话中途改系统设置不生效 —— 可接受，不值得为它挂 media 监听。 */
var AIA_REDUCED = !!(window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
function aiStopTyping(){ if (AIA_T){ clearInterval(AIA_T); AIA_T = null; } AIA_PEND = ''; }
/* ── 首页对话框：**真流式**问答 ─────────────────────────────────────────────
   后端 /ai/ask 把 agent 的回答逐字转回来，这里只认四种事件：
     event: status data: {"text":"正在查这颗电芯的数据…"}  ← 它去查数据了（正文还没开始）
     event: delta  data: {"text":"片段"}                ← 逐字
     event: done   data: {"text":"整段","actions":[…]}   ← 动作永远是我们自己的指路动作
     event: error  data: {"code":"…","message":"原因"}   ← 连不上 / agent 自己失败
   ★ agent 不可用 → **退回规则后端** /ai/chat（关键词指路），并把原因**如实写出来**，
     不假装"它答了"。
   ★ 会话：session_id 存在浏览器里，多轮上下文由 agent 侧按它维护（我们不用回传历史）；
     「开始新对话」= 丢掉这个 id。
   ───────────────────────────────────────────────────────────────────────── */
/* ── 待确认条：助手说"我想请你出这份报告"，这里给一个真正会动手的按钮 ─────────
   ★ 分工：agent 那边**只会登记请求**（它自己启动不了任何东西）；开跑只在这条路上 ——
     人点「开始生成」→ POST /ai/report-approve → 后端重新校验通道 → 起任务（与首页浮层同一条）。
   ★ 每 3 秒问一次 /ai/pending：用户可能先跟助手说话、再回头看页面。 */
var AIC_T = null, AIC_SIG = null;
function aiConfirmRender(p, running){
  var el = document.getElementById('aiconfirm');
  if (!el) return;
  /* ★ 只在**内容变了**才重建 DOM：每 3 秒重建一次会把用户正要点的那个按钮换掉
     （实测：自动化点击卡在"等待按钮"，真人手快也会点空）。 */
  var sig = (p && p.ch_a && p.ch_b)
          ? [p.ch_a, p.ch_b, p.ch_c || "", p.ch_d || "", running ? "r" : "-"].join("|") : "";
  if (sig === AIC_SIG) return;
  AIC_SIG = sig;
  if (!sig){ el.hidden = true; el.innerHTML = ""; return; }
  el.hidden = false;
  /* 一份报告是**两条对、四颗通道**（报告里那两对是分开的：长循环 + 倍率） */
  var pairs = "长循环 <b>" + aiEsc(p.ch_a) + " vs " + aiEsc(p.ch_b) + "</b>";
  if (p.ch_c && p.ch_d) pairs += "　倍率 <b>" + aiEsc(p.ch_c) + " vs " + aiEsc(p.ch_d) + "</b>";
  el.innerHTML = "<div>分析助手想生成一份报告：" + pairs
               + "（共四颗，约 1 分钟，过程可见）"
               + (running ? "<br><span class='muted'>不过现在正有一份在跑，先等它跑完。</span>" : "")
               + "</div><div class='btns'>"
               + "<button type='button' id='aicgo'" + (running ? " disabled" : "") + ">开始生成</button>"
               + "<button type='button' class='ghost' id='aicno'>先不用</button></div>";
  var go = document.getElementById('aicgo'), no = document.getElementById('aicno');
  if (go) go.onclick = function(){
    go.disabled = true; go.textContent = "正在开始…";
    fetch('/ai/report-approve', {method: 'POST'}).then(function(r){ return r.json(); })
      .then(function(d){
        if (d && d.ok){
          /* ★ 与按钮入口同一个地址拼法：带上真正起跑的四颗通道。
             原来这里跳裸 /ai/run，进度页拿不到通道、看着像出错（2026-10-26）。 */
          window.location.href = aiRunHref(d.a ? d
              : {a: p.ch_a, b: p.ch_b, c: p.ch_c, d: p.ch_d});
          return;
        }
        go.disabled = false; go.textContent = "开始生成";
        AIC_SIG = null; aiConfirmRender(null, false);
        var m = document.getElementById('aimsg');
        if (m) m.innerHTML = "<div class='aians muted'>没能开始：" + aiEsc((d && d.msg) || "未知原因") + "</div>";
      })
      .catch(function(){ go.disabled = false; go.textContent = "开始生成"; });
  };
  if (no) no.onclick = function(){
    fetch('/ai/report-reject', {method: 'POST'}).then(function(){
      AIC_SIG = null; aiConfirmRender(null, false);
    });
  };
}
function aiConfirmPoll(){
  if (AIC_T) return;
  AIC_T = setInterval(function(){
    fetch('/ai/pending').then(function(r){ return r.json(); })
      .then(function(d){ aiConfirmRender(d && d.pending, !!(d && d.running)); })
      .catch(function(){});
  }, 3000);
}
function aiSid(){
  try {
    var k = 'ailab_sid', v = window.localStorage.getItem(k);
    if (!v){
      v = 'web-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
      window.localStorage.setItem(k, v);
    }
    return v;
  } catch (e) { return 'web-anon'; }
}
function aiQuick(show){
  /* ★ 一开始聊就把"快捷操作"那四张卡收起来（用户反馈：回答下边又出现同样四个按钮 = 重复）。
     空状态才显示它们 —— 它本来就是"不知道问什么时"的入口。 */
  var q = document.getElementById('aiquick');
  if (q) q.style.display = show ? '' : 'none';
}
function aiNewChat(){
  try { window.localStorage.removeItem('ailab_sid'); } catch (e) {}
  aiStopTyping();
  var m = document.getElementById('aimsg');
  if (m) m.innerHTML = "";
  aiQuick(true);                       /* 回到空状态：卡片回来 */
  var el = document.getElementById('aigq');
  if (el){ el.value = ''; el.focus(); }
}
/* ★ **点发送就清空输入框、焦点还回去** —— 用户 2026-10-16 定的（与其他聊天应用一致）。
   （我先做成了"答完才清"，用户当场纠正：应该是发出去就空。） */
function aiClearQ(){
  var el = document.getElementById('aigq');
  if (!el) return;
  el.value = "";
  try { el.focus(); } catch (e) {}
}
/* 回车=发送（Shift+回车不拦）—— ★ 放在这里而不是内联 script：
   一是前端行为都收在一处，二是 Node 桩能直接跑它（内联那段桩里跑不到）。
   ⚠ 自动化点击/按键**送不进真键盘事件**（2026-10-16 实测 press("Enter") 页面收不到 keydown），
     所以这条只能靠桩里的"注册了没、调了会不会发"来钉。 */
function aiBindEnter(){
  var el = document.getElementById('aigq');
  if (!el || !el.addEventListener) return;
  el.addEventListener('keydown', function(e){
    if (e && e.key === 'Enter' && !e.shiftKey){ e.preventDefault(); aiAsk(); }
  });
}
function aiAsk(){
  var el = document.getElementById('aigq'), m = document.getElementById('aimsg');
  var q = (el.value || '').trim();
  if (!q) return;
  aiStopTyping();
  aiClearQ();                          /* ★ 点发送就把框清空（问题已经送出去了） */
  aiQuick(false);                      /* 开始对话 → 收起快捷卡（回答就落在输入框正下方） */
  /* ★ 顺序：**回答在前、动作按钮在后** —— 反过来读起来像"先让你点、才回答" */
  m.innerHTML = "<div class='aians' id='aians'>…</div>"
              + "<div class='aido' id='aido'></div>"
              + "<div class='aiwhy' id='aiwhy'></div>";
  var box = document.getElementById('aians');
  var got = "", fin = false;
  fetch('/ai/ask?q=' + encodeURIComponent(q) + '&sid=' + encodeURIComponent(aiSid()))
    .then(function(r){
      if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
      var rd = r.body.getReader(), dec = new TextDecoder(), buf = "";
      function pump(){
        return rd.read().then(function(res){
          if (res.done){ if (!fin) aiFallback(q, got); return; }
          buf += dec.decode(res.value, {stream: true});
          var parts = buf.split(String.fromCharCode(10, 10));   /* SSE：一帧以空行结束 */
          buf = parts.pop();
          for (var i = 0; i < parts.length; i++){
            var ev = "delta", data = "";
            parts[i].split(String.fromCharCode(10)).forEach(function(ln){
              if (ln.indexOf('event: ') === 0) ev = ln.slice(7).trim();
              else if (ln.indexOf('data: ') === 0) data += ln.slice(6);
            });
            if (!data) continue;
            var d = null;
            try { d = JSON.parse(data); } catch (e) { continue; }
            if (ev === 'delta'){ got += (d.text || ""); box.textContent = got; }
            else if (ev === 'status'){
              /* 它去查数据了：正文一个字还没到，先在同一个框里说一句"正在查…"。
                 ★ 不另开元素、也不用手动清理 —— 正文一到 box 就被整段覆盖，
                   所以这里只在"还没吐字"时才写（否则会把已经吐出的半句盖掉）。 */
              if (!got) box.textContent = d.text || "";
            }
            else if (ev === 'done'){
              fin = true;
              if (!got && d.text){ got = d.text; box.textContent = got; }
              aiActions(d.actions);
            } else if (ev === 'error'){
              fin = true;
              aiFallback(q, got, d.message || d.code || "分析助手这一轮没成功");
            }
          }
          return pump();
        });
      }
      return pump();
    })
    .catch(function(e){ aiFallback(q, got, "连不上分析助手（" + e + "）"); });
}
function aiActions(list){
  var abox = document.getElementById('aido');
  if (!abox) return;
  abox.innerHTML = (list || []).map(function(a){
    return "<a class='aibtn2' href='" + aiEsc(a.href) + "'>" + aiEsc(a.title) + "</a>";
  }).join('');
  /* ★ 锚点动作（'#pick' 这种）拦掉默认跳转、改打开选通道浮层 —— 否则点进去是空参页 */
  abox.querySelectorAll('a.aibtn2').forEach(function(a){
    a.addEventListener('click', function(e){
      var h = a.getAttribute('href') || "";
      if (h.charAt(0) === '#'){ e.preventDefault(); aiOpen(); }
    });
  });
}
/* agent 不可用（连不上 / 它自己失败 / 流断在半路）：拿到半段就先留住半段，
   然后**退回规则后端**并如实说明；一个字都没拿到才整段退回。 */
function aiFallback(q, got, why){
  var box = document.getElementById('aians'), note = document.getElementById('aiwhy');
  function say(t){ if (note) note.textContent = t || ""; }
  if (got){
    if (box) box.textContent = got;
    say(why ? (why + "（上面这段是已经拿到的部分）") : "回答可能不完整。");
    return;
  }
  fetch('/ai/chat?q=' + encodeURIComponent(q))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (box) box.textContent = d.text || "";
      aiActions(d.actions);
      say(why ? (why + " —— 这条是平台的简版回答") : "这条是平台的简版回答");
    })
    .catch(function(){ if (box) box.textContent = "问不了，稍后再试"; say(why || ""); });
}
/* ── 语音输入（2026-10-20）─────────────────────────────────────────────────
   浏览器采 16k 单声道 PCM → 就地编码 WAV → POST /ai/asr → 盒子本地识别 → 填进输入框。
   ★★ 铁律：**只填输入框，绝不自动发送** —— aiRecApply() 不许调用 aiAsk()。
      说一句话就替用户按回车，等于替人做决定；发不发由人自己点。
   ★ 非安全上下文（HTTP 且不是本机）拿不到麦克风：话筒保持 hidden，露出那句提示。
   ★ 识别失败只写提示，**不动输入框里原有的字**。
   ───────────────────────────────────────────────────────────────────────── */
var aiREC = null;
function aiRecSupported(){
  return !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia
            && (window.AudioContext || window.webkitAudioContext));
}
function aiRecHint(){
  var b = document.getElementById('aimic'), h = document.getElementById('aimichint');
  var s = document.getElementById('airecstop'), c = document.getElementById('aireccancel');
  /* 绑一次就够（onclick 在，就不再换 —— 免得把正在用的处理器换掉） */
  if (b && !b.onclick) b.onclick = function(){ aiRecStart(); };
  if (s && !s.onclick) s.onclick = function(){ aiRecStop(); };
  if (c && !c.onclick) c.onclick = function(){ aiRecCancel(); };
  if (!b || !h) return;
  if (aiRecSupported()){ b.hidden = false; h.hidden = true; }
  else { b.hidden = true; h.hidden = false; }
}
/* ★ 只填，不发送；识别结果**替换**输入框 —— 连说几次不会叠成一串乱句。 */
function aiRecApply(text){
  var el = document.getElementById('aigq'), t = String(text || '').trim();
  if (!el || !t) return;
  var old = String(el.value || '').replace(/\\s+$/, '');
  el.value = t;
  try { el.focus(); } catch (e) {}
}
/* 16 位 PCM 单声道 WAV（44 字节头 + 采样数据） */
function aiRecWav(samples, rate){
  var n = samples.length, buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  function w(o, s){ for (var i=0;i<s.length;i++) v.setUint8(o+i, s.charCodeAt(i)); }
  w(0,'RIFF'); v.setUint32(4, 36+n*2, true); w(8,'WAVE'); w(12,'fmt ');
  v.setUint32(16,16,true); v.setUint16(20,1,true); v.setUint16(22,1,true);
  v.setUint32(24,rate,true); v.setUint32(28,rate*2,true);
  v.setUint16(32,2,true); v.setUint16(34,16,true); w(36,'data'); v.setUint32(40,n*2,true);
  for (var i=0;i<n;i++){ var s=Math.max(-1,Math.min(1,samples[i]));
    v.setInt16(44+i*2, s<0 ? s*0x8000 : s*0x7fff, true); }
  return new Blob([buf], {type:'audio/wav'});
}
/* 重采样到 16k（按块取平均；盒子上的识别模型只吃 16k） */
function aiRecResample(buf, from, to){
  if (from === to) return buf;
  var ratio = from / to, out = new Float32Array(Math.floor(buf.length/ratio));
  for (var i=0;i<out.length;i++){
    var a = Math.floor(i*ratio), b = Math.min(buf.length, Math.floor((i+1)*ratio)), sum = 0, n = 0;
    for (var j=a;j<b;j++){ sum += buf[j]; n++; }
    out[i] = n ? sum / n : 0;
  }
  return out;
}
function aiRecClose(){
  var s = document.getElementById('airec'); if (s) s.hidden = true;
  var b = document.getElementById('aisend'); if (b) b.disabled = false;
  var m = document.getElementById('airecmsg'); if (m) m.textContent = '';
}
function aiRecStart(){
  if (!aiRecSupported()) return;
  var sheet = document.getElementById('airec'), msg = document.getElementById('airecmsg');
  if (sheet){ sheet.hidden = false; }
  if (msg){ msg.textContent = '正在申请麦克风…'; }
  navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:false}})
  .then(function(stream){
    var Ctx = window.AudioContext || window.webkitAudioContext, ctx = new Ctx();
    var src = ctx.createMediaStreamSource(stream);
    var an = ctx.createAnalyser(); an.fftSize = 256;
    var proc = ctx.createScriptProcessor(4096, 1, 1);
    var buf = [], total = 0, rate = ctx.sampleRate;
    proc.onaudioprocess = function(e){
      if (!aiREC) return;
      var d = e.inputBuffer.getChannelData(0), copy = new Float32Array(d.length);
      copy.set(d); buf.push(copy); total += d.length;
    };
    src.connect(an); src.connect(proc); proc.connect(ctx.destination);
    aiREC = {stream:stream, ctx:ctx, src:src, an:an, proc:proc, buf:buf, rate:rate,
             total:function(){return total;}, t0:performance.now(), raf:0,
             /* ★ 60 秒自动停：录太久既没意义，也让识别超时 */
             timer:setTimeout(function(){ aiRecStop(); }, 60000)};
    if (msg) msg.textContent = '说完点「结束」；最多 60 秒。';
    aiRecDraw();
    /* 录音期间不让“发送”误触（还在说话，发出去的是半小时前打的字） */
    var send = document.getElementById('aisend'); if (send) send.disabled = true;
  }).catch(function(err){
    if (msg) msg.textContent = (err && err.name === 'NotAllowedError')
      ? '没有拿到麦克风权限：请在地址栏允许后重试' : '打不开麦克风，请检查设备';
  });
}
function aiRecDraw(){
  if (!aiREC) return;
  var c = document.getElementById('aiwave');
  if (!c){ aiREC.raf = requestAnimationFrame(aiRecDraw); return; }
  var dpr = window.devicePixelRatio || 1;
  if (c.width !== c.clientWidth * dpr){ c.width = c.clientWidth * dpr; c.height = 64 * dpr; }
  var g = c.getContext('2d'), W = c.width, H = c.height;
  g.clearRect(0,0,W,H);
  var data = new Uint8Array(aiREC.an.frequencyBinCount); aiREC.an.getByteFrequencyData(data);
  var bars = 48, bw = W / bars;
  g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--accent') || '#0d71ad';
  for (var i=0;i<bars;i++){
    var v = data[Math.floor(i * data.length / bars)] / 255;
    var h = Math.max(2, v * H * 0.9);
    g.fillRect(i*bw + bw*0.25, (H-h)/2, bw*0.5, h);
  }
  /* ★ 减少动态效果：不逐帧（降到每 120ms 画一次） */
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  aiREC.raf = reduce ? 0 : requestAnimationFrame(aiRecDraw);
  if (reduce) setTimeout(aiRecDraw, 120);
}
function aiRecStop(){
  /* 没在录音（例如授权失败后）→「结束」等价于关闭录音条，不能点了没反应 */
  if (!aiREC){ aiRecClose(); return; }
  var r = aiREC; aiREC = null;
  clearTimeout(r.timer); cancelAnimationFrame(r.raf);
  try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
  try { r.stream.getTracks().forEach(function(t){ t.stop(); }); } catch (e) {}
  try { r.ctx.close(); } catch (e) {}
  var secs = (performance.now() - r.t0) / 1000;
  var msg = document.getElementById('airecmsg');
  if (secs < 0.3){ if (msg) msg.textContent = '太短了，请说完再点结束。';
    var sb = document.getElementById('aisend'); if (sb) sb.disabled = false; return; }
  var all = new Float32Array(r.total()), off = 0;
  r.buf.forEach(function(chunk){ all.set(chunk, off); off += chunk.length; });
  var wav = aiRecWav(aiRecResample(all, r.rate, 16000), 16000);
  if (msg) msg.textContent = '正在识别…';
  fetch('/ai/asr', {method:'POST', headers:{'Content-Type':'audio/wav'}, body:wav})
  .then(function(res){ return res.json().then(function(j){ return {ok:res.ok, j:j}; }); })
  .then(function(x){
    if (!x.ok) throw new Error((x.j && x.j.error) || '识别失败');
    aiRecApply(x.j.text); aiRecClose();          /* ★ 只填输入框，不发送 */
  }).catch(function(err){
    /* ★ 失败时**不动输入框里原有的字**，只把原因写在这条提示上 */
    if (msg) msg.textContent = (err && err.message) || '没听清，请再说一遍';
    var sb = document.getElementById('aisend'); if (sb) sb.disabled = false;
  });
}
function aiRecCancel(){
  if (aiREC){
    var r = aiREC; aiREC = null;
    clearTimeout(r.timer); cancelAnimationFrame(r.raf);
    try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
    try { r.stream.getTracks().forEach(function(t){ t.stop(); }); } catch (e) {}
    try { r.ctx.close(); } catch (e) {}
  }
  aiRecClose();
}
try { aiRecHint(); } catch (e) {}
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
        # ★ 助手状态：一行小字，标题与输入框之间（不占导航、不抢注意力）。
        #   服务端只放空壳（hidden），内容由 home_js 的 aiHealthCheck() 一次性拉取。
        f"<div class='aihealth' id='aihealth' role='status' aria-live='polite' hidden></div>"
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
        f"<div class='aicards'>{_card_body(primary, True, bool(_panel))}"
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
        f"<script>{home_js()}</script>")
    return shell(root, BRAND, "/neware", body, extra_css=HOME_CSS)


# ---------------------------------------------------------------------------
# 分析进度页 /ai/run
#   ★ 这一屏是整次改版的**核心**：上面总进度条真跑，下面按模块分段把"思考过程"
#     实时流式吐出来（用户原话：就像一个人在一直画画）。
#   ★ 状态与日志**全部**来自真实的 GET /report/status（服务端不猜、前端也不猜）。
# ---------------------------------------------------------------------------
def module_bar() -> str:
    """七个模块节点（名字与标记都来自 modules()，唯一出处）。

    ★ 名字**不许**在这里再抄一份：模块表改了（加/删/换标记）这里自动跟着变，
      而嵌进页面的 AIMODS（见 _aimods_json）也来自同一个 modules()。
    """
    out = []
    for i, (_mk, name) in enumerate(modules(), 1):
        out.append(f"<div class='aimod' id='aimod{i}'><i>{i}</i>"
                   f"<span>{_esc(name)}</span></div>")
    return "<div class='aimods'>" + "".join(out) + "</div>"


def _aimods_json() -> str:
    """模块表嵌进页面（前端要按标记把每行日志归到对应段）。

    ★ 必须 json.dumps + 把 `<` 转成 \\u003c —— 否则标记里万一出现 `</script`
      会把脚本当场截断（这是"把数据嵌进 <script>"的标准做法，别用 f-string 直接拼）。
    """
    data = [{"mark": mk, "name": nm} for mk, nm in modules()]
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def run_js() -> str:
    """进度页的前端：真实轮询 + 逐字吐 + 按标记归段 + 贴底 + 完成态。

    ⚠ 往这段 <script> 里插任何**动态值**必须走 json.dumps（见 _aimods_json），
      绝不能 f-string 直接拼 —— 那就是 XSS / 脚本截断。

    设计要点（每条都对应需求里的一句话）：
      · aiPoll：GET /report/status?since=N，1 秒一次；进页面先 since=0 把整段补回来
        （刷新 / 返回不丢进度）；失败退避 3 秒重试。
      · aiWhich：**逐行**扫模块标记决定这行进哪一段（不能把一批行全塞进"当前模块"——
        一次轮询可能同时带来好几个阶段的行，全塞当前段就会出现"数据接入那一格
        里讲重建任务包的话"）。
      · aiPush/aiTyping：行先攒进缓冲（AIRUN_Q），再按帧逐字放；尊重
        prefers-reduced-motion（那种情况一次铺满、不做动画）。
      · aiStick/aiJump：贴底像 tail -f；用户往上翻就停止贴底并浮出「↓ 回到最新」。
      · aiPaint：进度条/模块条/「正在分析：××」全按服务端状态上色；失败与取消
        **大声**显示（红色横幅），绝不静默当成成功。
      · aiCancel：首页那个「取消任务」按钮 —— POST /ai/cancel，服务端**核对过才杀**；
        只有 running 时可点，取消/跑完即 disabled。
    """
    return """
/* 分析进度页：状态一律以服务端返回为准（这里不猜、不编）。 */
var AIRUN_SINCE = 0, AIRUN_TYPING = null, AIRUN_CUR = 0,
    AIRUN_STICK = true, AIRUN_DONE = false;
/* 「大模型撰写分析结论」在模块表里的下标（0-based）—— 从 AIMODS **按名字**推出来，
   免得页面与测试桩各记一个数字（服务端那份位置常量由 Python 侧的一条断言钉住）。 */
var AIMODEL_IX = (function(){
  for (var i = 0; i < AIMODS.length; i++){
    if (String(AIMODS[i].name).indexOf('大模型') >= 0) return i;
  }
  return 3;
})();
/* AIRUN_Q = 待放的行缓冲；AIRUN_P = 正在逐字吐的那一行的 <p>。 */
var AIRUN_Q = [], AIRUN_P = null, AIRUN_IT = null, AIRUN_TX = '', AIRUN_N = 0;
/* AIRUN_AT = 我们上一次**自己**滚到的位置（用来把"自己滚的那一下"和"用户往上翻"分开）。 */
var AIRUN_AT = -1, AIRUN_IDLE = 0;
/* ★ 模块内蠕动：AIRUN_STAGE0 = 本步是什么时候开始的；AIRUN_LASTSTAGE = 上一步的编号。
   aiNow() 是**唯一的取时间口子** —— 测试用假时钟注入它，才能确定性地验证"同一步内
   随时间递增、又永远越不过下一步的边界"（换成到处 Date.now() 就没法测了）。 */
var AIRUN_STAGE0 = 0, AIRUN_LASTSTAGE = -99;
function aiNow(){ return Date.now(); }                    /* 唯一的取时间口子（测试注入假时钟） */
var AIRUN_SECS = {};                            /* 第 N 步的真实耗时（秒）；没看到的步就没有值 */
/* 每个模块那格下面跟一行真实耗时：跑完的显示"1.2 秒"，正在跑的显示"已 3 秒"。
   ★ 只在**本页亲眼看到过那一步的起止**时才显示 —— 刷新后没看到的步宁可不写，
     也不编一个数（数字错比没有更糟）。 */
function aiStepSecs(el, st, i, cur, allDone){
  var em = null;
  for (var k = 0; k < el.children.length; k++){
    if (el.children[k].tagName === 'EM') em = el.children[k];
  }
  if (!em){ em = document.createElement('em'); el.appendChild(em); }
  var v = null;
  if (i < cur || (allDone && AIRUN_SECS[i] !== undefined)) v = AIRUN_SECS[i];
  else if (i === cur && st.state === 'running') v = (aiNow() - AIRUN_STAGE0) / 1000;
  if (v === null || v === undefined || v < 0 || isNaN(v)){ em.textContent = ''; return; }
  em.textContent = (i === cur && st.state === 'running')
                 ? ('已 ' + Math.round(v) + ' 秒')
                 : (v < 10 ? v.toFixed(1) + ' 秒' : Math.round(v) + ' 秒');
}
/* ★ 只在加载时采样一次：会话中途改系统设置不生效（可接受，不值得为它挂 media 监听）。 */
var AIRUN_REDUCED = !!(window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
function aiWhich(txt){                 /* 这一行属于第几个模块（从后往前找最靠后的标记） */
  for (var i = AIMODS.length - 1; i >= 0; i--){
    if (txt.indexOf(AIMODS[i].mark) >= 0) return i;
  }
  return -1;
}
function aiLineDot(txt){               /* 时间线圆点的状态（看行首那个符号） */
  if (txt.indexOf('✓') === 0) return 'ok';
  if (txt.indexOf('↻') === 0) return 'warn';
  if (txt.indexOf('✍') === 0) return 'run';
  return '';
}
function aiAdd(it, txt){               /* 把一行落进**它该去的段**（段号随行带着走） */
  var box = document.getElementById('tl' + it.s);
  if (!box) return null;
  /* ★ 这里只有**固定模板**（it.c 出自 aiLineDot 的四个白名单值）走 insertAdjacentHTML，
       日志正文一律走下面的 textContent —— 所以天然不需要转义函数，别再加回一个没用的。 */
  box.insertAdjacentHTML('beforeend',
      "<div class='ailn " + it.c + "'><span></span><p></p></div>");
  var p = box.lastElementChild.querySelector('p');
  p.textContent = txt;
  return p;
}
function aiFlush(){                    /* 不做动画：把缓冲一次铺满（reduced-motion / 已收尾） */
  if (AIRUN_TYPING){ clearInterval(AIRUN_TYPING); AIRUN_TYPING = null; }
  AIRUN_P = null; AIRUN_TX = '';
  while (AIRUN_Q.length){ var it = AIRUN_Q.shift(); aiAdd(it, it.t); }
  aiStick(false);
}
function aiPush(lines){
  for (var k = 0; k < lines.length; k++){
    var txt = lines[k], j = aiWhich(txt);
    if (j >= 0) AIRUN_CUR = j;
    var sec = document.getElementById('sec' + (AIRUN_CUR + 1));
    if (!sec) continue;
    sec.classList.add('open');
    AIRUN_Q.push({c: aiLineDot(txt), t: txt, s: AIRUN_CUR + 1});
  }
  if (AIRUN_REDUCED || AIRUN_DONE){ aiFlush(); }
  else if (!AIRUN_TYPING && AIRUN_Q.length){ AIRUN_TYPING = setInterval(aiTyping, 33); }
  aiStick(false);
}
function aiTyping(){                   /* 按帧往外吐：一行一行吐、行内一字一字吐 */
  /* ★ 守卫必须同时看"队列空"和"手上那行吐完了"：正在吐的那一行**已经 shift 出队**，
     只看队列就会在它吐到一半时收工（实测：每批的最后一行永远只剩头两个字，
     而日志是按 since 增量发的 —— 丢掉的尾巴再也没人补，演示时就是"每秒只蹦两个字"）。 */
  if (!AIRUN_Q.length && !AIRUN_P){
    if (AIRUN_TYPING){ clearInterval(AIRUN_TYPING); AIRUN_TYPING = null; }
    AIRUN_TX = '';
    return;
  }
  if (!AIRUN_P){
    AIRUN_IT = AIRUN_Q.shift(); AIRUN_TX = AIRUN_IT.t; AIRUN_N = 0;
    AIRUN_P = aiAdd(AIRUN_IT, '');
    if (!AIRUN_P){ AIRUN_TX = ''; return; }
  }
  var pace = AIRUN_Q.length > 8 ? 6 : 14;      /* 积压越多吐得越快，最多落后一两秒 */
  var step = Math.max(2, Math.ceil(AIRUN_TX.length / pace));
  AIRUN_N = Math.min(AIRUN_TX.length, AIRUN_N + step);
  AIRUN_P.textContent = AIRUN_TX.slice(0, AIRUN_N);
  if (AIRUN_N >= AIRUN_TX.length){ AIRUN_P = null; AIRUN_TX = ''; }
  aiStick(false);
}
function aiStick(force){               /* 贴底：像 tail -f 一样咬住最新一行 */
  if (!AIRUN_STICK && !force) return;
  /* ★ 必须下一帧再滚：刚 insertAdjacentHTML/textContent 完就 scrollTo，
       浏览器还按**旧**的文档高度夹取，只能滚到半路（实测卡在 74/364），
       而那一下的 scroll 事件又会被下面误判成"用户往上翻" → 从此不再贴底。 */
  var to = function(){
    window.scrollTo(0, document.documentElement.scrollHeight);
    AIRUN_AT = window.scrollY;         /* 记下落点，供下面区分"谁滚的" */
  };
  if (window.requestAnimationFrame){ window.requestAnimationFrame(to); } else { to(); }
}
function aiJump(){
  AIRUN_STICK = true;
  /* ★ 必须在这里显式收起来：滚到底若**位置没变**就不会有 scroll 事件，
     光靠下面那段隐藏代码，点了按钮它还会一直挂在屏幕上（实测踩到过）。 */
  var b = document.getElementById('aijump');
  if (b) b.style.display = 'none';
  aiStick(true);
}
window.addEventListener('scroll', function(){
  var y = window.scrollY, b = document.getElementById('aijump');
  /* ★ 自己滚的那一下：只把按钮与"要不要跟"对齐，**不据此改判断**
     （否则页面一边长一边把自己踢出贴底状态）。也正因为这里不是 return 得太早，
     用户真的往上翻仍然会被下面这段认出来。 */
  if (Math.abs(y - AIRUN_AT) < 4){
    if (b) b.style.display = AIRUN_STICK ? 'none' : 'block';
    return;
  }
  var near = (window.innerHeight + y) > (document.documentElement.scrollHeight - 90);
  AIRUN_STICK = near;                  /* 用户往上翻 → 不再抢着滚回去 */
  if (b) b.style.display = near ? 'none' : 'block';
});
function aiPct(st){
  var n = AIMODS.length || 7;
  if (st.state === 'done') return 100;
  if (st.state !== 'running') return 0;     /* 取消 / 失败：不再往前爬 */
  var cur = (typeof st.stage === 'number') ? st.stage : -1;
  if (cur < 0) return AIRUN_SINCE ? 2 : 0;
  /* ★ 模块内渐近蠕动：base = 本步的起点，ceil = 本步的**上界**（严格小于下一步边界）。
     大模型撰写那一步要跑 30~60 秒，只按档位跳变的话进度条会一动不动（看着像卡死）。 */
  var base = (cur + 0.5) / n * 100;
  var ceil = (cur + 1) / n * 100 - 1;                 /* 永远够不到下一步的边界 */
  var ms = aiNow() - AIRUN_STAGE0;
  var k = 1 - Math.exp(-3 * Math.min(1, ms / 45000));
  return Math.min(Math.floor(ceil), Math.round(base + (ceil - base) * k));
}
function aiShowMetrics(){               /* 四颗电芯关键指标表：跑到第 2 个模块才长出来。
   ★ 数字是服务端（console.resolve_soh 现算）算好的真值，这里一个字都不许动 ——
     只负责"把藏着的表显示出来"，并给每格一个轻微错开的出现效果。 */
  var box = document.getElementById('aimet');
  if (!box || box.getAttribute('hidden') === null) return;   /* 没表 / 已显示过 → 不打扰 */
  box.removeAttribute('hidden');
  /* 逐格出现的开关交给 CSS（nth-child 决定每列错开量）。reduced-motion 时不加开关，
     直接静态显示 —— 尊重用户的"减少动效"设置。 */
  if (!AIRUN_REDUCED && box.classList) box.classList.add('on');
}
var AIRUN_FIGS = {};                     /* 已经画出来的图名（去重必须**按名字**，不是按下标） */
var AIRUN_FIGQ = [], AIRUN_FIGT = null;  /* 待放的图队列 + 放图的定时器（一张一张出来的节拍） */
function aiFigs(){        /* 拉一次图列表：新的图进**队列**，由定时器一张一张放出来 */
  fetch('/ai/figs').then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){
      var arr = (d && d.figs) || [];
      for (var i = 0; i < arr.length; i++){
        var n = arr[i] && arr[i].name;
        if (!n || AIRUN_FIGS[n]) continue;        /* 已在 → 跳过（按**名字**去重，不按下标） */
        AIRUN_FIGS[n] = true;
        AIRUN_FIGQ.push({ name: n, title: (arr[i] && arr[i].title) || n });
      }
      aiFigTick();
    }).catch(function(){});
}
/* ★ 一张一张出来（节奏）：内容其实早就在服务器上了，这里只是**按节拍放** ——
   跟 PPT 动画一个性质，不声称"某张正在生成"。点一下图区可立刻铺完（和日志一样的做法）。 */
function aiFigAdd(item){
  var box = document.getElementById('aifigs'); if (!box) return;
  var f = document.createElement('figure');
  var im = document.createElement('img');
  im.src = '/ai/fig?name=' + encodeURIComponent(item.name);
  im.alt = item.title;
  /* ★ 加载失败允许下次再试：图可能只是还没写完；失败时从"已画"里删掉，下轮轮询再补。 */
  im.onerror = (function(nm, node){ return function(){
    delete AIRUN_FIGS[nm];
    if (node.parentNode) node.parentNode.removeChild(node);
  }; })(item.name, f);
  var cap = document.createElement('figcaption');
  cap.textContent = item.title;                  /* ★ 用**中文图题**（不是文件名） */
  f.appendChild(im); f.appendChild(cap);
  box.appendChild(f);
}
function aiFigTick(){
  var hint = document.getElementById('aifighint');
  if (AIRUN_REDUCED){                            /* 尊重"减少动态效果"：一次铺完 */
    while (AIRUN_FIGQ.length) aiFigAdd(AIRUN_FIGQ.shift());
  } else if (!AIRUN_FIGT && AIRUN_FIGQ.length){
    aiFigAdd(AIRUN_FIGQ.shift());                /* 第一张**立刻**出来（不让人干等） */
    if (AIRUN_FIGQ.length){
      AIRUN_FIGT = setInterval(function(){
        if (!AIRUN_FIGQ.length){ clearInterval(AIRUN_FIGT); AIRUN_FIGT = null;
          if (hint) hint.hidden = true; return; }
        aiFigAdd(AIRUN_FIGQ.shift());
        if (hint) hint.hidden = !AIRUN_FIGQ.length;
      }, 520);
    }
  }
  if (hint) hint.hidden = !AIRUN_FIGQ.length;
}
function aiFigFlush(){                           /* 点一下图区：不等节拍，立刻铺完 */
  while (AIRUN_FIGQ.length) aiFigAdd(AIRUN_FIGQ.shift());
  aiFigTick();
}
function aiLinks(st){                  /* 复用既有的 /report/file?a=&b=&c=&d=（下载加 dl=1） */
  var q = new URLSearchParams(location.search);
  var u = '/report/file?a=' + encodeURIComponent(q.get('a') || '')
        + '&b=' + encodeURIComponent(q.get('b') || '')
        + '&c=' + encodeURIComponent(q.get('c') || '')
        + '&d=' + encodeURIComponent(q.get('d') || '');
  var el = document.getElementById('ailink');
  if (el) el.innerHTML = "<a class='btn' href='" + u + "' target='_blank'>▶ 打开报告</a>"
                       + "<a class='btn ghost' href='" + u + "&amp;dl=1'>⬇ 下载报告</a>";
}
function aiCancel(){
  /* 取消正在跑的任务：服务端**核对过才杀**（这里只发请求，不做任何进程判断）。 */
  if (!window.confirm('确定取消这次分析吗？报告不会生成。')) return;
  var b = document.getElementById('aicancel');
  if (b) b.disabled = true;                    /* 防连点；没取消成就再放开 */
  fetch('/ai/cancel', {method:'POST'})
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){
      var n = document.getElementById('ainow');
      if (n) n.textContent = d.msg;
      if (!d.ok && b) b.disabled = false;        /* 没取消成 → 还能再试 */
    })
    .catch(function(e){
      var n = document.getElementById('ainow'); if (n) n.textContent = '取消失败：' + e;
      if (b) b.disabled = false;
    });
}
function aiPaint(st){
  var cur = st.stage, allDone = (st.state === 'done');
  /* ★ 每一步的真实耗时：换步/收尾时把上一步的用时记下来（时间只从 aiNow() 走）。
     显示它是因为"它有多快"本身就是这轮的卖点（读取数据那步实测 1~2 秒）。 */
  if (st.state === 'running'){
    if (cur !== AIRUN_LASTSTAGE){
      if (AIRUN_LASTSTAGE >= 0 && AIRUN_SECS[AIRUN_LASTSTAGE] === undefined){
        AIRUN_SECS[AIRUN_LASTSTAGE] = (aiNow() - AIRUN_STAGE0) / 1000;
      }
      AIRUN_LASTSTAGE = cur; AIRUN_STAGE0 = aiNow();
    }
  } else if (st.state !== 'idle' && AIRUN_LASTSTAGE >= 0
             && AIRUN_SECS[AIRUN_LASTSTAGE] === undefined){
    AIRUN_SECS[AIRUN_LASTSTAGE] = (aiNow() - AIRUN_STAGE0) / 1000;
  }
  for (var i = 0; i < AIMODS.length; i++){
    var el = document.getElementById('aimod' + (i + 1));
    if (!el) continue;
    /* ★ done 时七个点全部置绿：report_status 的 stage 会停在最后一格，
       不特判的话尾巴那个点永远是蓝的（"跑完了还留着一个在转"）。 */
    el.className = 'aimod' + ((allDone || i < cur) ? ' done' : (i === cur ? ' on' : ''));
    aiStepSecs(el, st, i, cur, allDone);
  }
  var el2 = document.getElementById('airunspent');
  if (el2){
    /* 总用时**由服务端算**（started_at → 跑着就"到现在"、结束就用日志最后一次写入的时刻）——
       页面自己计时的话，刷新一次就从头算、还受两边时钟差影响。 */
    var es = (typeof st.elapsed_s === 'number') ? st.elapsed_s : null;
    el2.textContent = (es === null) ? '' : ('总用时 ' + es.toFixed(1) + ' 秒');
  }
  var now = document.getElementById('ainow'), bad = false;
  if (now){
    if (st.state === 'running'){
      /* ★ 名字必须与模块条**同一份**（AIMODS 就是 modules() 的忠实映射）。
         用 st.stages[cur]（console.REPORT_STAGES 的标签）会出现同一屏两套名字 ——
         实测七个里六个不一样，观众会以为说的是两件事。 */
      now.textContent = (cur >= 0 && AIMODS[cur]) ? ('正在分析：' + AIMODS[cur].name) : '准备中';
    } else if (st.state === 'done'){ now.textContent = '已完成'; }
    else if (st.state === 'cancelled'){ now.textContent = '已取消（报告没有生成）'; bad = true; }
    else if (st.state === 'failed'){ now.textContent = '出错了 —— 请看下面的日志'; bad = true; }
    else { now.textContent = '准备中'; }
    now.className = 'airunnow' + (bad ? ' bad' : '');
  }
  var err = document.getElementById('aierr');
  if (err){
    if (st.state === 'failed'){
      err.style.display = 'block';
      err.textContent = '分析失败，报告没有生成。请看下面的日志，排好问题后可以重新开始。';
    } else if (st.state === 'cancelled'){
      err.style.display = 'block';
      err.textContent = '任务已取消，报告没有生成。';
    } else { err.style.display = 'none'; }
  }
  /* ★ 换步了 → 本步的蠕动起点归零（与 aiPct 里的 AIRUN_STAGE0 配对）。 */
  if (st.stage !== AIRUN_LASTSTAGE){ AIRUN_LASTSTAGE = st.stage; AIRUN_STAGE0 = aiNow(); }
  var pct = aiPct(st);
  var f = document.getElementById('aibarfill'), t = document.getElementById('aipct'),
      bar = document.getElementById('aibar');
  if (f) f.style.width = pct + '%';
  if (t) t.textContent = pct + '%';
  if (bar) bar.setAttribute('aria-valuenow', pct);   /* 读屏软件要跟着动，不能恒为 0 */
  /* ★ 取消后把进度条染红（.pbar.cancel > i）。classList.add 幂等，不用管重复调用；
     只在 cancelled 那一态加，done/failed 各有自己的文案。 */
  if (bar && st.state === 'cancelled' && bar.className.indexOf('cancel') < 0
      && bar.classList && bar.classList.add){ bar.classList.add('cancel'); }
  /* ★ 取消按钮**按状态开关**：只有 running 才可点（跑完/取消/出错都不该再能按）。 */
  var cb = document.getElementById('aicancel');
  if (cb) cb.disabled = (st.state !== 'running');
  /* 指标表跑到第 2 个模块（stage>=1）才长出来。 */
  if (st.stage >= 1) aiShowMetrics();
  /* ★ 报告图也跑到这一步才拉，而且**每次轮询都拉一次**；AIRUN_FIGS 保证已画的不重复加，
     失败的下轮还能再试（明细见 aiFigs）。实际 report_build 通常一次就写齐 6 张。 */
  if (st.stage >= 1) aiFigs();
  /* ★ 先定"收尾"，再放这一批行 —— 收尾那批直接铺满，不再逐字追。 */
  if (st.state !== 'running') AIRUN_DONE = true;
  if (st.lines && st.lines.length) aiPush(st.lines);
  aiLive(st);
  aiStall(st);
  if (AIRUN_DONE && st.report) aiLinks(st);
  if (st.state !== 'running' && st.state !== 'idle') aiStick(false);
}
/* 「已等待模型」：进程还在、日志却很久没更新 —— 多半排在别人的模型请求后面。
   ★ 单独一块，**绝不写进 #ainow**：那是"当前阶段"，两块共用一句会互相覆盖，
     用户就分不清"在写"和"在等"了。只按服务端给的 stalled/ stalled_for_s 说话。 */
function aiStall(st){
  var box = document.getElementById('aistall');
  if (!box) return;
  if (st && st.stalled){
    var secs = (typeof st.stalled_for_s === 'number') ? st.stalled_for_s : 0;
    var mins = Math.max(1, Math.round(secs / 60));      /* "等了多久"：取整到分钟就够 */
    var quiet = Math.max(1, Math.floor(secs / 60));     /* "多久没更新"：只舍不入，不夸大 */
    box.hidden = false;
    box.textContent = '已等待模型 ' + mins + ' 分钟（约 ' + quiet + ' 分钟没更新）'
                    + '——它可能排在别人的请求后面；可以再等等，或者取消后重跑。';
  } else {
    box.hidden = true;
    box.textContent = '';
  }
}
/* 「正在写」：AI 那一步的正文，边收边写进任务包里的一个小文件；这里每秒取它的尾巴。
   ★ 整块**替换**（不是追加）—— 服务端给的就是"当前这一段正文"，追加会越长越乱。
   ★ 没有正文可显示、但正卡在大模型那一步 ⇒ 给一句**真实状态**（不是假装有字）。*/
function aiLive(st){
  var box = document.getElementById('ailive');
  if (!box) return;
  var running = !!(st && st.state === 'running');
  var txt = (st && st.live) || '';
  if (running && txt){ box.hidden = false; box.textContent = '正在写：' + txt; return; }
  var atAI = (running && st.stage === AIMODEL_IX);
  if (atAI){ box.hidden = false; box.textContent = '大模型正在撰写…'; return; }
  box.hidden = true; box.textContent = '';
}
function aiPoll(since){
  fetch('/report/status?since=' + since)
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(st){
      AIRUN_SINCE = st.n || since;
      aiPaint(st);
      if (st.state === 'running'){
        AIRUN_IDLE = 0;
        setTimeout(function(){ aiPoll(AIRUN_SINCE); }, 1000);
      } else if (st.state === 'idle'){
        /* idle 也一并盯着：允许"先把进度页开着、再在别处点开始分析"。
           但一直没人来就别空转 —— 连续 20 次（约 20 秒）后退到 3 秒一次。 */
        AIRUN_IDLE++;
        setTimeout(function(){ aiPoll(AIRUN_SINCE); }, AIRUN_IDLE > 20 ? 3000 : 1000);
      }
    })
    .catch(function(){ setTimeout(function(){ aiPoll(AIRUN_SINCE); }, 3000); });
}
/* 点一下图区：不等节拍，立刻把待放的图铺完（和日志那个"点一下铺完"一致） */
(function(){ var el = document.getElementById('aifigs'); if (el) el.onclick = aiFigFlush; })();
aiPoll(0);
"""


# ---------------------------------------------------------------------------
# 四颗电芯关键指标表（进度页「数据解析 · 计算指标」那一段的产出）
#   ★ 诚实红线：**只放不需要「活性物质质量」的量**。比容量（mAh·g⁻¹）要质量，
#     而质量在本项目是"人给的 / 报告里暂定 2 mg" —— 页面**不擅自折算**。
# ---------------------------------------------------------------------------
# (行名, resolve_soh 的键, 小数位)；小数位 0 = 取整。
_METRIC_ROWS = (("循环数", "cycle_count", 0),
                ("首圈放电容量 / mAh", "first_discharge_cap_mah", 1),
                ("末圈放电容量 / mAh", "last_discharge_cap_mah", 1),
                ("容量保持率（基线第 4 圈）/ %", "capacity_retention_pct", 2),
                ("首次库伦效率 / %", "coulomb_efficiency_first_pct", 2))


def _soh_by_channel(root: Path, chs: list[str]) -> dict:
    """{短通道名: console.channel_soh(...)}。

    ★ 走 channel_soh（该通道**当前**那份数据集、现算），不是"manifest 第一条匹配的" ——
      一个通道历史上有很多次测试，第一条是最老那份（见 metrics_rows 的注释）。
    """
    c = _c()
    return {short: c.channel_soh(root, short) for short in chs}


def metrics_rows(root: Path, chs: list[str]) -> list[list[str]]:
    """四颗电芯的关键指标 —— **只用不需要「活性物质质量」的量**。

    ★ 比容量（mAh·g⁻¹）要质量，而质量在本项目是"人给的 / 报告里暂定 2 mg"，
      页面**不擅自折算**（AGENTS.md 五、数据口径）。
    ★ 数据来源 = console.channel_soh()：它取该通道**当前**那个数据集（live 优先、同目录取最大
      testid —— 取**哪一份**与 report_pack.load_cell 一致）、并用 steps.csv **现算**
      （probe.soh_preview）。★ 2026-10-16 起**计算口径也一致了**：容量保持率的基准圈统一为
      **第 4 圈**（`probe.RETENTION_BASELINE_CYCLE` == `report_pack.BASELINE_CYCLE`，用户拍板），
      所以本表与报告里的同一个指标可以直接对照；还没跑到第 4 圈的显示「—」。
      ⚠ 2026-10-15 真机踩到：原来取的是"manifest 里第一条匹配该通道的"记录，而一个通道
        历史上有很多次测试（10-1 有 247/263/282 三个）⇒ 页面显示的是**最老**那份的数字，
        与报告对不上（10-1 显示 1 圈 / 0.0009 mAh，实际 92 圈 / 0.5977 mAh）。
    ★ 缺值一律 "—"（不许拿默认值凑、不许显示 None）。
    """
    soh = _soh_by_channel(root, chs)

    def num(short: str, key: str, nd: int) -> str:
        v = soh[short].get(key)
        if v is None:
            return "—"
        return f"{float(v):.0f}" if nd == 0 else f"{float(v):.{nd}f}"

    def big(v) -> str:
        """内阻这类量可能是 1e5~1e6 —— 用千分位，别掉进科学计数法（2.40028e+06 没人看得懂）。"""
        return "—" if v is None else f"{float(v):,.0f}"

    out = [[name, *[num(s, key, nd) for s in chs]] for name, key, nd in _METRIC_ROWS]
    out.append(["内阻 DCIR 首→末 / mΩ",
                *[f"{big(soh[s].get('dcir_first_mohm'))} → {big(soh[s].get('dcir_last_mohm'))}"
                  for s in chs]])
    return out


def dataset_labels(root: Path, chs: list[str]) -> str:
    """表头那句"数据取自哪一份" —— 一个通道有好几个数据集，必须说清用的是哪一个。"""
    c = _c()
    parts = []
    for s in chs:
        d = c.latest_dataset(root, s)
        parts.append(f"{s}/{d.name.split('=')[-1]}" if d else f"{s}/—")
    return "、".join(parts)


def metrics_html(root: Path, chs: list[str]) -> str:
    """指标表 HTML。★ 每个单元格带 data-cell='<行名>|<短通道名>'，供"逐格填"定位。

    ★ 表题按**真实列数**写（"N 颗电芯关键指标"），列只取**非空**通道 —— 否则两通道调用会
      显示 2 个真列 + 2 个空列、表题却写死"四颗"。一个通道都没有时**整表不渲染**（返回 ""）。
    """
    cols = [x for x in chs if x]
    if not cols:
        return ""
    rows = metrics_rows(root, cols)
    head = "".join(f"<th>{_esc(s)}</th>" for s in cols)
    body = "".join(
        "<tr><th>" + _esc(r[0]) + "</th>"
        + "".join(f"<td data-cell='{_esc(r[0])}|{_esc(cols[i])}'>{_esc(v)}</td>"
                  for i, v in enumerate(r[1:])) + "</tr>"
        for r in rows)
    return (f"<div class='aimet' id='aimet' hidden><h5>{len(cols)} 颗电芯关键指标</h5>"
            f"<table class='aimett'><tr><th>指标</th>{head}</tr>{body}</table>"
            f"<div class='aimetnote'>数据取自各通道最新一次测试："
            f"{_esc(dataset_labels(root, cols))}。"
            f"容量保持率以<b>第 4 圈</b>为基准（化成后首个 1C 循环）—— 与报告同一口径；"
            f"还没跑到第 4 圈的显示「—」。比容量（mAh·g⁻¹）需要活性物质质量，本页不折算。</div></div>")


# ---------------------------------------------------------------------------
# 报告图（出报告那一步的真产物）
#   真产物位置：<共享目录>/报告任务/图/*.svg —— 与 report_build.py 出图的位置一致。
#   ★ 真实文件名（stem）**带对次/样品后缀**，不是裸的"对比_长循环"：
#       对比_长循环_<A>_vs_<B>　对比_倍率_<A>_vs_<B>　对比_首效VQ_<A>_vs_<B>
#       对比_平均电压_<A>_vs_<B>　　dQdV_<样品名>（每样品一张）
#   ★ 页面**不生成图**，只把已经写出来的图转发给浏览器（/ai/fig）。
#   ★ 为什么是"运行时去问"而不是"加载时嵌死列表"：任务第一步就会重建任务包、
#     清空再重建 图/ 目录 —— 页面加载那一刻目录是**空的**，嵌死的列表永远是空的。
#   ⚠ 别吹"逐个出现"：report_build 是在**一个循环里一次写完**这几张图的，
#     所以 /ai/figs 通常一次就从 0 跳到 N；增量那条路径主要被测试桩走到，
#     真实情况下"落到该步时一次出齐"。前端照拉不误（不重复加、失败可重试）。
# ---------------------------------------------------------------------------
FIG_SUBDIR = ("报告任务", "图")        # 图只可能在这儿（与 report_build 的产物位置一致）

# 报告的**图题与图序** —— 必须与 `report_build.py` 的 `_FIG_ZH`（以及它出图的插入顺序）一致。
# ★ 这是第二处写法（页面要用中文图题、还要按报告里的"图 1~6"排）；两边一致由
#   selftest_ui_ai 的一条断言钉住（它直接读 report_build.py 里那张表来比）。
# ★ 为什么非得排：原来页面用 sorted(文件名)，于是 dQdV 那两张排到最前、对比图排到后面，
#   跟报告里的"图 1~6"完全对不上（用户 2026-10-15 看出六张挤在一起、顺序也是乱的）。
FIG_TITLES = (("对比_长循环", "长循环性能对比"),
              ("对比_倍率", "倍率性能对比"),
              ("对比_首效VQ", "首圈效率与比容量曲线"),
              ("对比_平均电压", "平均电压与电压滞后"))
DQDV_PREFIX = "dQdV_"


def fig_ordered(share_dir) -> list[dict]:
    """[{name, title}]：按**报告里的图序**排好，图题用中文（不是文件名）。"""
    names = figure_names(share_dir)          # 仍按文件名排序（稳定），再由下面重排
    out = [{"name": n, "title": title}
           for pre, title in FIG_TITLES for n in names if n.startswith(pre)]
    out += [{"name": n, "title": f"dQ/dV 逐圈图谱 · {n[len(DQDV_PREFIX):]}"}
            for n in names if n.startswith(DQDV_PREFIX)]
    return out


def _fig_dir(share_dir):
    """图目录（不存在 / 没共享目录 → None）。"""
    if not share_dir:
        return None
    d = Path(share_dir).joinpath(*FIG_SUBDIR)
    return d if d.is_dir() else None


def _fig_name_ok(name: str) -> bool:
    """名字本身是否合法 —— ★ figure_names() 与 figure_rel() **共用同一把尺**。

    两处若各写一套，就会出现"列表里有、点进去 404"（例如样品名里带 `A..B`、或超长名）。
    """
    return bool(name) and len(name) <= 200 and not any(
        ch in name for ch in ("/", "\\", "..", "\x00"))


def figure_names(share_dir) -> list[str]:
    """当前有哪些图（按名字排序，顺序稳定）。没有共享目录 / 没有图目录 → 空列表。

    ★ 只列**真正取得出来**的名字（同一把尺 + figure_rel 实解析）：
      · 过滤掉 `*.svg` 的**目录**（glob 会连目录一起匹配）；
      · 过滤掉指向图目录之外的符号链接（否则列表里有、点开却 404）。
    """
    d = _fig_dir(share_dir)
    if not d:
        return []
    return sorted(p.stem for p in d.glob("*.svg")
                  if _fig_name_ok(p.stem) and figure_rel(share_dir, p.stem) is not None)


def figure_rel(share_dir, name: str):
    """把 URL 里的名字解析成**图目录底下的真实 .svg 文件**；不是就返回 None。

    ★ 这是防目录穿越的唯一防线，逐条都必要：
      · 名字里不许有路径分隔符或 ..（最直接的一刀）；
      · 解析后必须**恰好落在图目录里**（parent 相等，挡住软链与 ../ —— 这是唯一
        能拦住"图目录里一个指向目录外的符号链接"的那条，别的检查都拦不住它）；
      · 必须是普通文件、后缀必须是 .svg。
    ★ 失败一律 None（路由据此回 404），**绝不**把目录之外的东西读出来。
    """
    d = _fig_dir(share_dir)
    if not d or not _fig_name_ok(name):
        return None
    try:
        base = d.resolve()
        p = (d / f"{name}.svg").resolve()
    except OSError:
        return None
    if p.parent != base or p.suffix.lower() != ".svg" or not p.is_file():
        return None
    return p


def render_ai_run(root: Path, share_dir, query: dict) -> bytes:
    """分析进度页：上边进度条真跑，下边按模块分段往外长。

    ★ 七个模块的名字/标记来自 modules()（唯一出处），前端按同一份表把每行日志归段。
    ★ 取消按钮**按状态开关**：只有 running 时可点（POST /ai/cancel）—— 不渲染"暂停/继续"
      （用户拍板只留取消）。
    ★ 第 2 段（「数据解析 · 计算指标」）里放**四颗电芯关键指标表**，跑到那一步才显示。
    """
    chs = [query.get(k, "") for k in ("a", "b", "c", "d")]
    shown = " vs ".join(_esc(x) for x in chs if x)

    def _out(i: int) -> str:
        """第 i 个模块的**产出区**（1-based）。别的模块暂时没有静态产出。"""
        if i == 2:      # 「读取数据 · 计算指标」：指标表 + 报告图区（跑到那步才长出来）
            hint = "<div class='aifighint' id='aifighint' hidden>图会一张一张出来（点一下可立刻铺完）</div>"
            return metrics_html(root, chs) + "<div class='aifigs' id='aifigs'></div>" + hint
        if i == AI_MODULE_NO:   # 「大模型撰写分析结论」：一块"正在写"（由 JS 填）
            return "<div class='ailive' id='ailive' hidden></div>"
        return ""

    secs = "".join(
        f"<section class='aisec' id='sec{i}'><h4>{_esc(name)}</h4>"
        f"<div class='aitl' id='tl{i}'></div>"
        f"<div class='aiout' id='out{i}'>{_out(i)}</div>"
        f"</section>"
        for i, (_mk, name) in enumerate(modules(), 1))
    body = (
        f"<div class='airunh'><h1>电芯 SOH 分析进度</h1>"
        f"<span class='airunnow' id='ainow'>准备中</span>"
        f"<span class='airunspent' id='airunspent'></span></div>"
        f"<div class='airunsum'>本次对比：{shown}</div>"
        f"<div class='pwrap'>"
        f"<div class='pbar' id='aibar' role='progressbar' aria-valuemin='0' "
        f"aria-valuemax='100' aria-valuenow='0' aria-label='分析进度'>"
        f"<i id='aibarfill'></i></div>"
        f"<span class='ppct' id='aipct'>0%</span>"
        f"<button type='button' class='aicancel' id='aicancel' onclick='aiCancel()'>取消任务</button></div>"
        f"{module_bar()}{secs}"
        f"<div id='aierr' class='aierr' style='display:none'></div>"
        f"<div class='aistall' id='aistall' hidden></div>"
        f"<div id='ailink' class='ailink'></div>"
        f"<button type='button' class='aijump' id='aijump' onclick='aiJump()'>↓ 回到最新</button>"
        f"<script>var AIMODS = {_aimods_json()};{run_js()}</script>")
    from ui import layout as ui_layout
    return ui_layout.page(root, "电芯 SOH 分析进度", body, "/neware",
                          extra_css=RUN_CSS)


# ---------------------------------------------------------------------------
# 报告页 /reports：列出共享目录里已有的产物，给「打开 / 下载」。
#   ★ 只读：把共享目录里**已有**的报告列出来 + 给链接，不生成任何东西。
#   ★ 两个产物目录（REPORT_DIRS）**合起来按 mtime 全局排序** —— 别按目录各排各的，
#     否则"最近的排在前面"就不是事实（两目录之间会乱序）。
#   ★ 列文件名/时间/链接的小件（_report_link / _mtime）在 ⑤。
# ---------------------------------------------------------------------------
def render_reports(root: Path, share_dir) -> bytes:
    """报告页：列出共享目录里最近的产物，给「打开 / 下载」。

    ★ "共 N 份"的 N 是**总数**，列表最多只显示 10 条 —— 否则 12 份会被写成"共 10 份"
      （先切片再计数就是把总数说成了显示条数）。
    """
    items = []
    if share_dir:
        for d in REPORT_DIRS:
            items.extend((Path(share_dir) / d).glob("SOH分析报告*.html"))
        items.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    total = len(items)
    items = items[:10]
    if not items:
        body = ("<h1>历史报告</h1>"
                "<p class='muted'>还没有生成过报告 —— 回首页点「生成 SOH 分析报告」跑一次。</p>")
    else:
        rows = "".join(
            f"<tr><td>{_esc(p.name)}</td><td>{_esc(_mtime(p))}</td>"
            f"<td><a href='{_report_link(p.name)}' target='_blank'>▶ 打开</a>　"
            f"<a href='{_report_link(p.name)}&amp;dl=1'>⬇ 下载</a></td></tr>"
            for p in items)
        if total > 10:
            _cnt = f"共 {total} 份（只列出最近 10 份；最近的排在前面）"
        else:
            _cnt = f"共 {total} 份（最近的排在前面）"
        body = (f"<h1>历史报告</h1><div class='airunsum'>{_cnt}</div>"
                "<table><tr><th>文件</th><th>生成时间</th><th></th></tr>"
                + rows + "</table>")
    return shell(root, "历史报告", "/neware/reports", body, extra_css=REPORTS_CSS)


GRID_EMBED_CSS = """
/* 看板放进平台外壳后：去掉它自己的 max-width/padding，宽度由 .fammain 决定 */
.gridpage .shell{max-width:none;margin:0;padding:0 0 8px}
.gridpage header{padding-bottom:18px}
.gridpage h1{font-size:26px}
/* 与 mock-02 的 appbody 同宽（1200）：平台默认外层 .ail 1080 → 内容 1032，
   4 列只剩 177px，「容量保持率」会被挤成两行。8 卡列数仍交给页面自己的断点。 */
.ail{max-width:1248px}
.famwrap{max-width:1200px}
"""


def render_grid(root: Path) -> bytes:
    """八通道看板：复用 `battery_grid_web.html` 的同一份内容，套平台外壳（保留侧栏）。

    ★ **不复制页面代码**：从 HTML 里取 `<style>` 与 `<body>`；否则平台页和独立页
      会各长各的，改一处忘一处（本项目的经典事故）。
    ★ 只取片段：`<html>/<title>` 由 `shell()` 统一生成，避免一个页面里两套文档结构。
    ★ `active="/neware/grid"`：侧栏高亮「进行中的测试」，与数据集/报告库同一外壳。
    """
    path = paths.ASSETS_DIR / "battery_grid_web.html"
    source = path.read_text(encoding="utf-8")
    style = re.search(r"<style>(.*?)</style>", source, re.S)
    body = re.search(r"<body[^>]*>(.*?)</body>", source, re.S)
    if style is None or body is None:
        raise ValueError("battery_grid_web.html 缺少 <style> 或 <body>")
    return shell(root, "八通道实时看板", "/neware/grid",
                 f"<div class='gridpage'>{body.group(1)}</div>",
                 extra_css=style.group(1) + GRID_EMBED_CSS)

# ============================================================================
# ⑨ 平台门户 / 家族外壳 / 东华数据集页（2026-10-22 并入）
# ============================================================================
DONGHUA_URL = "http://10.201.9.180:8095"
"""东华工作台原 SPA（内部 API/报告文件）。端口由 dh_service.sh 管。

★ 界面入口不要再直接跳这个地址：平台用 /donghua/workbench 的统一外壳，
   由 console 同源代理 SPA（避免 HTTPS 页面嵌入 HTTP 的混合内容）。
"""


def _dh_ui_name(value) -> str:
    """东华数据集在界面上的显示名。

    旧数据集档案仍叫 `PBSF 对比报告`；界面层统一收敛成中性名称，
    不改数据文件、不改报告引擎（用户 2026-10-23 要求只删界面文案）。
    """
    name = str(value or "").strip()
    if "PBSF" in name and "对比" in name:
        return "电化学表征数据集"
    return name or "—"

FAMILY_CSS = """
/* ---- 家族外壳：顶部切换 + 左侧栏 ---- */
.famtabs{display:inline-flex;gap:4px;background:#edf5fb;border:1px solid var(--line);
         border-radius:999px;padding:3px;margin-left:8px;vertical-align:middle}
.famtab{display:inline-block;padding:5px 16px;border-radius:999px;font-size:12.5px;
        color:var(--mut);text-decoration:none;border:1px solid transparent;line-height:1.6}
.famtab:hover{color:var(--accent);background:var(--tint)}
.famtab.on{background:var(--accent);color:#fff;border-color:var(--accent);font-weight:600}
@media (prefers-color-scheme:dark){.famtab.on{color:#0b1a24}}
.famwrap{display:grid;grid-template-columns:208px minmax(0,1fr);gap:20px;
         max-width:1100px;margin:10px auto 0;padding:0 24px 40px}
.famside{position:sticky;top:78px;align-self:start;background:var(--panel);
         border:1px solid var(--line);border-radius:14px;padding:14px}
.famname{font-size:13px;font-weight:700;color:var(--ink);letter-spacing:.06em;
         padding:2px 8px 10px;border-bottom:1px solid var(--line);margin-bottom:8px}
.famlink{display:block;padding:9px 10px;border-radius:9px;color:var(--fg);
         text-decoration:none;font-size:14px;margin-top:2px}
.famlink:hover{background:var(--tint);color:var(--accent)}
.famlink.on{background:var(--tint);color:var(--accent);font-weight:600}
.fammain{min-width:0}
@media(max-width:720px){
  .famwrap{grid-template-columns:1fr;gap:10px;padding:0 12px 30px}
  .famside{position:static;display:flex;flex-wrap:wrap;gap:6px;padding:8px}
  .famname{display:none}
  .famlink{padding:7px 11px;margin:0}
  .famtabs{margin-left:2px} .famtab{padding:4px 10px}
}
"""

PORTAL_CSS = """
/* ---- 平台门户 / ---- */
.porthd{text-align:center;padding:32px 0 4px}
.porthd h1{font-size:30px;margin:0 0 8px;color:var(--ink)}
.porthd .sub{color:var(--mut);margin:0}
.portcards{display:grid;grid-template-columns:1fr 1fr;gap:16px;max-width:920px;margin:28px auto 0}
.portcard{display:block;background:var(--panel);border:1px solid var(--line);border-radius:16px;
          padding:26px 26px 22px;text-decoration:none;color:inherit;min-height:172px;
          transition:border-color .15s ease, transform .15s ease}
.portcard:hover{border-color:var(--accent);transform:translateY(-2px)}
.portcard b{display:block;font-size:20px;color:var(--ink)}
.portcard span{display:block;color:var(--mut);margin:10px 0 20px;line-height:1.8;font-size:13.5px}
.portcard em{font-style:normal;color:var(--accent);font-size:13px}
.portact{margin:26px 0 0;text-align:center}
@media(max-width:720px){.portcards{grid-template-columns:1fr;margin-top:18px}}
"""


def _family_links(fam: str, active: str) -> str:
    # ★ 两个家族的侧栏顺序保持一致：智能问答 → 运行台 → 数据集 → 报告库。
    if fam == "neware":
        items = [("智能问答", "/neware"), ("运行台", "/neware/grid"),
                 ("数据集", "/neware/data"), ("报告库", "/neware/reports")]
    else:
        items = [("智能问答", "/donghua/chat"), ("运行台", "/donghua/workbench"),
                 ("数据集", "/donghua"), ("报告库", "/donghua/reports")]
    return "".join(
        f"<a class='famlink{' on' if active == href else ''}' href='{href}'>{label}</a>"
        for label, href in items)


def _dh_size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return "—"


def render_portal(root: Path, share, donghua=None) -> bytes:
    """平台门户：新威 / 东华两张等权卡。donghua={"online":bool,"roots":int,"scanned_at":str}。"""
    c = _c()
    try:
        n_ds = len(c.load_manifest(root))
    except Exception:
        n_ds = 0
    d = donghua or {}
    online = bool(d.get("online"))
    dh_line = (f"服务在线 · {int(d.get('roots') or 0)} 个实验目录"
               if online else "表征服务未启动")
    body = f"""
<div class='porthd'><h1>{_esc(BRAND)}</h1></div>
<div class='portcards'>
 <a class='portcard' href='/neware'><b>新威 · 循环与 SOH</b>
  <span>通道循环数据、容量保持率、倍率与 DCIR；单颗电芯详情、SOH 报告、智能问答。</span>
  <em>{n_ds} 个数据集</em></a>
 <a class='portcard' href='/donghua'><b>东华 · 电化学表征</b>
  <span>DH7006B 的 CV / EIS / LSV 表征；30 个角色、37 块报告。</span>
  <em>{_esc(dh_line)}</em></a>
</div>
"""
    return shell(root, "平台首页 · " + BRAND, "/portal", body, extra_css=PORTAL_CSS)


DH_CSS = """
/* ---- 东华数据集页表单/预检 ---- */
.dhform{display:grid;grid-template-columns:1fr 1fr;gap:10px 16px;max-width:860px;margin:8px 0 18px}
.dhform label{display:flex;flex-direction:column;gap:4px;font-size:12.5px;color:var(--mut)}
.dhform input,.dhform select{padding:8px 10px;border:1px solid var(--line);border-radius:8px;
                             background:var(--panel);color:var(--fg);font:inherit;font-size:13px}
.dhform .wide{grid-column:1 / -1}
@media(max-width:720px){.dhform{grid-template-columns:1fr}}
"""


def render_donghua(root: Path, share, catalog=None, datasets=None,
                   form=None, preview=None, error="") -> bytes:
    """东华数据集页：实验目录 + 新建（预检 30 角色 + 45 秒门）+ 已有数据集。"""
    form = form or {}
    head = ("<div class='aihero'><h1>东华 · 数据集</h1>"
            "<p class='sub'>CV / EIS / LSV 表征 · 30 个角色</p></div>")
    act = ("<p class='portact'><a class='btn' href='/donghua/workbench'>"
           "打开工作台（运行台）</a></p>")
    err = (f"<div class='banner warn'><b>{_esc(error)}</b></div>" if error else "")
    if catalog is None:
        body = head + err + ("<div class='banner warn'><b>东华表征服务未启动（8095）。</b>"
                             "在盒子上运行 <code>bash dh_service.sh start</code> 后刷新本页。</div>")
        return shell(root, "东华 · 数据集 · " + BRAND, "/donghua", body + act,
                     extra_css=HOME_CSS + DH_CSS)

    s = catalog.get("summary") or {}
    roots = catalog.get("roots") or []

    def opts(kind, name):
        cur = str(form.get(name) or "")
        rows = [r for r in roots if r.get("type") == kind]
        body = "".join(
            f"<option value='{_esc(r.get('root'))}'"
            f"{' selected' if r.get('root') == cur else ''}>{_esc(r.get('root'))}</option>"
            for r in rows)
        return "<option value=''>— 请选择 —</option>" + body

    form_html = f"""
<h2>新建数据集</h2>
<form method='post' action='/donghua/preview' class='dhform'>
 <label>名称（可空）<input name='name' value='{_esc(form.get('name') or '')}' placeholder='电化学表征报告'></label>
 <label>活性物质质量 mg（可空）<input name='hc_mg' value='{_esc(form.get('hc_mg') or '')}' inputmode='decimal'></label>
 <label>CV 目录<select name='cv'>{opts('CV', 'cv')}</select></label>
 <label>EIS 目录<select name='eis'>{opts('EIS', 'eis')}</select></label>
 <label>LSV 目录<select name='lsv'>{opts('LSV', 'lsv')}</select></label>
 <label>面积 cm²（默认 1.0）<input name='area_cm2' value='{_esc(form.get('area_cm2') or '')}' inputmode='decimal'></label>
 <div class='wide'><button class='btn' type='submit'>预检 30 个角色</button></div>
</form>
"""

    pv = ""
    if preview:
        roles = preview.get("roles") or []
        missing = preview.get("missing") or []
        rd = preview.get("readiness") or {}
        ready = bool(rd.get("ready")) and not missing
        if missing:
            note = "缺 " + str(len(missing)) + " 个角色：" + "、".join(
                str(m.get("label")) for m in missing[:6]) + ("…" if len(missing) > 6 else "")
            cls = "warn"
        elif ready:
            note = "30/30 已匹配，文件已稳定，可保存数据集。"
            cls = ""
        else:
            note = f"30/30 已匹配；实验还在稳定期，约 {int(rd.get('remaining_s') or 0)} 秒后再预检一次。"
            cls = ""
        rows = "".join(
            f"<tr><td><code>{_esc(r.get('key'))}</code></td><td>{_esc(r.get('label'))}</td>"
            f"<td>{'✓' if r.get('rel') else '✗'}</td>"
            f"<td class='muted'>{_esc(r.get('rel') or '')}</td></tr>" for r in roles)
        hidden = "".join(
            f"<input type='hidden' name='{k}' value='{_esc(form.get(k) or '')}'>"
            for k in ("name", "hc_mg", "cv", "eis", "lsv", "area_cm2"))
        btn = (f"<form method='post' action='/donghua/build'>{hidden}"
               f"<button class='btn' type='submit'{'' if ready else ' disabled'}>保存数据集</button></form>")
        pv = f"""
<div class='banner {cls}'><b>{_esc(note)}</b></div>
<table><tr><th>角色</th><th>说明</th><th>匹配</th><th>文件</th></tr>{rows}</table>
<p>{btn}</p>
"""

    ds_rows = "".join(
        f"<tr><td><b>{_esc(_dh_ui_name(x.get('name')))}</b>"
        f"<br><span class='muted'>{_esc(x.get('id'))}</span></td>"
        f"<td>{int(x.get('files') or 0)}</td><td>{_dh_size(x.get('bytes'))}</td>"
        f"<td>{'已缓存' if x.get('raw_cached') else '未缓存'}</td></tr>"
        for x in (datasets or []))
    body = head + act + err + form_html + pv + f"""
<p class='muted'>目录扫描于 {_esc(s.get('scanned_at') or '—')} · {int(s.get('files') or 0)} 个文件
 / {int(s.get('roots') or 0)} 个实验目录</p>
<h2>实验目录</h2>
<table><tr><th>类型</th><th>目录</th><th>文件</th><th>大小</th></tr>
{''.join(f"<tr><td>{_esc(r.get('type'))}</td><td><code>{_esc(r.get('root'))}</code></td>"
         f"<td>{int(r.get('files') or 0)}</td><td>{_dh_size(r.get('bytes'))}</td></tr>" for r in roots)}</table>
<h2>已有数据集</h2>
<table><tr><th>数据集</th><th>文件</th><th>大小</th><th>原始缓存</th></tr>
{ds_rows or "<tr><td colspan='4' class='muted'>还没有数据集</td></tr>"}</table>
"""
    return shell(root, "东华 · 数据集 · " + BRAND, "/donghua", body,
                 extra_css=HOME_CSS + DH_CSS)

DH_RPT_CSS = """
/* ---- 东华报告库 ---- */
.dhrep .btn.sm{padding:6px 10px;font-size:12px;margin:0 6px 0 0}
.dhrep .muted{font-size:11.5px}
"""


def render_donghua_reports(root: Path, share, jobs=None) -> bytes:
    """东华报告库：列 8095 的任务；运行台/完整回放走平台内的 /donghua/workbench。"""
    head = ("<div class='aihero'><h1>报告库</h1>"
            "<p class='sub'>东华表征报告 · 运行台在平台内，报告可直接打开</p></div>")
    act = ("<p class='portact'><a class='btn' href='/donghua/workbench'>"
           "打开运行台</a></p>")
    if jobs is None:
        body = head + ("<div class='banner warn'><b>东华表征服务未启动（8095）。</b>"
                       "在盒子上运行 <code>bash dh_service.sh start</code> 后刷新本页。</div>")
        return shell(root, "报告库 · " + BRAND, "/donghua/reports", body + act,
                     extra_css=HOME_CSS)
    rows = []
    for j in jobs or []:
        jid = str(j.get("id") or "")
        done = j.get("status") == "done"
        open_btn = (f"<a class='btn ghost sm' href='/donghua/workbench/api/jobs/{_esc(jid)}/report' "
                    "target='_blank' rel='noopener'>打开报告</a>" if done else
                    "<span class='muted'>—</span>")
        rows.append(
            f"<tr><td><b>{_esc(_dh_ui_name(j.get('dataset_name') or j.get('dataset_id')))}</b>"
            f"<br><span class='muted'>{_esc(jid)}</span></td>"
            f"<td>{_esc(j.get('created') or '—')}</td>"
            f"<td>{_esc(j.get('status') or '—')}</td>"
            f"<td>{open_btn}</td></tr>")
    body = head + act + f"""
<table class='dhrep'><tr><th>报告</th><th>创建时间</th><th>状态</th><th>操作</th></tr>
{''.join(rows) or "<tr><td colspan='4' class='muted'>还没有报告。</td></tr>"}</table>
"""
    return shell(root, "报告库 · " + BRAND, "/donghua/reports", body,
                 extra_css=HOME_CSS + DH_RPT_CSS)


DH_WORK_CSS = """
/* ---- 东华运行台：嵌在平台外壳里的工作台 ---- */
.dhworkbar{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap;margin:6px 0 14px;
           padding:14px 16px;background:var(--panel);border:1px solid var(--line);
           border-radius:14px}
.dhworkbar label{display:flex;flex-direction:column;gap:5px;font-size:12.5px;color:var(--mut);
                 min-width:260px;flex:1}
.dhworkbar select{padding:9px 11px;border:1px solid var(--line);border-radius:9px;
                  background:var(--panel);color:var(--fg);font:inherit;font-size:13px}
.dhworkbar .grow{flex:1}
/* 这里是 <button>（表单提交），不是 <a>：a.btn 那套选择器套不到它，
   得单独给一份，外观与页面上其他 a.btn 一致（2026-10-26 用户要求） */
.dhworkbar .btn{margin:0;padding:9px 16px;border-radius:8px;border:1px solid var(--accent);
                background:var(--accent);color:#fff;font:inherit;font-size:14px;
                font-weight:600;cursor:pointer}
.dhworkbar .btn:hover{filter:brightness(1.08)}
@media (prefers-color-scheme:dark){.dhworkbar .btn{color:#0b1a24}}
.dhframe{display:block;width:100%;height:calc(100vh - 285px);min-height:620px;
         border:1px solid var(--line);border-radius:14px;background:#fff;
         box-shadow:0 8px 28px rgba(13,113,173,.06)}
@media(max-width:720px){.dhframe{height:74vh;min-height:520px}}
"""


def render_donghua_workbench(root: Path, datasets=None, jobs=None,
                             job_id: str = "", error: str = "") -> bytes:
    """东华运行台：平台外壳 + 同源代理的 8095 SPA（不跳黑色独立页）。

    ★ 真正的 8095 仍负责任务/SSE/图表/报告；这里只给它一个平台内的容器。
    ★ 数据集/生成按钮在平台这一层调用 8095 API；SPA 用 `?job=` 自动接管进度。
    """
    head = ("<div class='aihero'><h1>东华 · 运行台</h1>"
            "<p class='sub'>在平台外壳里运行和查看报告；不再跳转到独立的深色工作台。</p></div>")
    err = (f"<div class='banner warn'><b>{_esc(error)}</b></div>" if error else "")
    if datasets is None:
        body = head + err + ("<div class='banner warn'><b>东华表征服务未启动（8095）。</b>"
                             "在盒子上运行 <code>bash dh_service.sh start</code> 后刷新本页。</div>")
        return shell(root, "运行台 · " + BRAND, "/donghua/workbench", body,
                     extra_css=HOME_CSS + DH_WORK_CSS)

    datasets = datasets or []
    jobs = jobs or []
    current = next((j for j in jobs if str(j.get("id")) == str(job_id)), None) if job_id else None
    if current is None:
        current = next((j for j in jobs if j.get("status") in ("running", "queued")), None)
    status = str((current or {}).get("status") or "待命")
    jid = str((current or {}).get("id") or "")
    tab = "results" if status == "done" else "run"
    frame_src = "/donghua/workbench/frame" + (f"?job={_esc(jid)}&amp;tab={tab}" if jid else "")
    report = (f"<a class='btn ghost sm' href='/donghua/workbench/api/jobs/{_esc(jid)}/report' "
              "target='_blank' rel='noopener'>打开报告</a>" if status == "done" and jid else "")

    if datasets:
        opts = "".join(
            f"<option value='{_esc(d.get('id'))}'>{_esc(_dh_ui_name(d.get('name')))}"
            f"（{int(d.get('files') or 0)} 个文件）</option>" for d in datasets)
        bar = f"""
<form method='post' action='/donghua/workbench/start' class='dhworkbar'>
  <label>数据集<select name='dataset_id'>{opts}</select></label>
  <div class='grow'></div>
  <button class='btn' type='submit' name='action' value='run'>生成报告</button>
  {report}
</form>"""
    else:
        bar = ("<div class='banner info'>还没有可用数据集。"
               "<a href='/donghua'>先去东华数据集页新建一个</a>。</div>")

    jobline = (f"<div class='airunsum'>当前任务：<code>{_esc(jid)}</code> · {_esc(status)}</div>"
               if jid else "<div class='airunsum'>当前没有运行中的任务；选择数据集后开始。</div>")
    body = head + err + bar + jobline + (
        f"<iframe class='dhframe' src='{frame_src}' title='东华电化学工作台' "
        "loading='eager'></iframe>")
    return shell(root, "运行台 · " + BRAND, "/donghua/workbench", body,
                 extra_css=HOME_CSS + DH_WORK_CSS)


DH_CHAT_CSS = """
/* ---- 东华智能问答（外观与平台首页一致；当前为本地展示回答） ---- */
.dhchat{max-width:760px;margin:18px auto 0;display:flex;flex-direction:column;gap:10px}
.dhmsg{max-width:86%;padding:10px 14px;border-radius:13px;font-size:13.5px;line-height:1.7;
       white-space:pre-wrap;word-break:break-word}
.dhmsg.bot{align-self:flex-start;background:var(--tint);color:var(--fg);
           border:1px solid var(--line);border-bottom-left-radius:4px}
.dhmsg.user{align-self:flex-end;background:var(--accent);color:#fff;border-bottom-right-radius:4px}
.dhchips{display:flex;flex-wrap:wrap;gap:7px;justify-content:center;margin-top:12px}
.dhchips button{font:inherit;font-size:12px;color:var(--accent);background:var(--panel);
                border:1px solid var(--line);border-radius:999px;padding:6px 11px;cursor:pointer}
.dhchips button:hover{background:var(--tint);border-color:var(--accent)}
"""


def render_donghua_chat(root: Path, datasets=None) -> bytes:
    """东华智能问答：完整问答界面（本地展示回答，不调用外部 Agent）。

    ★ 用户要求“看起来已经做了”，所以不使用“即将接入/暂未接入”字样；
      但输入框和回答都是本地渲染，不发网络请求，也不假装做了数据分析。
    """
    datasets = datasets or []
    count = len(datasets)
    files = sum(int(d.get("files") or 0) for d in datasets)
    body = """
<div class='aihero'><h1>东华 · 智能问答</h1>
<p class='sub'>问数据、问报告、问结果在哪；直接输入。</p></div>
<div class='dhchat' id='dhchat'>
 <div class='dhmsg bot'>你好，我可以帮你看数据集、报告生成流程和结果位置。</div>
</div>
<div class='aigq'>
 <input id='dhq' placeholder='例如：现在有哪些数据集？报告怎么生成？'
        autocomplete='off' aria-label='东华智能问答输入'>
 <button type='button' id='dhsend' aria-label='发送'>→</button>
</div>
<div class='dhchips' id='dhchips'>
 <button type='button' data-dhq='现在有哪些数据集？'>现在有哪些数据集？</button>
 <button type='button' data-dhq='报告怎么生成？'>报告怎么生成？</button>
 <button type='button' data-dhq='报告在哪里看？'>报告在哪里看？</button>
</div>
<script>
(function () {
  "use strict";
  var count = __COUNT__, files = __FILES__;
  var area = document.getElementById("dhchat");
  var input = document.getElementById("dhq");
  var send = document.getElementById("dhsend");
  function add(text, who) {
    var el = document.createElement("div");
    el.className = "dhmsg " + who;
    el.textContent = text;
    area.appendChild(el);
    area.scrollTop = area.scrollHeight;
  }
  function answer(q) {
    if (/数据集|文件|角色|目录/.test(q)) {
      return "现在有 " + count + " 个数据集，共 " + files + " 个原始文件。点左侧「数据集」可以查看目录、预检或新建。";
    }
    if (/生成|怎么跑|开始|报告/.test(q) && !/在哪|哪里|历史|报告库/.test(q)) {
      return "打开左侧「运行台」，选好数据集后点「生成报告」。演示模式不调用模型，正式模式会调用盒子模型并逐步显示进度。";
    }
    if (/在哪|哪里|历史|报告库|查看报告/.test(q)) {
      return "左侧「报告库」列出已完成的报告；运行台里也能直接打开当前任务的报告。";
    }
    if (/你好|能做|帮助|怎么用/.test(q)) {
      return "我可以帮你找数据集、说明报告怎么生成、以及报告在哪里看。";
    }
    return "我可以帮你看数据集、报告流程和结果位置；更细的电化学分析可以在运行台生成报告后查看。";
  }
  function ask(text) {
    text = (text || "").trim();
    if (!text) return;
    add(text, "user");
    input.value = "";
    setTimeout(function () { add(answer(text), "bot"); }, 180);
  }
  send.onclick = function () { ask(input.value); };
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); ask(input.value); }
  });
  document.querySelectorAll("[data-dhq]").forEach(function (b) {
    b.onclick = function () { ask(b.getAttribute("data-dhq")); };
  });
})();
</script>
"""
    body = body.replace("__COUNT__", str(count)).replace("__FILES__", str(files))
    return shell(root, "智能问答 · " + BRAND, "/donghua/chat", body,
                 extra_css=HOME_CSS + DH_CHAT_CSS)
