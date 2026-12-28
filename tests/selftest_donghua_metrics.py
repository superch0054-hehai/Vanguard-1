#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华指标计算层自检（A4 / T1-04，纯标准库为主；numpy/scipy 可用时实跑）。

    python tests/selftest_donghua_metrics.py
    bash scripts/check.sh --only selftest_donghua_metrics.py

覆盖：
  * 摘要函数 eis_summary / cv_summary / lsv_summary：字段、极值、单位、列名映射；
    None / 空点 / 缺列 / 异常行安全不抛；输入不被修改。
  * 报告级 report_metrics：临时 data-dir 用 A2 build_all_from_root 建库 + 自建
    set_payload fixture（不依赖 app/report_sets.py），断言 cv/eis/lsv 结构/key/
    数值类型/无 NaN/Inf；n=2 均值、Dapp 公式关系、LSV 电流趋势与中位曲线；
    不修改入参、不写盘（data-dir 文件快照不变）。
  * 容错：参数覆盖（area_cm2 + {value,source} 包装）、缺成员/坏成员/空点/拟合失败
    / None payload 均返回子块 ok=False + error，不抛未捕获异常。
  * numpy/scipy 缺失时输出显式 SKIP 并跳过报告级（不假绿）。
"""
from __future__ import annotations

import copy
import json
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402

import donghua_metrics as M  # noqa: E402
import donghua_parse as P  # noqa: E402
import donghua_store as S  # noqa: E402

BAR = "=" * 66
SAMPLE_ROOT = ROOT / "东华测试软件原数据"

EIS_COLUMNS = [
    "z_re_ohm", "z_im_ohm", "z_abs_ohm", "freq_hz",
    "phase_deg", "z_im_abs_ohm", "e_v",
]
EIS_UNITS = {
    "z_re_ohm": "ohm", "z_im_ohm": "ohm", "z_abs_ohm": "ohm",
    "freq_hz": "Hz", "phase_deg": "deg", "z_im_abs_ohm": "ohm", "e_v": "V",
}
LSV_COLUMNS = ["time_s", "e_v", "i_a", "irand_a", "ewe_v"]
LSV_UNITS = {"time_s": "s", "e_v": "V", "i_a": "A", "irand_a": "A", "ewe_v": "V"}
CV_RATES = [0.1, 0.2, 0.4, 0.6, 0.8, 1.0]


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.failures = []

    def section(self, title: str) -> None:
        print(BAR)
        print(title)
        print(BAR)

    def ok(self, cond, label: str, extra: str = "") -> bool:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
            return True
        self.failed += 1
        self.failures.append(label)
        print("  FAIL  " + label + ("   <- " + str(extra) if extra else ""))
        return False

    def report(self) -> int:
        print("-" * 66)
        print("通过 %d 项，失败 %d 项" % (self.passed, self.failed))
        if self.failures:
            print("失败列表：")
            for name in self.failures:
                print("  - " + name)
        return 0 if self.failed == 0 else 1


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _json_issues(obj, path="root") -> list:
    issues = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                issues.append("%s: non-str key %r" % (path, key))
            issues.extend(_json_issues(value, "%s.%s" % (path, key)))
    elif isinstance(obj, (list, tuple)):
        for idx, value in enumerate(obj):
            issues.extend(_json_issues(value, "%s[%d]" % (path, idx)))
    elif obj is None or isinstance(obj, (bool, str)):
        return issues
    elif isinstance(obj, int):
        return issues
    elif isinstance(obj, float):
        if not math.isfinite(obj):
            issues.append("%s: non-finite %r" % (path, obj))
    else:
        issues.append("%s: non-JSON type %s" % (path, type(obj).__name__))
    return issues


def _snapshot_tree(root: Path) -> list:
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            rows.append((rel, path.stat().st_size))
    return rows


# ------------------------------------------------------------------ ① 摘要函数
def _synthetic_docs():
    eis_doc = {
        "schema_version": "donghua-points/1.0",
        "stream": 0,
        "kind": "eis",
        "columns": list(EIS_COLUMNS),
        "units": dict(EIS_UNITS),
        "points": 3,
        "rows": [
            [1.0, -0.5, 1.118, 100000.0, -26.5, 0.5, 0.87],
            [2.5, -2.0, 3.202, 10.0, -38.7, 2.0, 0.87],
            [3.0, -1.0, 3.162, 0.01, -18.4, 1.0, 0.87],
        ],
    }
    cv_doc = {
        "schema_version": "donghua-points/1.0",
        "stream": 0,
        "kind": "lsv",
        "columns": list(LSV_COLUMNS),
        "units": dict(LSV_UNITS),
        "points": 4,
        "rows": [
            [0.0, 0.01, 0.0005, 0.0, 0.01],
            [25.0, 1.20, -0.0020, 0.0, 1.20],
            [50.0, 2.00, 0.0030, 0.0, 2.00],
            [75.0, 0.50, -0.0010, 0.0, 0.50],
        ],
    }
    lsv_doc = {
        "schema_version": "donghua-points/1.0",
        "stream": 0,
        "kind": "lsv",
        "columns": list(LSV_COLUMNS),
        "units": dict(LSV_UNITS),
        "points": 3,
        "rows": [
            [0.0, 2.0, 0.0, 0.0, 2.0],
            [10.0, 4.2, 0.0004, 0.0, 4.2],
            [20.0, 5.5, 0.018, 0.0, 5.5],
        ],
    }
    return eis_doc, cv_doc, lsv_doc


def test_summaries(c: Checker):
    c.section("① 摘要函数（合成 points_doc 字段/极值/单位 + 空输入安全）")
    eis_doc, cv_doc, lsv_doc = _synthetic_docs()

    eis_before = copy.deepcopy(eis_doc)
    out = M.eis_summary(eis_doc)
    c.ok(eis_doc == eis_before, "eis_summary 不修改输入")
    c.ok(out.get("ok") is True and out.get("error") is None, "EIS 摘要 ok=True/error=None")
    c.ok(out.get("points") == 3, "EIS points=3", out.get("points"))
    c.ok(out.get("freq_min") == 0.01 and out.get("freq_max") == 100000.0,
         "EIS 频率范围 0.01–100000 Hz", (out.get("freq_min"), out.get("freq_max")))
    c.ok(out.get("zre_min") == 1.0 and out.get("zre_max") == 3.0,
         "EIS Zre 范围 1.0–3.0 Ω", (out.get("zre_min"), out.get("zre_max")))
    c.ok(out.get("zim_min") == -2.0 and out.get("zim_max") == -0.5,
         "EIS Zim 范围 -2.0–-0.5 Ω（保留符号）", (out.get("zim_min"), out.get("zim_max")))
    c.ok(out.get("columns") == EIS_COLUMNS and out.get("units") == EIS_UNITS,
         "EIS columns/units 原样返回")
    c.ok(not _json_issues(out), "EIS 摘要纯 JSON 可序列化", _json_issues(out)[:3])

    # 列顺序打乱时按列名取值
    shuffled = {
        "kind": "eis",
        "columns": ["freq_hz", "z_im_ohm", "z_re_ohm"],
        "units": {"freq_hz": "Hz", "z_im_ohm": "ohm", "z_re_ohm": "ohm"},
        "points": 2,
        "rows": [[5.0, -3.0, 7.0], [0.5, -1.0, 2.0]],
    }
    out_s = M.eis_summary(shuffled)
    c.ok(out_s.get("freq_min") == 0.5 and out_s.get("freq_max") == 5.0
         and out_s.get("zre_min") == 2.0 and out_s.get("zre_max") == 7.0
         and out_s.get("zim_min") == -3.0 and out_s.get("zim_max") == -1.0,
         "EIS 摘要按列名（非列位置）取值")

    cv_before = copy.deepcopy(cv_doc)
    out_cv = M.cv_summary(cv_doc)
    c.ok(cv_doc == cv_before, "cv_summary 不修改输入")
    c.ok(out_cv.get("ok") is True and out_cv.get("kind") == "lsv"
         and out_cv.get("points") == 4, "CV 摘要 ok/kind/points")
    c.ok(out_cv.get("e_min") == 0.01 and out_cv.get("e_max") == 2.0,
         "CV e_min/e_max (V)", (out_cv.get("e_min"), out_cv.get("e_max")))
    c.ok(out_cv.get("i_min") == -0.0020 and out_cv.get("i_max") == 0.0030,
         "CV i_min/i_max (A)", (out_cv.get("i_min"), out_cv.get("i_max")))
    c.ok(out_cv.get("t_min") == 0.0 and out_cv.get("t_max") == 75.0,
         "CV t_min/t_max (s)", (out_cv.get("t_min"), out_cv.get("t_max")))
    c.ok(out_cv.get("columns") == LSV_COLUMNS and out_cv.get("units") == LSV_UNITS,
         "CV columns/units 原样返回")

    lsv_before = copy.deepcopy(lsv_doc)
    out_lsv = M.lsv_summary(lsv_doc)
    c.ok(lsv_doc == lsv_before, "lsv_summary 不修改输入")
    c.ok(out_lsv.get("ok") is True and out_lsv.get("points") == 3, "LSV 摘要 ok/points")
    c.ok(out_lsv.get("e_min") == 2.0 and out_lsv.get("e_max") == 5.5
         and out_lsv.get("i_min") == 0.0 and out_lsv.get("i_max") == 0.018
         and out_lsv.get("t_min") == 0.0 and out_lsv.get("t_max") == 20.0,
         "LSV e/i/t 极值", (out_lsv.get("e_min"), out_lsv.get("i_max")))

    # 空 / 缺列 / 异常输入安全
    for name, fn in (("eis", M.eis_summary), ("cv", M.cv_summary), ("lsv", M.lsv_summary)):
        none_out = fn(None)
        c.ok(none_out.get("points") is None and none_out.get("columns") == []
             and none_out.get("units") == {} and bool(none_out.get("error"))
             and not _json_issues(none_out),
             "%s_summary(None) 安全结构（字段 None / error 标记 / 不抛）" % name)
        num_fields = (
            ("freq_min", "freq_max", "zre_min", "zre_max", "zim_min", "zim_max")
            if name == "eis" else
            ("e_min", "e_max", "i_min", "i_max", "t_min", "t_max")
        )
        c.ok(all(none_out.get(k) is None for k in num_fields),
             "%s_summary(None) 数值字段均为 None" % name)

    eis_empty = {
        "kind": "eis", "columns": list(EIS_COLUMNS), "units": dict(EIS_UNITS),
        "points": 0, "rows": [],
    }
    out_e = M.eis_summary(eis_empty)
    c.ok(out_e.get("points") == 0 and out_e.get("freq_min") is None
         and out_e.get("error") == "empty" and out_e.get("ok") is False,
         "EIS 空点（rows=[]）安全：points=0 / 极值 None / error=empty")

    missing_doc = {
        "kind": "eis", "columns": ["freq_hz"], "units": {"freq_hz": "Hz"},
        "points": 2, "rows": [[10.0], [20.0]],
    }
    out_m = M.eis_summary(missing_doc)
    c.ok(out_m.get("freq_min") == 10.0 and out_m.get("freq_max") == 20.0
         and out_m.get("zre_min") is None and out_m.get("zre_max") is None
         and out_m.get("zim_min") is None and "missing_columns" in str(out_m.get("error")),
         "EIS 缺列：已有列仍计算 / 缺列字段 None / error 标记", out_m.get("error"))

    cv_missing = {
        "kind": "lsv", "columns": ["e_v", "i_a"], "units": {"e_v": "V", "i_a": "A"},
        "points": 2, "rows": [[1.0, 0.001], [2.0, -0.001]],
    }
    out_cm = M.cv_summary(cv_missing)
    c.ok(out_cm.get("e_min") == 1.0 and out_cm.get("e_max") == 2.0
         and out_cm.get("t_min") is None and out_cm.get("t_max") is None
         and "time_s" in str(out_cm.get("error")),
         "CV 缺 time_s：e/i 正常 / t 为 None / error 标记")

    bad_rows = {
        "kind": "lsv",
        "columns": list(LSV_COLUMNS),
        "units": dict(LSV_UNITS),
        "points": 6,
        "rows": [
            [0.0, 0.1, 0.001, 0.0, 0.1],
            ["bad", None, float("nan"), None, None],
            [True, False, True, False, True],
            [1.0, float("inf"), float("-inf"), 0.0, 1.0],
            [2.0, 2.0, -0.002, 0.0, 2.0],
            "not-a-list",
        ],
    }
    out_bad = M.lsv_summary(bad_rows)
    c.ok(out_bad.get("e_min") == 0.1 and out_bad.get("e_max") == 2.0
         and out_bad.get("i_min") == -0.002 and out_bad.get("i_max") == 0.001
         and out_bad.get("t_min") == 0.0 and out_bad.get("t_max") == 2.0
         and not _json_issues(out_bad),
         "异常行（非数值/bool/NaN/Inf/非列表）被跳过，不抛出", out_bad)

    odd_doc = {
        "kind": "lsv", "columns": list(LSV_COLUMNS), "units": dict(LSV_UNITS),
        "points": 2, "rows": [[0.0, 5.0, 0.0, 0.0, 5.0], [1.0, 6.0, 0.0, 0.0, 6.0]],
    }
    out_odd = M.lsv_summary(odd_doc)
    c.ok(out_odd.get("ok") is True and out_odd.get("points") == 2
         and out_odd.get("t_min") == 0.0,
         "LSV 摘要正常路径（仅 time_s 列也参与 t 范围）")


# ------------------------------------------------------------------ fixture
def _group_of(label: str):
    if "PBSF" in label:
        return "experimental"
    if "STD" in label:
        return "control"
    return None


def _eis_state_of(label: str):
    if "0.1C-1圈" in label:
        return "0.1C-1"
    if "0.1C-3圈" in label:
        return "0.1C-3"
    if "1C-1圈" in label:
        return "1C-1"
    if "1C-50圈" in label:
        return "1C-50"
    return None


def _make_set_payload(items: list) -> dict:
    by_id = {item["experiment_id"]: item for item in items}
    roles = {
        "cv": {"experimental": [], "control": []},
        "eis": {"experimental": [], "control": []},
        "lsv": {"experimental": [], "control": []},
    }
    for item in items:
        if item.get("status") != "ready":
            continue
        label = item.get("label") or ""
        group = _group_of(label)
        if group is None:
            continue
        eid = item["experiment_id"]
        types = item.get("types") or []
        if "CV" in types:
            roles["cv"][group].append(eid)
        elif "EIS" in types:
            if _eis_state_of(label):
                roles["eis"][group].append(eid)
        elif "LSV" in types:
            if "还原" in label or "氧化" in label:
                roles["lsv"][group].append(eid)
    for kind in roles:
        for group in roles[kind]:
            roles[kind][group] = sorted(
                set(roles[kind][group]),
                key=lambda eid: (by_id[eid].get("label") or "",
                                 by_id[eid].get("source_path") or "", eid),
            )
    return {
        "schema_version": "report-set/1.0",
        "id": "dh_pbsf_compare",
        "device_id": "donghua_dh7006b",
        "name": "PBSF vs STD 电化学表征集",
        "status": "confirmed",
        "groups": {
            "experimental": {"label": "1 wt% PBSF"},
            "control": {"label": "STD"},
        },
        "roles": roles,
        "params": {
            "area_cm2": 1.0,
            "hc_mg": 6.78,
            "nominal_capacity_mah_g": 300.0,
            "cv_window_v": [0.01, 2.0],
            "cv_rates_mv_s": list(CV_RATES),
            "eis_freq_hz": [0.01, 100000],
            "eis_amplitude_mv": 5,
            "lsv_rate_mv_s": 0.5,
        },
        "source_config": "donghua/datasets/pbsf_compare.json",
        "updated_at": "2026-12-28T00:00:00+08:00",
    }


def _write_mini_experiment(root: Path, exp_id: str, rev_id: str, label: str,
                           stream_kind: str, types: list, points_doc: dict):
    base = root / "donghua" / "parsed" / exp_id / rev_id
    (base / "points").mkdir(parents=True, exist_ok=True)
    exp = {
        "schema_version": "donghua-experiment/1.0",
        "instrument_id": "donghua_dh7006b",
        "experiment_id": exp_id,
        "revision_id": rev_id,
        "label": label,
        "source_path": "mini/" + exp_id,
        "status": "ready",
        "types": list(types),
        "data_streams": [{
            "index": 0,
            "kind": stream_kind,
            "source_file": "0.dat",
            "points": points_doc.get("points", 0),
            "columns": list(points_doc.get("columns") or []),
            "units": dict(points_doc.get("units") or {}),
            "points_ref": "points/0.json",
        }],
        "files": [],
    }
    (base / "experiment.json").write_text(
        json.dumps(exp, ensure_ascii=False), encoding="utf-8"
    )
    (base / "points" / "0.json").write_text(
        json.dumps(points_doc, ensure_ascii=False), encoding="utf-8"
    )
    current = root / "donghua" / "current"
    current.mkdir(parents=True, exist_ok=True)
    (current / ("%s.json" % exp_id)).write_text(
        json.dumps({"experiment_id": exp_id, "revision_id": rev_id},
                   ensure_ascii=False),
        encoding="utf-8",
    )


# ------------------------------------------------------------------ ② 报告级
def test_report_metrics(c: Checker):
    c.section("② 报告级 report_metrics（本地样本 31 实验 + 自建 set_payload）")
    if not SAMPLE_ROOT.is_dir():
        print("  SKIP  本地样本目录不存在：东华测试软件原数据")
        return
    tmp_data = Path(tempfile.mkdtemp(prefix="dh_metrics_data_"))
    mini_root = Path(tempfile.mkdtemp(prefix="dh_metrics_mini_"))
    try:
        t0 = time.time()
        built = P.build_all_from_root(SAMPLE_ROOT, tmp_data)
        elapsed_build = time.time() - t0
        items = S.list_experiments(tmp_data)
        c.ok(len(built) == 31 and len(items) == 31,
             "临时 data-dir 建库 31 实验（耗时 %.1fs）" % elapsed_build,
             (len(built), len(items)))

        payload = _make_set_payload(items)
        roles = payload["roles"]
        c.ok(len(roles["cv"]["experimental"]) == 1 and len(roles["cv"]["control"]) == 1,
             "fixture roles.cv = 1/1")
        c.ok(len(roles["eis"]["experimental"]) == 8 and len(roles["eis"]["control"]) == 8,
             "fixture roles.eis = 8/8（4 状态 × n=2）")
        c.ok(len(roles["lsv"]["experimental"]) == 6 and len(roles["lsv"]["control"]) == 6,
             "fixture roles.lsv = 6/6（2 方向 × n=3）")

        payload_before = copy.deepcopy(payload)
        files_before = _snapshot_tree(tmp_data)
        t0 = time.time()
        result = M.report_metrics(tmp_data, payload)
        elapsed = time.time() - t0
        print("  INFO  report_metrics 耗时 %.1fs" % elapsed)
        c.ok(payload == payload_before, "report_metrics 不修改 set_payload")
        c.ok(_snapshot_tree(tmp_data) == files_before,
             "report_metrics 不写 data-dir（文件集/大小快照一致）")

        c.ok(isinstance(result, dict) and {"ok", "cv", "eis", "lsv", "errors"}.issubset(result.keys()),
             "顶层含 {ok, cv, eis, lsv, errors, meta}")
        c.ok(result.get("ok") is True and result.get("errors") == [],
             "顶层 ok=True / errors=[]", result.get("errors"))
        issues = _json_issues(result)
        c.ok(not issues, "结果纯 JSON 可序列化且无 NaN/Inf", issues[:5])
        try:
            json.dumps(result, ensure_ascii=False, allow_nan=False)
            dumped = True
        except Exception:
            dumped = False
        c.ok(dumped, "json.dumps(allow_nan=False) 成功")

        # -------- CV
        cv = result["cv"]
        c.ok(cv.get("ok") is True and cv.get("error") is None, "cv 子块 ok=True/error=None")
        c.ok(cv.get("rates_mv_s") == CV_RATES,
             "CV 扫速来自 params.cv_rates_mv_s（0.1..1.0）", cv.get("rates_mv_s"))
        c.ok(cv.get("units", {}).get("ipa") == "A" and cv.get("units", {}).get("epa") == "V",
             "CV units 元数据（A/V）")
        for group in ("experimental", "control"):
            gout = cv.get("groups", {}).get(group) or {}
            c.ok(gout.get("n") == 1 and gout.get("label"),
                 "CV %s 组 n=1 且有组标签" % group)
            rows = gout.get("rows") or []
            c.ok(len(rows) == 6 and [r["rate_mv_s"] for r in rows] == CV_RATES,
                 "CV %s 组 6 个扫速行" % group)
            c.ok(all(_is_num(r.get(k)) for r in rows for k in ("ipa", "ipc", "epa", "epc")),
                 "CV %s 组 ipa/ipc/epa/epc 均为数值" % group)
            c.ok(all(r["ipa"] > 0 and r["ipc"] < 0 for r in rows),
                 "CV %s 组 ipa>0 / ipc<0" % group)
            c.ok(all(r["epa"] > r["epc"] for r in rows),
                 "CV %s 组 epa > epc（氧化峰电位高于还原峰）" % group)
            c.ok(rows[-1]["ipa"] > rows[0]["ipa"] and rows[-1]["ipc"] < rows[0]["ipc"],
                 "CV %s 组峰电流随扫速增大（绝对值）" % group)
            fit = gout.get("fit") or {}
            an = fit.get("anodic") or {}
            ca = fit.get("cathodic") or {}
            c.ok(_is_num(an.get("K")) and an["K"] > 0
                 and _is_num(ca.get("K")) and ca["K"] < 0,
                 "CV %s RS 拟合 K 符号正确（阳极>0/阴极<0）" % group)
            c.ok(all(_is_num(f.get("R2")) and 0.0 < f["R2"] <= 1.0 for f in (an, ca)),
                 "CV %s RS 拟合 R² 在 (0,1]" % group)
            c.ok(_is_num(fit.get("Dapp_a")) and fit["Dapp_a"] > 0
                 and _is_num(fit.get("Dapp_c")) and fit["Dapp_c"] > 0,
                 "CV %s Dapp_a/Dapp_c 为正" % group)
            expect_da = (abs(an["K"]) / (2.69e5 * 1.0 ** 1.5 * 1.0 * 1.0)) ** 2
            expect_dc = (abs(ca["K"]) / (2.69e5 * 1.0 ** 1.5 * 1.0 * 1.0)) ** 2
            c.ok(abs(fit["Dapp_a"] - expect_da) <= 1e-24 * max(1.0, expect_da)
                 and abs(fit["Dapp_c"] - expect_dc) <= 1e-24 * max(1.0, expect_dc),
                 "CV %s Dapp 与 Randles–Sevcik 公式一致" % group)
        cvc = cv.get("comparison") or {}
        c.ok(cvc.get("rates_mv_s") == CV_RATES
             and len(cvc.get("dipa_pct") or []) == 6
             and len(cvc.get("gap_control_mv") or []) == 6
             and len(cvc.get("gap_experimental_mv") or []) == 6,
             "CV comparison 含 6 扫速的 dipa_pct / gap 数组")
        c.ok(all(_is_num(v) for v in (cvc.get("dipa_pct") or [])),
             "CV comparison dipa_pct 均为数值")
        dapp_cmp = cvc.get("Dapp_a") or {}
        c.ok(_is_num(dapp_cmp.get("experimental")) and _is_num(dapp_cmp.get("control"))
             and _is_num(dapp_cmp.get("ratio")) and dapp_cmp["ratio"] > 0,
             "CV comparison Dapp_a 含实验/对照/比值")
        exp_da = cv["groups"]["experimental"]["fit"]["Dapp_a"]
        ctl_da = cv["groups"]["control"]["fit"]["Dapp_a"]
        c.ok(abs(dapp_cmp["ratio"] - exp_da / ctl_da) < 1e-9,
             "CV comparison Dapp_a ratio = 实验/对照")

        # -------- EIS
        eis = result["eis"]
        c.ok(eis.get("ok") is True and eis.get("error") is None, "eis 子块 ok=True/error=None")
        c.ok(eis.get("states") == list(M.EIS_STATES), "EIS 4 状态定义齐全")
        c.ok(_is_num(eis.get("max_rmse_rel")) and 0.0 <= eis["max_rmse_rel"] < 0.10
             and eis.get("fit_ok") is True,
             "EIS 拟合质量 max_rmse_rel < 0.10（实测 %.4f）" % (eis.get("max_rmse_rel") or -1),
             eis.get("max_rmse_rel"))
        for group in ("experimental", "control"):
            states = ((eis.get("groups") or {}).get(group) or {}).get("states") or {}
            c.ok(set(states.keys()) == set(M.EIS_STATES),
                 "EIS %s 组 4 状态齐全" % group)
            for state in M.EIS_STATES:
                entry = states.get(state) or {}
                reps = entry.get("reps") or []
                mean = entry.get("mean") or {}
                c.ok(entry.get("n") == 2 and len(reps) == 2
                     and sorted(r.get("rep") for r in reps) == [1, 2],
                     "EIS %s %s n=2 且重复编号 1/2" % (group, state),
                     [r.get("rep") for r in reps])
                c.ok(all(_is_num(r.get(k)) for r in reps for k in M.EIS_PARAM_KEYS),
                     "EIS %s %s 每个 rep 含全部 11 参数且为数值" % (group, state))
                c.ok(all(k in mean for k in M.EIS_PARAM_KEYS)
                     and all(_is_num(mean.get(k)) for k in M.EIS_PARAM_KEYS),
                     "EIS %s %s mean 含全部 11 参数" % (group, state))
                if all(k in mean for k in M.EIS_PARAM_KEYS):
                    ok_mean = True
                    for key in M.EIS_PARAM_KEYS:
                        expect = sum(r[key] for r in reps) / len(reps)
                        if abs(mean[key] - expect) > 1e-9 * max(1.0, abs(expect)):
                            ok_mean = False
                            break
                    c.ok(ok_mean, "EIS %s %s mean = n=2 算术均值" % (group, state),
                         state)
                c.ok(mean.get("Rs", 0) > 0 and mean.get("Rf", 0) > 0
                     and mean.get("Rct", 0) > 0 and mean.get("R3", 0) > 0
                     and mean.get("tau_f", 0) > 0 and mean.get("tau_ct", 0) > 0
                     and mean.get("tau3", 0) > 0,
                     "EIS %s %s R/tau 为正" % (group, state))
                c.ok(all(0.3 <= mean.get(k, -1) <= 1.0
                         for k in ("alpha_f", "alpha_ct", "alpha3")),
                     "EIS %s %s alpha 在 [0.3,1.0]" % (group, state))
                c.ok(_is_num(mean.get("rmse_rel")) and 0.0 <= mean["rmse_rel"] < 0.10,
                     "EIS %s %s rmse_rel 合理 (<0.10)" % (group, state))
        eis_cmp = eis.get("comparison") or {}
        by_state = eis_cmp.get("by_state") or {}
        c.ok(set(by_state.keys()) == set(M.EIS_STATES),
             "EIS comparison.by_state 覆盖 4 状态")
        ok_cmp = True
        for state in M.EIS_STATES:
            item = by_state.get(state) or {}
            if not isinstance(item.get("Rf"), dict) or not isinstance(item.get("Rct"), dict):
                ok_cmp = False
                break
            if not (_is_num(item["Rf"].get("ratio")) and _is_num(item["Rct"].get("ratio"))):
                ok_cmp = False
                break
        c.ok(ok_cmp, "EIS 状态间 Rf/Rct 对比含 ratio")
        exp_01 = eis["groups"]["experimental"]["states"]["0.1C-1"]["mean"]
        ctl_01 = eis["groups"]["control"]["states"]["0.1C-1"]["mean"]
        rf_cmp = by_state["0.1C-1"]["Rf"]
        c.ok(abs(rf_cmp["ratio"] - exp_01["Rf"] / ctl_01["Rf"]) < 1e-9,
             "EIS comparison Rf ratio = 实验/对照")
        evo = eis_cmp.get("evolution") or {}
        c.ok("experimental" in evo and "control" in evo
             and "Rf" in evo["experimental"] and "Rct" in evo["control"],
             "EIS evolution 含 4 状态间变化（Rf/Rct）")

        # -------- LSV
        lsv = result["lsv"]
        c.ok(lsv.get("ok") is True and lsv.get("error") is None, "lsv 子块 ok=True/error=None")
        c.ok(lsv.get("area_cm2") == 1.0, "LSV area_cm2=1.0（来自 set params）")
        for direction in ("reduction", "oxidation"):
            block = lsv.get(direction) or {}
            for group in ("experimental", "control"):
                gout = (block.get("groups") or {}).get(group) or {}
                reps = gout.get("reps") or []
                feats = gout.get("features") or {}
                c.ok(gout.get("n") == 3 and len(reps) == 3
                     and sorted(r.get("rep") for r in reps) == [1, 2, 3],
                     "LSV %s %s n=3 且重复编号 1/2/3" % (direction, group),
                     [r.get("rep") for r in reps])
                c.ok(all(_is_num(r.get(k)) for r in reps
                         for k in ("E_min_v", "E_max_v")),
                     "LSV %s %s rep 电位字段为数值" % (direction, group))
                if direction == "reduction":
                    c.ok(_is_num(feats.get("E_half_v")) and 0.5 < feats["E_half_v"] < 1.5,
                         "LSV reduction %s E_half 在合理窗口 (0.5–1.5 V)" % group,
                         feats.get("E_half_v"))
                    c.ok(_is_num(feats.get("I_plateau_a_cm2"))
                         and feats["I_plateau_a_cm2"] < 0,
                         "LSV reduction %s I_plateau < 0（还原电流）" % group)
                    c.ok(_is_num(feats.get("I_085_a_cm2"))
                         and feats["I_085_a_cm2"] < 0,
                         "LSV reduction %s I_085 < 0" % group)
                    c.ok(_is_num(feats.get("E_onset_v"))
                         and feats["E_onset_v"] > feats["E_half_v"],
                         "LSV reduction %s 起始电位 > 半波电位" % group)
                    for key in ("E_half_v", "I_plateau_a_cm2", "I_085_a_cm2"):
                        expect = sum(r[key] for r in reps) / len(reps)
                        if abs(feats[key] - expect) > 1e-12 * max(1.0, abs(expect)):
                            c.ok(False, "LSV reduction %s %s = n=3 均值" % (group, key),
                                 (feats[key], expect))
                            break
                    else:
                        c.ok(True, "LSV reduction %s 特征为 n=3 均值" % group)
                    disp = gout.get("display") or {}
                    c.ok(abs(disp.get("I_plateau_ma_cm2", 0)
                             - feats["I_plateau_a_cm2"] * 1000.0) < 1e-9,
                         "LSV reduction %s 显示口径 mA/cm² = A/cm² × 1000" % group)
                else:
                    c.ok(_is_num(feats.get("E_onset_v"))
                         and 3.5 < feats["E_onset_v"] < 5.0,
                         "LSV oxidation %s E_onset 在合理窗口 (3.5–5.0 V)" % group,
                         feats.get("E_onset_v"))
                    vals = [feats.get("I_4_5_a_cm2"), feats.get("I_5_0_a_cm2"),
                            feats.get("I_5_4_a_cm2")]
                    c.ok(all(_is_num(v) and v > 0 for v in vals)
                         and vals[0] < vals[1] < vals[2],
                         "LSV oxidation %s 电流 4.5/5.0/5.4 V 为正且递增" % group, vals)
                    for key in ("I_4_5_a_cm2", "I_5_0_a_cm2", "I_5_4_a_cm2"):
                        ordered = sorted(r[key] for r in reps)
                        expect = ordered[len(ordered) // 2]
                        if abs(feats[key] - expect) > 1e-12 * max(1.0, abs(expect)):
                            c.ok(False, "LSV oxidation %s %s = n=3 中位（上中位）"
                                 % (group, key), (feats[key], expect))
                            break
                    else:
                        c.ok(True, "LSV oxidation %s 电流特征为 n=3 中位聚合" % group)
                    disp = gout.get("display") or {}
                    c.ok(abs(disp.get("I_4_5_ma_cm2", 0)
                             - feats["I_4_5_a_cm2"] * 1000.0) < 1e-9,
                         "LSV oxidation %s 显示口径 mA/cm² = A/cm² × 1000" % group)
            comp = block.get("comparison") or {}
            if direction == "reduction":
                exp_f = ((block.get("groups") or {}).get("experimental") or {}).get("features") or {}
                ctl_f = ((block.get("groups") or {}).get("control") or {}).get("features") or {}
                c.ok(_is_num(comp.get("dE_half_mv"))
                     and abs(comp["dE_half_mv"]
                             - (exp_f["E_half_v"] - ctl_f["E_half_v"]) * 1000.0) < 1e-9,
                     "LSV reduction comparison dE_half_mv = 实验-对照")
                expect_pct = (abs(exp_f["I_plateau_a_cm2"]) / abs(ctl_f["I_plateau_a_cm2"]) - 1.0) * 100.0
                c.ok(_is_num(comp.get("dI_plateau_pct"))
                     and abs(comp["dI_plateau_pct"] - expect_pct) < 1e-9,
                     "LSV reduction dI_plateau_pct = |实验|/|对照|-1")
                c.ok(_is_num(comp.get("ratio_I_plateau"))
                     and comp["ratio_I_plateau"] > 0,
                     "LSV reduction ratio_I_plateau > 0")
            else:
                exp_f = ((block.get("groups") or {}).get("experimental") or {}).get("features") or {}
                ctl_f = ((block.get("groups") or {}).get("control") or {}).get("features") or {}
                c.ok(_is_num(comp.get("dE_onset_mv"))
                     and abs(comp["dE_onset_mv"]
                             - (exp_f["E_onset_v"] - ctl_f["E_onset_v"]) * 1000.0) < 1e-9,
                     "LSV oxidation dE_onset_mv = 实验-对照")
                expect_ratio = exp_f["I_4_5_a_cm2"] / ctl_f["I_4_5_a_cm2"]
                c.ok(_is_num(comp.get("ratio_4_5"))
                     and abs(comp["ratio_4_5"] - expect_ratio) < 1e-9
                     and _is_num(comp.get("pct_4_5"))
                     and abs(comp["pct_4_5"] - (expect_ratio - 1.0) * 100.0) < 1e-9,
                     "LSV oxidation ratio_4_5 / pct_4_5 一致")
                c.ok(_is_num(comp.get("ratio_5_0")) and _is_num(comp.get("ratio_5_4"))
                     and comp["ratio_5_0"] > 0 and comp["ratio_5_4"] > 0,
                     "LSV oxidation ratio_5_0 / ratio_5_4 > 0")
                c.ok(_is_num(comp.get("spike_max_ma_cm2")) and comp["spike_max_ma_cm2"] > 0
                     and _is_num(comp.get("spike_max_a_cm2"))
                     and abs(comp["spike_max_ma_cm2"] - comp["spike_max_a_cm2"] * 1000.0) < 1e-9,
                     "LSV oxidation spike_max 单位换算一致")
            for group in ("experimental", "control"):
                mc = ((block.get("median_curve") or {}).get(group))
                c.ok(isinstance(mc, dict) and len(mc.get("E_v") or []) == len(mc.get("I_a_cm2") or [])
                     == len(mc.get("I_ma_cm2") or []) and 2 <= len(mc.get("E_v") or []) <= 200,
                     "LSV %s %s 中位曲线点数一致且 <=200" % (direction, group))
                if not isinstance(mc, dict):
                    continue
                e_vals = mc["E_v"]
                c.ok(all(e_vals[i] < e_vals[i + 1] for i in range(len(e_vals) - 1)),
                     "LSV %s %s 中位曲线 E 严格递增" % (direction, group))
                c.ok(all(abs(mc["I_ma_cm2"][i] - mc["I_a_cm2"][i] * 1000.0) < 1e-12
                         for i in range(len(e_vals))),
                     "LSV %s %s 中位曲线 A/cm² 与 mA/cm² 自洽" % (direction, group))
                if direction == "oxidation":
                    c.ok(mc.get("medfilt") == 9,
                         "LSV oxidation %s 中位曲线先 medfilt(9)" % group)
                    exp_cmp = block.get("comparison") or {}
                    if group == "experimental" and _is_num(exp_cmp.get("spike_max_ma_cm2")):
                        c.ok(max(mc["I_ma_cm2"]) < exp_cmp["spike_max_ma_cm2"],
                             "LSV oxidation 中位曲线不叠加单样品尖峰（max %.2f < spike %.2f mA/cm²）"
                             % (max(mc["I_ma_cm2"]), exp_cmp["spike_max_ma_cm2"]))
                else:
                    c.ok(mc.get("medfilt") == 0,
                         "LSV reduction %s 中位曲线不做 medfilt" % group)

        # -------- 参数覆盖（仅 LSV 子集，避免重复拟合 EIS；area_cm2=2.0 且用 {value,source} 包装）
        subset = copy.deepcopy(payload)
        subset["roles"] = {"lsv": copy.deepcopy(payload["roles"]["lsv"])}
        subset_before = copy.deepcopy(subset)
        override = {"area_cm2": {"value": 2.0, "source": "user"}}
        override_before = copy.deepcopy(override)
        files_before2 = _snapshot_tree(tmp_data)
        t0 = time.time()
        res2 = M.report_metrics(tmp_data, subset, params=override)
        print("  INFO  report_metrics(lsv 子集 + params 覆盖) 耗时 %.1fs" % (time.time() - t0))
        c.ok(override == override_before, "report_metrics 不修改 params 覆盖入参")
        c.ok(subset == subset_before, "子集 payload 未被修改")
        c.ok(subset["roles"]["lsv"] == payload["roles"]["lsv"], "子集 roles.lsv 与原始一致")
        c.ok(_snapshot_tree(tmp_data) == files_before2,
             "子集调用不写 data-dir")
        c.ok(res2.get("ok") is False and res2.get("errors"),
             "缺 cv/eis roles → 顶层 ok=False 且 errors 非空")
        c.ok(res2["cv"].get("ok") is False and bool(res2["cv"].get("error"))
             and res2["eis"].get("ok") is False and bool(res2["eis"].get("error")),
             "缺 roles 的 cv/eis 子块 ok=False + error", (res2["cv"].get("error"), res2["eis"].get("error")))
        c.ok(res2["lsv"].get("ok") is True and res2["lsv"].get("area_cm2") == 2.0,
             "params 覆盖 area_cm2=2.0 生效（优先于 set params 的 1.0）",
             res2["lsv"].get("area_cm2"))
        c.ok(not _json_issues(res2), "子集结果仍为纯 JSON 且无 NaN/Inf", _json_issues(res2)[:3])
        exp_r = res2["lsv"]["reduction"]["groups"]["experimental"]["features"]
        ctl_r = res2["lsv"]["reduction"]["groups"]["control"]["features"]
        ref_exp = lsv["reduction"]["groups"]["experimental"]["features"]
        ref_ctl = lsv["reduction"]["groups"]["control"]["features"]
        c.ok(abs(exp_r["I_plateau_a_cm2"] - ref_exp["I_plateau_a_cm2"] / 2.0) < 1e-12
             and abs(ctl_r["I_plateau_a_cm2"] - ref_ctl["I_plateau_a_cm2"] / 2.0) < 1e-12,
             "area_cm2 翻倍 → 电流密度减半（A/cm²）")
        c.ok(abs(exp_r["E_half_v"] - ref_exp["E_half_v"]) < 1e-12
             and abs(res2["lsv"]["reduction"]["comparison"]["ratio_I_plateau"]
                     - lsv["reduction"]["comparison"]["ratio_I_plateau"]) < 1e-12,
             "area_cm2 不影响电位与相对比值")
        ox2 = res2["lsv"]["oxidation"]["groups"]["experimental"]["features"]
        ox_ref = lsv["oxidation"]["groups"]["experimental"]["features"]
        c.ok(abs(ox2["I_4_5_a_cm2"] - ox_ref["I_4_5_a_cm2"] / 2.0) < 1e-12,
             "area_cm2 翻倍 → 氧化 4.5 V 电流密度减半")

        # -------- 容错：None payload / 空 roles / 不存在成员（真实 data-dir，不触发拟合）
        for label_name, bad_payload in (
            ("None", None),
            ("空 roles", {"roles": {}}),
            ("不存在成员", {
                "groups": {"experimental": {"label": "1 wt% PBSF"}, "control": {"label": "STD"}},
                "roles": {
                    "cv": {"experimental": ["DH-deadbeef"], "control": []},
                    "eis": {"experimental": ["DH-deadbeef"], "control": []},
                    "lsv": {"experimental": ["DH-deadbeef"], "control": []},
                },
                "params": {"area_cm2": 1.0},
            }),
        ):
            try:
                res_bad = M.report_metrics(tmp_data, bad_payload)
                ok_raise = False
            except Exception as exc:
                res_bad = None
                ok_raise = True
                err_exc = str(exc)
            c.ok(not ok_raise and isinstance(res_bad, dict)
                 and res_bad.get("ok") is False and res_bad.get("errors")
                 and all(res_bad[k].get("ok") is False and bool(res_bad[k].get("error"))
                         for k in ("cv", "eis", "lsv")),
                 "容错（%s）：不抛异常，三个子块 ok=False + error" % label_name,
                 err_exc if ok_raise else "")
            if isinstance(res_bad, dict):
                c.ok(not _json_issues(res_bad),
                     "容错（%s）：结果仍纯 JSON 无 NaN/Inf" % label_name,
                     _json_issues(res_bad)[:3])

        # -------- 容错：空点 / 点数不足 / 拟合前期失败（自建最小 data-dir，无慢拟合）
        c.section("③ 容错：最小 data-dir（点数不足 / 空点）不抛异常 + 子块错误标记")
        mini_cv = {
            "schema_version": "donghua-points/1.0", "stream": 0, "kind": "lsv",
            "columns": list(LSV_COLUMNS), "units": dict(LSV_UNITS),
            "points": 2, "rows": [[0.0, 0.1, 0.0, 0.0, 0.1], [1.0, 0.2, 0.0, 0.0, 0.2]],
        }
        mini_eis = {
            "schema_version": "donghua-points/1.0", "stream": 0, "kind": "eis",
            "columns": list(EIS_COLUMNS), "units": dict(EIS_UNITS),
            "points": 2, "rows": [
                [1.0, -0.5, 1.118, 100000.0, -26.5, 0.5, 0.87],
                [2.0, -1.0, 2.236, 1000.0, -26.5, 1.0, 0.87],
            ],
        }
        mini_lsv = {
            "schema_version": "donghua-points/1.0", "stream": 0, "kind": "lsv",
            "columns": list(LSV_COLUMNS), "units": dict(LSV_UNITS),
            "points": 0, "rows": [],
        }
        _write_mini_experiment(mini_root, "DH-00000001", "r-000000000001",
                               "CV-STD-mini-1", "lsv", ["CV"], mini_cv)
        _write_mini_experiment(mini_root, "DH-00000002", "r-000000000002",
                               "EIS-HC-醚类（STD）-1C-1圈-1", "eis", ["EIS"], mini_eis)
        _write_mini_experiment(mini_root, "DH-00000003", "r-000000000003",
                               "STD-LSV（还原0.01V）-0.5mVs-1", "lsv", ["LSV"], mini_lsv)
        mini_payload = {
            "schema_version": "report-set/1.0",
            "id": "mini",
            "device_id": "donghua_dh7006b",
            "groups": {"experimental": {"label": "1 wt% PBSF"}, "control": {"label": "STD"}},
            "roles": {
                "cv": {"experimental": [], "control": ["DH-00000001"]},
                "eis": {"experimental": [], "control": ["DH-00000002"]},
                "lsv": {"experimental": [], "control": ["DH-00000003"]},
            },
            "params": {"area_cm2": 1.0},
        }
        try:
            t0 = time.time()
            res_mini = M.report_metrics(mini_root, mini_payload)
            elapsed_mini = time.time() - t0
            ok_raise = False
        except Exception as exc:
            res_mini = None
            ok_raise = True
            err_exc = str(exc)
        c.ok(not ok_raise, "最小 data-dir 调用不抛异常", err_exc if ok_raise else "")
        if isinstance(res_mini, dict):
            c.ok(elapsed_mini < 5.0, "点数不足/空点在拟合前快速失败（%.2fs）" % elapsed_mini)
            c.ok(res_mini.get("ok") is False and res_mini.get("errors"),
                 "最小 data-dir 顶层 ok=False / errors 非空")
            cv_err = str(res_mini["cv"].get("error") or "")
            eis_err = str(res_mini["eis"].get("error") or "")
            lsv_err = str(res_mini["lsv"].get("error") or "")
            c.ok(res_mini["cv"].get("ok") is False and "insufficient_points" in cv_err,
                 "CV 点数不足 → ok=False + insufficient_points", cv_err[:120])
            c.ok(res_mini["eis"].get("ok") is False and "insufficient_points" in eis_err,
                 "EIS 点数不足 → ok=False + insufficient_points（不触发慢拟合）", eis_err[:120])
            c.ok(res_mini["lsv"].get("ok") is False and "empty_points" in lsv_err,
                 "LSV 空点 → ok=False + empty_points", lsv_err[:120])
            c.ok(not _json_issues(res_mini), "最小 data-dir 结果纯 JSON 无 NaN/Inf",
                 _json_issues(res_mini)[:3])
        else:
            c.ok(False, "最小 data-dir 返回 dict")
    finally:
        shutil.rmtree(tmp_data, ignore_errors=True)
        shutil.rmtree(mini_root, ignore_errors=True)


def main() -> int:
    c = Checker()
    test_summaries(c)

    try:
        import numpy as _np
        import scipy as _sp
        deps_ok = True
        dep_desc = "numpy %s / scipy %s" % (_np.__version__, _sp.__version__)
    except Exception as exc:  # noqa: BLE001
        deps_ok = False
        dep_desc = str(exc)

    if not deps_ok:
        print(BAR)
        print("SKIP 报告级测试：缺少 numpy/scipy（%s）" % dep_desc)
        print(BAR)
    else:
        print("依赖：%s" % dep_desc)
        test_report_metrics(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
