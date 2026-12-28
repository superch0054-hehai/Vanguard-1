"""数据集 / 东华：电化学表征实验列表（本地只读，来自采集 PC 的只读拉取）。

数据来源：``donghua_store.list_experiments`` + ``donghua_store.sync_status``；
只读本地数据目录，不依赖外部东华服务，也不触发任何写操作。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

import donghua_store as store

from .. import components as c
from .. import layout

KNOWN_STATES = ("all", "ready", "incomplete")
STATUS_META = {
    "ready": ("已解析", "run"),
    "provisional": ("解析中", "warn"),
    "incomplete": ("数据不完整", "bad"),
}
TYPE_LABEL = {"EIS": "EIS", "CV": "CV", "LSV": "LSV"}


def _types_text(value) -> str:
    values = value if isinstance(value, list) else []
    out = []
    for item in values:
        text = str(item or "").strip()
        if not text:
            continue
        if text.lower() == "unknown":
            label = "未知"
        else:
            label = TYPE_LABEL.get(text, text)
        if label not in out:
            out.append(label)
    return " / ".join(out) if out else "—"


def _channel_text(row: dict) -> str:
    channel = row.get("channel")
    if isinstance(channel, dict):
        text = str(channel.get("source_channel_text") or "").strip()
        if text:
            return text
    return "—"


def _points_text(value) -> str:
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "—"


def _sync_warning(status: dict) -> str:
    """最近一次同步是否失败；返回原因摘要（空串表示没有失败）。"""
    errors = status.get("errors")
    errors = errors if isinstance(errors, list) else []
    if errors:
        first = errors[0]
        reason = str(first if first is not None else "").strip()
        reason = " ".join(reason.split())
        if len(reason) > 120:
            reason = reason[:119] + "…"
        return reason or "同步返回了错误"
    last_ok = status.get("last_ok_at")
    last_scan = status.get("last_scan_at")
    if last_scan and not last_ok:
        return "上次扫描未成功完成"
    if last_scan and last_ok and str(last_scan) > str(last_ok):
        return "上次扫描失败（未更新成功时间）"
    return ""


def _sync_meta(status: dict) -> str:
    last_ok = status.get("last_ok_at")
    sync_text = f"最近同步 {layout.human_ts(last_ok)}" if last_ok else "尚未同步"
    return (f'<p class="muted meta-sm">{c.esc(sync_text)} · '
            "文件时间仅溯源，实验时间未知</p>")


def _row_html(row: dict) -> str:
    experiment_id = str(row.get("experiment_id") or "")
    label = str(row.get("label") or "—")
    status_value = str(row.get("status") or "")
    status_text, status_tone = STATUS_META.get(status_value, ("未知", ""))
    synced_at = row.get("synced_at")
    sync_text = layout.human_ts(synced_at) if synced_at else "—"
    href = "/neware/analysis/donghua?exp=" + quote(experiment_id, safe="")
    return (
        f'<tr><td><b>{c.esc(label)}</b></td>'
        f'<td>{c.esc(_types_text(row.get("types")))}</td>'
        f'<td class="mono">{c.esc(_channel_text(row))}</td>'
        f'<td>{c.pill(status_text, status_tone)}</td>'
        f'<td class="num">{c.esc(_points_text(row.get("points")))}</td>'
        f'<td class="mono">{c.esc(sync_text)}</td>'
        f'<td>{c.btn("分析 →", href, "ghost")}</td></tr>'
    )


def render(root: Path, state: str = "") -> bytes:
    root = Path(root)
    state = str(state or "").strip().lower()
    if state not in KNOWN_STATES:
        state = "all"

    try:
        all_rows = store.list_experiments(root)
    except Exception:  # noqa: BLE001 - 页面降级为空列表，不 500
        all_rows = []
    all_rows = [row for row in all_rows if isinstance(row, dict)]
    try:
        sync_status = store.sync_status(root)
    except Exception:  # noqa: BLE001 - 状态条缺失不影响列表
        sync_status = {}
    if not isinstance(sync_status, dict):
        sync_status = {}

    ready_n = sum(1 for row in all_rows if str(row.get("status")) == "ready")
    incomplete_n = sum(1 for row in all_rows if str(row.get("status")) == "incomplete")
    if state == "ready":
        rows_data = [row for row in all_rows if str(row.get("status")) == "ready"]
    elif state == "incomplete":
        rows_data = [row for row in all_rows if str(row.get("status")) == "incomplete"]
    else:
        rows_data = all_rows

    filt = (
        c.btn(f"全部 {len(all_rows)}", "/neware/datasets/donghua?state=all",
              "primary" if state == "all" else "ghost")
        + c.btn(f"可用 {ready_n}", "/neware/datasets/donghua?state=ready",
                "primary" if state == "ready" else "ghost")
        + c.btn(f"数据不完整 {incomplete_n}", "/neware/datasets/donghua?state=incomplete",
                "primary" if state == "incomplete" else "ghost")
    )

    warning = _sync_warning(sync_status)
    warning_html = ""
    if warning:
        warning_html = (
            '<div class="block"><div class="card" role="alert">'
            f'<b class="bad">最近同步失败：</b>{c.esc(warning)}'
            "</div></div>"
        )

    if rows_data:
        table = c.table(
            ["数据集", "类型", "通道", "状态", "点数", "同步时间", "操作"],
            "".join(_row_html(row) for row in rows_data),
        )
    elif not all_rows:
        table = c.empty(
            "盒子上执行一次同步后出现",
            "还没有东华数据集。在盒子上执行 bash scripts/dh_sync.sh 后刷新本页。",
            icon_name="folder",
        )
    else:
        table = c.empty("这个筛选下没有数据集", "换一个筛选条件看看。", icon_name="folder")

    actions = c.btn("刷新同步状态", f"/neware/datasets/donghua?state={state}", "ghost")
    body = f"""
{c.page_head("数据集 · 东华", "电化学表征 · 来自采集 PC 的只读拉取", actions)}
{warning_html}
{_sync_meta(sync_status)}
{c.section_head("全部数据集", f"{len(rows_data)} 个", filt)}
{table}"""
    return layout.page(root, "数据集 · 东华", body, "/neware/datasets/donghua")
