#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常量与契约定义（版本/参数冻结字段/块位矩阵/图表定义/BuildError）。

从 ``app/fusion_report_build.py`` 拆出的纯搬移模块；接口与行为不变。
"""
from __future__ import annotations

import argparse
import copy
import html as _html
import json
import math
import os
import re
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(HERE), str(ROOT), str(ROOT / "scaffold")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SCHEMA_VERSION = "fusion-metrics/1.0"
BUILD_VERSION = "1.0"
CHART_SCHEMA_VERSION = "fusion-chart-data/1.0"
# 真实模型单次输出预算：思考模型 reasoning 与正文共享 max_tokens；
# 融合 27 块正文 + 思考需 >12000（prompt ~16k + 40k << 131072 上下文）。
AI_MAX_TOKENS = 40000
# 真实模型输出校验失败时的最大尝试次数（不静默降级/不放宽校验）。
AI_MAX_ATTEMPTS = 3
TZ = timezone(timedelta(hours=8))

STAGES = ["validate", "inputs", "compute", "figures", "sections", "ai",
          "validate", "render"]

NEWARE = "neware_bts_188"
DONGHUA = "donghua_dh7006b"
REPORT_TYPES = ("fusion", "single_neware", "single_donghua")
REPORT_TYPE_LABELS = {
    "fusion": "融合报告（新威 × 东华）",
    "single_neware": "单设备分析报告（新威）",
    "single_donghua": "单设备分析报告（东华）",
}

# 报告参数冻结字段（00 §2.8；key 不改名，缺失时回退默认值）
PARAM_DEFAULTS = {
    "report_title": "PBSF电化学性能 多源数据融合分析报告",
    "report_subtitle": "新威电池测试数据×东华电化学测试数据",
    "experimental_label": "1 wt% PBSF",
    "control_label": "STD",
    "active_mass_mg": 2.0,
    "area_cm2": 1.0,
    "nominal_capacity_mah_g": 300.0,
    "voltage_window_v": [0.01, 2.0],
    "c_rate_def": "1C=300 mA/g",
    "n_cv": 1,
    "n_eis": 2,
    "n_lsv": 3,
    "cv_scan": {
        "rates_mv_s": [0.1, 0.2, 0.4, 0.6, 0.8, 1.0],
        "window_v": [0.01, 2.0],
    },
    "eis_params": {"freq_hz": [0.01, 100000], "amplitude_mv": 5},
    "lsv_params": {"rate_mv_s": 0.5},
    "temperature": "25 ℃",
    "cell": "CR2032 扣式电池",
    "separator": "Celgard 2400 隔膜",
    "collector": "铜箔",
}
PARAM_ORDER = tuple(PARAM_DEFAULTS.keys())
PARAM_LABELS = {
    "report_title": "报告主标题",
    "report_subtitle": "报告副标题",
    "experimental_label": "实验组标签",
    "control_label": "对照组标签",
    "active_mass_mg": "活性物质质量 (mg)",
    "area_cm2": "电极面积 (cm²)",
    "nominal_capacity_mah_g": "标称容量 (mAh/g)",
    "voltage_window_v": "电压窗口 (V)",
    "c_rate_def": "倍率定义",
    "n_cv": "CV 重复数 n",
    "n_eis": "EIS 重复数 n",
    "n_lsv": "LSV 重复数 n",
    "cv_scan": "CV 扫描参数",
    "eis_params": "EIS 参数",
    "lsv_params": "LSV 参数",
    "temperature": "温度",
    "cell": "电池类型",
    "separator": "隔膜",
    "collector": "集流体",
}
PARAM_SOURCE_LABELS = {
    "from_set": "数据集配置",
    "default": "默认假设",
    "user": "用户提供",
}

DQDV_CYCLES = [1, 10, 50, 100, 200, 300]
BASELINE_CYCLE = 4
RATE_PROGRAM_C = [0.2, 0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 4.0, 3.0, 2.0, 1.0, 0.5, 0.2]
LSV_OX_POTENTIALS = [4.5, 5.0, 5.4]
LSV_RED_PLATEAU_WINDOW = [0.1, 0.3]
EIS_STATES = ("0.1C-1", "0.1C-3", "1C-1", "1C-50")
EIS_STATE_LABELS = {
    "0.1C-1": "0.1C 第1圈",
    "0.1C-3": "0.1C 第3圈",
    "1C-1": "1C 第1圈",
    "1C-50": "1C 第50圈",
}

# 式样 2.0 标题块默认文案（PR-4 校准；自定义值仍按参数回退）
DEFAULT_REPORT_TITLE = "PBSF电化学性能 多源数据融合分析报告"
DEFAULT_TITLE_LINES = ["PBSF电化学性能", "多源数据融合分析报告"]
STYLE_RESEARCH_SENTENCE = "研究对象：钠离子电池醚类电解液PBSF添加剂（1 wt%）"
STYLE_CONTROL_SENTENCE = "对照体系：STD基础电解液"

# 8 张图（00 §2.8 / §8.4）
FIGURE_DEFS = {
    "01": {"file": "01_first_cycle.png", "device": "neware",
           "title": "首圈充放电电压-比容量曲线（含各样品首圈库仑效率）"},
    "02": {"file": "02_lsv_reduction_oxidation.png", "device": "donghua",
           "title": "还原 LSV + 氧化 LSV（n=3 中位曲线，单样品尖峰不叠加）"},
    "03": {"file": "03_long_cycle.png", "device": "neware",
           "title": "长循环放电比容量与库仑效率对比"},
    "04": {"file": "04_eis_nyquist_4states.png", "device": "donghua",
           "title": "EIS 四个阶段 Nyquist 谱（n=2 实测均值 + 三元 RQ 拟合标注）"},
    "05": {"file": "05_rate.png", "device": "neware",
           "title": "倍率实验样 vs 对比样"},
    "06": {"file": "06_cv_rs.png", "device": "donghua",
           "title": "CV 回线 + 峰电流-扫描速率平方根关系（Randles–Sevcik）"},
    "07": {"file": "07_avg_voltage_dv.png", "device": "neware",
           "title": "充放电平均电压随循环变化（两者之差即 ΔV）"},
    "08": {"file": "08_dqdv_multicycle.png", "device": "neware",
           "title": "STD 与 1%PBSF 多圈 dQ/dV 图谱"},
}
EXPECTED_FIGURES = {
    "fusion": ["01", "02", "03", "04", "05", "06", "07", "08"],
    "single_neware": ["01", "03", "05", "07", "08"],
    "single_donghua": ["02", "04", "06"],
}
# 3.1–3.4 的图位（图号）；东华单设备 3.4 复用图 02
SECTION_FIGURES = {
    "3.1": {"fusion": ["01", "02"], "single_neware": ["01"],
            "single_donghua": ["02"]},
    "3.2": {"fusion": ["03", "04"], "single_neware": ["03"],
            "single_donghua": ["04"]},
    "3.3": {"fusion": ["05", "06"], "single_neware": ["05"],
            "single_donghua": ["06"]},
    "3.4": {"fusion": ["07", "08"], "single_neware": ["07", "08"],
            "single_donghua": ["02"]},
}

# 块 ID（00 §2.10 / §8.2）；模板占位、sections 文件名、校验器共用同一套 ID
ALL_BLOCK_IDS = [
    "TITLE", "SUM1", "SUM2", "SUM3", "TBL_MAIN",
    "1.1", "1.2", "2.1", "2.2", "TBL_2_3",
    "3.1", "3.2", "3.3", "3.4", "TBL_3_5",
    "4.1_1", "4.1_2", "4.1_3",
    "4.2_1", "4.2_2", "4.2_3", "4.2_4",
    "4.3_1", "4.3_2",
    "4.4_1", "4.4_2", "4.4_3", "4.4_4", "4.4_5",
    "5.1_1", "5.1_2", "5.2", "TBL_APPX",
]
REQUIRED_BLOCKS = {
    "fusion": list(ALL_BLOCK_IDS),
    "single_neware": [b for b in ALL_BLOCK_IDS if b not in (
        "2.2", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")],
    "single_donghua": [b for b in ALL_BLOCK_IDS if b not in (
        "2.1", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")],
}
CROSS_DEVICE_BLOCKS = ("TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")
AI_TEXT_BLOCKS = (
    "SUM1", "SUM2", "SUM3", "3.1", "3.2", "3.3", "3.4",
    "4.1_1", "4.1_2", "4.1_3",
    "4.2_1", "4.2_2", "4.2_3", "4.2_4",
    "4.4_1", "4.4_2", "4.4_3", "4.4_4", "4.4_5",
    "5.1_1", "5.1_2", "5.2",
)
AI_TABLE_BLOCKS = ("TBL_MAIN", "TBL_2_3", "TBL_3_5")
AI_BLOCKS_FUSION = list(AI_TEXT_BLOCKS) + [
    "TBL_MAIN", "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"]
AI_BLOCKS_BY_TYPE = {
    "fusion": AI_BLOCKS_FUSION,
    "single_neware": [b for b in AI_BLOCKS_FUSION if b not in (
        "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")],
    "single_donghua": [b for b in AI_BLOCKS_FUSION if b not in (
        "TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")],
}
TBL_MAIN_ROW_KEYS = [
    "initial_interface", "interface_impedance", "kinetics_rate", "high_voltage"]
TBL_MAIN_ROW_LABELS = {
    "initial_interface": "初始界面反应",
    "interface_impedance": "界面阻抗",
    "kinetics_rate": "动力学/倍率",
    "high_voltage": "高电压稳定性",
}
TBL_2_3_ROW_LABELS = {
    "first_lsv": "新威首圈CE/不可逆容量↔东华LSV还原",
    "longcycle_eis": "新威长循环↔东华EIS",
    "rate_cv": "新威倍率↔东华CV/Dapp",
    "voltage_lsv": "新威电池性能↔东华LSV氧化",
}
TBL_3_5_ROW_LABELS = {
    "initial_interface": "初始界面形成",
    "interface_impedance": "界面阻抗/循环",
    "kinetics_rate": "动力学/倍率",
    "high_voltage": "氧化稳定性",
}


class BuildError(RuntimeError):
    """构建失败（可读原因；不暴露本机绝对路径）。"""
