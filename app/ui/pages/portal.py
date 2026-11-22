"""平台门户：新威 / 东华两个家族入口。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout
from .. import view_models as vm


def render(root: Path, share_dir=None, donghua=None) -> bytes:
    d = donghua or {}
    online = bool(d.get("online"))
    roots = int(d.get("roots") or 0)
    datasets = len(vm.manifest(root))
    dh_meta = (f"服务在线 · {roots} 个实验目录" if online else "服务未启动")
    body = f"""
<div class="portal">
  <div class="portal-hero">
    <h1>{c.esc(layout.BRAND)}</h1>
    <p class="portal-lead">从测试数据到分析报告，一次点完</p>
  </div>
  <div class="portal-cards">
    <a class="portal-card" href="/neware">
      <span class="portal-kicker">循环测试</span>
      <span class="portal-name">新威 · 循环与 SOH</span>
      <span class="portal-desc">八通道实时看板、逐圈数据、容量保持率、SOH 报告和智能问答。</span>
      <span class="portal-meta"><span>{datasets} 个数据集</span><span>进入 →</span></span>
    </a>
    <a class="portal-card" href="/neware/datasets/donghua">
      <span class="portal-kicker">电化学表征</span>
      <span class="portal-name">东华 · 电化学表征</span>
      <span class="portal-desc">DH7006B 的 CV / EIS / LSV 数据、实验目录和表征报告。</span>
      <span class="portal-meta"><span>{c.esc(dh_meta)}</span><span>进入 →</span></span>
    </a>
  </div>
  <p class="portal-foot">数据由实验室采集服务提供，平台只读展示，不改原始数据。</p>
</div>"""
    return layout.page(root, "平台首页", body, "/", with_sidebar=False)
