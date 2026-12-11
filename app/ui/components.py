"""通用 HTML 片段。所有数据字符串必须经过 esc()。"""

from __future__ import annotations

import html

from .icons import icon


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def btn(label: str, href: str | None = None, kind: str = "", icon_name: str = "",
        attrs: str = "") -> str:
    """按钮或链接。kind: primary / ghost / danger。"""
    klass = "btn" + ((" " + kind) if kind else "")
    body = (icon(icon_name, 15) if icon_name else "") + f"<span>{esc(label)}</span>"
    if href:
        return f'<a class="{klass}" href="{esc(href)}"{(" " + attrs) if attrs else ""}>{body}</a>'
    return (f'<button class="{klass}" type="button"{(" " + attrs) if attrs else ""}>'
            f"{body}</button>")


def pill(text: str, tone: str = "", dot: bool = True) -> str:
    """状态药丸。tone: run / warn / bad / brand。"""
    klass = "pill" + ((" " + tone) if tone else "")
    dot_html = '<span class="pdot"></span>' if dot else ""
    return f'<span class="{klass}">{dot_html}{esc(text)}</span>'


def page_head(title: str, sub: str = "", actions: str = "") -> str:
    sub_html = f'<p class="sub">{sub}</p>' if sub else ""
    act_html = f'<div class="page-actions">{actions}</div>' if actions else ""
    return (f'<header class="page-head"><div><h1>{esc(title)}</h1>{sub_html}</div>'
            f"{act_html}</header>")


def section_head(title: str, count: str = "", actions: str = "") -> str:
    count_html = f'<span class="count">{esc(count)}</span>' if count else ""
    act_html = f'<div class="section-actions">{actions}</div>' if actions else ""
    return (f'<div class="section-head"><h2>{esc(title)}</h2>'
            f'<div class="section-tail">{count_html}{act_html}</div></div>')


def metric(label: str, value: str, unit: str = "", tone: str = "") -> str:
    klass = "metric" + ((" " + tone) if tone else "")
    unit_html = f'<span class="unit">{esc(unit)}</span>' if unit else ""
    return (f'<div class="{klass}"><span class="metric-k">{esc(label)}</span>'
            f'<b class="metric-v">{esc(value)}{unit_html}</b></div>')


# 空态线稿（定调：空态要有一张图领读，不只是一个小图标）。
# 线条走 currentColor（钴蓝），徽标底色走 --surface，重音一笔用湖泊黄 / 成功绿。
_ART_OPEN = ('<svg viewBox="0 0 120 84" width="120" height="84" fill="none" '
             'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
             'stroke-linejoin="round" aria-hidden="true">')
_EMPTY_ART = {
    "doc": _ART_OPEN
           + '<rect x="26" y="8" width="68" height="64" rx="8"/>'
           + '<path d="M38 26h44M38 38h44M38 50h28"/>'
           + '<circle class="badge" cx="94" cy="68" r="10"/>'
           + '<path class="accent" d="M89 68h10" stroke-width="2.4"/></svg>',
    "tray": _ART_OPEN
            + '<path d="M20 36h80v28a8 8 0 0 1-8 8H28a8 8 0 0 1-8-8z"/>'
            + '<path d="M20 36l10-18h60l10 18"/>'
            + '<path d="M46 54h28" stroke-dasharray="4 6" opacity=".55"/>'
            + '<circle class="badge" cx="96" cy="26" r="9"/>'
            + '<path class="accent" d="M92 26h8" stroke-width="2.4"/></svg>',
    "check": _ART_OPEN
             + '<circle cx="60" cy="42" r="24"/>'
             + '<path class="good" d="M49 42l8 8 15-17" stroke-width="2.6"/></svg>',
}


def empty(title: str, text: str = "", action: str = "", icon_name: str = "") -> str:
    """空态：线稿图 + 标题 + 说明 + 可选动作。

    icon_name 现在只用来挑线稿：report / doc → 文档；check → 对勾；其余 → 托盘。
    """
    kind = {"report": "doc", "doc": "doc", "check": "check"}.get(icon_name, "tray")
    art = f'<div class="empty-art">{_EMPTY_ART[kind]}</div>'
    text_html = f'<p>{esc(text)}</p>' if text else ""
    act_html = f'<div class="empty-act">{action}</div>' if action else ""
    return (f'<div class="empty">{art}<b>{esc(title)}</b>{text_html}{act_html}</div>')


def card(body: str, cls: str = "") -> str:
    klass = "card" + ((" " + cls) if cls else "")
    return f'<section class="{klass}">{body}</section>'


def table(headers: list[str], rows: str, cls: str = "") -> str:
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    klass = "data-table" + ((" " + cls) if cls else "")
    return (f'<div class="table-wrap"><table class="{klass}">'
            f"<thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>")


def crumbs(items: list[tuple[str, str] | str]) -> str:
    parts = []
    for i, item in enumerate(items):
        if isinstance(item, tuple):
            label, href = item
            parts.append(f'<a href="{esc(href)}">{esc(label)}</a>')
        else:
            parts.append(f'<span>{esc(item)}</span>')
        if i < len(items) - 1:
            parts.append('<span class="sep">/</span>')
    return '<nav class="crumbs" aria-label="面包屑">' + "".join(parts) + "</nav>"


def tag(text: str, tone: str = "") -> str:
    klass = "tag" + ((" " + tone) if tone else "")
    return f'<span class="{klass}">{esc(text)}</span>'
