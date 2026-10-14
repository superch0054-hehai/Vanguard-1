#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui_ai.py 的离线测试。复用 selftest_console 的 Checker 与假数据工厂。"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import console
import ui_ai
from selftest_console import (Checker, DATA, SHARE, free_port, get, get_full,
                              make_fake_data, make_fake_share)

BAR = "=" * 66
ui_ai.bind(console)


def test_shell() -> int:
    c = Checker()
    print(BAR); print("① 统一外壳"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    c.ok(home.startswith("<!doctype html>"), "整页 HTML（不是片段）")
    c.ok(ui_ai.BRAND in home, f"页头有平台名 {ui_ai.BRAND}")
    for label, _ in ui_ai.NAV:
        c.ok(label in home, f"导航项「{label}」在页头")
    c.ok(home.count("data:image/png;base64,") == 1, "★ 校徽整页只内嵌一份")
    c.ok("个人中心" not in home, "★ 没有假「个人中心」")
    c.ok("<footer" in home and "河海大学" in home, "页脚仍在")
    return c.report()


def test_modules() -> int:
    c = Checker()
    print(BAR); print("② 模块表与真实阶段一一对应"); print(BAR)
    mods = ui_ai.modules()
    c.ok(len(mods) == len(console.REPORT_STAGES),
         f"模块数 == REPORT_STAGES 数（{len(mods)}）")
    marks = [m for m, _ in mods]
    real = [m for m, _ in console.REPORT_STAGES]
    c.ok(marks == real, "★ 每个模块的日志标记都取自 REPORT_STAGES（单一出处）", str(marks))
    c.ok(all(name and name != mk for mk, name in mods), "每个模块都有独立展示名")
    return c.report()


if __name__ == "__main__":
    rc = test_shell() | test_modules()
    raise SystemExit(rc)
