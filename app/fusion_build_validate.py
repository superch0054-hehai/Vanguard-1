#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数字白名单/精度/占位符校验与 AI 段错误检查。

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

from fusion_build_spec import AI_BLOCKS_BY_TYPE, PARAM_ORDER
from fusion_build_common import _is_num

_SUP_DIGITS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_SUP_MAP = {c: str(i) for i, c in enumerate(_SUP_DIGITS)}
_SUP_MAP.update({"⁻": "-", "⁺": "+"})
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"([+-]?\d+(?:\.\d+)?)"
    r"(?:\s*[×xX*]\s*10\s*(?:\^|\*\*)?\s*([+\-−]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+)"
    r"|\s*[eE]\s*([+\-−]?\d+))?"
)
_ALLOWED_STRUCT_PATTERNS = [
    r"图\s*\d+(?:\s*[、/,及和]\s*\d+)*",
    r"表\s*\d+",
    r"第\s*\d+(?:\.\d+)?\s*圈",
    r"\d+\.\d+(?:\.\d+)?\s*节",
    r"n\s*=\s*\d+",
]


def _unwrap_sci_exp(exp: str) -> int | None:
    if not exp:
        return None
    s = "".join(_SUP_MAP.get(ch, ch) for ch in exp).replace("−", "-")
    try:
        return int(s)
    except ValueError:
        return None


def _sig_digits(mantissa: str) -> int:
    """一个数字字面量的有效数字位数（如 99.94 → 4、0.0012 → 2、123 → 3）。"""
    s = str(mantissa or "").lstrip("+-").replace(".", "")
    s = s.lstrip("0")
    return max(1, len(s))


def _extract_number_tokens(text: str) -> list:
    """从文本抽取数字 → [(float_value, sig_digits), …]（支持 ×10⁻¹³ / e-13）。"""
    out = []
    for m in _NUM_RE.finditer(text):
        raw_base = m.group(1)
        try:
            base = float(raw_base)
        except ValueError:
            continue
        p = _sig_digits(raw_base)
        exp_tok = m.group(2) or m.group(3)
        if exp_tok:
            exp = _unwrap_sci_exp(exp_tok)
            if exp is not None:
                try:
                    out.append((base * (10.0 ** exp), p))
                    continue
                except OverflowError:
                    pass
        out.append((base, p))
    return out


def _extract_numbers_with_sci(text: str) -> list:
    return [v for v, _p in _extract_number_tokens(text)]


def _build_whitelist(metrics: dict, params: dict) -> list:
    """收集 metrics.json 与 params 出现的全部数字（含字符串内数字与绝对值变体）。"""
    raw = []

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                walk(v)
        elif isinstance(obj, bool) or obj is None:
            return
        elif isinstance(obj, (int, float)):
            if _is_num(obj):
                raw.append(float(obj))
        elif isinstance(obj, str):
            for tok in _extract_numbers_with_sci(obj):
                raw.append(float(tok))

    walk(metrics)
    for field in PARAM_ORDER:
        item = pctx_value = (params or {}).get(field)
        if isinstance(item, dict) and "value" in item:
            walk(item.get("value"))
        else:
            walk(item)
    pool = []
    seen = set()
    for v in raw:
        for cand in (v, -v, abs(v)):
            if not math.isfinite(cand):
                continue
            # 按有效数字去重（不能用 round(cand, 12)：会把 <1e-12 的科学计数值全部压成 0）
            key = "%.12g" % cand
            if key not in seen:
                seen.add(key)
                pool.append(cand)
    return pool


def _round_sig(x: float, sig: int) -> float:
    if x == 0 or not math.isfinite(x):
        return x
    try:
        nd = -int(math.floor(math.log10(abs(x)))) + (max(1, int(sig)) - 1)
        return round(x, nd)
    except (ValueError, OverflowError):
        return x


def _number_in_whitelist(v: float, whitelist: list,
                         sig: int | None = None) -> bool:
    """按字面量有效数字比对白名单：允许显示四舍五入，不接受白名单外数值。"""
    if not math.isfinite(v):
        return False
    for w in whitelist:
        if not math.isfinite(w):
            continue
        if math.isclose(v, w, rel_tol=1e-9, abs_tol=1e-24):
            return True
        if sig is not None:
            target = _round_sig(w, sig)
            if math.isclose(v, target, rel_tol=1e-9, abs_tol=1e-24):
                return True
    return False


def _strip_structural_numbers(text: str) -> str:
    out = str(text or "")
    for pat in _ALLOWED_STRUCT_PATTERNS:
        out = re.sub(pat, " ", out)
    return out


def check_ai_text_numbers(text: str, whitelist: list) -> list:
    """返回 AI 文本里未命中白名单的数字（字符串列表）。"""
    clean = _strip_structural_numbers(text)
    bad = []
    for v, sig in _extract_number_tokens(clean):
        if not _number_in_whitelist(v, whitelist, sig):
            tok = ("%g" % v)
            if tok not in bad:
                bad.append(tok)
    return bad


MAX_AI_SIG_DIGITS = 6


def check_ai_text_precision(text: str) -> list:
    """返回 AI 文本里有效数字超过 6 位的数字 token（展示精度规则）。"""
    clean = _strip_structural_numbers(text)
    bad = []
    for v, sig in _extract_number_tokens(clean):
        if sig > MAX_AI_SIG_DIGITS:
            tok = "%g（%d 位有效数字）" % (v, sig)
            if tok not in bad:
                bad.append(tok)
    return bad


_PLACEHOLDER_PATTERNS = [
    (re.compile(r"\{\{|\}\}"), "未替换占位符 {{ }}"),
    (re.compile(r"<!--|-->"), "HTML 注释占位"),
    (re.compile(r"\bTBD\b|\bTODO\b", re.I), "TBD/TODO 占位符"),
    (re.compile(r"待填|待补充|待生成|占位符|占位"), "中文占位符"),
    (re.compile(r"【[^【】]*(?:待|TBD|TODO|占位|缺失|未提供)[^【】]*】", re.I),
     "全角占位块"),
    (re.compile(r"_{3,}"), "下划线占位"),
]


def _placeholder_hits(text: str) -> list:
    hits = []
    for pat, msg in _PLACEHOLDER_PATTERNS:
        if pat.search(str(text or "")):
            hits.append(msg)
    return hits


def _iter_ai_texts(sections: dict, report_type: str):
    """产出 (bid, field_path, text) —— 仅 AI 撰写的文本。"""
    for bid in AI_BLOCKS_BY_TYPE[report_type]:
        sec = sections.get(bid)
        if not isinstance(sec, dict):
            continue
        if bid in ("3.1", "3.2", "3.3", "3.4"):
            yield bid, "ai_text", str(sec.get("ai_text") or "")
        elif bid == "TBL_MAIN":
            for row in sec.get("rows") or []:
                yield bid, "rows.%s.judgment" % row.get("key"), str(row.get("judgment") or "")
        elif bid == "TBL_2_3":
            for row in sec.get("rows") or []:
                yield bid, "rows.%s.match" % row.get("key"), str(row.get("match") or "")
                yield bid, "rows.%s.method" % row.get("key"), str(row.get("method") or "")
        elif bid == "TBL_3_5":
            for row in sec.get("rows") or []:
                yield bid, "rows.%s.consistency" % row.get("key"), str(row.get("consistency") or "")
                yield bid, "rows.%s.conclusion" % row.get("key"), str(row.get("conclusion") or "")
        else:
            yield bid, "text", str(sec.get("text") or "")


def _ai_section_errors(sections: dict, report_type: str,
                       whitelist: list) -> list:
    """AI 段专属校验：非空/占位符/术语/数字白名单/展示精度（重试与 validate_job 共用）。"""
    errors = []
    for bid, where, text in _iter_ai_texts(sections, report_type):
        if not str(text or "").strip():
            errors.append("invalid: AI 段 %s.%s 为空" % (bid, where))
            continue
        for hit in _placeholder_hits(text):
            errors.append("invalid: %s.%s 含%s" % (bid, where, hit))
        if ("库" + "伦") in str(text or ""):
            errors.append("invalid: %s.%s 术语不规范，应统一写作「库仑」"
                          % (bid, where))
        bad = check_ai_text_numbers(text, whitelist)
        if bad:
            errors.append("invalid: AI 段 %s.%s 含白名单外数字：%s"
                          % (bid, where, "、".join(bad[:6]))
                          + "（数字须来自 metrics.json/参数常量）")
        over_precise = check_ai_text_precision(text)
        if over_precise:
            errors.append("invalid: AI 段 %s.%s 数字精度超过 6 位有效数字，"
                          "应按展示精度引用：%s"
                          % (bid, where, "、".join(over_precise[:6])))
    return errors
