#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 分析外壳与两页：对话式首页 /ai、分析进度页 /ai/run、报告页 /reports。

为什么单独一个文件：console.py 已近 1500 行，而这几页是一块独立的新界面。
拆开之后"改首页"碰不到报告/数据逻辑，自检也能分别钉住。

★ 只读：本模块不写数据、不碰测试机。
★ 契约化：聊天只走 chat_reply()；将来换成 agent 调用，本模块之外一行都不用改。
★ 不自 import console：由 console.py 调 bind() 把自己递进来
  （否则 console 以 __main__ 运行时会被重复导入成两份，见计划"文件结构"一节）。
"""
import html
from pathlib import Path

_C = None            # console 模块对象，由 bind() 注入


def bind(mod) -> None:
    """由 console.py（或测试）调用，注入 console 模块。"""
    global _C
    _C = mod


def _c():
    if _C is None:
        raise RuntimeError("ui_ai 未 bind()：应由 console.py 或测试先调用 ui_ai.bind(console)")
    return _C


BRAND = "河海电池智能分析平台"
SUB = "从测试数据到分析报告，一次点完"
NAV = [("分析", "/ai"), ("数据", "/"), ("报告", "/reports")]

# ---- 动作登记表：首页卡片、聊天提示、导航都从这里生成（改一处即全改）----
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


# ---- 外壳 ----
SHELL_CSS = """
/* 配色沿用河海校徽蓝（#0D71AD，取自 assets/生成校徽.py 取样）。
   结构学参考截图：无边框淡灰卡、大圆角、圆形图标；颜色是自家的。 */
:root{--bg:#f7fbfe;--panel:#fff;--fg:#1b2430;--mut:#7d8b99;--line:#e3eef7;
      --ok:#1a7f37;--warn:#9a6700;--bad:#b42318;
      --accent:#0d71ad;--accent2:#3aa8dd;--tint:#eef7fd;--seal:url("__SEAL__");}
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
.aiside b{font-size:15.5px;color:#0b2d45}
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
.aihero{text-align:center;padding:34px 0 6px}
.aihero h1{margin:0 0 6px;font-size:30px;letter-spacing:.5px;color:#0b2d45}
.aihero .sub{color:var(--mut);margin:0}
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


def shell(root: Path, title: str, active: str, body: str) -> bytes:
    """所有页面统一入口：外壳 + 页头（页头由这里拼，避免两处传 active 写岔）。"""
    css = SHELL_CSS.replace("__SEAL__", _c().seal_uri())
    return PAGE.format(title=_esc(title), css=css, top=top_bar(root, active),
                       body=body, BRAND=_esc(BRAND)).encode("utf-8")


def render_ai_home(root: Path, share_dir) -> bytes:
    """首页骨架。

    ★ 契约：所有页面函数都用同一个签名 ``(root, share_dir)``，由路由统一分派 ——
    即便某一页暂时用不到 ``share_dir`` 也保留该参数，**不要**当成漏删而删掉。
    本任务只给骨架；首页正文与卡片在后续任务填。
    """
    body = ("<div class='aihero'><h1>" + _esc(BRAND) + "</h1>"
            "<p class='sub'>" + _esc(SUB) + "</p></div>")
    return shell(root, BRAND, "/ai", body)
