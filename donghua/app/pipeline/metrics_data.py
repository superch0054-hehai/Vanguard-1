# -*- coding: utf-8 -*-
"""读取 metrics.json（绘图与报告共用）。路径由工作台在运行时绑定。"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, "..", "data", "metrics.json")
_CACHE = {}


def set_path(path):
    global PATH
    PATH = os.path.abspath(path)
    _CACHE.clear()
    return PATH


def load():
    if "d" not in _CACHE:
        with open(PATH, encoding="utf-8") as fh:
            _CACHE["d"] = json.load(fh)
    return _CACHE["d"]


def eis_mean(d, elec, rate, cyc):
    v = d["eis"].get(f"{elec}|{rate}|{cyc}", [])
    if not v:
        return None
    return {k: sum(x[k] for x in v) / len(v) for k in ("Rs", "Rf", "Rct", "alpha_ct")}
