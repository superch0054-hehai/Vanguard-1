"""数据集 / 东华：表征实验目录列表。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout


def _size(value) -> str:
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return "—"


def render(root: Path, online: bool, catalog=None, datasets=None) -> bytes:
    catalog = catalog or {}
    summary = catalog.get("summary") or {}
    datasets = datasets if isinstance(datasets, list) else []
    actions = (c.btn("打开东华控制台", "/donghua", attrs='target="_blank" rel="noopener"')
               + c.btn("去运行台", "/neware/devices/dh", "primary"))
    head = c.page_head("数据集 · 东华", "CV / EIS / LSV 实验目录", actions)

    if not online:
        body = head + c.empty("东华服务未启动", "在盒子上启动 8095 后刷新本页。",
                              icon_name="flask")
    elif not datasets:
        body = head + c.empty("还没有东华数据集", "在东华控制台新建或扫描实验目录。",
                              c.btn("打开东华控制台", "/donghua", attrs='target="_blank" rel="noopener"'), "folder")
    else:
        rows = "".join(
            f'<tr><td><b>{c.esc(d.get("name") or "—")}</b></td>'
            f'<td class="mono">{c.esc(d.get("id") or "—")}</td>'
            f'<td class="num">{int(d.get("files") or 0)}</td>'
            f'<td class="num">{c.esc(_size(d.get("bytes")))}</td>'
            f'<td>{"已缓存" if d.get("raw_cached") else "未缓存"}</td></tr>'
            for d in datasets)
        scanned = summary.get("scanned_at") or "—"
        meta = (f'扫描于 {c.esc(scanned)} · {int(summary.get("files") or 0)} 个文件 / '
                f'{int(summary.get("roots") or 0)} 个实验目录')
        body = (head + f'<p class="muted" style="font-size:11px">{meta}</p>'
                + f'<div class="section-head"><h2>实验目录</h2>'
                  f'<span class="count">{len(datasets)} 个</span></div>'
                + c.table(["数据集", "ID", "文件", "大小", "原始缓存"], rows))
    return layout.page(root, "数据集 · 东华", body, "/neware/datasets/donghua")
