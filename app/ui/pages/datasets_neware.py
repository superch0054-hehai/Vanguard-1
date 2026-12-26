"""数据集 / 新威 8 通道：只列老设备（27-188-*）的采集数据。

214 的数据集在 `/neware/datasets/neware214`（独立板块），两边不混。
"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout
from .. import view_models as vm

INSTRUMENT_ID = "neware_bts_188"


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


def render(root: Path, share_dir=None, state: str = "") -> bytes:
    state = str(state or "").strip().lower()
    if state not in ("finished", "running"):
        state = "all"
    all_rows = sorted(vm.all_records(root, INSTRUMENT_ID),
                      key=lambda r: str(r.get("collected_at") or ""), reverse=True)
    finished_n = sum(1 for r in all_rows if r.get("upload_complete"))
    running_n = len(all_rows) - finished_n
    if state == "finished":
        rows_data = [r for r in all_rows if r.get("upload_complete")]
    elif state == "running":
        rows_data = [r for r in all_rows if not r.get("upload_complete")]
    else:
        rows_data = all_rows
    filt = (c.btn(f"全部 {len(all_rows)}", "/neware/datasets/neware",
                  "primary" if state == "all" else "ghost")
            + c.btn(f"已采完 {finished_n}", "/neware/datasets/neware?state=finished",
                    "primary" if state == "finished" else "ghost")
            + c.btn(f"采集中 {running_n}", "/neware/datasets/neware?state=running",
                    "primary" if state == "running" else "ghost"))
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
            status = c.pill("已采完", "run") if rec.get("upload_complete") else c.pill("采集中", "warn")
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
    else:
        table = c.empty("还没有数据集", "采集器写入第一条 manifest 后，这里会出现。",
                        c.btn("去设备", "/neware/devices/bts"), "folder")

    actions = (c.btn("分析工作台", "/neware/analysis", attrs='target="_blank" rel="noopener"')
               + c.btn("去设备", "/neware/devices/bts", "primary"))
    body = f"""
{c.page_head("数据集 · 新威 8 通道", "只读界面：老设备（27-188-*）的采集数据只读，不会对测试机发命令；点一行看逐圈曲线和工步", actions)}
{c.section_head("全部数据集", f"{len(rows_data)} 个", filt)}
{table}"""
    return layout.page(root, "数据集 · 新威 8 通道", body, "/neware/datasets/neware")
