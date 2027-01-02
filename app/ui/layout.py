"""页面外壳：顶栏、统一侧栏、搜索面板、页脚。

侧栏是一棵固定树：今天 / 智能问答 / 设备（新威、东华）/ 数据集（新威、东华）/ 报告。
设备和数据集是折叠组，展开状态在页面之间保留。
"""

from __future__ import annotations

from pathlib import Path

from . import components as c
from .icons import icon
from .tokens import TOKENS_CSS, UI_VERSION

BRAND = "电研智枢"
BRAND_FULL = "电研智枢—基于多模态数据融合与AI Agent的电池智能平台"

NAV_TREE = [
    {"key": "today", "label": "工作台", "href": "/today", "icon": "grid"},
    {"key": "qa", "label": "智能问答", "href": "/neware/ai", "icon": "chat"},
    {"key": "steps", "label": "工步设计", "href": "/neware/steps", "icon": "flask"},
    {"key": "devices", "label": "设备", "icon": "grid", "children": [
        {"label": "新威", "href": "/neware/devices/bts"},
        {"label": "新威 214（80 通道）", "href": "/neware/devices/bts214"},
    ]},
    {"key": "datasets", "label": "数据集", "icon": "folder", "children": [
        {"label": "新威 8 通道", "href": "/neware/datasets/neware"},
        {"label": "新威 214（80 通道）", "href": "/neware/datasets/neware214"},
        {"label": "东华", "href": "/neware/datasets/donghua"},
    ]},
    {"key": "new_report", "label": "生成报告", "href": "/neware/reports/new", "icon": "report"},
    {"key": "reports", "label": "报告", "icon": "report", "children": [
        {"label": "新威", "href": "/neware/reports"},
        {"label": "东华", "href": "/neware/reports/donghua"},
        {"label": "融合", "href": "/neware/reports/fusion"},
    ]},
]


def human_ts(value) -> str:
    s = str(value or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[10] in ("T", " "):
        return f"{s[:10]} {s[11:16]}"
    return s or "—"


def _service(root: Path) -> tuple[str, str, str]:
    """返回 (文案, 色调, 数据时间)。任何异常都显示未知，不让页面 500。"""
    try:
        import dataset_info
        st = dataset_info.load_status(root)
        age, tone = dataset_info.latest_status_age(st)
    except Exception:
        return ("服务状态未知", "muted", "")
    if not st.get("updated_at"):
        return ("服务状态未知", "muted", "")
    if tone == "bad":
        text = "采集可能已停 · " + age.split("（")[0]
    elif tone == "warn":
        text = "采集更新偏慢 · " + age
    else:
        text = "服务正常 · " + age
    return (text, tone, human_ts(st.get("updated_at")))


def _child_on(active: str, child: dict) -> bool:
    return active == child["href"]


def _group_on(active: str, item: dict) -> bool:
    return any(_child_on(active, child) for child in item.get("children", []))


def topbar(active: str, root: Path) -> str:
    text, tone, data_time = _service(root)
    time_html = f'<span class="ui-data-time">数据 {c.esc(data_time)}</span>' if data_time else ""
    return f"""
<header class="ui-topbar">
  <a class="ui-brand" href="/today" aria-label="回到 电研智枢 工作台" title="{c.esc(BRAND_FULL)}">
    <span class="ui-mark" aria-hidden="true">电</span>
    <b>{c.esc(BRAND)}</b>
  </a>
  <span class="ui-grow"></span>
  <button class="ui-search" id="ui-search-open" type="button" aria-label="搜索或跳转">
    {icon("search", 15)}<span>搜索或跳转</span><kbd>/</kbd>
  </button>
  <a class="ui-write" href="/write">写操作解锁</a>
  <span class="ui-service" title="{c.esc(text)}">
    <i class="ui-dot {c.esc(tone)}" aria-hidden="true"></i>
    <span>{c.esc(text)}</span>{time_html}
  </span>
</header>"""


def sidebar(active: str, qa_tasks: bool = False) -> str:
    items = []
    for item in NAV_TREE:
        if item.get("key") == "qa" and qa_tasks:
            items.append(
                f'<div class="ui-nav-group open">'
                f'<button class="ui-nav ui-nav-parent active" type="button" '
                f'data-nav-group="qa" aria-controls="nav-qa" aria-expanded="true">'
                f'{icon(item["icon"], 16)}<span>{c.esc(item["label"])}</span>'
                f'<span class="ui-caret">{icon("chevron", 13)}</span></button>'
                f'<div class="ui-sub open" id="nav-qa">'
                f'<div class="rail-tasks" id="rail-tasks">'
                f'<button type="button" class="rail-new" id="rail-new">'
                f'＋ 新建任务<kbd>Ctrl+N</kbd></button>'
                f'<input id="rail-search" type="search" placeholder="搜索任务…" '
                f'autocomplete="off">'
                f'<div id="rail-list" class="rail-list"></div>'
                f'</div></div></div>')
            continue
        children = item.get("children") or []
        if children:
            group_on = _group_on(active, item)
            open_cls = " open" if group_on else ""
            expanded = "true" if group_on else "false"
            subs_list = []
            for child in children:
                child_on = _child_on(active, child)
                cur = ' aria-current="page"' if child_on else ""
                cls = "ui-subitem on" if child_on else "ui-subitem"
                subs_list.append(
                    f'<a class="{cls}" href="{c.esc(child["href"])}"{cur}>'
                    f'{c.esc(child["label"])}</a>')
            subs = "".join(subs_list)
            items.append(
                f'<div class="ui-nav-group{open_cls}">'
                f'<button class="ui-nav ui-nav-parent{" active" if group_on else ""}" '
                f'type="button" data-nav-group="{c.esc(item["key"])}" '
                f'aria-controls="nav-{c.esc(item["key"])}" aria-expanded="{expanded}">'
                f'{icon(item["icon"], 16)}<span>{c.esc(item["label"])}</span>'
                f'<span class="ui-caret">{icon("chevron", 13)}</span></button>'
                f'<div class="ui-sub{open_cls}" id="nav-{c.esc(item["key"])}">{subs}</div>'
                f'</div>')
        else:
            on = active == item["href"]
            cur = ' aria-current="page"' if on else ""
            cls = "ui-nav on" if on else "ui-nav"
            items.append(
                f'<a class="{cls}" href="{c.esc(item["href"])}"{cur}>'
                f'{icon(item["icon"], 16)}<span>{c.esc(item["label"])}</span></a>')
    return ('<aside class="ui-rail" aria-label="主导航">'
            '<div class="ui-rail-title">平台</div>'
            + "".join(items)
            + '<span class="ui-rail-grow"></span>'
              '<a class="ui-nav ui-rail-end" href="/">'
            + icon("back", 15) + "<span>回到首页</span></a></aside>")


def search_dialog() -> str:
    entries = [
        ("工作台", "/today", "设备状态、待处理事项和最近数据集"),
        ("智能问答", "/neware/ai", "只读问答、任务与报告请求确认"),
        ("工步设计", "/neware/steps", "模板工步匹配、样品电流计算与候选工步导出"),
        ("设备 · 新威", "/neware/devices/bts", "BTS 八通道"),
        ("设备 · 新威 214", "/neware/devices/bts214", "BTS 80 通道 · 45 ℃ / 60 ℃ / 低温"),
        ("数据集 · 新威 8 通道", "/neware/datasets/neware", "老设备 27-188-* 的采集数据"),
        ("数据集 · 新威 214", "/neware/datasets/neware214", "80 通道设备的归档数据（本期通常为空）"),
        ("数据集 · 东华", "/neware/datasets/donghua", "CV / EIS / LSV 目录"),
        ("生成报告", "/neware/reports/new", "选择设备与具体数据集生成报告"),
        ("报告库 · 新威", "/neware/reports", "已生成的 SOH 报告"),
        ("报告库 · 东华", "/neware/reports/donghua", "表征报告任务"),
    ]
    rows = "".join(
        f'<a class="ui-search-item" href="{c.esc(href)}" data-search="{c.esc(label + " " + desc)}">'
        f'<b>{c.esc(label)}</b><span>{c.esc(desc)}</span></a>'
        for label, href, desc in entries)
    return f"""
<div class="ui-search-mask" id="ui-search" hidden>
  <div class="ui-search-card" role="dialog" aria-modal="true" aria-labelledby="ui-search-title">
    <div class="ui-search-head">
      {icon("search", 16)}
      <input id="ui-search-q" type="search" autocomplete="off"
             placeholder="搜索页面、实验、通道" aria-label="搜索或跳转">
      <kbd>Esc</kbd>
    </div>
    <div class="ui-search-list" id="ui-search-list">
      <div class="ui-search-title" id="ui-search-title">跳转到</div>
      {rows}
    </div>
  </div>
</div>"""


def page(root: Path, title: str, body: str, active: str,
         with_sidebar: bool = True, extra_css: str = "", body_class: str = "",
         qa_tasks: bool = False) -> bytes:
    """渲染一张新页面。root 只用于服务状态，不会被修改。"""
    rail = sidebar(active, qa_tasks) if with_sidebar else ""
    shell_cls = "ui-shell" + ("" if with_sidebar else " ui-shell-focus")
    body_cls = ("ui-body " + body_class).strip()
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{c.esc(title)} · {c.esc(BRAND)}</title>
<style>{TOKENS_CSS}</style>
<link rel="stylesheet" href="/assets/ui/app.css?v={UI_VERSION}">
<style>{extra_css}</style>
</head>
<body class="{body_cls}">
{topbar(active, root)}
<div class="{shell_cls}">
{rail}
<main class="ui-main">{body}</main>
</div>
<footer class="ui-foot">
  <span>河海大学 · 电池实验室</span>
  <span>{c.esc(BRAND_FULL)}</span>
</footer>
{search_dialog()}
<div class="ui-toast" id="ui-toast" hidden role="status" aria-live="polite"></div>
<script src="/assets/ui/app.js?v={UI_VERSION}" defer></script>
</body>
</html>"""
    return doc.encode("utf-8")
