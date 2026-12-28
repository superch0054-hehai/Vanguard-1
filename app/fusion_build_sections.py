#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""块骨架 sections 构建与读写。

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
    BASELINE_CYCLE, DONGHUA, NEWARE, PARAM_DEFAULTS, PARAM_LABELS, PARAM_ORDER,
    SECTION_FIGURES, STYLE_CONTROL_SENTENCE, STYLE_RESEARCH_SENTENCE,
    TBL_2_3_ROW_LABELS, TBL_3_5_ROW_LABELS, TBL_MAIN_ROW_LABELS
)
from fusion_build_common import (
    _atomic_write_json, _cv_k_ma, _dg, _fmt, _fmt_sci, _int_or, _is_num, _read_json,
    _title_lines
)
from fusion_build_inputs import _donghua_member_ids, _report_devices
from fusion_build_figures import _format_param_value, _param_value_text

def _nw_m(metrics: dict) -> dict:
    return metrics.get("neware") if isinstance(metrics.get("neware"), dict) else {}


def _dh_m(metrics: dict) -> dict:
    return metrics.get("donghua") if isinstance(metrics.get("donghua"), dict) else {}


def _stats_text(metrics: dict) -> dict:
    """程序段常用取值（全部来自 metrics.json）。"""
    nw = _nw_m(metrics)
    dh = _dh_m(metrics)
    fc = nw.get("first_cycle") or {}
    lc = nw.get("long_cycle") or {}
    rate = nw.get("rate") or {}
    vol = nw.get("voltage") or {}
    dq = nw.get("dqdv") or {}
    cv = dh.get("cv") or {}
    eis = dh.get("eis") or {}
    lsv = dh.get("lsv") or {}
    return {
        "fc_e": fc.get("experimental") or {},
        "fc_c": fc.get("control") or {},
        "fc_diff": fc.get("diff") or {},
        "lc_e": lc.get("experimental") or {},
        "lc_c": lc.get("control") or {},
        "rate": rate,
        "vol_e": vol.get("experimental") or {},
        "vol_c": vol.get("control") or {},
        "vol_diff": vol.get("diff") or {},
        "dq_e": dq.get("experimental") or {},
        "dq_c": dq.get("control") or {},
        "cv": cv,
        "eis": eis,
        "lsv": lsv,
    }


def _cv_group(metrics: dict, group: str) -> dict:
    return _dg(metrics, "donghua", "cv", "groups", group, default={}) or {}


def _eis_mean(metrics: dict, group: str, state: str) -> dict:
    return _dg(metrics, "donghua", "eis", "groups", group, "states",
               state, "mean", default={}) or {}


def _lsv_feat(metrics: dict, direction: str, group: str) -> dict:
    return _dg(metrics, "donghua", "lsv", direction, "groups", group,
               "features", default={}) or {}


def _lsv_disp(metrics: dict, direction: str, group: str) -> dict:
    return _dg(metrics, "donghua", "lsv", direction, "groups", group,
               "display", default={}) or {}


def _lsv_cmp(metrics: dict, direction: str) -> dict:
    return _dg(metrics, "donghua", "lsv", direction, "comparison",
               default={}) or {}


def _role_meta_from_metrics(metrics: dict, role: str) -> dict:
    return _dg(metrics, "meta", "devices", NEWARE, "roles", role,
               default={}) or {}


def _dh_ids(inputs: dict, role: str, group: str) -> list:
    sel = (inputs.get("selection") or {}).get(DONGHUA) or {}
    return _donghua_member_ids(sel, role, group)


def _build_sections(job_dir: Path, report_type: str, inputs: dict,
                    pctx: dict, metrics: dict, chart_data: dict) -> dict:
    has_neware, has_donghua = _report_devices(inputs)
    stats = _stats_text(metrics)
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])

    sections = {}

    # ---- TITLE ----
    param_sources = []
    for field in PARAM_ORDER:
        item = pctx[field]
        param_sources.append({
            "field": field,
            "label": PARAM_LABELS.get(field, field),
            "value_text": _param_value_text(field, pctx),
            "source": item["source"],
            "source_label": item["source_label"],
        })
    title_raw = str(pctx["report_title"]["value"])
    research_sentence = (
        STYLE_RESEARCH_SENTENCE
        if exp_label == str(PARAM_DEFAULTS["experimental_label"])
        else "研究对象：%s" % exp_label)
    control_sentence = (
        STYLE_CONTROL_SENTENCE
        if ctl_label == str(PARAM_DEFAULTS["control_label"])
        else "对照体系：%s" % ctl_label)
    sections["TITLE"] = {
        "id": "TITLE",
        "kind": "title",
        "title": title_raw,
        "title_lines": _title_lines(title_raw),
        "subtitle": str(pctx["report_subtitle"]["value"]),
        "research": research_sentence,
        "control": control_sentence,
        "param_sources": param_sources,
    }

    # ---- 纯 AI 文本块骨架（ai 阶段填充）----
    for bid in ("SUM1", "SUM2", "SUM3"):
        sections[bid] = {"id": bid, "kind": "ai", "text": ""}
    for bid, prefix in (("4.1_1", "（1）"), ("4.1_2", "（2）"), ("4.1_3", "（3）"),
                        ("4.2_1", "（1）"), ("4.2_2", "（2）"),
                        ("4.2_3", "（3）"), ("4.2_4", "（4）")):
        sections[bid] = {"id": bid, "kind": "ai", "text": "", "prefix": prefix}
    # 4.4 按式样无显式编号前缀（各自独立段落）
    for bid in ("4.4_1", "4.4_2", "4.4_3", "4.4_4", "4.4_5"):
        sections[bid] = {"id": bid, "kind": "ai", "text": ""}
    for bid in ("5.1_1", "5.1_2", "5.2"):
        sections[bid] = {"id": bid, "kind": "ai", "text": ""}
    if report_type == "fusion":
        sections["4.3_1"] = {"id": "4.3_1", "kind": "ai", "text": "",
                             "heading": "4.3联合机制判断"}
        sections["4.3_2"] = {"id": "4.3_2", "kind": "ai", "text": ""}

    # ---- 1.1 / 1.2 ----
    if report_type == "fusion":
        p11 = ("以钠离子电池硬碳负极/醚类电解液体系为对象，比较%s基础电解液与加入%s后的"
               "电池性能及电化学行为。通过整合新威电池测试数据与东华电化学工作站测试数据，"
               "考察两组体系在首圈界面反应、界面阻抗、反应动力学、循环性能、倍率性能及电解液"
               "氧化还原特征等方面的差异与关联。" % (ctl_label, exp_label))
        goals = [
            "将首圈库仑效率、首圈不可逆容量与东华 LSV 还原特征进行对照，分析两组体系是否表现出初始成膜相关响应。",
            "将新威循环性能与东华不同状态下的 EIS 参数进行趋势性对照，判断界面阻抗变化是否与电池性能变化方向一致。",
            "将倍率性能、CV 峰电流及 Randles–Sevcik 表观扩散参数进行对照，评估动力学变化能否转化为实际倍率性能差异。",
            "结合东华 LSV 氧化特征，识别实验组在高电位条件下可能存在的稳定性风险。",
        ]
    elif report_type == "single_neware":
        p11 = ("以钠离子电池硬碳负极/醚类电解液体系为对象，比较%s基础电解液与加入%s后的"
               "新威电池测试数据，考察两组体系在首圈界面反应、长循环性能、倍率性能、电压极化"
               "及 dQ/dV 特征等方面的差异。" % (ctl_label, exp_label))
        goals = [
            "比较两组电池的首圈库仑效率与首圈不可逆容量，评估初始界面反应差异。",
            "比较两组电池的长循环有效圈数、容量保持率与稳态平均库仑效率，评估循环稳定性差异。",
            "比较两组电池在倍率测试各档位的放电比容量及恢复率，评估倍率性能差异。",
            "比较两组电池的平均放电电压、ΔV 与多圈 dQ/dV 主峰特征，评估电压极化与反应路径差异。",
        ]
    else:
        p11 = ("以钠离子电池硬碳负极/醚类电解液体系为对象，比较%s基础电解液与加入%s后的"
               "东华电化学测试数据，考察两组体系在 CV、EIS 与 LSV 测试中的界面反应、"
               "界面阻抗、反应动力学及氧化还原特征差异。" % (ctl_label, exp_label))
        goals = [
            "比较两组样品的 LSV 还原半波电位与还原平台电流密度，评估初始还原响应差异。",
            "比较两组样品在四个 EIS 状态下的 Rf、Rct 与 Rs，评估界面阻抗及其阶段性变化。",
            "比较两组样品的 CV 峰电流、Randles–Sevcik 拟合 K 值与表观扩散系数 Dapp，评估表观动力学差异。",
            "比较两组样品的 LSV 氧化起始电位与 4.5–5.4 V 氧化电流，评估高电位氧化响应差异。",
        ]
    sections["1.1"] = {"id": "1.1", "kind": "program",
                       "title": "1.1整体研究目标", "paragraphs": [p11]}
    sections["1.2"] = {"id": "1.2", "kind": "program",
                       "title": "1.2联合验证目标", "items": goals}

    # ---- 2.1 / 2.2 ----
    if has_neware:
        p21a = ("新威测试采用%s（%s），隔膜为%s（%s），集流体为%s（%s）；"
                "实验组为%s，对照组为%s；电压窗口 %s（%s），标称比容量 %s（%s），"
                "倍率定义 %s（%s），活性物质质量 %s（%s）。" % (
                    pctx["cell"]["value"], pctx["cell"]["source_label"],
                    pctx["separator"]["value"], pctx["separator"]["source_label"],
                    pctx["collector"]["value"], pctx["collector"]["source_label"],
                    exp_label, ctl_label,
                    _param_value_text("voltage_window_v", pctx),
                    pctx["voltage_window_v"]["source_label"],
                    _param_value_text("nominal_capacity_mah_g", pctx),
                    pctx["nominal_capacity_mah_g"]["source_label"],
                    pctx["c_rate_def"]["value"], pctx["c_rate_def"]["source_label"],
                    _param_value_text("active_mass_mg", pctx),
                    pctx["active_mass_mg"]["source_label"]))
        unfinished_notes = []
        for role in ("a", "b", "c", "d"):
            meta = _role_meta_from_metrics(metrics, role)
            if meta.get("unfinished"):
                unfinished_notes.append("通道 %s / 测试号 %s（%s）" % (
                    meta.get("channel") or "—", meta.get("testid") or "—",
                    meta.get("status") or "进行中"))
        p21b = ("测试流程包括静置、化成活化、倍率测试与长循环测试；倍率测试各档放电比容量"
                "取该档最后一圈，容量保持率基线取第 %d 圈；报告按单颗电芯口径分析，"
                "环境温度 %s（%s）。" % (BASELINE_CYCLE, pctx["temperature"]["value"],
                                       pctx["temperature"]["source_label"]))
        if unfinished_notes:
            p21b += ("部分通道数据在报告截取时仍处于进行中状态（%s），"
                     "相关统计按当前已同步数据计算。" % "、".join(unfinished_notes))
        sections["2.1"] = {"id": "2.1", "kind": "program",
                           "title": "2.1新威电池测试体系",
                           "paragraphs": [p21a, p21b]}
    if has_donghua:
        p22 = ("东华电化学测试包括 CV、EIS 与 LSV：CV %s，重复数 n=%s（%s）；"
               "EIS %s，重复数 n=%s（%s）；LSV %s，重复数 n=%s（%s）；"
               "电极面积 %s（%s）。" % (
                   _param_value_text("cv_scan", pctx),
                   _format_param_value("n_cv", pctx["n_cv"]["value"]),
                   pctx["n_cv"]["source_label"],
                   _param_value_text("eis_params", pctx),
                   _format_param_value("n_eis", pctx["n_eis"]["value"]),
                   pctx["n_eis"]["source_label"],
                   _param_value_text("lsv_params", pctx),
                   _format_param_value("n_lsv", pctx["n_lsv"]["value"]),
                   pctx["n_lsv"]["source_label"],
                   _param_value_text("area_cm2", pctx),
                   pctx["area_cm2"]["source_label"]))
        sections["2.2"] = {"id": "2.2", "kind": "program",
                           "title": "2.2东华电化学测试体系",
                           "paragraphs": [p22]}

    # ---- TBL_MAIN（程序取值列 + AI 联合判断列）----
    e_fc, c_fc = stats["fc_e"], stats["fc_c"]
    main_rows = []
    nw_initial = ("首圈 CE：%s vs %s；首圈不可逆容量：%s vs %s mAh·g⁻¹" % (
        _fmt(e_fc.get("ce"), 2, "%"), _fmt(c_fc.get("ce"), 2, "%"),
        _fmt(e_fc.get("irreversible_sp"), 2),
        _fmt(c_fc.get("irreversible_sp"), 2)))
    dh_red_e = _lsv_feat(metrics, "reduction", "experimental")
    dh_red_c = _lsv_feat(metrics, "reduction", "control")
    dh_ox_e = _lsv_feat(metrics, "oxidation", "experimental")
    dh_ox_c = _lsv_feat(metrics, "oxidation", "control")
    dh_red_de = _lsv_disp(metrics, "reduction", "experimental")
    dh_red_dc = _lsv_disp(metrics, "reduction", "control")
    ip_e = dh_red_de.get("I_plateau_ma_cm2")
    ip_c = dh_red_dc.get("I_plateau_ma_cm2")
    dh_initial = ("LSV 还原半波电位：%s vs %s V；还原平台电流密度绝对值：%s vs %s mA·cm⁻²；"
                  "氧化起始电位：%s vs %s V" % (
                      _fmt(dh_red_e.get("E_half_v"), 3),
                      _fmt(dh_red_c.get("E_half_v"), 3),
                      _fmt(abs(ip_e) if ip_e is not None else None, 3),
                      _fmt(abs(ip_c) if ip_c is not None else None, 3),
                      _fmt(dh_ox_e.get("E_onset_v"), 3),
                      _fmt(dh_ox_c.get("E_onset_v"), 3)))
    e_lc, c_lc = stats["lc_e"], stats["lc_c"]
    nw_imp = ("有效循环：%s vs %s 圈；第 %s 圈基线保持率：%s vs %s；稳态平均 CE：%s vs %s" % (
        _fmt(e_lc.get("effective_cycles"), 0), _fmt(c_lc.get("effective_cycles"), 0),
        e_lc.get("baseline_cycle", BASELINE_CYCLE),
        _fmt(e_lc.get("retention_last_pct"), 2, "%"),
        _fmt(c_lc.get("retention_last_pct"), 2, "%"),
        _fmt(e_lc.get("ce_steady_mean"), 2, "%"),
        _fmt(c_lc.get("ce_steady_mean"), 2, "%")))
    e_rf = _eis_mean(metrics, "experimental", "0.1C-1")
    c_rf = _eis_mean(metrics, "control", "0.1C-1")
    e_rct50 = _eis_mean(metrics, "experimental", "1C-50")
    c_rct50 = _eis_mean(metrics, "control", "1C-50")
    dh_imp = ("0.1C 第1圈 Rf/Rct：%s/%s vs %s/%s Ω；1C 第50圈 Rct：%s vs %s Ω" % (
        _fmt(e_rf.get("Rf"), 2), _fmt(e_rf.get("Rct"), 1),
        _fmt(c_rf.get("Rf"), 2), _fmt(c_rf.get("Rct"), 1),
        _fmt(e_rct50.get("Rct"), 1), _fmt(c_rct50.get("Rct"), 1)))
    rate_m = stats["rate"]
    steps = rate_m.get("steps") or []
    ret = rate_m.get("retention") or {}
    keep = ret.get("keep_pct") or []
    rec = ret.get("recover_pct") or []
    hi_label = ret.get("hi_label") or (steps[0].get("label") if steps else None)
    hi_step = next((s for s in steps if s.get("label") == hi_label),
                   steps[0] if steps else {})
    nw_rate = ("极限档 %s 容量：%s vs %s mAh·g⁻¹；相对首档保持率：%s vs %s；"
               "恢复率：%s vs %s" % (
                   hi_label or "—", _fmt(hi_step.get("a"), 2),
                   _fmt(hi_step.get("b"), 2),
                   _fmt(keep[0] if len(keep) > 0 else None, 1, "%"),
                   _fmt(keep[1] if len(keep) > 1 else None, 1, "%"),
                   _fmt(rec[0] if len(rec) > 0 else None, 1, "%"),
                   _fmt(rec[1] if len(rec) > 1 else None, 1, "%")))
    cv_fe = _cv_group(metrics, "experimental").get("fit") or {}
    cv_fc = _cv_group(metrics, "control").get("fit") or {}
    dh_kin = ("Randles–Sevcik K_a：%s vs %s；Dapp,a：%s vs %s cm²·s⁻¹；"
              "Dapp,c：%s vs %s cm²·s⁻¹" % (
                  _fmt(_cv_k_ma(cv_fe, "anodic"), 1),
                  _fmt(_cv_k_ma(cv_fc, "anodic"), 1),
                  _fmt_sci(cv_fe.get("Dapp_a")), _fmt_sci(cv_fc.get("Dapp_a")),
                  _fmt_sci(cv_fe.get("Dapp_c")), _fmt_sci(cv_fc.get("Dapp_c"))))
    win = pctx["voltage_window_v"]["value"]
    win_txt = ("–".join("%g" % float(x) for x in win if _is_num(x))
               if isinstance(win, (list, tuple)) else str(win))
    nw_hv = ("新威电压窗口 %s V，本次未包含正极高电位验证区间" % win_txt)
    dh_ox_disp_e = _lsv_disp(metrics, "oxidation", "experimental")
    dh_ox_disp_c = _lsv_disp(metrics, "oxidation", "control")
    dh_hv = ("氧化起始电位：%s vs %s V；4.5 V 氧化电流：%s vs %s mA·cm⁻²" % (
        _fmt(dh_ox_e.get("E_onset_v"), 3), _fmt(dh_ox_c.get("E_onset_v"), 3),
        _fmt(dh_ox_disp_e.get("I_4_5_ma_cm2"), 2),
        _fmt(dh_ox_disp_c.get("I_4_5_ma_cm2"), 2)))
    dims = [
        ("initial_interface", nw_initial, dh_initial),
        ("interface_impedance", nw_imp, dh_imp),
        ("kinetics_rate", nw_rate, dh_kin),
        ("high_voltage", nw_hv, dh_hv),
    ]
    if report_type == "fusion":
        tbl_main = {
            "id": "TBL_MAIN", "kind": "table", "table_key": "main",
            "title": "主要数据结论一览",
            "headers": ["分析维度", "新威结果", "东华结果", "联合判断"],
            "columns": ["dimension", "neware", "donghua", "judgment"],
            "rows": [{"key": k, "dimension": TBL_MAIN_ROW_LABELS[k],
                      "neware": nw, "donghua": dh, "judgment": ""}
                     for k, nw, dh in dims],
        }
    elif report_type == "single_neware":
        tbl_main = {
            "id": "TBL_MAIN", "kind": "table", "table_key": "main",
            "title": "主要数据结论一览",
            "headers": ["分析维度", "新威结果", "综合判断"],
            "columns": ["dimension", "device", "judgment"],
            "rows": [{"key": k, "dimension": TBL_MAIN_ROW_LABELS[k],
                      "device": nw, "judgment": ""}
                     for k, nw, dh in dims],
        }
    else:
        tbl_main = {
            "id": "TBL_MAIN", "kind": "table", "table_key": "main",
            "title": "主要数据结论一览",
            "headers": ["分析维度", "东华结果", "综合判断"],
            "columns": ["dimension", "device", "judgment"],
            "rows": [{"key": k, "dimension": TBL_MAIN_ROW_LABELS[k],
                      "device": dh, "judgment": ""}
                     for k, nw, dh in dims],
        }
    sections["TBL_MAIN"] = tbl_main

    # ---- TBL_2_3（仅融合）----
    if report_type == "fusion":
        sections["TBL_2_3"] = {
            "id": "TBL_2_3", "kind": "table", "table_key": "comparability",
            "title": "跨平台数据可比性边界", "show_heading": True,
            "heading": "2.3跨平台数据可比性边界",
            "headers": ["数据组合", "匹配程度", "本报告采用的分析方式"],
            "columns": ["combo", "match", "method"],
            "rows": [{"key": k, "combo": TBL_2_3_ROW_LABELS[k],
                      "match": "", "method": ""}
                     for k in ("first_lsv", "longcycle_eis", "rate_cv",
                               "voltage_lsv")],
        }

    # ---- 3.1–3.4 ----
    figs_by_id = {f["id"]: f for f in (chart_data.get("figures") or [])}
    seen_reuse = set()

    def fig_list(section_id: str) -> list:
        out = []
        for fid in SECTION_FIGURES[section_id][report_type]:
            meta = figs_by_id.get(fid)
            if not meta:
                continue
            item = dict(meta)
            if fid in seen_reuse or (report_type == "single_donghua"
                                     and section_id == "3.4"):
                item["reuse"] = True
                item["caption"] = item.get("caption", "") + "（复用）"
            seen_reuse.add(fid)
            out.append(item)
        return out

    # 3.1
    p31 = []
    if has_neware:
        p31.append(
            "新威首圈测试中，%s组首圈放电比容量、充电比容量分别为 %s 和 %s mAh·g⁻¹，"
            "首圈不可逆容量为 %s mAh·g⁻¹，首圈库仑效率为 %s；%s组对应数值为 %s、%s、"
            "%s mAh·g⁻¹ 和 %s。两组首圈库仑效率差值为 %s 个百分点，不可逆容量差值为 %s "
            "mAh·g⁻¹。" % (
                exp_label, _fmt(e_fc.get("discharge_sp"), 2),
                _fmt(e_fc.get("charge_sp"), 2),
                _fmt(e_fc.get("irreversible_sp"), 2), _fmt(e_fc.get("ce"), 2, "%"),
                ctl_label, _fmt(c_fc.get("discharge_sp"), 2),
                _fmt(c_fc.get("charge_sp"), 2),
                _fmt(c_fc.get("irreversible_sp"), 2), _fmt(c_fc.get("ce"), 2, "%"),
                _fmt(stats["fc_diff"].get("ce_pp"), 2),
                _fmt(stats["fc_diff"].get("irreversible_sp"), 2)))
    if has_donghua:
        red_d_e = _lsv_disp(metrics, "reduction", "experimental")
        red_d_c = _lsv_disp(metrics, "reduction", "control")
        red_cmp = _lsv_cmp(metrics, "reduction")
        ox_cmp = _lsv_cmp(metrics, "oxidation")
        ip_e_ = red_d_e.get("I_plateau_ma_cm2")
        ip_c_ = red_d_c.get("I_plateau_ma_cm2")
        p31.append(
            "还原 LSV 中，%s组与%s组的还原半波电位分别为 %s V 与 %s V，还原平台电流密度绝对值"
            "分别为 %s 与 %s mA·cm⁻²，平台电流相对差异约为 %s。" % (
                exp_label, ctl_label,
                _fmt(dh_red_e.get("E_half_v"), 3), _fmt(dh_red_c.get("E_half_v"), 3),
                _fmt(abs(ip_e_) if ip_e_ is not None else None, 3),
                _fmt(abs(ip_c_) if ip_c_ is not None else None, 3),
                _fmt(red_cmp.get("dI_plateau_pct"), 1, "%")))
        p31.append(
            "氧化 LSV 中，%s组与%s组的氧化起始电位分别为 %s V 与 %s V；4.5 V 处氧化电流分别为 "
            "%s 与 %s mA·cm⁻²，5.0 V 处分别为 %s 与 %s mA·cm⁻²，5.4 V 处分别为 %s 与 %s "
            "mA·cm⁻²；以%s组为参照，%s组 4.5 V 氧化电流相对变化约为 %s，氧化起始电位差值"
            "（%s−%s）约为 %s mV。" % (
                exp_label, ctl_label,
                _fmt(dh_ox_e.get("E_onset_v"), 3), _fmt(dh_ox_c.get("E_onset_v"), 3),
                _fmt(dh_ox_disp_e.get("I_4_5_ma_cm2"), 2),
                _fmt(dh_ox_disp_c.get("I_4_5_ma_cm2"), 2),
                _fmt(dh_ox_disp_e.get("I_5_0_ma_cm2"), 2),
                _fmt(dh_ox_disp_c.get("I_5_0_ma_cm2"), 2),
                _fmt(dh_ox_disp_e.get("I_5_4_ma_cm2"), 2),
                _fmt(dh_ox_disp_c.get("I_5_4_ma_cm2"), 2),
                ctl_label, exp_label,
                _fmt(ox_cmp.get("pct_4_5"), 1, "%"),
                exp_label, ctl_label,
                _fmt(ox_cmp.get("dE_onset_mv"), 1)))
    sections["3.1"] = {
        "id": "3.1", "kind": "section",
        "title": "3.1初始界面反应与首圈效率",
        "program_paragraphs": p31, "ai_text": "",
        "figures": fig_list("3.1"),
    }

    # 3.2
    p32 = []
    if has_neware:
        base_cyc = _int_or(e_lc.get("baseline_cycle"), BASELINE_CYCLE)
        fade_e = e_lc.get("fade_rate_mah_g_100c")
        fade_c = c_lc.get("fade_rate_mah_g_100c")
        fade_txt = ("容量衰减线性拟合斜率分别为 %s 与 %s mAh·g⁻¹·百圈⁻¹" % (
            _fmt(fade_e, 2), _fmt(fade_c, 2)))
        if not (_is_num(fade_e) and _is_num(fade_c)):
            fade_txt += "（部分组因容量序列非单调跳变未给出斜率）"
        fade_txt += "，该斜率仅供参考。"
        p32.append(
            "在 1 C 恒流充放电条件下，%s组完成 %s 圈有效循环，%s组完成 %s 圈。以化成后第 %s 圈"
            "为基线，%s组容量保持率为 %s，%s组为 %s；稳态平均库仑效率分别为 %s 与 %s；%s" % (
                exp_label, _fmt(e_lc.get("effective_cycles"), 0),
                ctl_label, _fmt(c_lc.get("effective_cycles"), 0),
                base_cyc,
                exp_label, _fmt(e_lc.get("retention_last_pct"), 2, "%"),
                ctl_label, _fmt(c_lc.get("retention_last_pct"), 2, "%"),
                _fmt(e_lc.get("ce_steady_mean"), 2, "%"),
                _fmt(c_lc.get("ce_steady_mean"), 2, "%"),
                fade_txt))
        p32.append(
            "由于%s组与%s组的有效循环数分别为 %s 圈和 %s 圈，且报告截取时两组测试进度不同，"
            "不能将两组当前容量保持率直接解释为同一循环寿命节点的优劣。" % (
                exp_label, ctl_label,
                _fmt(e_lc.get("effective_cycles"), 0),
                _fmt(c_lc.get("effective_cycles"), 0)))
    if has_donghua:
        e10 = _eis_mean(metrics, "experimental", "0.1C-1")
        c10 = _eis_mean(metrics, "control", "0.1C-1")
        e03 = _eis_mean(metrics, "experimental", "0.1C-3")
        c03 = _eis_mean(metrics, "control", "0.1C-3")
        e1 = _eis_mean(metrics, "experimental", "1C-1")
        c1 = _eis_mean(metrics, "control", "1C-1")
        e50 = _eis_mean(metrics, "experimental", "1C-50")
        c50 = _eis_mean(metrics, "control", "1C-50")
        max_rmse = _dg(metrics, "donghua", "eis", "max_rmse_rel")
        p32.append(
            "东华 EIS 采用三元 RQ 等效电路拟合（每组 n=%s，max_rmse_rel=%s）。化成阶段"
            "（0.1C 第1/3圈）%s组的 Rf 为 %s/%s Ω、Rct 为 %s/%s Ω；%s组的 Rf 为 %s/%s Ω、"
            "Rct 为 %s/%s Ω。到 1C 第1圈，%s组与%s组的 Rct 分别为 %s Ω 与 %s Ω；1C 第50圈，"
            "Rf 分别为 %s Ω 与 %s Ω，Rct 分别为 %s Ω 与 %s Ω。" % (
                _format_param_value("n_eis", pctx["n_eis"]["value"]),
                _fmt(max_rmse, 4),
                exp_label,
                _fmt(e10.get("Rf"), 2), _fmt(e03.get("Rf"), 2),
                _fmt(e10.get("Rct"), 1), _fmt(e03.get("Rct"), 1),
                ctl_label,
                _fmt(c10.get("Rf"), 2), _fmt(c03.get("Rf"), 2),
                _fmt(c10.get("Rct"), 1), _fmt(c03.get("Rct"), 1),
                exp_label, ctl_label,
                _fmt(e1.get("Rct"), 1), _fmt(c1.get("Rct"), 1),
                _fmt(e50.get("Rf"), 2), _fmt(c50.get("Rf"), 2),
                _fmt(e50.get("Rct"), 1), _fmt(c50.get("Rct"), 1)))
    sections["3.2"] = {
        "id": "3.2", "kind": "section",
        "title": "3.2界面阻抗与循环性能",
        "program_paragraphs": p32, "ai_text": "",
        "figures": fig_list("3.2"),
    }

    # 3.3
    p33 = []
    if has_neware:
        if steps:
            first_step = steps[0]
            last_step = steps[-1]
            step_txt = (
                "倍率测试按设定程序分档，每档取该档最后一圈放电比容量；首档 %s 放电比容量 "
                "%s/%s 分别为 %s 与 %s mAh·g⁻¹；极限档 %s 分别为 %s 与 %s mAh·g⁻¹，"
                "相对首档容量保持率分别为 %s 与 %s；返回 %s 后容量恢复率分别为 %s 与 %s。" % (
                    first_step.get("label"),
                    exp_label, ctl_label,
                    _fmt(first_step.get("a"), 2), _fmt(first_step.get("b"), 2),
                    hi_label or "—", _fmt(hi_step.get("a"), 2),
                    _fmt(hi_step.get("b"), 2),
                    _fmt(keep[0] if len(keep) > 0 else None, 1, "%"),
                    _fmt(keep[1] if len(keep) > 1 else None, 1, "%"),
                    last_step.get("label"),
                    _fmt(rec[0] if len(rec) > 0 else None, 1, "%"),
                    _fmt(rec[1] if len(rec) > 1 else None, 1, "%")))
            if hi_step.get("diff") is not None:
                step_txt += "极限档放电比容量差值为 %s mAh·g⁻¹。" % _fmt(
                    hi_step.get("diff"), 2)
            if any(s.get("b") is None for s in steps):
                ctl_eff = _dg(metrics, "neware", "rate", "control",
                              "effective_cycles")
                step_txt += ("%s组当前仅有 %s 圈可用数据，部分倍率档位未取得，相应数值以“—”表示。"
                             % (ctl_label, _fmt(ctl_eff, 0)))
            p33.append(step_txt)
        else:
            p33.append("新威倍率测试中，当前数据未形成可用的倍率分档统计。")
    if has_donghua:
        cv_obj = _cv_group(metrics, "experimental")
        cv_ctl_obj = _cv_group(metrics, "control")
        rows_e = sorted(
            [r for r in (cv_obj.get("rows") or []) if isinstance(r, dict)],
            key=lambda r: r.get("rate_mv_s") if _is_num(r.get("rate_mv_s")) else 0)
        rows_c = sorted(
            [r for r in (cv_ctl_obj.get("rows") or []) if isinstance(r, dict)],
            key=lambda r: r.get("rate_mv_s") if _is_num(r.get("rate_mv_s")) else 0)
        cv_cmp = (stats["cv"].get("comparison") or {}) if isinstance(
            stats["cv"], dict) else {}
        if rows_e and rows_c:
            r_e0, r_e1 = rows_e[0], rows_e[-1]
            r_c0, r_c1 = rows_c[0], rows_c[-1]
            epa_e = [r.get("epa_mv") for r in rows_e if _is_num(r.get("epa_mv"))]
            epa_c = [r.get("epa_mv") for r in rows_c if _is_num(r.get("epa_mv"))]
            dipa = cv_cmp.get("dipa_pct") or []
            dipa_last = (abs(dipa[-1]) if dipa and _is_num(dipa[-1]) else None)
            p33.append(
                "东华 CV 测试（%s）中，扫描速率由 %s 增至 %s mV·s⁻¹ 时，%s组氧化峰电流由 %s "
                "增至 %s mA·cm⁻²，%s组由 %s 增至 %s mA·cm⁻²；在 %s mV·s⁻¹ 时两组氧化峰电流"
                "相对差异约为 %s。%s组氧化峰位范围为 %s–%s mV，%s组为 %s–%s mV。" % (
                    _param_value_text("cv_scan", pctx),
                    _fmt(r_e0.get("rate_mv_s"), 1), _fmt(r_e1.get("rate_mv_s"), 1),
                    exp_label, _fmt(r_e0.get("ipa_ma"), 3), _fmt(r_e1.get("ipa_ma"), 3),
                    ctl_label, _fmt(r_c0.get("ipa_ma"), 3), _fmt(r_c1.get("ipa_ma"), 3),
                    _fmt(r_e1.get("rate_mv_s"), 1),
                    _fmt(dipa_last, 1, "%"),
                    exp_label,
                    _fmt(min(epa_e) if epa_e else None, 1),
                    _fmt(max(epa_e) if epa_e else None, 1),
                    ctl_label,
                    _fmt(min(epa_c) if epa_c else None, 1),
                    _fmt(max(epa_c) if epa_c else None, 1)))
        else:
            p33.append("东华 CV 测试（%s）中，当前数据未形成可用的多扫速峰电流统计。"
                       % _param_value_text("cv_scan", pctx))
        fe_an = _dg(cv_fe, "anodic", default={}) or {}
        fc_an = _dg(cv_fc, "anodic", default={}) or {}
        cv_cmp_fit = cv_cmp.get("fit") or {}
        p33.append(
            "Randles–Sevcik 拟合得到的氧化 K 值由 %s 的 %s 增至 %s 的 %s（%s），还原 K 值"
            "绝对值由 %s 增至 %s（%s）；氧化 R² 分别为 %s 与 %s；表观扩散系数 Dapp,a 由 %s "
            "增至 %s cm²·s⁻¹（%s），Dapp,c 由 %s 增至 %s cm²·s⁻¹（%s）。" % (
                ctl_label, _fmt(_cv_k_ma(cv_fc, "anodic"), 1),
                exp_label, _fmt(_cv_k_ma(cv_fe, "anodic"), 1),
                _fmt(_dg(cv_cmp_fit, "anodic", "K", "diff_pct"), 1, "%"),
                _fmt(abs(_cv_k_ma(cv_fc, "cathodic"))
                     if _is_num(_cv_k_ma(cv_fc, "cathodic")) else None, 1),
                _fmt(abs(_cv_k_ma(cv_fe, "cathodic"))
                     if _is_num(_cv_k_ma(cv_fe, "cathodic")) else None, 1),
                _fmt(_dg(cv_cmp_fit, "cathodic", "K", "diff_pct"), 1, "%"),
                _fmt(fe_an.get("R2"), 3), _fmt(fc_an.get("R2"), 3),
                _fmt_sci(cv_fc.get("Dapp_a")), _fmt_sci(cv_fe.get("Dapp_a")),
                _fmt(_dg(cv_cmp_fit, "anodic", "Dapp", "diff_pct"), 1, "%"),
                _fmt_sci(cv_fc.get("Dapp_c")), _fmt_sci(cv_fe.get("Dapp_c")),
                _fmt(_dg(cv_cmp_fit, "cathodic", "Dapp", "diff_pct"), 1, "%")))
    sections["3.3"] = {
        "id": "3.3", "kind": "section",
        "title": "3.3动力学参数与倍率性能",
        "program_paragraphs": p33, "ai_text": "",
        "figures": fig_list("3.3"),
    }

    # 3.4
    p34 = []
    if has_neware:
        ve, vc = stats["vol_e"], stats["vol_c"]
        de, dc = stats["dq_e"], stats["dq_c"]
        pe = de.get("peak_first") or {}
        pc = dc.get("peak_first") or {}
        p34.append(
            "新威测试中，%s组平均放电电压由初始 %s V 变化至末值 %s V，%s组由初始 %s V 变化至"
            "末值 %s V；报告统计的平均放电电压衰减斜率分别为 %s 与 %s mV·百圈⁻¹。" % (
                exp_label,
                _fmt(ve.get("avg_discharge_voltage_first_v"), 4),
                _fmt(ve.get("avg_discharge_voltage_last_v"), 4),
                ctl_label,
                _fmt(vc.get("avg_discharge_voltage_first_v"), 4),
                _fmt(vc.get("avg_discharge_voltage_last_v"), 4),
                _fmt(ve.get("voltage_fade_slope_mv_100c"), 2),
                _fmt(vc.get("voltage_fade_slope_mv_100c"), 2)))
        p34.append(
            "两组平均电压差 ΔV 均值分别为 %s（%s mV）与 %s（%s mV），差值为 %s mV；"
            "该指标受电压平台占比、"
            "容量分布及数据截取方式影响。第1圈 dQ/dV 放电主峰位置分别为 %s 与 %s V，充电主峰"
            "位置分别为 %s 与 %s V；多圈 dQ/dV 已画圈次为 %s，未到达圈次为 %s。" % (
                exp_label, _fmt(ve.get("dv_mean_mv"), 1),
                ctl_label, _fmt(vc.get("dv_mean_mv"), 1),
                _fmt(stats["vol_diff"].get("dv_mean_mv"), 1),
                _fmt(_dg(pe, "dis", "voltage_V"), 3),
                _fmt(_dg(pc, "dis", "voltage_V"), 3),
                _fmt(_dg(pe, "chg", "voltage_V"), 3),
                _fmt(_dg(pc, "chg", "voltage_V"), 3),
                "、".join(str(x) for x in (de.get("cycles_drawn") or [])) or "无",
                "、".join(str(x) for x in (de.get("cycles_missing") or [])) or "无"))
    if has_donghua:
        ox_cmp34 = _lsv_cmp(metrics, "oxidation")
        p34.append(
            "东华 LSV 氧化测试中，%s组与%s组的氧化起始电位分别为 %s V 与 %s V；4.5 V 氧化"
            "电流分别为 %s 与 %s mA·cm⁻²（相对变化约 %s），5.0 V 分别为 %s 与 %s mA·cm⁻²"
            "（相对变化约 %s），5.4 V 分别为 %s 与 %s mA·cm⁻²（相对变化约 %s）。" % (
                exp_label, ctl_label,
                _fmt(dh_ox_e.get("E_onset_v"), 3), _fmt(dh_ox_c.get("E_onset_v"), 3),
                _fmt(dh_ox_disp_e.get("I_4_5_ma_cm2"), 2),
                _fmt(dh_ox_disp_c.get("I_4_5_ma_cm2"), 2),
                _fmt(ox_cmp34.get("pct_4_5"), 1, "%"),
                _fmt(dh_ox_disp_e.get("I_5_0_ma_cm2"), 2),
                _fmt(dh_ox_disp_c.get("I_5_0_ma_cm2"), 2),
                _fmt(ox_cmp34.get("pct_5_0"), 1, "%"),
                _fmt(dh_ox_disp_e.get("I_5_4_ma_cm2"), 2),
                _fmt(dh_ox_disp_c.get("I_5_4_ma_cm2"), 2),
                _fmt(ox_cmp34.get("pct_5_4"), 1, "%")))
    sections["3.4"] = {
        "id": "3.4", "kind": "section",
        "title": "3.4电压极化特征及氧化稳定性与电池性能",
        "program_paragraphs": p34, "ai_text": "",
        "figures": fig_list("3.4"),
    }

    # ---- TBL_3_5（仅融合）----
    if report_type == "fusion":
        ev = {
            "initial_interface": (
                "首圈 CE %s vs %s；不可逆容量 %s vs %s mAh·g⁻¹" % (
                    _fmt(e_fc.get("ce"), 2, "%"), _fmt(c_fc.get("ce"), 2, "%"),
                    _fmt(e_fc.get("irreversible_sp"), 2),
                    _fmt(c_fc.get("irreversible_sp"), 2)),
                "LSV 还原平台电流密度 %s vs %s mA·cm⁻²；半波电位 %s vs %s V" % (
                    _fmt(abs(_lsv_disp(metrics, "reduction", "experimental").get("I_plateau_ma_cm2"))
                         if _lsv_disp(metrics, "reduction", "experimental").get("I_plateau_ma_cm2") is not None
                         else None, 3),
                    _fmt(abs(_lsv_disp(metrics, "reduction", "control").get("I_plateau_ma_cm2"))
                         if _lsv_disp(metrics, "reduction", "control").get("I_plateau_ma_cm2") is not None
                         else None, 3),
                    _fmt(dh_red_e.get("E_half_v"), 3),
                    _fmt(dh_red_c.get("E_half_v"), 3)),
            ),
            "interface_impedance": (
                "稳态 CE %s vs %s；有效循环 %s vs %s 圈；保持率 %s vs %s" % (
                    _fmt(e_lc.get("ce_steady_mean"), 2, "%"),
                    _fmt(c_lc.get("ce_steady_mean"), 2, "%"),
                    _fmt(e_lc.get("effective_cycles"), 0),
                    _fmt(c_lc.get("effective_cycles"), 0),
                    _fmt(e_lc.get("retention_last_pct"), 2, "%"),
                    _fmt(c_lc.get("retention_last_pct"), 2, "%")),
                "1C 第50圈 Rct %s vs %s Ω；Rf %s vs %s Ω" % (
                    _fmt(e_rct50.get("Rct"), 1), _fmt(c_rct50.get("Rct"), 1),
                    _fmt(e_rct50.get("Rf"), 2), _fmt(c_rct50.get("Rf"), 2)),
            ),
            "kinetics_rate": (
                "极限档 %s：%s vs %s mAh·g⁻¹；恢复率 %s vs %s" % (
                    hi_label or "—", _fmt(hi_step.get("a"), 2),
                    _fmt(hi_step.get("b"), 2),
                    _fmt(rec[0] if len(rec) > 0 else None, 1, "%"),
                    _fmt(rec[1] if len(rec) > 1 else None, 1, "%")),
                "Dapp,a %s vs %s cm²·s⁻¹；Dapp,c %s vs %s cm²·s⁻¹" % (
                    _fmt_sci(cv_fe.get("Dapp_a")), _fmt_sci(cv_fc.get("Dapp_a")),
                    _fmt_sci(cv_fe.get("Dapp_c")), _fmt_sci(cv_fc.get("Dapp_c"))),
            ),
            "high_voltage": (
                "电压窗口 %s V，本次未提供正极高电位验证" % win_txt,
                "4.5 V 氧化电流 %s vs %s mA·cm⁻²；氧化起始电位 %s vs %s V" % (
                    _fmt(dh_ox_disp_e.get("I_4_5_ma_cm2"), 2),
                    _fmt(dh_ox_disp_c.get("I_4_5_ma_cm2"), 2),
                    _fmt(dh_ox_e.get("E_onset_v"), 3),
                    _fmt(dh_ox_c.get("E_onset_v"), 3)),
            ),
        }
        sections["TBL_3_5"] = {
            "id": "TBL_3_5", "kind": "table", "table_key": "consistency",
            "title": "跨平台数据一致性汇总", "show_heading": True,
            "heading": "3.5跨平台数据一致性汇总",
            "headers": ["关联维度", "新威证据", "东华证据", "一致性判断", "当前结论"],
            "columns": ["dimension", "neware", "donghua", "consistency",
                        "conclusion"],
            "rows": [{
                "key": k, "dimension": TBL_3_5_ROW_LABELS[k],
                "neware": ev[k][0], "donghua": ev[k][1],
                "consistency": "", "conclusion": "",
            } for k in ("initial_interface", "interface_impedance",
                        "kinetics_rate", "high_voltage")],
        }

    # ---- TBL_APPX ----
    appx_rows = []
    if has_neware:
        role_a = _role_meta_from_metrics(metrics, "a")
        role_b = _role_meta_from_metrics(metrics, "b")
        role_c = _role_meta_from_metrics(metrics, "c")
        role_d = _role_meta_from_metrics(metrics, "d")

        def ch_txt(meta) -> str:
            ch = meta.get("channel") or "—"
            tid = meta.get("testid") or "—"
            status = meta.get("status")
            suffix = ""
            if isinstance(status, str) and status.strip():
                suffix = "（%s）" % status.strip()
            elif meta.get("unfinished"):
                suffix = "（进行中）"
            return "通道 %s / 测试号 %s%s" % (ch, tid, suffix)

        appx_rows.append({
            "module": "新威长循环",
            "source": "%s（a）；%s（b）；基线第 %d 圈" % (
                ch_txt(role_a), ch_txt(role_b), BASELINE_CYCLE),
            "caliber": "1C；第 %d 圈基线；%s %s 圈、%s %s 圈；保持率 %s/%s；稳态平均 CE %s/%s" % (
                BASELINE_CYCLE,
                exp_label, _fmt(e_lc.get("effective_cycles"), 0),
                ctl_label, _fmt(c_lc.get("effective_cycles"), 0),
                _fmt(e_lc.get("retention_last_pct"), 2, "%"),
                _fmt(c_lc.get("retention_last_pct"), 2, "%"),
                _fmt(e_lc.get("ce_steady_mean"), 2, "%"),
                _fmt(c_lc.get("ce_steady_mean"), 2, "%")),
        })
        appx_rows.append({
            "module": "新威倍率",
            "source": "%s（c）；%s（d）" % (ch_txt(role_c), ch_txt(role_d)),
            "caliber": "0.2C→5C→0.2C 设定程序（实测分档）；每档取该档最后一圈放电比容量；"
                       "标称比容量 %s；%s" % (
                           _param_value_text("nominal_capacity_mah_g", pctx),
                           pctx["c_rate_def"]["value"]),
        })
        appx_rows.append({
            "module": "新威首圈/dQdV",
            "source": "%s（a）；%s（b）" % (ch_txt(role_a), ch_txt(role_b)),
            "caliber": "首圈 CE %s/%s；放电 dQ/dV 主峰 %s/%s V，充电主峰 %s/%s V；多圈选取 %s" % (
                _fmt(e_fc.get("ce"), 2, "%"), _fmt(c_fc.get("ce"), 2, "%"),
                _fmt(_dg(stats["dq_e"].get("peak_first"), "dis", "voltage_V"), 3),
                _fmt(_dg(stats["dq_c"].get("peak_first"), "dis", "voltage_V"), 3),
                _fmt(_dg(stats["dq_e"].get("peak_first"), "chg", "voltage_V"), 3),
                _fmt(_dg(stats["dq_c"].get("peak_first"), "chg", "voltage_V"), 3),
                "、".join(str(x) for x in (stats["dq_e"].get("cycles_drawn") or []))
                or "—"),
        })
    if has_donghua:
        cv_ids_e = _dh_ids(inputs, "cv", "experimental")
        cv_ids_c = _dh_ids(inputs, "cv", "control")
        appx_rows.append({
            "module": "东华 CV/Randles–Sevcik",
            "source": "数据集 %s / %s；n=%s" % (
                "、".join(cv_ids_e) or "—", "、".join(cv_ids_c) or "—",
                _format_param_value("n_cv", pctx["n_cv"]["value"])),
            "caliber": "%s；K_a %s/%s；R²_a %s/%s；Dapp,a %s/%s cm²·s⁻¹；"
                       "Dapp,c %s/%s cm²·s⁻¹" % (
                           _param_value_text("cv_scan", pctx),
                           _fmt(_cv_k_ma(cv_fe, "anodic"), 1),
                           _fmt(_cv_k_ma(cv_fc, "anodic"), 1),
                           _fmt(_dg(cv_fe, "R2", "anodic"), 3),
                           _fmt(_dg(cv_fc, "R2", "anodic"), 3),
                           _fmt_sci(cv_fe.get("Dapp_a")),
                           _fmt_sci(cv_fc.get("Dapp_a")),
                           _fmt_sci(cv_fe.get("Dapp_c")),
                           _fmt_sci(cv_fc.get("Dapp_c"))),
        })
        eis_ids_e = _dh_ids(inputs, "eis", "experimental")
        eis_ids_c = _dh_ids(inputs, "eis", "control")
        appx_rows.append({
            "module": "东华 EIS",
            "source": "数据集各 %d 项（experimental/control）；n=%s" % (
                len(eis_ids_e), _format_param_value("n_eis", pctx["n_eis"]["value"])),
            "caliber": "三元 RQ 拟合；状态 0.1C 第1/3圈、1C 第1圈、1C 第50圈；"
                       "max_rmse_rel %s；1C 第50圈 Rct %s/%s Ω" % (
                           _fmt(_dg(metrics, "donghua", "eis", "max_rmse_rel"), 4),
                           _fmt(e_rct50.get("Rct"), 1),
                           _fmt(c_rct50.get("Rct"), 1)),
        })
        lsv_ids_e = _dh_ids(inputs, "lsv", "experimental")
        lsv_ids_c = _dh_ids(inputs, "lsv", "control")
        appx_rows.append({
            "module": "东华 LSV",
            "source": "数据集各 %d 项（experimental/control）；n=%s；%s" % (
                len(lsv_ids_e),
                _format_param_value("n_lsv", pctx["n_lsv"]["value"]),
                _param_value_text("lsv_params", pctx)),
            "caliber": "Na||不锈钢；n=%s；氧化电流采用中位数；氧化起始 %s/%s V；"
                       "I@4.5V %s/%s mA·cm⁻²" % (
                           _format_param_value("n_lsv", pctx["n_lsv"]["value"]),
                           _fmt(dh_ox_e.get("E_onset_v"), 3),
                           _fmt(dh_ox_c.get("E_onset_v"), 3),
                           _fmt(dh_ox_disp_e.get("I_4_5_ma_cm2"), 2),
                           _fmt(dh_ox_disp_c.get("I_4_5_ma_cm2"), 2)),
        })
    sections["TBL_APPX"] = {
        "id": "TBL_APPX", "kind": "table", "table_key": "appendix",
        "title": "数据来源与关键计算口径",
        "headers": ["数据模块", "来源数据", "本报告采用的关键数值/口径"],
        "columns": ["module", "source", "caliber"],
        "rows": appx_rows,
    }
    return sections


def _write_sections(job_dir: Path, sections: dict) -> None:
    sec_dir = Path(job_dir) / "sections"
    sec_dir.mkdir(parents=True, exist_ok=True)
    for bid, sec in sections.items():
        _atomic_write_json(sec_dir / ("%s.json" % bid), sec)


def _load_sections(job_dir: Path) -> dict:
    sec_dir = Path(job_dir) / "sections"
    out = {}
    if not sec_dir.is_dir():
        return out
    for p in sorted(sec_dir.glob("*.json")):
        doc = _read_json(p)
        if isinstance(doc, dict):
            out[p.stem] = doc
    return out
