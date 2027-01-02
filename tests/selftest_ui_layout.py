#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新前端外壳与组件的最小结构测试。不启动服务器。"""

from __future__ import annotations

import sys
from pathlib import Path

from _bootstrap import TMP  # noqa: E402

from ui import components as c  # noqa: E402
from ui import layout  # noqa: E402

FAILS: list[str] = []
COUNT = 0


def check(cond, label: str, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print("  PASS", label)
    else:
        print("  FAIL", label, detail)
        FAILS.append(label)


def main() -> int:
    root = TMP / "ui_layout_empty"
    root.mkdir(parents=True, exist_ok=True)
    body = "<p id='probe'>内容</p>"
    page = layout.page(root, "测试页", body, "/neware/ai").decode("utf-8")

    check(page.count("<html") == 1 and page.count("<body") == 1,
          "整页只有一个 html/body")
    check('class="ui-topbar"' in page and 'class="ui-rail"' in page,
          "顶栏和侧栏都在")
    check('href="/write"' in page, "顶栏有 /write 写操作解锁链接")
    for label in ("工作台", "智能问答", "工步设计", "设备", "数据集", "报告"):
        check(f">{label}</span>" in page, f"导航包含 {label}")
    check('href="/neware/steps"' in page, "导航有工步设计入口")
    check('class="ui-nav on" href="/neware/ai" aria-current="page"' in page,
          "智能问答页为当前页")
    check(all(f'data-nav-group="{k}"' in page for k in ("devices", "datasets", "reports")),
          "设备、数据集、报告是可展开组")
    check('href="/neware/devices/bts"' in page and 'href="/neware/devices/bts214"' in page
          and 'href="/neware/devices/dh"' not in page and "设备 · 东华" not in page,
          "设备组有新威/新威 214，且无东华")
    check('href="/neware/datasets/neware"' in page and 'href="/neware/datasets/donghua"' in page,
          "数据集组有新威/东华")
    check('href="/neware/reports"' in page and 'href="/neware/reports/donghua"' in page,
          "报告组有新威/东华")
    check("famtab" not in page, "不再用顶部家族切换")
    check("/assets/ui/app.css?v=" in page and "/assets/ui/app.js?v=" in page,
          "共享 CSS/JS 走版本化地址")
    check('id="ui-search"' in page and "搜索或跳转" in page,
          "搜索面板在")
    check("河海大学 · 电池实验室" in page, "页脚署名")

    focus = layout.page(root, "任务页", body, "/neware/grid/start",
                        with_sidebar=False).decode("utf-8")
    check('class="ui-rail"' not in focus and "ui-shell-focus" in focus,
          "焦点页不渲染侧栏")

    bts = layout.page(root, "BTS", body, "/neware/devices/bts").decode("utf-8")
    check('class="ui-sub open" id="nav-devices"' in bts
          and 'aria-current="page">新威</a>' in bts,
          "当前设备子项自动展开并高亮")
    check(layout.page(root, "A", body, "/neware/ai").decode("utf-8").count("data-nav-group") ==
          bts.count("data-nav-group"), "换页时侧栏结构不变")

    btn = c.btn("开始", "/neware", "primary", "play")
    check('class="btn primary"' in btn and 'href="/neware"' in btn and "<svg" in btn,
          "按钮组件：链接 + 图标")
    pill = c.pill("运行", "run")
    check("pill run" in pill and "pdot" in pill, "状态药丸")
    metric = c.metric("通道", "8", "路")
    check("metric-v" in metric and ">8" in metric and "路" in metric, "指标卡")
    table = c.table(["A"], "<tr><td>x</td></tr>")
    check("data-table" in table and "<thead>" in table, "表格组件")
    empty = c.empty("没有数据", "说明", c.btn("去设备", "/today"), "folder")
    check("empty" in empty and "没有数据" in empty and "去设备" in empty, "空态组件")
    check("&lt;script&gt;" in c.esc("<script>"), "转义函数")

    print("-" * 50)
    print(f"通过 {COUNT - len(FAILS)} 项，失败 {len(FAILS)} 项")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
