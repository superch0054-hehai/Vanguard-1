"""设备 / 新威 214（80 通道）：同一份看板 HTML，注入分组配置后套统一外壳。

★ 不复制看板代码：`<style>` / `<body>` 仍从 `assets/battery_grid_web.html` 取，
   与 `device_bts.py` 走同一个文件；本模块只负责注入 `window.__GRID_CONFIG__`。
★ 通道清单**不在这里硬编码**：`app/instruments.py` 的 `load_registry` + `groups`
   是唯一出处（声明式推导，连上设备后再核对）。
★ 214 页只读：`control: false` —— 页面不绑定右键菜单、不渲染控制按钮。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .. import layout
from .device_bts import EMBED_CSS
from ..css import GRID_EMBED_CSS

INSTRUMENT_ID = "neware_bts_214"


def _group_hint(spec, rows) -> str:
    """页副标题：分区页要说清“按什么分、每组多少路”。"""
    if not spec.zones:
        return f"按 {len(rows)} 个单元分组"
    parts = [f"{label} {len(channels)} 路"
             for (label, _), (_, channels) in zip(spec.zones, rows)]
    return "按温度分区（" + " · ".join(parts) + "）"


def _grid_config() -> dict:
    import paths
    from instruments import display_groups, load_registry

    registry = Path(paths.CONFIG_DIR) / "devices.json"
    specs = load_registry(registry)
    spec = next((s for s in specs if s.instrument_id == INSTRUMENT_ID), None)
    if spec is None:
        raise ValueError(f"设备注册表 {registry} 里没有 {INSTRUMENT_ID}")
    rows = display_groups(spec)
    return {
        "instrument": INSTRUMENT_ID,
        "refreshMs": 2000,
        "control": False,
        "groupHint": _group_hint(spec, rows),
        "groups": [{"name": name, "channels": list(channels)}
                   for name, channels in rows],
    }


def render(root: Path) -> bytes:
    import paths

    source = (paths.ASSETS_DIR / "battery_grid_web.html").read_text(encoding="utf-8")
    style = re.search(r"<style>(.*?)</style>", source, re.S)
    body = re.search(r"<body[^>]*>(.*?)</body>", source, re.S)
    if style is None or body is None:
        raise ValueError("battery_grid_web.html 缺少 <style> 或 <body>")
    cfg = json.dumps(_grid_config(), ensure_ascii=False).replace("<", "\\u003c")
    inject = f"<script>window.__GRID_CONFIG__ = {cfg};</script>"
    css = style.group(1) + GRID_EMBED_CSS + EMBED_CSS
    page = f"<div class='gridpage grid-embed'>{inject}{body.group(1)}</div>"
    return layout.page(root, "新威 214 · 运行台", page,
                       "/neware/devices/bts214", extra_css=css)
