"""设备 / 新威：把原八通道看板嵌进统一外壳。"""

from __future__ import annotations

import re
from pathlib import Path

from .. import layout
from ..css import GRID_EMBED_CSS


EMBED_CSS = """
.gridpage.grid-embed{background:#f1f5f9;color:#1e293b;border:1px solid var(--line);
  border-radius:var(--r);padding:18px 20px;margin:0}
.gridpage.grid-embed .shell{max-width:none;margin:0;padding:0 0 8px}
.gridpage.grid-embed header{padding-bottom:18px}
.gridpage.grid-embed h1{font-size:26px}
@media(max-width:720px){.gridpage.grid-embed{padding:14px 12px}}
"""


def render(root: Path) -> bytes:
    import paths

    source = (paths.ASSETS_DIR / "battery_grid_web.html").read_text(encoding="utf-8")
    style = re.search(r"<style>(.*?)</style>", source, re.S)
    body = re.search(r"<body[^>]*>(.*?)</body>", source, re.S)
    if style is None or body is None:
        raise ValueError("battery_grid_web.html 缺少 <style> 或 <body>")
    css = style.group(1) + GRID_EMBED_CSS + EMBED_CSS
    page = f"<div class='gridpage grid-embed'>{body.group(1)}</div>"
    return layout.page(root, "新威 · 运行台", page, "/neware/devices/bts", extra_css=css)
