#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""程序算数（新威四角色指标 + 东华 CV/EIS/LSV 指标与图表数据）。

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

from fusion_build_spec import (
    BASELINE_CYCLE, BuildError, DONGHUA, DQDV_CYCLES, EIS_STATES
)
from fusion_build_common import _dg, _diff, _round, _sanitize_text
from fusion_build_inputs import (
    _a4_params, _dataset_meta, _donghua_members, _donghua_set_payload, _neware_roles
)

def _clean_peaks(pk) -> dict:
    pk = pk if isinstance(pk, dict) else {}
    out = {}
    for br in ("chg", "dis"):
        item = pk.get(br)
        if isinstance(item, dict):
            out[br] = {
                "voltage_V": item.get("voltage_V"),
                "dQdV": item.get("dQdV"),
            }
    return out


def _style_label(cell, role: str) -> str:
    return "%s 组" % role


def _neware_metrics_from_cells(cells: dict, pctx: dict, warnings: list,
                               role_meta: dict) -> tuple[dict, dict]:
    """由 load_cell 结果算 neware 指标 + 图数据（只读、不改公式）。"""
    try:
        import report_pack_stats as RPS
        import figures_data as FD
    except Exception as exc:
        raise BuildError("新威指标模块不可用：%s" % type(exc).__name__)

    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    mass_mg = float(pctx["active_mass_mg"]["value"])
    nominal_cap = float(pctx["nominal_capacity_mah_g"]["value"])
    nominal_mah = nominal_cap * mass_mg / 1000.0

    def role_summary(role: str) -> dict:
        return {"role": role, "label": exp_label if role in ("a", "c") else ctl_label,
                "dataset_id": role_meta[role]["dataset_id"]}

    # ---- 首圈 ----
    def first_one(role: str) -> dict:
        f = cells[role].get("first") or {}
        d = role_summary(role)
        d.update({
            "charge_sp": f.get("charge_sp"),
            "discharge_sp": f.get("discharge_sp"),
            "irreversible_sp": f.get("irreversible_sp"),
            "ce": f.get("ce"),
        })
        return d

    fc_e = first_one("a")
    fc_c = first_one("b")
    first_cycle = {
        "experimental": fc_e,
        "control": fc_c,
        "diff": {
            "ce_pp": _diff(fc_e.get("ce"), fc_c.get("ce"), 2),
            "irreversible_sp": _diff(fc_e.get("irreversible_sp"),
                                     fc_c.get("irreversible_sp"), 2),
            "discharge_sp": _diff(fc_e.get("discharge_sp"),
                                  fc_c.get("discharge_sp"), 2),
            "charge_sp": _diff(fc_e.get("charge_sp"), fc_c.get("charge_sp"), 2),
        },
    }

    # ---- 长循环 ----
    def long_one(role: str) -> dict:
        cell = cells[role]
        ret_rel = cell.get("retention_rel_base") or {}
        ret_last = None
        if isinstance(ret_rel, dict) and ret_rel:
            keys = [k for k in ret_rel if isinstance(k, int)]
            if keys:
                ret_last = ret_rel.get(max(keys))
        pk = RPS.peaks(cell.get("dqdv") or {})
        d = role_summary(role)
        d.update({
            "effective_cycles": cell.get("effective_cycles"),
            "cycle_range": cell.get("cycle_range"),
            "baseline_cycle": BASELINE_CYCLE,
            "retention_last_pct": _round(ret_last, 2),
            "ce_steady_mean": cell.get("ce_steady_mean"),
            "fade_rate_mah_g_100c": cell.get("fade_rate_linear_fit"),
            "fade_rate_unreliable": cell.get("fade_rate_unreliable"),
            "avg_discharge_voltage_first_v": cell.get("dis_v_first"),
            "avg_discharge_voltage_last_v": cell.get("dis_v_last"),
            "voltage_fade_slope_mv_100c": cell.get("avgv_slope_mv_100c"),
            "dv_mean_mv": cell.get("dv_mean"),
            "dqdv_peak_charge_v": (pk.get("chg") or {}).get("voltage_V"),
            "dqdv_peak_discharge_v": (pk.get("dis") or {}).get("voltage_V"),
        })
        return d

    lc_e, lc_c = long_one("a"), long_one("b")
    long_cycle = {"baseline_cycle": BASELINE_CYCLE,
                  "experimental": lc_e, "control": lc_c}

    # ---- 倍率 ----
    rs_cells = {"c": cells["c"], "d": cells["d"]}
    rs_labels = {"c": exp_label, "d": ctl_label}
    try:
        rs = RPS.rate_step_stats(rs_cells, rs_labels, ["c", "d"], nominal_mah)
    except Exception as exc:
        warnings.append("倍率分档统计失败：%s" % type(exc).__name__)
        rs = {"pairs": [exp_label, ctl_label], "steps": [], "retention": {}}
    steps = []
    for st in rs.get("steps") or []:
        steps.append({
            "label": st.get("label"),
            "a": _round(st.get("a"), 2),
            "b": _round(st.get("b"), 2),
            "diff": _round(st.get("diff"), 2),
            "a_cycle": st.get("a_cycle"),
            "b_cycle": st.get("b_cycle"),
        })
    ret_raw = rs.get("retention") or {}
    rate = {
        "c_rate_def": pctx["c_rate_def"]["value"],
        "nominal_capacity_mah_g": nominal_cap,
        "active_mass_mg": mass_mg,
        "nominal_capacity_mah": _round(nominal_mah, 6),
        "experimental": dict(role_summary("c"), effective_cycles=(
            cells["c"].get("effective_cycles")), rate_labels=[
                r.get("label") for r in FD.rates_from_cs(
                    cells["c"].get("cs_plot") or [], nominal_mah)]),
        "control": dict(role_summary("d"), effective_cycles=(
            cells["d"].get("effective_cycles")), rate_labels=[
                r.get("label") for r in FD.rates_from_cs(
                    cells["d"].get("cs_plot") or [], nominal_mah)]),
        "steps": steps,
        "retention": {
            "keep_pct": [_round(v, 1) for v in (ret_raw.get("keep_pct") or [])],
            "recover_pct": [_round(v, 1) for v in (ret_raw.get("recover_pct") or [])],
            "hi_label": ret_raw.get("hi_label"),
        },
    }

    # ---- 电压极化 ----
    def voltage_one(role: str) -> dict:
        cell = cells[role]
        d = role_summary(role)
        d.update({
            "effective_cycles": cell.get("effective_cycles"),
            "avg_discharge_voltage_first_v": cell.get("dis_v_first"),
            "avg_discharge_voltage_last_v": cell.get("dis_v_last"),
            "voltage_fade_slope_mv_100c": cell.get("avgv_slope_mv_100c"),
            "dv_mean_mv": cell.get("dv_mean"),
            "dv_last_mv": cell.get("dv_last"),
            "avg_v_trend": cell.get("avg_v_trend"),
            "dv_trend": cell.get("dv_trend"),
        })
        return d

    v_e, v_c = voltage_one("a"), voltage_one("b")
    voltage = {
        "experimental": v_e,
        "control": v_c,
        "diff": {"dv_mean_mv": _diff(v_e.get("dv_mean_mv"),
                                     v_c.get("dv_mean_mv"), 1)},
    }

    # ---- dQ/dV ----
    def dqdv_one(role: str) -> dict:
        cell = cells[role]
        peaks_multi = cell.get("peaks_multi") or {}
        pbc = {}
        for cyc in sorted(peaks_multi, key=lambda c: int(c)):
            pbc[str(cyc)] = _clean_peaks(peaks_multi.get(cyc))
        gaps = cell.get("peak_gaps_mv") or {}
        gap_by = {}
        for cyc in sorted(gaps, key=lambda c: int(c)):
            gap_by[str(cyc)] = gaps.get(cyc)
        d = role_summary(role)
        d.update({
            "cycles_drawn": list(cell.get("dqdv_cycles_drawn") or []),
            "cycles_missing": list(cell.get("dqdv_cycles_missing") or []),
            "peak_first": _clean_peaks(RPS.peaks(cell.get("dqdv") or {})),
            "peaks_by_cycle": pbc,
            "peak_gap_mv_by_cycle": gap_by,
            "peak_gap_first_mv": cell.get("peak_gap_first_mv"),
            "peak_gap_last_mv": cell.get("peak_gap_last_mv"),
            "peak_gap_trend": cell.get("peak_gap_trend"),
        })
        return d

    dqdv = {"experimental": dqdv_one("a"), "control": dqdv_one("b")}

    metrics_neware = {
        "first_cycle": first_cycle,
        "long_cycle": long_cycle,
        "rate": rate,
        "voltage": voltage,
        "dqdv": dqdv,
    }

    # ---- 图数据（轻量副本；只取绘图所需）----
    def cs_points(cell) -> list:
        out = []
        for c in cell.get("cs_plot") or []:
            out.append({
                "cycle": c.get("cycle"),
                "dis_sp": _round(c.get("dis_sp"), 4),
                "chg_sp": _round(c.get("chg_sp"), 4),
                "ce": _round(c.get("ce"), 3),
                "dis": _round(c.get("dis"), 6),
                "chg": _round(c.get("chg"), 6),
                "chg_eng": _round(c.get("chg_eng"), 6),
                "dis_eng": _round(c.get("dis_eng"), 6),
            })
        return out

    def vq_branch(points) -> list:
        out = []
        pts = list(points or [])
        if len(pts) > 600:
            step = max(1, len(pts) // 600)
            pts = pts[::step] + [pts[-1]]
        for p in pts:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                out.append([_round(p[0], 5), _round(p[1], 5)])
        return out

    def first_chart(role: str) -> dict:
        cell = cells[role]
        vq = cell.get("vq1") or {}
        return {
            "label": exp_label if role == "a" else ctl_label,
            "role": "实验样" if role == "a" else "对比样",
            "charge": vq_branch(vq.get("charge")),
            "discharge": vq_branch(vq.get("discharge")),
            "ice": _round(vq.get("ice"), 3),
        }

    def dqdv_multi(cell) -> dict:
        dm = cell.get("dqdv_multi") or {}
        out = {}
        for cyc in sorted(dm, key=lambda c: int(c)):
            brs = dm.get(cyc) or {}
            out[str(cyc)] = {
                "chg": [[_round(v, 4), _round(q, 4)]
                        for v, q in (brs.get("chg") or [])],
                "dis": [[_round(v, 4), _round(q, 4)]
                        for v, q in (brs.get("dis") or [])],
            }
        return out

    def rates_list(cell) -> list:
        out = []
        for r in FD.rates_from_cs(cell.get("cs_plot") or [], nominal_mah):
            out.append({"cycle": r.get("cycle"), "rate": r.get("rate"),
                        "label": r.get("label")})
        return out

    chart_neware = {
        "first_cycle": {"experimental": first_chart("a"),
                        "control": first_chart("b")},
        "long_cycle": {
            "experimental": {"label": exp_label, "role": "实验样",
                             "points": cs_points(cells["a"])},
            "control": {"label": ctl_label, "role": "对比样",
                        "points": cs_points(cells["b"])},
        },
        "rate": {
            "experimental": {"label": exp_label, "role": "实验样",
                             "points": cs_points(cells["c"]),
                             "rates": rates_list(cells["c"])},
            "control": {"label": ctl_label, "role": "对比样",
                        "points": cs_points(cells["d"]),
                        "rates": rates_list(cells["d"])},
        },
        "avg_voltage": {
            "experimental": {"label": exp_label, "role": "实验样",
                             "points": cs_points(cells["a"])},
            "control": {"label": ctl_label, "role": "对比样",
                        "points": cs_points(cells["b"])},
        },
        "dqdv": {
            "experimental": {
                "label": exp_label, "role": "实验样",
                "cycles_drawn": list(cells["a"].get("dqdv_cycles_drawn") or []),
                "cycles_missing": list(cells["a"].get("dqdv_cycles_missing") or []),
                "multi": dqdv_multi(cells["a"]),
            },
            "control": {
                "label": ctl_label, "role": "对比样",
                "cycles_drawn": list(cells["b"].get("dqdv_cycles_drawn") or []),
                "cycles_missing": list(cells["b"].get("dqdv_cycles_missing") or []),
                "multi": dqdv_multi(cells["b"]),
            },
        },
    }
    return metrics_neware, chart_neware


def _compute_neware(data_dir: Path, sel: dict, pctx: dict,
                    warnings: list) -> tuple[dict, dict, dict]:
    try:
        import report_pack_cells as RPC
    except Exception as exc:
        raise BuildError("新威报告数据模块不可用：%s" % type(exc).__name__)
    roles = _neware_roles(sel)
    mass_mg = float(pctx["active_mass_mg"]["value"])
    cells = {}
    role_meta = {}
    for role in ("a", "b", "c", "d"):
        did = roles[role].get("dataset_id")
        if not isinstance(did, str) or not did:
            raise BuildError("selection.neware_bts_188.roles.%s 缺少 dataset_id" % role)
        cell = RPC.load_cell(Path(data_dir), did, mass_mg,
                             dqdv_cycles=list(DQDV_CYCLES))
        if not cell:
            raise BuildError("新威角色 %s 数据集不可用：%s" % (role, did))
        if cell.get("error"):
            raise BuildError("新威角色 %s 数据无法用于报告：%s"
                             % (role, cell.get("error")))
        cells[role] = cell
        role_meta[role] = _dataset_meta(did, roles[role].get("entry"))
    metrics_neware, chart_neware = _neware_metrics_from_cells(
        cells, pctx, warnings, role_meta)
    return metrics_neware, chart_neware, role_meta


def _mean_eis_spectra(spectra: list, np):
    """n=2 实测均值（同频点直接平均；频率不同则在重叠区间插值）。"""
    cleaned = [s for s in spectra if s and len(s.get("freq", [])) >= 4]
    if not cleaned:
        return None
    f0 = np.asarray(cleaned[0]["freq"], dtype=float)
    same = all(len(s["freq"]) == len(f0)
               and np.allclose(np.asarray(s["freq"], dtype=float), f0)
               for s in cleaned)
    if same:
        zr = np.mean([np.asarray(s["zre"], dtype=float) for s in cleaned], axis=0)
        zi = np.mean([np.asarray(s["zim"], dtype=float) for s in cleaned], axis=0)
        return {"freq": f0, "zre": zr, "zim": zi}
    lo = max(min(float(np.min(s["freq"]))) for s in cleaned)
    hi = min(max(float(np.max(s["freq"]))) for s in cleaned)
    if hi <= lo or lo <= 0:
        s = cleaned[0]
        return {"freq": np.asarray(s["freq"], dtype=float),
                "zre": np.asarray(s["zre"], dtype=float),
                "zim": np.asarray(s["zim"], dtype=float)}
    grid = np.logspace(math.log10(hi), math.log10(lo), 120)
    zrs, zis = [], []
    for s in cleaned:
        fs = np.asarray(s["freq"], dtype=float)
        order = np.argsort(fs)
        zrs.append(np.interp(grid, fs[order],
                             np.asarray(s["zre"], dtype=float)[order]))
        zis.append(np.interp(grid, fs[order],
                             np.asarray(s["zim"], dtype=float)[order]))
    return {"freq": grid,
            "zre": np.mean(np.asarray(zrs), axis=0),
            "zim": np.mean(np.asarray(zis), axis=0)}


def _eis_model_curve(freq, params, np):
    p = params if isinstance(params, dict) else {}
    try:
        w = 2.0 * np.pi * np.asarray(freq, dtype=float)
        z = np.full_like(w, float(p.get("Rs")), dtype=complex)
        z = z + float(p.get("Rf")) / (1 + (1j * w * float(p.get("tau_f")))
                                      ** float(p.get("alpha_f")))
        z = z + float(p.get("Rct")) / (1 + (1j * w * float(p.get("tau_ct")))
                                       ** float(p.get("alpha_ct")))
        if (p.get("R3") is not None and p.get("tau3") is not None
                and p.get("alpha3") is not None):
            z = z + float(p["R3"]) / (1 + (1j * w * float(p["tau3"]))
                                      ** float(p["alpha3"]))
        return {"zre": z.real, "zim": z.imag}
    except Exception:
        return None


def _minmax_downsample(xs, ys, max_points: int = 800):
    n = len(xs)
    if n <= max_points:
        return list(xs), list(ys)
    bucket = max(2, n // max(1, max_points // 2))
    ox, oy = [], []
    for start in range(0, n, bucket):
        seg = range(start, min(n, start + bucket))
        idxs = list(seg)
        if not idxs:
            continue
        i_min = min(idxs, key=lambda i: ys[i] if ys[i] is not None else 0)
        i_max = max(idxs, key=lambda i: ys[i] if ys[i] is not None else 0)
        for i in sorted({idxs[0], i_min, i_max, idxs[-1]}):
            ox.append(_round(xs[i], 5))
            oy.append(_round(ys[i], 5))
    return ox, oy


def _build_donghua_chart_data(data_dir: Path, sel: dict, dh_metrics: dict,
                              pctx: dict, warnings: list) -> dict:
    """东华图数据：LSV 中位曲线（来自 A4）+ EIS 实测均值/拟合曲线 + CV 回线/R-S。"""
    try:
        import numpy as np
    except Exception as exc:
        raise BuildError("numpy 不可用，无法生成东华图数据：%s" % type(exc).__name__)
    try:
        import donghua_store as store
    except Exception as exc:
        raise BuildError("donghua_store 不可用：%s" % type(exc).__name__)
    try:
        import donghua_metrics as DM
    except Exception as exc:
        raise BuildError("donghua_metrics 不可用：%s" % type(exc).__name__)

    out = {"lsv": {}, "eis": {"states": {}}, "cv": {}}

    # ---- LSV 中位曲线（来自 A4 输出，不重算）----
    for direction in ("reduction", "oxidation"):
        block = {}
        for group in ("experimental", "control"):
            mc = _dg(dh_metrics, "lsv", direction, "median_curve", group)
            if isinstance(mc, dict):
                block[group] = {
                    "label": str(pctx["experimental_label" if group == "experimental"
                                      else "control_label"]["value"]),
                    "E_v": list(mc.get("E_v") or []),
                    "I_ma_cm2": list(mc.get("I_ma_cm2") or []),
                    "points": mc.get("points"),
                    "medfilt": mc.get("medfilt"),
                    "n_curves": mc.get("n_curves"),
                }
            else:
                block[group] = None
        out["lsv"][direction] = block

    # ---- EIS 四状态 Nyquist（n=2 实测均值 + 三元 RQ 拟合）----
    for state in EIS_STATES:
        state_entry = {}
        for group in ("experimental", "control"):
            members = _donghua_members(sel, "eis", group)
            spectra = []
            for m in members:
                label = str(m.get("label") or "")
                if DM._parse_eis_state(label) != state:
                    continue
                eid = m.get("experiment_id")
                if not eid:
                    continue
                doc = store.points(Path(data_dir), eid, 0)
                if not isinstance(doc, dict):
                    continue
                built = DM._points_to_eis(doc, np)
                if built.get("ok"):
                    spectra.append(built)
            mean = _mean_eis_spectra(spectra, np)
            if mean is None:
                warnings.append("EIS 图数据缺失：%s/%s" % (state, group))
                state_entry[group] = None
                continue
            params_mean = _dg(dh_metrics, "eis", "groups", group, "states",
                              state, "mean") or {}
            fit = _eis_model_curve(mean["freq"], params_mean, np)
            state_entry[group] = {
                "label": str(pctx["experimental_label" if group == "experimental"
                                  else "control_label"]["value"]),
                "n_spectra": len(spectra),
                "freq": [float(v) for v in mean["freq"]],
                "zre": [_round(v, 5) for v in mean["zre"]],
                "zim": [_round(v, 5) for v in mean["zim"]],
                "fit_zre": ([_round(v, 5) for v in fit["zre"]]
                            if fit is not None else None),
                "fit_zim": ([_round(v, 5) for v in fit["zim"]]
                            if fit is not None else None),
                "params": {
                    k: params_mean.get(k)
                    for k in ("Rs", "Rf", "Rct", "R3", "rmse_rel")
                },
            }
        out["eis"]["states"][state] = state_entry

    # ---- CV 回线 + Randles–Sevcik ----
    try:
        from scipy.signal import find_peaks
    except Exception as exc:
        raise BuildError("scipy 不可用，无法计算 CV 回线：%s" % type(exc).__name__)
    rates_target = pctx["cv_scan"]["value"].get("rates_mv_s") \
        if isinstance(pctx["cv_scan"]["value"], dict) else None
    for group in ("experimental", "control"):
        members = _donghua_members(sel, "cv", group)
        loops = []
        source_id = None
        if members:
            eid = members[0].get("experiment_id")
            source_id = eid
            doc = store.points(Path(data_dir), eid, 0) if eid else None
            if isinstance(doc, dict):
                built = DM._points_to_t_e_i(doc, np)
                if built.get("ok"):
                    cycles = DM._cv_cycles(built["pts"], np, find_peaks)
                    grouped = {}
                    if rates_target:
                        grouped = DM._group_cycles(cycles, list(rates_target))
                    if not grouped:
                        grouped = DM._group_cycles(cycles, list(DM.CV_RATES_DEFAULT))
                    if not grouped and cycles:
                        detected = DM._detect_cycle_rates(cycles)
                        grouped = DM._group_cycles(cycles, detected)
                    for rate in sorted(grouped):
                        cyc = grouped[rate][-1]
                        down, up = cyc["down"], cyc["up"]
                        E = np.concatenate([down[:, 1], up[:, 1]]) / 1000.0
                        I = np.concatenate([down[:, 2], up[:, 2]])
                        ox, oy = _minmax_downsample(list(E), list(I), 800)
                        loops.append({"rate_mv_s": float(rate), "E": ox,
                                      "I_ma": oy})
            else:
                warnings.append("CV 曲线数据缺失：%s" % group)
        rows = _dg(dh_metrics, "cv", "groups", group, "rows") or []
        fit = _dg(dh_metrics, "cv", "groups", group, "fit") or {}
        out["cv"][group] = {
            "label": str(pctx["experimental_label" if group == "experimental"
                              else "control_label"]["value"]),
            "experiment_id": source_id,
            "loops": loops,
            "rs": {
                "rates": [r.get("rate_mv_s") for r in rows],
                "ipa_ma": [r.get("ipa_ma") for r in rows],
                "ipc_ma": [r.get("ipc_ma") for r in rows],
                "K_ma": {
                    "anodic": _dg(fit, "anodic", "K_ma"),
                    "cathodic": _dg(fit, "cathodic", "K_ma"),
                },
                "b_ma": {
                    "anodic": _dg(fit, "anodic", "b_ma"),
                    "cathodic": _dg(fit, "cathodic", "b_ma"),
                },
                "R2": {
                    "anodic": _dg(fit, "R2", "anodic"),
                    "cathodic": _dg(fit, "R2", "cathodic"),
                },
            },
        }
    return out


def _compute_donghua(data_dir: Path, inputs: dict, pctx: dict,
                     warnings: list) -> tuple[dict, dict, dict]:
    try:
        import donghua_metrics as DM
    except Exception as exc:
        raise BuildError("donghua_metrics 不可用：%s" % type(exc).__name__)
    sel = inputs["selection"][DONGHUA]
    payload = _donghua_set_payload(sel)
    a4_params = _a4_params(pctx)
    try:
        result = DM.report_metrics(Path(data_dir), payload, params=a4_params)
    except Exception as exc:
        raise BuildError("东华指标计算失败：%s: %s"
                         % (type(exc).__name__, _sanitize_text(exc)))
    if not isinstance(result, dict):
        raise BuildError("东华指标计算结果格式非法")
    block_errors = []
    for key in ("cv", "eis", "lsv"):
        block = result.get(key)
        if not isinstance(block, dict):
            block_errors.append("%s 缺失" % key)
        elif not block.get("ok"):
            block_errors.append("%s 未通过（%s）"
                                % (key, block.get("error") or "unknown"))
    if block_errors:
        errs = result.get("errors") or []
        msg = "；".join(block_errors)
        if errs:
            msg += "；" + "；".join(str(e) for e in errs[:6])
        raise BuildError("东华指标计算不完整：%s" % msg)
    metrics_dh = {
        "cv": result.get("cv"),
        "eis": result.get("eis"),
        "lsv": result.get("lsv"),
    }
    meta_dh = copy.deepcopy(result.get("meta") or {})
    chart_dh = _build_donghua_chart_data(Path(data_dir), sel, metrics_dh,
                                         pctx, warnings)
    return metrics_dh, chart_dh, meta_dh
