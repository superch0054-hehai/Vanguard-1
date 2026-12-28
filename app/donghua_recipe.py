#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华 .dhsln 配方 XML 解析（纯标准库，只读）。

迁入来源：``_学习_项目通读_20261203/00_GitHub原文/feat-donghua/box/parse_dhsln.py``
（分支原文件不改；本模块只在 ``app/`` 内提供平台侧版本）。

输出契约::

    {
      "file": "<basename>",
      "machine_id": "<MachineId 或 null>",
      "data_file": "<FileName 或 null>",
      "experiments": [
        {"index": <int|str>, "type": <str|null>, "name": <str|null>,
         "signals": <str|null>, "params": {<ParamName>: <ParamValue>}}
      ]
    }

解析失败返回 ``None`` 并记 warning，不抛异常、不阻断 ``.dat`` 解析。
"""
from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path

LOGGER = logging.getLogger(__name__)


def _maybe_int(value):
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    return text


def _child_text(parent, tag):
    if parent is None:
        return None
    node = parent.find(tag)
    if node is None or node.text is None:
        return None
    text = node.text.strip()
    return text or None


def parse_recipe(path):
    """解析单个 .dhsln；成功返回契约 dict，失败返回 None 并记 warning。"""
    p = Path(path)
    try:
        tree = ET.parse(str(p))
        root = tree.getroot()
    except Exception as exc:  # 坏 XML / 文件不可读：只告警，不阻断
        LOGGER.warning("东华配方解析失败 %s: %s", p.name, exc)
        return None

    try:
        out = {
            "file": p.name,
            "machine_id": None,
            "data_file": None,
            "experiments": [],
        }
        analysis = root.find("AnalysisItem")
        if analysis is not None:
            out["machine_id"] = _child_text(analysis, "MachineId")
            out["data_file"] = _child_text(analysis, "FileName")

        for ep in root.iter("ExperimentParam"):
            item = {
                "index": _maybe_int(ep.get("ExperimentIndex")),
                "type": None,
                "name": None,
                "signals": None,
                "params": {},
            }
            info = ep.find("ExperimentInfo")
            if info is not None:
                base = info.find("BaseView")
                if base is not None:
                    item["type"] = base.get("ExperimentType")
                    item["name"] = base.get("ExperimentName")
                    item["signals"] = base.get("DefaultSignals")
                for param in info.iter("UIParam"):
                    name = param.get("ParamName")
                    value = param.get("ParamValue")
                    if name and value not in (None, ""):
                        item["params"][name] = value
            out["experiments"].append(item)
    except Exception as exc:  # 结构异常同样只告警
        LOGGER.warning("东华配方结构解析失败 %s: %s", p.name, exc)
        return None
    return out


# 兼容旧调用名
parse = parse_recipe
