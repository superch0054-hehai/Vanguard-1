"""数据集 / 新威 214（80 通道）：独立板块，只列 214 的采集数据。

本期 214 是 `collect=none`（只实时看、不建桶），所以正常情况下这里**是空的**；
S2 打开白名单建桶后，这里才会出现数据。空状态要把这句话说清楚，
免得有人以为坏了。
"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout
from .. import view_models as vm

INSTRUMENT_ID = "neware_bts_214"


def _pct(value) -> str:
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "—"


def _cycles(rec: dict) -> str:
    soh = rec.get("soh")
    if isinstance(soh, dict):
        try:
            return str(int(soh.get("cycle_count") or 0))
        except (TypeError, ValueError):
            pass
    return "—"


def render(root: Path, share_dir=None) -> bytes:
    rows_data = sorted(vm.manifest_for(root, INSTRUMENT_ID),
                       key=lambda r: str(r.get("collected_at") or ""), reverse=True)
    if rows_data:
        rows = []
        for rec in rows_data:
            rec = {**rec, "soh": vm.soh_for(root, rec)}
            soh = rec.get("soh")
            retention = None
            if isinstance(soh, dict) and soh.get("available"):
                retention = soh.get("capacity_retention_pct")
            note = vm.retention_note(soh)
            ret = c.esc(_pct(retention)) + ((" " + c.tag(note)) if note else "")
            status = (c.pill("已采完", "run") if rec.get("upload_complete")
                      else c.pill("采集中", "warn"))
            rows.append(
                f'<tr><td><a href="{c.esc(vm.dataset_href(rec))}">{c.esc(vm.dataset_name(rec))}</a></td>'
                f'<td class="mono">{c.esc(vm.short_channel(str(rec.get("channel") or "")))}</td>'
                f'<td class="mono">{c.esc(rec.get("testid") or "—")}</td>'
                f"<td>{status}</td>"
                f'<td class="num">{c.esc(_cycles(rec))}</td>'
                f'<td class="num">{ret}</td>'
                f'<td class="mono">{c.esc(vm.human_ts(rec.get("collected_at")))}</td>'
                f'<td>{c.btn("分析 →", vm.analysis_href(rec), "ghost")}</td></tr>')
        table = c.table(["数据集", "通道", "测试号", "状态", "圈数", "保持率", "采集时间", "操作"],
                        "".join(rows))
        empty_note = ""
    else:
        table = c.empty(
            "214 本期没有数据集",
            "这台设备现在只做实时显示（80 路看板），**不下载数据、不建桶**。"
            "S2 打开白名单建桶之后，指定的通道才会出现在这里。",
            c.btn("去看板", "/neware/devices/bts214", "primary"), "folder")
        empty_note = ('<p class="muted">说明：实时数据仍然每秒在更新，只是没有落到数据集里；'
                      '要归档某几路请找平台方把它们加进白名单。</p>')

    actions = c.btn("去看板", "/neware/devices/bts214", "primary")
    body = f"""
{c.page_head("数据集 · 新威 214", "只读界面：80 通道设备（27-214-*）的归档数据；本期 collect=none，通常为空", actions)}
<div class="section-head"><h2>全部数据集</h2><span class="count">{len(rows_data)} 个</span></div>
{table}{empty_note}"""
    return layout.page(root, "数据集 · 新威 214", body, "/neware/datasets/neware214")
