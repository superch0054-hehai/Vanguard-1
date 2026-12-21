#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""聊天页：对话式首页与聊天契约（问答改版 P2 完成后连这段一起走）。

★ 只读：本模块不写数据、不碰测试机。
★ 契约化：聊天只走 chat_reply()；将来换成 agent 调用，本模块之外一行都不用改。
★ 不自 import console：由 console.py 调 bind() 把自己递进来
  （否则 console 以 __main__ 运行时会被重复导入成两份，见计划"文件结构"一节）。

★ 2026-12-05 拆分：外壳/注入 → ui/shell.py；各页 CSS → ui/css.py；报告图 → ui/figures.py；
  进度页 → ui/run_page.py；报告页 → ui/reports_page.py；看板嵌入 → ui/grid_page.py；
  东华页 → ui/donghua_pages.py。本文件只剩聊天页，并对旧引用方保留同名转发。
"""
from pathlib import Path

from ui.css import (
    ANALYSIS_CSS, DATA_CSS, DETAIL_CSS, DH_CHAT_CSS, DH_CSS, DH_RPT_CSS,
    DH_WORK_CSS, GRID_EMBED_CSS, HOME_CSS, REPORTS_CSS, RUN_CSS,
)
from ui.figures import (
    DQDV_PREFIX, FIG_SUBDIR, FIG_TITLES, fig_ordered, figure_names, figure_rel,
)
from ui.shell import (
    BRAND, SUB, _c, _esc, _icon, bind, human_ts, shell, top_bar,
)
from ui.donghua_pages import (
    DONGHUA_URL, _dh_size, _dh_ui_name, render_donghua, render_donghua_chat,
    render_donghua_reports, render_donghua_workbench,
)
from ui.grid_page import render_grid
from ui.reports_page import REPORT_DIRS, _mtime, _report_link, render_reports
from ui.run_page import (
    AI_MODULE_NO, MODULE_BY_MARK, _aimods_json, dataset_labels, metrics_html,
    metrics_rows, module_bar, modules, render_ai_run, run_js,
)


# 任务列表改版批 4：左栏任务组 + 会话两态的**最小样式**（不做视觉定稿）。
# ★ 只负责布局与可读性；配色/动效留给视觉定稿那一批。
CHAT_P2_CSS = """
/* 任务列表：占满 rail 宽度（不吃 .ui-sub 的缩进），长列表内部滚动 */
#nav-qa{margin-left:0;padding-left:0;border-left:0}
.rail-tasks{padding:0 2px var(--sp-2)}
/* 新建任务：整页唯一一块湖泊黄 —— 它是“要你动手”的入口，10% 的注意力花在这里 */
.rail-new{display:flex;align-items:center;justify-content:space-between;gap:var(--sp-2);
  width:100%;white-space:nowrap;color:var(--ink);font-weight:600;font-size:var(--fs-sm);
  padding:var(--sp-2) var(--sp-3);cursor:pointer;
  border:1px solid color-mix(in srgb,var(--lake-2) 45%,var(--line));border-radius:var(--r-sm);
  background:linear-gradient(180deg,#fffdf6 0%,#fbf0d6 100%);
  box-shadow:0 1px 2px rgba(169,121,28,.10),inset 3px 0 0 var(--lake),
    inset 0 1px 0 rgba(255,255,255,.95);
  transition:background var(--dur-1),border-color var(--dur-1),box-shadow var(--dur-1)}
.rail-new:hover{background:linear-gradient(180deg,#fffef9 0%,#f9e9c4 100%);
  border-color:var(--lake-2);
  box-shadow:0 4px 12px -8px rgba(217,169,59,.65),inset 3px 0 0 var(--lake-2),
    inset 0 1px 0 rgba(255,255,255,.9)}
.rail-new:active{transform:translateY(1px)}
.rail-new kbd{font-size:var(--fs-micro);color:var(--mut);
  border:1px solid color-mix(in srgb,var(--lake-2) 35%,var(--line));
  border-radius:var(--r-xs);padding:0 4px;background:rgba(255,255,255,.55)}
#rail-search{width:100%;box-sizing:border-box;height:32px;border:1px solid var(--line-2);
  border-radius:var(--r-sm);padding:0 var(--sp-2);margin:var(--sp-1) 0 var(--sp-2);
  background:linear-gradient(180deg,#fff,#f7fbff);color:var(--fg);
  font-size:var(--fs-sm);box-shadow:inset 0 1px 2px rgba(11,58,105,.07)}
#rail-search:focus{outline:none;border-color:var(--brand);
  box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 14%,transparent),
    inset 0 1px 2px rgba(11,58,105,.05)}
.rail-list{display:flex;flex-direction:column;gap:2px;max-height:30vh;overflow:auto}
.rail-group-label{font-size:var(--fs-micro);color:var(--mut);
  margin:var(--sp-2) 0 2px;padding-left:2px}
.rail-task{display:flex;align-items:center;gap:var(--sp-1);border-radius:var(--r-sm);
  padding:var(--sp-1) 6px;transition:background var(--dur-1),box-shadow var(--dur-1)}
.rail-task:hover{background:rgba(255,255,255,.85);box-shadow:0 1px 2px rgba(11,58,105,.07)}
.rail-task.on{background:var(--brand-tint);
  box-shadow:inset 2px 0 0 var(--brand),0 1px 2px rgba(11,111,216,.12)}
.rail-task-main{flex:1;min-width:0;border:0;background:transparent;text-align:left;
  font-size:var(--fs-sm);color:var(--fg);overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;cursor:pointer}
.rail-act{display:none;font-size:var(--fs-micro);border:1px solid var(--line);
  background:transparent;border-radius:var(--r-xs);padding:0 4px;cursor:pointer}
.rail-task:hover .rail-act{display:inline-block}
/* rail 自身可滚：任务组变长时不把设备/数据集/报告顶出视口 */
.ui-rail{overflow-y:auto}
/* 聊天列收窄居中：输入条不再横跨整个主区，消息阅读宽度也更舒服 */
.qa-page{display:flex;flex-direction:column;min-height:calc(100vh - 190px);
  width:100%;max-width:880px;margin:0 auto}
.qa-page.new{justify-content:center}
.qa-page.chat{justify-content:flex-start}
.qa-new-empty{text-align:center}
.qa-hello{font-size:var(--fs-display);font-weight:650;color:var(--ink);
  line-height:var(--lh-title);margin-bottom:var(--sp-4)}
/* 首页那句“想查什么？”下面一小段钴蓝→湖泊黄的短线：整页唯一的装饰性黄 */
.qa-hello::after{content:"";display:block;width:48px;height:3px;
  margin:var(--sp-3) auto 0;border-radius:2px;
  background:linear-gradient(90deg,var(--brand),var(--lake))}
.qa-msgs{flex:1 1 auto;min-height:0;overflow:auto;text-align:left;padding:var(--sp-2) 0}
.qa-head{font-size:var(--fs-sm);color:var(--mut);margin:var(--sp-1) 0 var(--sp-2)}
.qa-composer{display:flex;align-items:center;gap:var(--sp-2);
  border:1px solid var(--glass-line);border-radius:22px;padding:6px 8px 6px 10px;
  background:linear-gradient(180deg,rgba(255,255,255,.95),rgba(242,249,255,.9));
  backdrop-filter:blur(10px);margin-top:var(--sp-3);
  box-shadow:0 12px 32px -22px rgba(11,58,105,.45),inset 0 1px 0 #fff;
  transition:border-color var(--dur-1),box-shadow var(--dur-1)}
.qa-composer:focus-within{border-color:color-mix(in srgb,var(--brand) 60%,var(--line));
  box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 13%,transparent),
    0 12px 32px -22px rgba(11,58,105,.45),inset 0 1px 0 #fff}
#aimic{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;
  color:var(--brand-2);flex:0 0 auto;padding:0;
  background:color-mix(in srgb,var(--brand) 7%,transparent);
  transition:background var(--dur-1),color var(--dur-1),opacity var(--dur-1)}
#aimic:hover{background:color-mix(in srgb,var(--brand) 13%,transparent)}
#aimic[data-off="1"]{opacity:.5;cursor:not-allowed;color:var(--mut);
  background:color-mix(in srgb,var(--mut) 8%,transparent)}
#aimic[data-off="1"]:hover{background:color-mix(in srgb,var(--mut) 8%,transparent)}
#aisend{border:1px solid #0a62c7;border-radius:50%;color:#fff;
  width:36px;height:36px;min-width:36px;padding:0;display:grid;place-items:center;
  cursor:pointer;font-size:14px;line-height:1;
  background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
  box-shadow:0 6px 14px -8px rgba(11,111,216,.65),inset 0 1px 0 rgba(255,255,255,.35);
  transition:filter var(--dur-1),box-shadow var(--dur-1),transform 80ms}
#aisend:not(:disabled):hover{filter:brightness(1.06);
  box-shadow:0 8px 18px -8px rgba(11,111,216,.7),inset 0 1px 0 rgba(255,255,255,.4)}
#aisend:active{transform:translateY(1px)}
#aisend:disabled{opacity:.45;cursor:not-allowed;filter:saturate(.35);
  box-shadow:none}
.qa-hint{font-size:var(--fs-label);color:var(--mut);text-align:right;
  margin:var(--sp-1) var(--sp-1) 0;white-space:nowrap}
#aigq{flex:1;resize:none;border:0;outline:0;font:inherit;
  line-height:var(--lh-ui);max-height:160px;background:transparent;
  padding:var(--sp-2) var(--sp-1);min-height:24px}
/* 对话：用户是“按文本收缩”的气泡（靠右，最多半屏）；平台回复铺满宽度、不加气泡底 */
.qa-msgs .aians{margin:var(--sp-2) 0;max-width:100%;padding:0;border-radius:0;
  background:transparent;font-size:var(--fs-body);line-height:1.7;white-space:pre-wrap}
/* 用户气泡：亮钴蓝实心 + 顶部高光。平台回复仍是全宽无底，保持“读文章”的节奏 */
.qa-msgs .aians.aiuser{width:fit-content;max-width:52%;margin-left:auto;
  padding:var(--sp-2) var(--sp-3);border-radius:var(--r-lg) var(--r-lg) 4px var(--r-lg);
  color:#fff;
  background:linear-gradient(160deg,#2f8bef 0%,#0b6fd8 62%,#0a60c2 100%);
  box-shadow:0 8px 18px -12px rgba(11,111,216,.7),inset 0 1px 0 rgba(255,255,255,.28)}
.qa-msgs .aians.aiassistant,.qa-msgs .aiturn .aians:not(.aiuser){margin-right:auto}
@media (max-width:900px){.qa-msgs .aians.aiuser{max-width:85%}}
.qa-msgs .aido{justify-content:flex-start;margin-top:var(--sp-2)}
.qa-msgs .aiwhy{text-align:left}
.aiturn{display:flex;flex-direction:column;gap:var(--sp-2);margin:0 0 var(--sp-4)}
.aiguard{font-size:var(--fs-sm);color:var(--warn);margin-top:2px}
.aictx{display:flex;align-items:center;gap:var(--sp-2);font-size:var(--fs-sm);
  color:var(--mut);margin:0 var(--sp-1)}
.aictx[hidden]{display:none}
.aictxring{flex:none}
/* 深色：奶油黄换成深琥珀，钴蓝按钮换成浅钴蓝（深色下才压得住） */
@media (prefers-color-scheme:dark){
  .rail-new{color:var(--fg);border-color:rgba(232,193,90,.35);
    background:linear-gradient(180deg,#2a2415 0%,#221d11 100%);
    box-shadow:0 1px 2px rgba(0,0,0,.35),inset 3px 0 0 var(--lake),
      inset 0 1px 0 rgba(255,255,255,.05)}
  .rail-new:hover{background:linear-gradient(180deg,#332c1a 0%,#2a2415 100%);
    border-color:var(--lake-2)}
  .rail-new kbd{background:rgba(255,255,255,.06)}
  #rail-search{background:linear-gradient(180deg,#14263a,#0f1c2b);border-color:var(--line-2)}
  .rail-task:hover{background:rgba(255,255,255,.06)}
  .qa-composer{background:linear-gradient(180deg,rgba(21,37,53,.96),rgba(15,28,43,.93));
    border-color:var(--line-2);box-shadow:var(--shadow-2)}
  #aisend{background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    border-color:#5aa9ff;color:var(--on-brand);
    box-shadow:0 6px 14px -8px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
  .qa-msgs .aians.aiuser{background:linear-gradient(160deg,#8cc8ff 0%,#5aa9ff 62%,#4a97ea 100%);
    color:var(--on-brand);
    box-shadow:0 8px 18px -12px rgba(90,169,255,.55),inset 0 1px 0 rgba(255,255,255,.4)}
  .aiguard{color:var(--lake-2)}
}
"""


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
    return (f"<div class='aimask' id='aimask'>"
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
/* ★ P2：sid 一律由服务端在首个 session 事件里给；这里只保存本轮当前会话号。
   不生成 web- 号、也不写 localStorage（旧键只清理、不续写）。 */
var AI_SID = null;
try { window.localStorage.removeItem('ailab_sid'); } catch (e) {}
function aiSid(){ return AI_SID; }
function aiQuick(show){
  /* ★ 一开始聊就把"快捷操作"那四张卡收起来（用户反馈：回答下边又出现同样四个按钮 = 重复）。
     空状态才显示它们 —— 它本来就是"不知道问什么时"的入口。 */
  var q = document.getElementById('aiquick');
  if (q) q.style.display = show ? '' : 'none';
}
function aiNewChat(){
  AI_SID = null; AI_TITLE = '';        /* 下一条问题交给服务端新建平台会话 */
  try { window.localStorage.removeItem('ailab_sid'); } catch (e) {}
  aiStopTyping();
  var m = document.getElementById('aimsg');
  if (m) m.innerHTML = "";
  aiQuick(true);                       /* 回到空状态：卡片回来 */
  var el = document.getElementById('aigq');
  if (el){ el.value = ''; el.style.height = ''; try { el.focus(); } catch (e) {} }
  aiStateSet('new');
  aiSessMark();                        /* 列表高亮清掉（不发任何请求） */
}
/* ── 任务列表改版（2/5）：两态状态机 + 左栏任务列表 ─────────────────────────
   ★ 会话列表、回放、改名/删除、搜索全在这里；服务端仍只给 /ai/sessions* 数据。
   ★ 所有函数对元素做空值保护：元素不在时整块是空操作，不影响其它页面。
   ★ 回放文本一律 textContent，不拿 innerHTML 拼历史原文。 */
var AI_STATE = 'new', AI_TITLE = '', AI_SESSIONS = [], AI_BOOT = true;
var AI_SESS_T = null;
function aiStateSet(st){
  AI_STATE = st;
  var page = document.getElementById('qa-page');
  if (page) page.className = 'qa-page ' + st;
  var head = document.getElementById('qa-head');
  if (head){ head.hidden = (st !== 'chat'); head.textContent = AI_TITLE || '任务'; }
  var empty = document.getElementById('qa-empty');
  if (empty) empty.hidden = (st !== 'new');
  var mic = document.getElementById('aimic'), ctx = document.getElementById('aictx');
  /* 话筒两态都显示：空状态也能用语音提问；能不能录由 aiRecHint() 置灰说明。
     （旧逻辑在这里把空状态的话筒藏了 —— 用户 2026-12-11 问“语音输入按钮呢”。） */
  if (mic) mic.hidden = false;
  if (ctx) ctx.hidden = (st !== 'chat');
}
function aiSessWhen(ts){
  var t = new Date(String(ts || '').replace(' ', 'T'));
  if (isNaN(t.getTime())) return '更早';
  var now = new Date();
  var d0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  var d = t.getTime();
  if (d >= d0) return '今天';
  if (d >= d0 - 86400000) return '昨天';
  if (d >= d0 - 7 * 86400000) return '近 7 天';
  return '更早';
}
function aiSessRender(list){
  var box = document.getElementById('rail-list'); if (!box) return;
  box.innerHTML = '';
  var groups = {'今天': [], '昨天': [], '近 7 天': [], '更早': []};
  (list || []).forEach(function(s){ groups[aiSessWhen(s.updated_at)].push(s); });
  Object.keys(groups).forEach(function(g){
    if (!groups[g].length) return;
    var lab = document.createElement('div'); lab.className = 'rail-group-label';
    lab.textContent = g; box.appendChild(lab);
    groups[g].forEach(function(s){
      var row = document.createElement('div');
      row.className = 'rail-task' + (s.sid === AI_SID ? ' on' : '');
      var b = document.createElement('button'); b.type = 'button'; b.className = 'rail-task-main';
      b.textContent = s.title || '未命名任务';
      b.setAttribute('data-sid', s.sid || '');
      b.setAttribute('aria-current', s.sid === AI_SID ? 'true' : 'false');
      b.onclick = function(){ aiSessOpen(s.sid, s.title); };
      var ren = document.createElement('button'); ren.type = 'button'; ren.className = 'rail-act';
      ren.textContent = '改名'; ren.setAttribute('aria-label', '改名');
      ren.onclick = function(ev){ if (ev && ev.stopPropagation) ev.stopPropagation();
                                  aiSessRename(s.sid, s.title); };
      var del = document.createElement('button'); del.type = 'button'; del.className = 'rail-act';
      del.textContent = '删'; del.setAttribute('aria-label', '删除');
      del.onclick = function(ev){ if (ev && ev.stopPropagation) ev.stopPropagation();
                                  aiSessDelete(s.sid); };
      row.appendChild(b); row.appendChild(ren); row.appendChild(del);
      box.appendChild(row);
    });
  });
}
function aiSessLoad(q){
  var url = '/ai/sessions?limit=100' + (q ? '&q=' + encodeURIComponent(q) : '');
  return fetch(url).then(function(r){ return r.json(); }).then(function(d){
    if (!d || !d.ok) return;
    AI_SESSIONS = d.sessions || [];
    aiSessRender(AI_SESSIONS);
    if (AI_BOOT){
      AI_BOOT = false;
      if (AI_SESSIONS.length) aiSessOpen(AI_SESSIONS[0].sid, AI_SESSIONS[0].title);
      else aiNewChat();
    }
  }).catch(function(){});
}
function aiSessOpen(sid, title){
  if (!sid) return;
  fetch('/ai/sessions/messages?sid=' + encodeURIComponent(sid))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (!d || !d.ok) return;
      AI_SID = sid; AI_TITLE = title || '';
      var m = document.getElementById('aimsg'); if (m) m.innerHTML = '';
      (d.messages || []).forEach(function(msg){
        var el = document.createElement('div');
        el.className = 'aians ' + (msg.role === 'user' ? 'aiuser' : 'aiassistant');
        el.textContent = String(msg.text || '');
        m.appendChild(el);
      });
      aiStateSet('chat'); aiSessMark();
    }).catch(function(){});
}
function aiSessMark(){
  var rows = document.querySelectorAll('#rail-list .rail-task');
  for (var i=0;i<rows.length;i++){
    var b = rows[i].querySelector('.rail-task-main');
    var on = b && b.getAttribute('data-sid') === AI_SID;
    rows[i].className = 'rail-task' + (on ? ' on' : '');
    if (b) b.setAttribute('aria-current', on ? 'true' : 'false');
  }
}
function aiSessRename(sid, title){
  var t = window.prompt('新标题', title || '');
  if (t === null || t === undefined) return;
  t = String(t).trim(); if (!t) return;
  fetch('/ai/sessions/rename', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sid: sid, title: t})})
    .then(function(r){ return r.json(); })
    .then(function(d){ if (d && d.ok) aiSessLoad(aiSessQ()); })
    .catch(function(){});
}
function aiSessDelete(sid){
  if (!window.confirm('删除这个会话？')) return;
  fetch('/ai/sessions/delete', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sid: sid})})
    .then(function(){
      if (sid === AI_SID) aiNewChat();
      aiSessLoad(aiSessQ());
    }).catch(function(){});
}
function aiSessQ(){ var el = document.getElementById('rail-search'); return el ? String(el.value || '') : ''; }
function aiSessBind(){
  var q = document.getElementById('rail-search');
  if (q && q.addEventListener){
    q.addEventListener('input', function(){
      if (AI_SESS_T) clearTimeout(AI_SESS_T);
      AI_SESS_T = setTimeout(function(){ AI_SESS_T = null; aiSessLoad(aiSessQ()); }, 250);
    });
  }
  var n = document.getElementById('rail-new');
  if (n) n.onclick = function(){ aiNewChat(); };
}
/* ★ **点发送就清空输入框、焦点还回去** —— 用户 2026-10-16 定的（与其他聊天应用一致）。
   （我先做成了"答完才清"，用户当场纠正：应该是发出去就空。） */
function aiClearQ(){
  var el = document.getElementById('aigq');
  if (!el) return;
  el.value = "";
  el.style.height = "";                /* 发出后高度复位（多行草稿不把输入框撑住） */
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
    if (e && e.key === 'Enter' && !e.shiftKey){
      /* ★ 中文输入法正在组词/候选确认（isComposing 或 keyCode 229）→ 这次回车只选词，不发送 */
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault(); aiAsk();
    }
  });
  el.addEventListener('input', function(){
    /* 三行以内不滚：先归零再按内容长，最高 160px（再高就滚动） */
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight || 0, 160) + 'px';
  });
  if (document.addEventListener){
    document.addEventListener('keydown', function(e){
      if ((e.ctrlKey || e.metaKey) && String(e.key || '').toLowerCase() === 'n'){
        e.preventDefault(); aiNewChat();
      }
    });
  }
}
/* ── P2 批 2：每轮一个 .aiturn ─────────────────────────────────────────────
   ★ 追问**追加**到 #aimsg 末尾，不重置已有内容（打开历史会话后再提问，旧消息不再被冲掉）；
     只有 aiNewChat() 清空整块。
   ★ 每轮的问题/回答/动作/Guard/兜底说明都取**本轮局部引用**，两轮同时存在也互不覆盖。
   ★ 顺序仍是**回答在前、动作按钮在后** —— 反过来读起来像"先让你点、才回答"。 */
function aiTurnNew(q){
  var m = document.getElementById('aimsg');
  if (!m) return null;
  var turn = document.createElement('div'); turn.className = 'aiturn';
  var ask = document.createElement('div'); ask.className = 'aians aiuser';
  ask.textContent = q;                 /* ★ 问题只走 textContent，不拼 HTML */
  var ans = document.createElement('div'); ans.className = 'aians'; ans.textContent = '…';
  var acts = document.createElement('div'); acts.className = 'aido';
  var guard = document.createElement('div'); guard.className = 'aiguard'; guard.hidden = true;
  var why = document.createElement('div'); why.className = 'aiwhy';
  turn.appendChild(ask); turn.appendChild(ans); turn.appendChild(acts);
  turn.appendChild(guard); turn.appendChild(why);
  m.appendChild(turn);
  aiScrollEnd(turn);
  return {turn: turn, ans: ans, acts: acts, guard: guard, why: why};
}
/* 滚到最新一轮（容器/页面能滚即可；桩里没有 scrollIntoView 就退到 window.scrollTo） */
function aiScrollEnd(el){
  try {
    if (el && el.scrollIntoView){ el.scrollIntoView({block: 'end'}); return; }
    if (window.scrollTo && document.body){
      window.scrollTo(0, document.body.scrollHeight || 0);
    }
  } catch (e) {}
}
/* 从本轮元素回溯到 .aiturn，再取同类兄弟（给 aiFallback 找本轮的动作格） */
function aiTurnPart(el, cls){
  var t = el;
  while (t && !(t.className && String(t.className).split(/\\s+/).indexOf('aiturn') >= 0)){
    t = t.parentNode;
  }
  if (!t || !t.children) return null;
  for (var i = 0; i < t.children.length; i++){
    var c = t.children[i];
    if (c && String(c.className || '').split(/\\s+/).indexOf(cls) >= 0) return c;
  }
  return null;
}
/* ── Guard 提示：只在 done.guard.violations 非空时露出；最多列 5 个 raw ─────── */
function aiGuardSet(el, g){
  if (!el) return;
  var vs = (g && g.violations) || [];
  if (!vs.length){ el.hidden = true; el.textContent = ''; return; }
  var raws = vs.slice(0, 5).map(function(v){
    var raw = v && v.raw;
    if (raw === undefined || raw === null || raw === '') raw = v ? v.value : '';
    return String(raw === undefined || raw === null ? '' : raw);
  });
  el.textContent = '⚠ ' + vs.length + ' 个数字未核到来源：' + raws.join('、');
  el.hidden = false;
}
/* ── 上下文环：done.context = {max_model_len,budget,estimated,level} ─────────
   ★ 没有 context / level==='unknown' → 明确写「上下文：未知」，不猜百分比；
     每一次 done 都刷新（拿不到也显示未知，让用户知道这个信息目前拿不到）。
   ★ 圆环用内联 SVG（circle + stroke-dasharray）；颜色只做 ok/warn 功能区分。 */
function aiCtxSvg(tag){
  if (document.createElementNS){
    try { return document.createElementNS('http://www.w3.org/2000/svg', tag); }
    catch (e) {}
  }
  return document.createElement(tag);
}
function aiCtxSet(ctx){
  var el = document.getElementById('aictx');
  if (!el) return;
  el.hidden = false;
  el.innerHTML = '';
  el.title = '';
  var txt = document.createElement('span'); txt.className = 'aictxt';
  var budget = ctx ? Number(ctx.budget) : 0;
  var estimated = ctx ? Number(ctx.estimated) : NaN;
  if (!ctx || ctx.level === 'unknown' || !(budget > 0) || !isFinite(estimated)){
    txt.textContent = '上下文：未知';
    el.appendChild(txt);
    return;
  }
  var pct = Math.max(0, Math.min(1, estimated / budget));
  var shown = Math.round(pct * 100);
  var R = 8, C = 2 * Math.PI * R, dash = C * pct;
  var svg = aiCtxSvg('svg');
  svg.setAttribute('class', 'aictxring');
  svg.setAttribute('width', '20'); svg.setAttribute('height', '20');
  svg.setAttribute('viewBox', '0 0 20 20');
  var bg = aiCtxSvg('circle');
  bg.setAttribute('cx', '10'); bg.setAttribute('cy', '10'); bg.setAttribute('r', String(R));
  bg.setAttribute('fill', 'none');
  bg.setAttribute('stroke', 'rgba(100,116,139,.25)'); bg.setAttribute('stroke-width', '3');
  var fg = aiCtxSvg('circle');
  fg.setAttribute('cx', '10'); fg.setAttribute('cy', '10'); fg.setAttribute('r', String(R));
  fg.setAttribute('fill', 'none'); fg.setAttribute('stroke-width', '3');
  fg.setAttribute('stroke', ctx.level === 'warn' ? 'var(--warn,#9a6700)' : 'var(--accent,#0b6fd8)');
  fg.setAttribute('stroke-dasharray', dash.toFixed(2) + ' ' + (C - dash).toFixed(2));
  fg.setAttribute('transform', 'rotate(-90 10 10)');
  svg.appendChild(bg); svg.appendChild(fg);
  el.appendChild(svg);
  txt.textContent = '上下文 ' + shown + '%';
  el.appendChild(txt);
  el.title = '已估算 ' + estimated + ' / ' + budget;
}
function aiAsk(){
  var el = document.getElementById('aigq'), m = document.getElementById('aimsg');
  var q = (el.value || '').trim();
  if (!q) return;
  if (AI_STATE !== 'chat') aiStateSet('chat');   /* 首问/新建后发问 → 从 new 切到 chat */
  aiStopTyping();
  aiClearQ();                          /* ★ 点发送就把框清空（问题已经送出去了） */
  aiQuick(false);                      /* 开始对话 → 收起快捷卡（回答就落在输入框正下方） */
  var t = aiTurnNew(q);                /* ★ 追加一轮，不重置 #aimsg */
  if (!t) return;
  var send = document.getElementById('aisend');
  if (send) send.disabled = true;      /* 流式期间不许重复发送 */
  var box = t.ans, got = "", fin = false;
  var url = '/ai/ask?q=' + encodeURIComponent(q)
          + (AI_SID ? ('&sid=' + encodeURIComponent(AI_SID)) : '');
  fetch(url)
    .then(function(r){
      if (r.status === 401){
        aiNeedUnlock(box, t.why);
        aiScrollEnd(t.turn);
        if (send) send.disabled = false;
        return;
      }
      if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
      var rd = r.body.getReader(), dec = new TextDecoder(), buf = "";
      function pump(){
        return rd.read().then(function(res){
          if (res.done){
            if (!fin) aiFallback(q, got, "", box, t.why);
            aiScrollEnd(t.turn);
            if (send) send.disabled = false;   /* 流结束（含 done/断流）恢复发送 */
            return;
          }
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
            else if (ev === 'session'){
              /* 服务端新建平台会话时给 sid/标题：只留在内存里给下一问带上，不展示、不写 localStorage。 */
              AI_SID = d.sid || AI_SID;
              AI_TITLE = d.title || AI_TITLE || '';
              aiStateSet('chat');
              aiSessLoad(aiSessQ());
            }
            else if (ev === 'done'){
              fin = true;
              if (!got && d.text){ got = d.text; box.textContent = got; }
              aiActions(d.actions, t.acts);
              aiGuardSet(t.guard, d.guard);
              aiCtxSet(d.context);
              aiScrollEnd(t.turn);
            } else if (ev === 'error'){
              fin = true;
              aiFallback(q, got, d.message || d.code || "分析助手这一轮没成功", box, t.why);
              aiScrollEnd(t.turn);
              if (send) send.disabled = false;
            }
          }
          return pump();
        });
      }
      return pump();
    })
    .catch(function(e){
      aiFallback(q, got, "连不上分析助手（" + e + "）", box, t.why);
      aiScrollEnd(t.turn);
      if (send) send.disabled = false;
    });
}
/* 401：写操作认证未解锁（不是模型/网络故障）。给出明确提示与 /write 入口，不走规则版简版回答。 */
function aiNeedUnlock(box, note){
  box = box || document.getElementById('aians');
  note = note || document.getElementById('aiwhy');
  if (box) box.textContent = '写操作未解锁，暂时不能使用 AI 助手。';
  if (note) note.innerHTML = "写操作未解锁：请先 <a class='aibtn2' href='/write'>写操作解锁</a>，输入口令后再提问。";
}
/* target 缺省时回退到旧的全局 #aido（向后兼容；新代码一律传本轮的动作格） */
function aiActions(list, target){
  var abox = target || document.getElementById('aido');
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
   然后**退回规则后端**并如实说明；一个字都没拿到才整段退回。
   box/note 缺省时回退到旧的全局 id（向后兼容）；新代码传本轮元素。 */
function aiFallback(q, got, why, box, note){
  box = box || document.getElementById('aians');
  note = note || document.getElementById('aiwhy');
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
      aiActions(d.actions, aiTurnPart(box, 'aido'));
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
  /* ★ 话筒**始终可见**（它是入口，不能凭空消失）；录不了音时置灰 + 那句如实提示。
     2026-12-11 用户反馈“语音输入按钮呢” —— 旧逻辑在不支持时把它整个藏掉，
     入口没了，用户只能猜。 */
  var ok = aiRecSupported();
  b.hidden = false;
  b.setAttribute('data-off', ok ? '' : '1');
  b.setAttribute('aria-disabled', ok ? 'false' : 'true');
  b.title = ok ? '语音输入' : '语音输入需要 HTTPS 或在本机打开';
  h.hidden = ok;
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
  if (!aiRecSupported()){
    /* 点了不可用：把“为什么”露出来，别让按钮像坏了 */
    var h = document.getElementById('aimichint');
    if (h) h.hidden = false;
    return;
  }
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
  g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--accent') || '#0b6fd8';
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
try { aiSessBind(); aiSessLoad(''); } catch (e) {}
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
        f"</main></div>"
        f"<script>{home_js()}</script>")
    return shell(root, BRAND, "/neware", body, extra_css=HOME_CSS + CHAT_P2_CSS)












