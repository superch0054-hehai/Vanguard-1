#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目路径的**唯一出处**。

目录整理（2026-11-04）后，代码/测试/脚本/运行数据/资产/依赖分开存放。
所有模块都不再自己拼 `Path(__file__).parent/...` 或 `./data`，统一从这里取。
环境变量覆盖保留给盒子上排障和共享目录里的扁平副本：

    BATTERYLAB_ROOT       项目根（默认 app/ 的上一级）
    BATTERYLAB_DATA_DIR   数据目录（默认 runtime/data）
    BATTERYLAB_LOGS_DIR   日志目录（默认 runtime/logs）
    BATTERYLAB_STATE_DIR  状态目录（默认 runtime/state）
    BATTERYLAB_CONFIG_DIR 配置目录（默认 config）
    BATTERYLAB_VENDOR_DIR 依赖目录（默认 vendor）
"""
from __future__ import annotations

import os
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    v = os.environ.get(name)
    return Path(v).expanduser().resolve() if v else default


ROOT = _env_path("BATTERYLAB_ROOT", Path(__file__).resolve().parents[1])
APP_DIR = ROOT / "app"
TESTS_DIR = ROOT / "tests"
SCRIPTS_DIR = ROOT / "scripts"
SCAFFOLD_DIR = ROOT / "scaffold"
MODEL_OPS_DIR = ROOT / "model_ops"
DONGHUA_DIR = ROOT / "donghua"
ASSETS_DIR = ROOT / "assets"
VENDOR_DIR = _env_path("BATTERYLAB_VENDOR_DIR", ROOT / "vendor")
RUNTIME_DIR = ROOT / "runtime"
CONFIG_DIR = _env_path("BATTERYLAB_CONFIG_DIR", ROOT / "config")
DATA_DIR = _env_path("BATTERYLAB_DATA_DIR", RUNTIME_DIR / "data")
LOGS_DIR = _env_path("BATTERYLAB_LOGS_DIR", RUNTIME_DIR / "logs")
STATE_DIR = _env_path("BATTERYLAB_STATE_DIR", RUNTIME_DIR / "state")
BACKUPS_DIR = RUNTIME_DIR / "backups"
RUN_DIR = RUNTIME_DIR / "run"
TMP_DIR = RUNTIME_DIR / "tmp"


def ensure_runtime_dirs() -> None:
    """服务启动前调用一次；只创建运行目录，不碰数据内容。"""
    for p in (DATA_DIR, LOGS_DIR, STATE_DIR, BACKUPS_DIR, RUN_DIR, TMP_DIR):
        p.mkdir(parents=True, exist_ok=True)
