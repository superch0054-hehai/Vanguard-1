"""实验列表：从 manifest + start_params 轻量派生。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout
from .. import view_models as vm


def _pct(value) -> str:
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "—"


def render(root: Path, share_dir=None) -> bytes:
    items = vm.derive_experiments(root)
    if items:
        rows = []
        for exp in items:
            tag = c.tag("单样本") if exp["sample_count"] == 1 else c.tag(f'{exp["sample_count"]} 样本')
            rows.append(
                f'<tr><td><a href="{c.esc(exp["href"])}">{c.esc(exp["name"])}</a> {tag}</td>'
                f'<td class="num">{exp["sample_count"]}</td>'
                f'<td class="mono">{c.esc(" ".join(exp["channels"]) or "—")}</td>'
                f'<td>{c.pill(exp["state"], exp["tone"])}</td>'
                f'<td class="num">{exp["cycles"] or "—"}</td>'
                f'<td class="num">{c.esc(_pct(exp["retention"]))}'
                f'{((" " + c.tag(exp["retention_note"])) if exp.get("retention_note") else "")}</td>'
                f'<td class="mono">{c.esc(vm.human_ts(exp["latest"]))}</td></tr>')
        table = c.table(["实验", "样本", "通道", "状态", "圈数", "保持率", "最近采集"],
                        "".join(rows))
        body_main = table
    else:
        body_main = c.empty("还没有实验", "采集到第一条数据后，这里会按批次或单样本列出。",
                            action=c.btn("看数据集", "/neware/datasets/neware"), icon_name="flask")

    actions = c.btn("全部数据集", "/neware/datasets/neware") + c.btn("去设备", "/neware/devices/bts", "primary")
    body = f"""
{c.page_head("实验", "有批次的按批次聚合，没有批次的按单样本列出", actions)}
<div class="section-head"><h2>全部实验</h2><span class="count">{len(items)} 个</span></div>
{body_main}"""
    return layout.page(root, "实验", body, "/neware/experiments")
