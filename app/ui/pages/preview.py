"""开发用组件预览页，只在 --ui-preview 时开放。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout


def render(root: Path) -> bytes:
    body = f"""
{c.page_head("UI 预览", "组件与外壳的静态预览，数据是固定的。",
             c.btn("主按钮", "#", "primary") + c.btn("次按钮", "#"))}
<div class="metric-grid">
  {c.metric("通道", "8", "路")}
  {c.metric("运行", "2", "路", "brand")}
  {c.metric("离线 / 过期", "1", "路", "bad")}
  {c.metric("数据集", "19", "个")}
</div>
<section class="block">
  <div class="section-head"><h2>状态药丸</h2><span class="count">4 种</span></div>
  <p>{c.pill("运行", "run")} {c.pill("暂停", "warn")} {c.pill("离线", "bad")} {c.pill("建议入报告", "brand")} {c.pill("已结束")}</p>
</section>
<section class="block">
  <div class="section-head"><h2>设备卡</h2><a class="btn ghost" href="#">全部</a></div>
  <div class="today-devices">
    <a class="device-card" href="#"><span class="device-ico">{c.icon("device", 18)}</span>
      <span><span class="device-name">BTS 测试柜</span><span class="device-meta">八通道循环测试</span></span>
      <span class="device-stat">2 运行 · 1 离线</span><span class="arrow">{c.icon("chevron", 14)}</span></a>
    <a class="device-card" href="#"><span class="device-ico">{c.icon("flask", 18)}</span>
      <span><span class="device-name">东华 DH7006B</span><span class="device-meta">电化学表征</span></span>
      <span class="device-stat">2 个实验目录</span><span class="arrow">{c.icon("chevron", 14)}</span></a>
  </div>
</section>
<section class="block">
  <div class="section-head"><h2>表格</h2><span class="count">3 条</span></div>
  {c.table(["实验", "样本", "状态", "圈数", "保持率"], "<tr><td>NCM811 批次 A</td><td class='num'>3</td><td>" + c.pill("运行中", "run") + "</td><td class='num'>38</td><td class='num'>95.8%</td></tr><tr><td>LFP 批次 B</td><td class='num'>2</td><td>" + c.pill("已结束") + "</td><td class='num'>50</td><td class='num'>97.1%</td></tr>")}
</section>
<section class="block">
  <div class="section-head"><h2>空态</h2></div>
  {c.empty("还没有数据", "这里会显示第一条采集记录。", c.btn("去设备", "#"), "folder")}
</section>
<section class="block">
  <div class="section-head"><h2>表单</h2></div>
  <div class="card narrow">
    <label class="field">名称<input class="inp" value="示例"></label>
  </div>
</section>"""
    extra = """
.card.narrow{max-width:560px}
.field{display:flex;flex-direction:column;gap:5px;font-size:11px;color:var(--mut)}
.inp{height:32px;border:1px solid var(--line-2);border-radius:6px;background:var(--surface);
  color:var(--fg);padding:0 9px;font:12px var(--mono)}
"""
    return layout.page(root, "UI 预览", body, "/ui-preview", extra_css=extra)
