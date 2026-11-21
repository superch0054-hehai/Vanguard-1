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


def empty(title: str, text: str = "", action: str = "", icon_name: str = "") -> str:
    ico = f'<div class="empty-ico">{icon(icon_name or "folder", 22)}</div>' if icon_name else ""
    text_html = f'<p>{esc(text)}</p>' if text else ""
    act_html = f'<div class="empty-act">{action}</div>' if action else ""
    return (f'<div class="empty">{ico}<b>{esc(title)}</b>{text_html}{act_html}</div>')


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
