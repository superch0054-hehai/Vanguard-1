"""报告 / 东华：列出 8095 的表征报告任务。"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from .. import components as c
from .. import layout


def _status(value) -> str:
    s = str(value or "").lower()
    if s == "done":
        return c.pill("已完成", "run")
    if s in ("running", "queued"):
        return c.pill("运行中" if s == "running" else "排队中", "warn")
    if s in ("failed", "error"):
        return c.pill("失败", "bad")
    return c.pill(value or "—")


def render(root: Path, online: bool, jobs=None) -> bytes:
    actions = c.btn("去运行台", "/neware/devices/dh", "primary")
    head = c.page_head("报告", "东华 · 表征报告任务，只读", actions)
    if not online:
        body = head + c.empty("东华服务未启动", "在盒子上启动 8095 后刷新本页。",
                              icon_name="report")
    elif not jobs:
        body = head + c.empty("还没有报告任务", "在东华运行台里生成一份表征报告。",
                              c.btn("去运行台", "/neware/devices/dh"), "report")
    else:
        rows = []
        for job in jobs:
            jid = str(job.get("id") or "")
            name = job.get("dataset_name") or job.get("dataset_id") or "—"
            if job.get("status") == "done" and jid:
                op = (f'<a class="btn ghost" target="_blank" rel="noopener" '
                      f'href="/donghua/workbench/api/jobs/{c.esc(quote(jid, safe=""))}/report">'
                      f"打开报告</a>")
            else:
                op = '<span class="muted">—</span>'
            rows.append(
                f'<tr><td><b>{c.esc(name)}</b><br>'
                f'<span class="muted mono" style="font-size:10px">{c.esc(jid or "—")}</span></td>'
                f'<td class="mono">{c.esc(job.get("created") or "—")}</td>'
                f'<td>{_status(job.get("status"))}</td><td>{op}</td></tr>')
        body = (head + '<div class="section-head"><h2>全部任务</h2>'
                f'<span class="count">{len(jobs)} 个</span></div>'
                + c.table(["数据集 / 任务", "创建时间", "状态", "操作"], "".join(rows)))
    return layout.page(root, "报告 · 东华", body, "/neware/reports/donghua")
