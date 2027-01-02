"""今天：真实聚合页。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .. import components as c
from .. import layout
from .. import view_models as vm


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


def _row(rec: dict) -> str:
    name = vm.dataset_name(rec)
    channel = vm.short_channel(str(rec.get("channel") or ""))
    done = bool(rec.get("upload_complete"))
    status = c.pill("已采完", "run") if done else c.pill("采集中", "warn")
    soh = rec.get("soh")
    retention = None
    if isinstance(soh, dict) and soh.get("available"):
        retention = soh.get("capacity_retention_pct")
    note = vm.retention_note(soh)
    ret_html = c.esc(_pct(retention)) + ((" " + c.tag(note)) if note else "")
    peers = rec.get("donghua_peers") or []
    if peers:
        cross = "；".join(
            f'<a href="{c.esc(peer["href"])}">{c.esc(peer["label"])}'
            f'（{c.esc("/".join(peer["types"]))}）</a>' for peer in peers)
    else:
        cross = "东华 EIS/CV 未关联（缺少共同样品/批次键）"
    return (
        f'<tr><td><a href="{c.esc(vm.dataset_href(rec))}">{c.esc(name)}</a>'
        f'<div class="today-archive"><a href="{c.esc(vm.dataset_href(rec))}">打开档案 →</a></div></td>'
        f'<td class="mono">{c.esc(channel)}</td>'
        f"<td>{status}</td>"
        f'<td class="num">{c.esc(_cycles(rec))}</td>'
        f'<td class="num">{ret_html}</td>'
        f'<td>{cross}</td>'
        f'<td class="mono">{c.esc(vm.human_ts(rec.get("collected_at")))}</td></tr>'
    )


TODAY_CSS = """
.today-ask{display:flex;align-items:center;gap:10px;margin:0 0 18px;padding:12px 14px;
  border:1px solid var(--line);border-radius:12px;background:var(--surface);box-shadow:var(--shadow-sm)}
.today-ask label{flex:none;color:var(--ink);font-size:13px;font-weight:600}
.today-actions{display:flex;flex-wrap:wrap;gap:9px}
.today-devices{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.today-devices .device-card{min-width:0}
.today-devices .device-stat{grid-column:2/4}
.today-devices .device-card.disabled{opacity:.55;cursor:not-allowed}
.today-device{min-width:0;padding:12px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
.today-device .device-card{border:0;padding:0;box-shadow:none}
.today-device .device-shortcuts{display:flex;gap:8px;margin:10px 0 0 38px;font-size:12px}
.today-device .device-shortcuts a,.today-archive a{color:var(--brand)}
.device-state{font-size:11px;font-weight:700;margin-left:7px}
.today-alerts .q-row{border-bottom:1px solid var(--line)}
@media(max-width:980px){.today-devices{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.today-devices{grid-template-columns:1fr}}
.today-ask input{flex:1;min-width:0;height:38px;padding:0 12px;border:1px solid var(--line-2);
  border-radius:8px;background:var(--surface-2);color:var(--fg);font:inherit}
.today-ask input:focus{outline:3px solid color-mix(in srgb,var(--brand) 18%,transparent);border-color:var(--brand)}
@media(max-width:600px){.today-ask{align-items:stretch;flex-wrap:wrap}.today-ask label{flex-basis:100%}.today-ask input{flex-basis:100%}}
"""


def render(root: Path, share_dir=None, donghua=None) -> bytes:
    data = vm.today(root, share_dir, donghua)
    d = data.get("donghua") or {}
    date = datetime.now().strftime("%m 月 %d 日")
    actions = (f'<span class="today-date">{c.esc(date)}</span>'
               + c.btn("188 数据集", "/neware/datasets/neware")
               + c.btn("214 数据集", "/neware/datasets/neware214"))

    metrics = (f'<div class="metric-grid today-metrics">'
               + c.metric("通道", str(data["channels"]), "路")
               + c.metric("运行", str(data["running"]), "路", "brand" if data["running"] else "")
               + c.metric("离线 / 过期", str(data["offline"]), "路", "bad" if data["offline"] else "")
               + c.metric("数据集", str(data["datasets"]), "个")
               + "</div>")

    if data["items"]:
        queue = "".join(
            f'<div class="q-row"><span class="q-dot {c.esc(item["tone"])}" aria-hidden="true"></span>'
            f'<div><div class="q-title">{c.esc(item["title"])}</div>'
            f'<div class="q-meta">{c.esc(item["meta"])}</div></div>'
            f'<a class="q-act" href="{c.esc(item["href"])}">{c.esc(item["action"])}</a></div>'
            for item in data["items"])
        queue = f'<div class="queue">{queue}</div>'
    else:
        queue = c.empty("没有需要处理的事", "通道和报告都正常。", icon_name="check")

    if data["recent"]:
        rows = "".join(_row(rec) for rec in data["recent"])
        recent = c.table(["样品 / 数据集", "通道", "状态", "电芯循环", "保持率", "东华 EIS / CV", "采集时间"], rows)
    else:
        recent = c.empty("还没有样品数据", "采集器写入第一条 manifest 后，这里会出现。",
                         action=(c.btn("188 数据集", "/neware/datasets/neware")
                                 + c.btn("214 数据集", "/neware/datasets/neware214")), icon_name="folder")

    device_cards = []
    for device in data.get("devices") or []:
        state = (f'<span class="device-state" data-tone="{c.esc(device.get("tone") or "muted")}">'
                 f'{c.esc(device.get("state") or "状态未知")}</span>')
        card = (f'<a class="device-card" href="{c.esc(device["href"])}">'
                f'<span class="device-ico">{c.icon("device", 18)}</span>'
                f'<span><span class="device-name">{c.esc(device["name"])}{state}</span>'
                f'<span class="device-meta">{c.esc(device["kind"])}</span></span>'
                f'<span class="device-stat">{c.esc(device["stat"])}</span>'
                f'<span class="arrow">{c.icon("chevron", 14)}</span></a>')
        shortcuts = "".join(f'<a href="{c.esc(a["href"])}">{c.esc(a["label"])}</a>'
                            for a in device.get("shortcuts", []))
        device_cards.append(f'<div class="today-device">{card}<div class="device-shortcuts">{shortcuts}</div></div>')
    devices = '<div class="today-devices">' + "".join(device_cards) + '</div>'

    if data.get("alerts"):
        alert_rows = "".join(
            f'<div class="q-row"><span class="q-dot {c.esc(item["tone"])}" aria-hidden="true"></span>'
            f'<div><div class="q-title">{c.esc(item["title"])}</div>'
            f'<div class="q-meta">{c.esc(item["meta"])}</div></div>'
            f'<a class="q-act" href="{c.esc(item["href"])}">{c.esc(item["action"])}</a></div>'
            for item in data["alerts"])
        exceptions = '<div class="queue today-alerts">' + alert_rows + '</div>'
    else:
        exceptions = c.empty("没有设备异常", "当前快照没有报告离线或暂停通道。", icon_name="check")

    body = f"""
{c.page_head("实验室总览", "设备状态、待处理事项和最近数据集", actions)}
<form class="today-ask" action="/neware/ai" method="get">
  <label for="today-question">向 AI 助手提问</label>
  <input id="today-question" name="q" type="text" maxlength="1200" autocomplete="off"
         placeholder="例如：现在有哪些真实数据集可以分析？">
  <button class="btn primary" type="submit">继续提问</button>
</form>
<section class="block today-quick">
  <div class="section-head"><h2>快捷操作</h2></div>
  <div class="today-actions">{c.btn("智能问答", "/neware/ai", "primary")}
    {c.btn("工步设计", "/neware/steps")}
    {c.btn("生成报告", "/neware/reports/new")}
    {c.btn("报告库", "/neware/reports")}
  </div>
</section>
{metrics}
<section class="block">
  <div class="section-head"><h2>设备状态</h2><span class="count">{len(data.get("devices") or [])} 台</span></div>
  {devices}
</section>
<section class="block">
  <div class="section-head"><h2>待处理异常</h2><span class="count">{len(data.get("alerts") or [])} 项</span></div>
  {exceptions}
</section>
<section class="block">
  <div class="section-head"><h2>需要你处理</h2><span class="count">{len(data["items"])} 件</span></div>
  {queue}
</section>
<section class="block">
  <div class="section-head"><h2>最近样品</h2>
    <div class="section-tail"><span class="count">最近 {len(data["recent"])} 条</span>
      <a class="btn ghost" href="/neware/datasets/neware">188 数据集</a>
      <a class="btn ghost" href="/neware/datasets/neware214">214 数据集</a></div>
  </div>
  {recent}
</section>"""
    return layout.page(root, "实验室总览", body, "/today", extra_css=TODAY_CSS)
