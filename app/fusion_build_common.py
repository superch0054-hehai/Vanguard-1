#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基础工具（时间/原子读写/日志与状态/数值格式化）。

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

from fusion_build_spec import DEFAULT_REPORT_TITLE, DEFAULT_TITLE_LINES, ROOT, TZ

def _now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.tmp-%d-%s" % (path.name, os.getpid(),
                                            uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _atomic_write_json(path: Path, obj, *, compact: bool = False) -> None:
    if compact:
        text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=False) + "\n"
    else:
        text = json.dumps(obj, ensure_ascii=False, indent=2,
                          allow_nan=False) + "\n"
    _atomic_write_text(path, text)


def _sanitize_text(text, data_dir=None, job_dir=None) -> str:
    s = str(text or "")
    for p, repl in ((job_dir, "<job-dir>"), (data_dir, "<data-dir>"),
                    (ROOT, "<root>")):
        if p is None:
            continue
        try:
            raw = str(p)
            if raw:
                s = s.replace(raw, repl)
            resolved = str(Path(p).resolve())
            if resolved and resolved != raw:
                s = s.replace(resolved, repl)
        except OSError:
            continue
    # 兜底：日志/错误里不得留下盘符绝对路径或 /home/<user>
    s = re.sub(r"[A-Za-z]:[\\/][^\s，,；;）)\]]*", "<path>", s)
    s = re.sub(r"/(?:home|Users|tmp|var)/[^\s，,；;）)\]]*", "<path>", s)
    return s


def _append_log(job_dir: Path, stage: str, message: str, *,
                data_dir=None) -> None:
    line = "[%s] [%s] %s\n" % (_now_iso(), stage,
                               _sanitize_text(message, data_dir=data_dir,
                                              job_dir=job_dir))
    try:
        job_dir.mkdir(parents=True, exist_ok=True)
        with open(Path(job_dir) / "build.log", "a", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(line)
    except OSError:
        pass


def _read_state(job_dir: Path) -> dict:
    obj = _read_json(Path(job_dir) / "state.json")
    return obj if isinstance(obj, dict) else {}


def _write_state(job_dir: Path, state: dict) -> None:
    _atomic_write_json(Path(job_dir) / "state.json", state)


def _clean_json(value, warnings: list | None = None):
    """递归清洗：numpy 标量转 Python 类型；NaN/Inf → None 并记 warning。"""
    if isinstance(value, dict):
        return {str(k): _clean_json(v, warnings) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_json(v, warnings) for v in value]
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        if warnings is not None:
            warnings.append("非有限数值已置为 null")
        return None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _clean_json(item(), warnings)
        except Exception:
            if warnings is not None:
                warnings.append("不可序列化数值已置为 null")
            return None
    return str(value)


def _is_num(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


def _round(x, nd=4):
    if not _is_num(x):
        return None if x is None else x
    return round(float(x), nd)


def _diff(a, b, nd=2):
    if _is_num(a) and _is_num(b):
        return round(float(a) - float(b), nd)
    return None


def _dg(d, *keys, default=None):
    cur = d
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
        if cur is None:
            return default
    return cur


def _fmt(v, nd=2, unit="") -> str:
    if not _is_num(v):
        return "—"
    return ("%%.%df%%s" % nd) % (float(v), unit)


def _fmt_sci(v, sig=2, unit="") -> str:
    if not _is_num(v):
        return "—"
    x = float(v)
    if x == 0:
        return "0" + unit
    exp = int(math.floor(math.log10(abs(x))))
    mant = x / (10 ** exp)
    sup_map = {"-": "⁻", "+": "⁺"}
    digits = "⁰¹²³⁴⁵⁶⁷⁸⁹"
    sup = "".join(sup_map.get(c, c) if c in "-+" else digits[int(c)]
                  for c in str(exp))
    return ("%%.%df×10%%s%%s" % sig) % (mant, sup, unit)


def _title_lines(raw) -> list:
    """式样 2.0 标题块：默认标题折成两行；含换行按换行；自定义标题单行。"""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return []
    if "\n" in s:
        lines = [x.strip() for x in s.splitlines() if x.strip()]
        return lines or [s]
    if re.sub(r"\s+", "", s) == re.sub(r"\s+", "", DEFAULT_REPORT_TITLE):
        return list(DEFAULT_TITLE_LINES)
    return [s]


def _cv_k_ma(fit: dict, branch: str):
    """CV 拟合 K 值统一用 mA 口径（式样示例 209.3/216.6）；缺 K_ma 时由 A 口径换算。"""
    item = _dg(fit, branch, default={}) or {}
    if _is_num(item.get("K_ma")):
        return item.get("K_ma")
    if _is_num(item.get("K")):
        return float(item.get("K")) * 1000.0
    return None


def _int_or(v, default: int) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    try:
        if not math.isfinite(float(v)):
            return default
        return int(v)
    except (TypeError, ValueError):
        return default
