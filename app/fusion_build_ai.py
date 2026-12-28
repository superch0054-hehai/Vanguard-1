#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 判断段（展示精度/digest/提示词/本地模型调用/解析校验应用）。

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
    AI_BLOCKS_BY_TYPE, AI_BLOCKS_FUSION, AI_MAX_TOKENS, AI_TABLE_BLOCKS, BuildError,
    EIS_STATES, PARAM_ORDER, REPORT_TYPE_LABELS, ROOT, TBL_MAIN_ROW_KEYS
)
from fusion_build_common import _clean_json, _dg, _sanitize_text
from fusion_build_sections import _dh_m

def _display_float(x: float) -> float:
    """展示精度归一（仅用于给 AI 的 digest；不改 metrics/程序段/表格/图）。

    规则：|x|>=100 → 1 位小数；1<=|x|<100 → 2 位小数；0.01<=|x|<1 → 4 位小数；
    |x|<0.01 → 3 位有效数字（科学计数法）；-0.0 归一为 0.0。
    """
    try:
        f = float(x)
    except (TypeError, ValueError):
        return x
    if not math.isfinite(f):
        return x
    if f == 0:
        return 0.0
    a = abs(f)
    if a >= 100:
        out = round(f, 1)
    elif a >= 1:
        out = round(f, 2)
    elif a >= 0.01:
        out = round(f, 4)
    else:
        try:
            out = float("%.3g" % f)
        except (ValueError, OverflowError):
            out = f
    return 0.0 if out == 0 else out


def _normalize_display_numbers(obj):
    """递归把 digest 中的 float 归一为展示精度；int/str/结构保持不变。"""
    if isinstance(obj, dict):
        return {k: _normalize_display_numbers(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_normalize_display_numbers(v) for v in obj]
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return _display_float(obj)
    return obj


def _metrics_digest(metrics: dict, pctx: dict, report_type: str) -> dict:
    """给 AI 的唯一数值素材（去掉重复的 reps/曲线与内部元信息）。"""
    dh = _dh_m(metrics)
    digest_dh = {}
    cv = dh.get("cv") or {}
    if cv:
        digest_dh["cv"] = {
            "well_ok": cv.get("ok"),
            "rates_mv_s": cv.get("rates_mv_s"),
            "groups": {
                g: {
                    "label": _dg(cv, "groups", g, "label"),
                    "n": _dg(cv, "groups", g, "n"),
                    "rows": _dg(cv, "groups", g, "rows"),
                    "fit": _dg(cv, "groups", g, "fit"),
                } for g in ("experimental", "control")
                if isinstance(_dg(cv, "groups", g), dict)
            },
            "comparison": cv.get("comparison"),
        }
    eis = dh.get("eis") or {}
    if eis:
        digest_dh["eis"] = {
            "ok": eis.get("ok"),
            "fit_ok": eis.get("fit_ok"),
            "max_rmse_rel": eis.get("max_rmse_rel"),
            "states": eis.get("states"),
            "groups": {
                g: {
                    "label": _dg(eis, "groups", g, "label"),
                    "states": {
                        st: {
                            "n": _dg(eis, "groups", g, "states", st, "n"),
                            "mean": _dg(eis, "groups", g, "states", st, "mean"),
                        }
                        for st in EIS_STATES
                    },
                } for g in ("experimental", "control")
                if isinstance(_dg(eis, "groups", g), dict)
            },
            "comparison": eis.get("comparison"),
        }
    lsv = dh.get("lsv") or {}
    if lsv:
        digest_dh["lsv"] = {
            "ok": lsv.get("ok"),
            "area_cm2": lsv.get("area_cm2"),
            "reduction": {
                "groups": {
                    g: {
                        "label": _dg(lsv, "reduction", "groups", g, "label"),
                        "n": _dg(lsv, "reduction", "groups", g, "n"),
                        "features": _dg(lsv, "reduction", "groups", g, "features"),
                        "display": _dg(lsv, "reduction", "groups", g, "display"),
                    } for g in ("experimental", "control")
                    if isinstance(_dg(lsv, "reduction", "groups", g), dict)
                },
                "comparison": _dg(lsv, "reduction", "comparison"),
            },
            "oxidation": {
                "groups": {
                    g: {
                        "label": _dg(lsv, "oxidation", "groups", g, "label"),
                        "n": _dg(lsv, "oxidation", "groups", g, "n"),
                        "features": _dg(lsv, "oxidation", "groups", g, "features"),
                        "display": _dg(lsv, "oxidation", "groups", g, "display"),
                    } for g in ("experimental", "control")
                    if isinstance(_dg(lsv, "oxidation", "groups", g), dict)
                },
                "comparison": _dg(lsv, "oxidation", "comparison"),
            },
        }
    digest = {
        "report_type": report_type,
        "params": {f: pctx[f]["value"] for f in PARAM_ORDER},
        "param_sources": {f: pctx[f]["source"] for f in PARAM_ORDER},
        "neware": metrics.get("neware") or {},
        "donghua": digest_dh,
        "report_constants": (metrics.get("meta") or {}).get("report_constants") or {},
    }
    return _normalize_display_numbers(digest)


def _mock_aim_texts(report_type: str) -> dict:
    """确定性占位判断段（--mock-ai；不含任何非结构数字，过白名单/无占位符）。"""
    dev = {
        "fusion": "新威电池测试数据与东华电化学测试数据",
        "single_neware": "新威电池测试数据",
        "single_donghua": "东华电化学测试数据",
    }[report_type]
    out = {}
    out["SUM1"] = (
        "本报告基于所选报告数据集组，对%s进行联合分析与结果整理；全部指标数值均由程序计算，"
        "并在程序段、表格与图中给出。" % dev)
    out["SUM2"] = (
        "分析显示，所选样品在首圈界面反应、界面阻抗、动力学与倍率性能以及高电压稳定性等"
        "方面呈现不同方向的特征，具体数值与口径见程序段、表格及图示。")
    out["SUM3"] = (
        "综合而言，现有数据仅支持趋势性判断，相关机制解释属于推测，仍需通过平行样品复测、"
        "界面表征与实际体系验证进一步确认。")
    out["3.1"] = (
        "本节程序段给出初始界面反应与首圈效率相关指标的数值与口径，判断段仅作趋势性说明；"
        "相关数值以程序段、表格和图为准，不宜据此单独外推成膜效果。")
    out["3.2"] = (
        "本节程序段给出界面阻抗与循环性能相关指标的数值与口径，判断段仅作阶段性趋势说明；"
        "跨状态比较需注意测试条件与样本量限制。")
    out["3.3"] = (
        "本节程序段给出动力学参数与倍率性能相关指标的数值与口径，判断段仅作方向性说明；"
        "表观动力学参数与实际倍率表现之间的关系需结合多项因素综合理解。")
    out["3.4"] = (
        "本节程序段给出电压极化特征及氧化稳定性相关指标的数值与口径，判断段仅作风险提示；"
        "高电位氧化响应与电池实际应用之间的关系仍需进一步验证。")
    # 4.1 核心结论（3 条）
    if report_type == "single_donghua":
        c41 = [
            "所选两组样品的 CV 峰电流与峰位整体接近，主要氧化还原反应路径未呈现明显差异，相关判断属于趋势性观察。",
            "Randles–Sevcik 拟合得到的表观扩散参数呈小幅变化，但样本量有限且属表观比较口径，证据强度有限。",
            "EIS 显示两组样品的界面阻抗随状态变化具有阶段性，尚不能概括为持续降低或升高界面阻抗。",
        ]
    elif report_type == "single_neware":
        c41 = [
            "所选两组样品的首圈库仑效率与首圈不可逆容量存在小幅差异，提示初始界面反应过程可能有所不同。",
            "两组样品的稳态平均库仑效率均接近完全可逆水平；受有效循环圈数与测试进度差异影响，当前容量保持率不宜作严格寿命排序。",
            "倍率测试中两组样品的容量保持与恢复表现接近，尚未观察到明确的倍率性能优势。",
        ]
    else:
        c41 = [
            "所选两组样品的首圈库仑效率与首圈不可逆容量存在小幅差异，提示初始界面反应过程可能有所不同。",
            "两组样品的稳态平均库仑效率接近；长循环保持率受有效圈数与测试进度影响，现阶段不宜作严格寿命比较。",
            "倍率测试中两组样品的容量保持与恢复表现接近，尚未观察到明确的倍率性能优势。",
        ]
    out["4.1_1"], out["4.1_2"], out["4.1_3"] = c41
    # 4.2 电化学特性（4 条）
    if report_type == "single_donghua":
        c42 = [
            "CV 曲线形状与峰位整体接近，所选添加剂未明显改变硬碳电极的主要氧化还原反应路径。",
            "Randles–Sevcik 拟合的 K 值与表观扩散系数呈小幅变化，但样本量有限，仅作相对比较。",
            "EIS 显示初始状态与循环后状态的界面阻抗变化具有阶段性，需结合荷电状态与平行样品进一步确认。",
            "LSV 还原响应与氧化响应的变化方向不一致，提示高电位氧化稳定性需要重点复核。",
        ]
    elif report_type == "single_neware":
        c42 = [
            "首圈库仑效率与不可逆容量的差异提示添加剂可能影响初始界面反应过程，但尚需表面化学表征验证。",
            "长循环过程中两组稳态库仑效率接近，容量衰减速率与保持率受测试进度差异影响，需谨慎解读。",
            "倍率测试显示各档位容量与恢复率差异有限，实际倍率表现还受界面阻抗、电极结构与极化等因素共同影响。",
            "平均电压与 dQ/dV 主峰位置的差异提示反应路径与极化特征可能略有变化，但幅度有限。",
        ]
    else:
        c42 = [
            "CV 与 Randles–Sevcik 结果提示表观动力学参数存在小幅变化，但尚不足以认定本征动力学改善。",
            "EIS 显示初始界面阻抗与循环后界面阻抗变化具有阶段性，不能简单概括为持续降低界面阻抗。",
            "LSV 还原响应增强提示添加剂可能参与初始还原或界面形成过程，但仍需排除其他还原过程贡献。",
            "LSV 氧化起始提前与高电位氧化电流增大提示高电压稳定性可能存在不利变化，需开展实际正极体系验证。",
        ]
    for i, txt in enumerate(c42, 1):
        out["4.2_%d" % i] = txt
    # 4.3 联合机制（仅融合；2 段）
    if report_type == "fusion":
        out["4.3_1"] = (
            "综合两类仪器的结果，所选添加剂在本次测试条件下更可能表现为能够改变初始还原与"
            "界面形成过程的候选添加剂；其初始响应差异与首圈效率的小幅变化具有一定方向上的"
            "对应性，但现有数据尚不足以确认形成了更稳定、阻抗更低的界面膜。")
        out["4.3_2"] = (
            "因此，当前较稳妥的机制表述为：该添加剂可能参与硬碳负极初始界面形成，并对界面"
            "阻抗演变产生阶段性影响；其对长期循环稳定性及高电位氧化稳定性的净效应尚未得到"
            "充分证明，相关推测仍需进一步表征与验证。")
    # 4.4 后续验证建议（5 条）
    out["4.4_1"] = "补充每组不少于三颗平行电池的首圈、倍率及长循环测试，统一循环节点与容量保持率计算基准。"
    out["4.4_2"] = "在明确荷电状态与电压状态的条件下开展 EIS，并对同一颗电池进行化成后、循环中期及循环后的跟踪测试。"
    out["4.4_3"] = "对首圈化成后的硬碳电极开展 XPS、FTIR 或 TOF-SIMS 表征，确认添加剂是否参与界面膜形成及其分解产物组成。"
    out["4.4_4"] = "针对高电位氧化风险，采用实际正极材料开展 LSV、恒电位浮充及高电压循环验证，避免仅依赖筛选体系。"
    out["4.4_5"] = "补充 dQ/dV 峰宽、峰高、峰面积和连续循环跟踪，并结合极化与阻抗数据判断反应动力学变化。"
    # 5.1 / 5.2
    if report_type == "single_donghua":
        out["5.1_1"] = (
            "本报告基于东华电化学测试数据，对所选两组样品的 CV、EIS 与 LSV 结果进行联合解读；"
            "CV 主反应特征接近，表观扩散参数与界面阻抗变化具有阶段性，LSV 还原与氧化响应呈现不同方向变化。")
        out["5.1_2"] = (
            "现有结果适合用于确定下一阶段验证方向，不宜据此直接判断添加剂对电化学性能的全面影响；"
            "相关机制属于推测，需进一步表征确认。")
        out["5.2"] = (
            "从当前证据看，所选添加剂在醚类钠离子电解液中具有进一步研究价值，尤其值得围绕硬碳负极"
            "初始成膜行为与高电位氧化稳定性开展验证；若面向高电压正极应用，应优先确认正极侧氧化稳定性。")
    elif report_type == "single_neware":
        out["5.1_1"] = (
            "本报告基于新威电池测试数据，对所选两组样品的首圈、长循环、倍率及电压极化特征进行联合解读；"
            "首圈效率存在小幅差异，倍率性能未见明确优势，长循环比较受测试进度与样本数量限制。")
        out["5.1_2"] = (
            "两类测试指标共同提示所选添加剂可能参与初始界面反应，但目前缺乏其持续改善界面稳定性与"
            "倍率性能的充分证据；现有结果适合用于确定下一阶段验证方向。")
        out["5.2"] = (
            "从当前证据看，所选添加剂具有进一步研究价值，但需要围绕硬碳负极初始成膜行为补充平行样品与"
            "表征证据；若目标应用涉及高电压正极，应优先评估其高电位稳定性及全电池循环表现。")
    else:
        out["5.1_1"] = (
            "本报告将新威电池测试数据与东华电化学工作站数据进行联合解读；新威结果显示首圈效率存在"
            "小幅差异，倍率性能未见明确优势，长循环比较受测试进度与样本数量限制；东华结果显示 CV "
            "主反应特征影响较小，EIS 阻抗变化具有阶段性，LSV 还原与氧化响应均有所增强。")
        out["5.1_2"] = (
            "两类数据共同提示所选添加剂可能参与初始界面反应，但目前缺乏其持续改善界面稳定性、动力学"
            "及高电压适用性的充分证据；现有结果适合用于确定下一阶段验证方向，不宜作出全面提升性能的结论。")
        out["5.2"] = (
            "从当前证据看，所选添加剂在醚类钠离子电解液中具有进一步研究价值，尤其值得围绕硬碳负极初始"
            "成膜行为开展验证；但其高电位氧化响应增强是应用评估中的重要约束，若目标应用涉及高电压正极，"
            "应优先确认正极侧氧化稳定性及全电池循环表现。")
    # 表块（AI 填充的单元格）
    out["TBL_MAIN"] = {
        "initial_interface": "方向上提示两组在初始界面反应存在差异，具体数值见程序段、表格与相关图。",
        "interface_impedance": "界面阻抗与循环表现需结合程序给出的阻抗拟合值与循环指标综合判断。",
        "kinetics_rate": "动力学参数与倍率表现呈有限变化，需结合程序数值与图示趋势理解。",
        "high_voltage": "高电压氧化响应提示需要重点关注高电位稳定性并开展进一步验证。",
    }
    out["TBL_2_3"] = {
        "first_lsv": {
            "match": "测试电池与电极体系存在差异，匹配程度有限",
            "method": "采用定性趋势关联，不将 LSV 电流等同于实际成膜量",
        },
        "longcycle_eis": {
            "match": "均涉及硬碳负极，但缺少同一颗电池的同步映射",
            "method": "采用阶段性趋势对照，不作逐颗电池定量相关性计算",
        },
        "rate_cv": {
            "match": "电解液配方一致但测试方法与状态不同",
            "method": "采用方向性比较，不将表观扩散参数直接视为倍率决定因素",
        },
        "voltage_lsv": {
            "match": "LSV 为筛选体系，不含实际正极界面",
            "method": "作为电解液氧化响应筛查，不直接外推全电池高电压寿命",
        },
    }
    out["TBL_3_5"] = {
        "initial_interface": {
            "consistency": "部分一致",
            "conclusion": "支持两组存在初始还原响应差异，成膜效果仍需表征验证",
        },
        "interface_impedance": {
            "consistency": "部分一致或证据不足",
            "conclusion": "界面阻抗影响具有阶段性，尚不能认定持续降低阻抗",
        },
        "kinetics_rate": {
            "consistency": "不完全一致",
            "conclusion": "表观动力学参数变化有限，未形成明确倍率优势",
        },
        "high_voltage": {
            "consistency": "无法直接交叉验证",
            "conclusion": "存在高电位氧化响应增强的风险提示，需在实际正极体系复核",
        },
    }
    return out


def _ai_schema(report_type: str) -> dict:
    blocks = {}
    for bid in AI_BLOCKS_BY_TYPE[report_type]:
        if bid in AI_TABLE_BLOCKS:
            if bid == "TBL_MAIN":
                blocks[bid] = {"type": "string_map", "keys": TBL_MAIN_ROW_KEYS}
            elif bid == "TBL_2_3":
                blocks[bid] = {"type": "field_map",
                               "keys": ["first_lsv", "longcycle_eis", "rate_cv",
                                        "voltage_lsv"],
                               "fields": ["match", "method"]}
            else:
                blocks[bid] = {"type": "field_map",
                               "keys": TBL_MAIN_ROW_KEYS,
                               "fields": ["consistency", "conclusion"]}
        else:
            blocks[bid] = {"type": "string"}
    return {"schema_version": "fusion-ai-schema/1.0",
            "report_type": report_type, "blocks": blocks}


def _load_prompt_file(name: str) -> str:
    path = ROOT / "scaffold" / "提示词_fusion" / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _build_ai_prompt(report_type: str, digest: dict, pctx: dict) -> str:
    sys_prompt = _load_prompt_file("_system_prompt.txt")
    schema = _ai_schema(report_type)
    parts = [sys_prompt.strip(),
             "【报告类型】%s" % REPORT_TYPE_LABELS.get(report_type, report_type),
             "【唯一数值来源（metrics + params 白名单）】",
             json.dumps(_clean_json(digest), ensure_ascii=False, separators=(",", ":")),
             "【输出 schema（仅列各块类型与键；实际输出顶层键直接是块 ID，"
             "不要照搬 schema_version/report_type/blocks 包装层）】",
             json.dumps(schema, ensure_ascii=False, indent=1)]
    for bid in AI_BLOCKS_BY_TYPE[report_type]:
        spec = _load_prompt_file("%s.txt" % bid)
        if not spec:
            spec = "按块 ID 对应的报告章节要求撰写判断段正文，不写数字、不编造。"
        parts.append("=== 单元 %s ===\n%s" % (bid, spec))
    parts.append(
        "【输出】只输出一个 JSON 对象；顶层键直接是块 ID（示例：{\"SUM1\": \"...\", "
        "\"TBL_MAIN\": {...}, ...}），不要包裹在 blocks / schema_version / report_type "
        "等外层对象中，也不要代码块或解释文字。顶层键必须包含：%s。"
        % "、".join(AI_BLOCKS_BY_TYPE[report_type]))
    return "\n\n".join(parts)


def call_ai_model(prompt: str, job_id: str = "fusion-build") -> str:
    """真实模式调本地模型（复用 scaffold/write_ai_sections.py 的接口模式）。"""
    try:
        import write_ai_sections as WAI
    except Exception as exc:
        raise BuildError("无法加载本地模型调用模块：%s" % type(exc).__name__)
    try:
        if hasattr(WAI, "_leased_call"):
            return WAI._leased_call(
                lambda: WAI.call_model(prompt, max_tokens=AI_MAX_TOKENS),
                job=job_id)
        return WAI.call_model(prompt, max_tokens=AI_MAX_TOKENS)
    except Exception as exc:
        raise BuildError("AI 模型调用失败：%s: %s"
                         % (type(exc).__name__, _sanitize_text(exc)))


_AI_WRAPPER_META_KEYS = ("schema_version", "report_type", "blocks")


def _parse_ai_json(text: str) -> dict:
    try:
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(text or "").strip())
        i, j = s.find("{"), s.rfind("}")
        if i < 0 or j <= i:
            raise ValueError("no_json_object")
        obj = json.loads(s[i:j + 1])
    except Exception as exc:
        raise BuildError("AI 输出解析失败：%s" % type(exc).__name__)
    if not isinstance(obj, dict):
        raise BuildError("AI 输出必须是 JSON 对象")
    # 兼容模型把块映射包在 {"schema_version":..,"report_type":..,"blocks":{..}}
    # 中返回；只解包明显的包装层，其余结构仍交给 _validate_ai_payload 严格校验。
    if isinstance(obj.get("blocks"), dict):
        extra = set(obj.keys()) - set(_AI_WRAPPER_META_KEYS)
        if not extra:
            obj = obj["blocks"]
    return obj


def _normalize_ai_payload(payload: dict, report_type: str) -> dict:
    """把 AI 返回归一化为「顶层键=块 ID」的映射；过滤元信息与未知键。"""
    if not isinstance(payload, dict):
        return payload
    known = set(AI_BLOCKS_BY_TYPE.get(report_type) or AI_BLOCKS_FUSION)
    src = payload
    blocks = src.get("blocks")
    if isinstance(blocks, dict):
        extra = set(src.keys()) - set(_AI_WRAPPER_META_KEYS)
        if not (extra & known):
            src = blocks
    return {k: v for k, v in src.items() if k in known}


def _validate_ai_payload(payload: dict, report_type: str) -> None:
    schema = _ai_schema(report_type)["blocks"]
    missing = []
    bad = []
    for bid, spec in schema.items():
        val = payload.get(bid)
        if val is None:
            missing.append(bid)
            continue
        if spec["type"] == "string":
            if not isinstance(val, str) or not val.strip():
                bad.append("%s 应为非空字符串" % bid)
        elif spec["type"] == "string_map":
            if not isinstance(val, dict):
                bad.append("%s 应为对象" % bid)
                continue
            for k in spec["keys"]:
                if not isinstance(val.get(k), str) or not val.get(k).strip():
                    bad.append("%s.%s 缺失或为空" % (bid, k))
        elif spec["type"] == "field_map":
            if not isinstance(val, dict):
                bad.append("%s 应为对象" % bid)
                continue
            for k in spec["keys"]:
                row = val.get(k)
                if not isinstance(row, dict):
                    bad.append("%s.%s 缺失或非对象" % (bid, k))
                    continue
                for f in spec["fields"]:
                    if not isinstance(row.get(f), str) or not row.get(f).strip():
                        bad.append("%s.%s.%s 缺失或为空" % (bid, k, f))
    if missing:
        raise BuildError("AI 输出缺少必需块：%s" % "、".join(missing))
    if bad:
        raise BuildError("AI 输出格式非法：%s" % "；".join(bad[:10]))


def _apply_ai_payload(sections: dict, payload: dict, report_type: str) -> None:
    for bid in AI_BLOCKS_BY_TYPE[report_type]:
        if bid in AI_TABLE_BLOCKS:
            sec = sections.get(bid)
            if not isinstance(sec, dict):
                continue
            val = payload.get(bid)
            if bid == "TBL_MAIN":
                for row in sec.get("rows") or []:
                    text = (val or {}).get(row.get("key")) if isinstance(val, dict) else None
                    row["judgment"] = str(text).strip()
            elif bid == "TBL_2_3":
                for row in sec.get("rows") or []:
                    cell = (val or {}).get(row.get("key")) if isinstance(val, dict) else None
                    if isinstance(cell, dict):
                        row["match"] = str(cell.get("match") or "").strip()
                        row["method"] = str(cell.get("method") or "").strip()
            elif bid == "TBL_3_5":
                for row in sec.get("rows") or []:
                    cell = (val or {}).get(row.get("key")) if isinstance(val, dict) else None
                    if isinstance(cell, dict):
                        row["consistency"] = str(cell.get("consistency") or "").strip()
                        row["conclusion"] = str(cell.get("conclusion") or "").strip()
        else:
            sec = sections.get(bid)
            if isinstance(sec, dict):
                val = payload.get(bid)
                if bid in ("3.1", "3.2", "3.3", "3.4"):
                    sec["ai_text"] = str(val or "").strip()
                else:
                    sec["text"] = str(val or "").strip()
