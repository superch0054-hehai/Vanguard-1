"""报告库：只读列出已生成的 SOH 报告。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout
from .. import view_models as vm


def render(root: Path, share_dir=None) -> bytes:
    items = vm.reports(root, share_dir)
    if items:
        rows = []
        for item in items:
            sep = "&" if "?" in item["link"] else "?"
            dl = item["link"] + sep + "dl=1"
            rows.append(
                f'<tr><td class="report-name">{c.esc(item["name"])}</td>'
                f'<td class="mono">{c.esc(item["mtime"])}</td>'
                f'<td class="report-ops"><a class="btn ghost" href="{c.esc(item["link"])}" '
                f'target="_blank" rel="noopener">打开</a>'
                f'<a class="btn ghost" href="{c.esc(dl)}">下载</a></td></tr>')
        table = c.table(["文件", "生成时间", "操作"], "".join(rows))
        body_main = table
    else:
        body_main = c.empty("还没有报告", "去「生成报告」选择设备与具体数据集后，这里会出现。",
                            action=c.btn("生成报告", "/neware/reports/new", "primary"),
                            icon_name="report")

    body = f"""
{c.page_head("报告", "新威 · 已生成的 SOH 报告，只读", c.btn("生成报告", "/neware/reports/new", "primary"))}
<div class="section-head"><h2>全部报告</h2><span class="count">{len(items)} 份</span></div>
{body_main}"""
    return layout.page(root, "报告库", body, "/neware/reports")
