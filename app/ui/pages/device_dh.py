"""设备 / 东华：在同源 iframe 里运行东华 SPA。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout

CSS = """
.dh-embed{display:block;width:100%;height:calc(100vh - 220px);min-height:560px;
  border:1px solid var(--line);border-radius:var(--r);background:#fff}
@media(max-width:720px){.dh-embed{height:72vh;min-height:460px}}
"""


def render(root: Path, online: bool) -> bytes:
    actions = c.btn("打开独立页", "/donghua/workbench", attrs='target="_blank" rel="noopener"')
    if not online:
        body = (f"{c.page_head('东华 · 运行台', 'DH7006B · 电化学表征', actions)}"
                + c.empty("东华服务未启动", "在盒子上启动 8095 后刷新本页。",
                          c.btn("看数据集", "/neware/datasets/donghua"), "flask"))
    else:
        body = (f"{c.page_head('东华 · 运行台', 'DH7006B · 电化学表征', actions)}"
                "<iframe class='dh-embed' src='/donghua/workbench/frame' "
                "title='东华 DH7006B 工作台' loading='lazy'></iframe>")
    return layout.page(root, "东华 · 运行台", body, "/neware/devices/dh", extra_css=CSS)
