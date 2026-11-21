"""内联 SVG 图标。统一 16x16，stroke=currentColor，不引外部图标库。"""

_ICONS = {
    "today": '<circle cx="8" cy="8" r="5.2"/><path d="M8 4.6v3.8l2.2 1.4"/>',
    "chat": '<path d="M3 3h10v7H7l-4 3z"/><path d="M6 6h4M6 8h2"/>',
    "flask": ('<path d="M6 2h4v4l3 6a1.4 1.4 0 0 1-1.3 2H4.3A1.4 1.4 0 0 1 3 12l3-6z"/>'
              '<path d="M5.2 10h5.6"/>'),
    "grid": ('<rect x="2.5" y="2.5" width="4.5" height="4.5" rx="1"/>'
             '<rect x="9" y="2.5" width="4.5" height="4.5" rx="1"/>'
             '<rect x="2.5" y="9" width="4.5" height="4.5" rx="1"/>'
             '<rect x="9" y="9" width="4.5" height="4.5" rx="1"/>'),
    "report": '<path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3"/><path d="M6 8h4M6 11h4"/>',
    "search": '<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5L13 13"/>',
    "chevron": '<path d="M6 3l5 5-5 5"/>',
    "back": '<path d="M13 8H4"/><path d="M7 5L4 8l3 3"/>',
    "plus": '<path d="M8 3v10M3 8h10"/>',
    "refresh": '<path d="M13 8a5 5 0 1 1-1.6-3.7"/><path d="M13 3v2.5h-2.5"/>',
    "play": '<path d="M5.5 3.5l7 4.5-7 4.5z"/>',
    "stop": '<rect x="4" y="4" width="8" height="8" rx="1"/>',
    "pause": '<path d="M6 4v8M10 4v8"/>',
    "more": '<circle cx="3.5" cy="8" r=".9" fill="currentColor" stroke="none"/>'
            '<circle cx="8" cy="8" r=".9" fill="currentColor" stroke="none"/>'
            '<circle cx="12.5" cy="8" r=".9" fill="currentColor" stroke="none"/>',
    "alert": '<path d="M8 2.5l5.5 9.5h-11z"/><path d="M8 6v3.2"/><circle cx="8" cy="11.4" r=".7" fill="currentColor" stroke="none"/>',
    "check": '<path d="M3.5 8.5l3 3 6-7"/>',
    "device": '<rect x="2" y="3" width="12" height="8" rx="1.5"/><path d="M6 13h4M8 11v2"/>',
    "folder": '<path d="M2 4h4l1.5 2H14v7H2z"/>',
    "clock": '<circle cx="8" cy="8" r="5.2"/><path d="M8 4.8v3.5l2.2 1.3"/>',
    "bolt": '<path d="M9 2L4 9h3l-1 5 6-8H9z"/>',
    "arrow": '<path d="M3 8h9"/><path d="M9 5l3 3-3 3"/>',
}


def icon(name: str, size: int = 16, cls: str = "") -> str:
    """返回一个内联 SVG；未知名字返回空串，不抛异常。"""
    body = _ICONS.get(name, "")
    if not body:
        return ""
    klass = "ui-i" + ((" " + cls) if cls else "")
    return (f'<svg class="{klass}" viewBox="0 0 16 16" width="{int(size)}" '
            f'height="{int(size)}" fill="none" stroke="currentColor" '
            f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" '
            f'aria-hidden="true">{body}</svg>')
