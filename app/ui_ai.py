#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""聊天页：对话式首页与聊天契约（问答改版 P2 完成后连这段一起走）。

★ 只读：本模块不写数据、不碰测试机。
★ 契约化：聊天只走 chat_reply()；将来换成 agent 调用，本模块之外一行都不用改。
★ 不自 import console：由 console.py 调 bind() 把自己递进来
  （否则 console 以 __main__ 运行时会被重复导入成两份，见计划"文件结构"一节）。

★ 2026-12-05 拆分：外壳/注入 → ui/shell.py；各页 CSS → ui/css.py；报告图 → ui/figures.py；
  进度页 → ui/run_page.py；报告页 → ui/reports_page.py；看板嵌入 → ui/grid_page.py；
  东华页 → ui/donghua_pages.py。本文件只剩聊天页，并对旧引用方保留同名转发。
"""
from __future__ import annotations

from pathlib import Path

from ui.css import (
    ANALYSIS_CSS, DATA_CSS, DETAIL_CSS, DH_CHAT_CSS, DH_CSS,
    DH_RPT_CSS, DH_WORK_CSS, GRID_EMBED_CSS, HOME_CSS, REPORTS_CSS, RUN_CSS,
)
from ui.qa_css import CHAT_P2_CSS
from ui.figures import (
    DQDV_PREFIX, FIG_SUBDIR, FIG_TITLES, fig_ordered, figure_names, figure_rel,
)
from ui.shell import (
    BRAND, SUB, _c, _esc, _icon, bind, human_ts, shell, top_bar,
)
from ui.donghua_pages import (
    DONGHUA_URL, _dh_size, _dh_ui_name, render_donghua, render_donghua_chat,
    render_donghua_reports, render_donghua_workbench,
)
from ui.grid_page import render_grid
from ui.reports_page import REPORT_DIRS, _mtime, _report_link, render_reports
from ui.run_page import (
    AI_MODULE_NO, MODULE_BY_MARK, _aimods_json, dataset_labels, metrics_html,
    metrics_rows, module_bar, modules, render_ai_run, run_js,
)
from ui.qa_js import home_js
from ui.qa_page import (
    ACTIONS, DEFAULT_PICK, _CHAT_HINT, _CHAT_SAY, _ROLE_LABEL, _RULES,
    _action_of, _card_body, actions_for_text, chat_actions, chat_reply,
    pick_panel, render_ai_home,
)
