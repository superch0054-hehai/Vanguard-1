# -*- coding: utf-8 -*-
"""测试引导：设置路径与临时目录。

所有 `tests/selftest_*.py` 顶部先 `from _bootstrap import ROOT, TEST_DIR, TMP`，
再 import app 模块。这样测试既能从仓库根运行，也能从 `tests/` 运行。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
TMP = ROOT / "runtime" / "tmp" / "tests"
TMP.mkdir(parents=True, exist_ok=True)

os.environ.setdefault("BATTERYLAB_ROOT", str(ROOT))
for _p in (ROOT / "app", ROOT, ROOT / "scaffold"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import paths  # noqa: E402

APP_DIR = paths.APP_DIR
SCRIPTS_DIR = paths.SCRIPTS_DIR
SCAFFOLD_DIR = paths.SCAFFOLD_DIR
MODEL_OPS_DIR = paths.MODEL_OPS_DIR
DONGHUA_DIR = paths.DONGHUA_DIR
ASSETS_DIR = paths.ASSETS_DIR
CONFIG_DIR = paths.CONFIG_DIR
DATA_DIR = paths.DATA_DIR
LOGS_DIR = paths.LOGS_DIR
STATE_DIR = paths.STATE_DIR
