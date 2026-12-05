"""八通道看板嵌入页（从 ui_ai.py 原样抽出）。"""
from __future__ import annotations

import re
from pathlib import Path

import paths

from .css import GRID_EMBED_CSS
from .shell import shell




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

