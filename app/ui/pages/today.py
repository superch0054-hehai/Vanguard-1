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
    return (
        f'<tr><td><a href="{c.esc(vm.dataset_href(rec))}">{c.esc(name)}</a></td>'
        f'<td class="mono">{c.esc(channel)}</td>'
        f"<td>{status}</td>"
        f'<td class="num">{c.esc(_cycles(rec))}</td>'
        f'<td class="num">{ret_html}</td>'
        f'<td class="mono">{c.esc(vm.human_ts(rec.get("collected_at")))}</td></tr>'
    )


TODAY_CSS = """
.today-ask{display:flex;align-items:center;gap:10px;margin:0 0 18px;padding:12px 14px;
  border:1px solid var(--line);border-radius:12px;background:var(--surface);box-shadow:var(--shadow-sm)}
.today-ask label{flex:none;color:var(--ink);font-size:13px;font-weight:600}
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
               + c.btn("全部数据集", "/neware/datasets/neware"))

    metrics = (f'<div class="metric-grid today-metrics">'
               + c.metric("通道", "8", "路")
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
        recent = c.table(["数据集", "通道", "状态", "圈数", "保持率", "采集时间"], rows)
    else:
        recent = c.empty("还没有数据集", "采集器写入第一条 manifest 后，这里会出现。",
                         action=c.btn("看采集说明", "/neware/datasets/neware"), icon_name="folder")

    bts_meta = f'{data["running"]} 运行 · {data["offline"]} 离线'
    dh_online = bool(d.get("online"))
    dh_meta = (f'{int(d.get("roots") or 0)} 个实验目录' if dh_online else "服务未启动")
    live214 = vm.snapshots(root, "neware_bts_214")
    if live214:
        run214 = sum(row.get("status") == "running" for row in live214)
        offline214 = sum(row.get("status") == "offline" for row in live214)
        bts214_meta = f'{run214} 运行 · {offline214} 离线'
    else:
        bts214_meta = "暂无实时快照"
    devices = f"""
<div class="today-devices">
  <a class="device-card" href="/neware/devices/bts">
    <span class="device-ico">{c.icon("device", 18)}</span>
    <span><span class="device-name">BTS 测试柜</span><span class="device-meta">八通道循环测试</span></span>
    <span class="device-stat">{c.esc(bts_meta)}</span>
    <span class="arrow">{c.icon("chevron", 14)}</span>
  </a>
  <a class="device-card" href="/neware/devices/bts214">
    <span class="device-ico">{c.icon("device", 18)}</span>
    <span><span class="device-name">新威 214</span><span class="device-meta">80 通道 · 高低温分区</span></span>
    <span class="device-stat">{c.esc(bts214_meta)}</span>
    <span class="arrow">{c.icon("chevron", 14)}</span>
  </a>
  <a class="device-card" href="/neware/datasets/donghua">
    <span class="device-ico">{c.icon("flask", 18)}</span>
    <span><span class="device-name">东华 DH7006B</span><span class="device-meta">电化学表征</span></span>
    <span class="device-stat">{c.esc(dh_meta)}</span>
    <span class="arrow">{c.icon("chevron", 14)}</span>
  </a>
</div>"""

    body = f"""
{c.page_head("实验室总览", "设备状态、待处理事项和最近数据集", actions)}
<form class="today-ask" action="/neware/ai" method="get">
  <label for="today-question">向 AI 助手提问</label>
  <input id="today-question" name="q" type="text" maxlength="1200" autocomplete="off"
         placeholder="例如：现在有哪些真实数据集可以分析？">
  <button class="btn primary" type="submit">继续提问</button>
</form>
{metrics}
<section class="block">
  <div class="section-head"><h2>设备</h2><span class="count">3 类</span></div>
  {devices}
</section>
<section class="block">
  <div class="section-head"><h2>需要你处理</h2><span class="count">{len(data["items"])} 件</span></div>
  {queue}
</section>
<section class="block">
  <div class="section-head"><h2>最近数据集</h2>
    <div class="section-tail"><span class="count">最近 {len(data["recent"])} 条</span>
      <a class="btn ghost" href="/neware/datasets/neware">全部</a></div>
  </div>
  {recent}
</section>"""
    return layout.page(root, "实验室总览", body, "/today", extra_css=TODAY_CSS)
