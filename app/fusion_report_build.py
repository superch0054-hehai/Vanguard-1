#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合 / 单设备报告构建子进程（W3 报告层内容生产）。

职责（与 A6 `fusion_report.start_job` 契约一致）：
  --job-dir <runtime/data/reports/fusion/<job_id>>
  --data-dir <data_dir>
  [--mock-ai]

阶段：validate → inputs → compute → figures → sections → ai → validate → render。
产物：metrics.json、chart_data.json、figures/NN_*.png、sections/*.json、
      state.json、build.log、report.html。

四原则沿用旧报告链路：程序算数（数字只由程序产生）、AI 只写判断段、
校验器闸门（数字白名单/占位符/块位/图表对应）、确定性模板渲染。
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


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# 参数与输入
# ---------------------------------------------------------------------------

def _normalize_params(raw) -> tuple[dict, list]:
    """返回 ({field: {value, source, source_label}}, warnings)。"""
    warnings = []
    out = {}
    raw = raw if isinstance(raw, dict) else {}
    for field in PARAM_ORDER:
        default_val = copy.deepcopy(PARAM_DEFAULTS[field])
        item = raw.get(field)
        val = None
        source = None
        if isinstance(item, dict) and "value" in item:
            val = item.get("value")
            source = item.get("source")
        elif item is not None and not isinstance(item, dict):
            val = item
            source = "user"
        if val is None:
            val = default_val
            source = "default" if field not in raw else source
            if field not in raw:
                warnings.append("params 缺少字段 %s，按默认值回退" % field)
        if source not in PARAM_SOURCE_LABELS:
            warnings.append("params.%s 来源标记非法，按默认假设计" % field)
            source = "default"
        out[field] = {
            "value": copy.deepcopy(val),
            "source": source,
            "source_label": PARAM_SOURCE_LABELS[source],
        }
    return out, warnings


def _a4_params(pctx: dict) -> dict:
    vals = {k: copy.deepcopy(v["value"]) for k, v in pctx.items()}
    out = dict(vals)
    cv = vals.get("cv_scan")
    if isinstance(cv, dict):
        if isinstance(cv.get("rates_mv_s"), list):
            out["cv_rates_mv_s"] = cv["rates_mv_s"]
        if isinstance(cv.get("window_v"), list):
            out["cv_window_v"] = cv["window_v"]
    if isinstance(vals.get("voltage_window_v"), list):
        out.setdefault("cv_window_v", vals["voltage_window_v"])
    eis = vals.get("eis_params")
    if isinstance(eis, dict):
        if "freq_hz" in eis:
            out["eis_freq_hz"] = eis["freq_hz"]
        if "amplitude_mv" in eis:
            out["eis_amplitude_mv"] = eis["amplitude_mv"]
    lsv = vals.get("lsv_params")
    if isinstance(lsv, dict) and "rate_mv_s" in lsv:
        out["lsv_rate_mv_s"] = lsv["rate_mv_s"]
    return out


def _load_inputs(job_dir: Path) -> dict:
    path = Path(job_dir) / "inputs.json"
    if not path.is_file():
        raise BuildError("inputs.json 不存在，无法开始构建")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError("inputs.json 读取失败或 JSON 损坏：%s" % type(exc).__name__)
    if not isinstance(doc, dict):
        raise BuildError("inputs.json 顶层必须是 JSON 对象")
    return doc


def _validate_inputs(inputs: dict) -> None:
    report_type = inputs.get("report_type")
    if report_type not in REPORT_TYPES:
        raise BuildError("inputs.json.report_type 非法：%r" % (report_type,))
    d1 = inputs.get("device_1")
    d2 = inputs.get("device_2")
    if not isinstance(d1, dict) or d1.get("device_id") not in (NEWARE, DONGHUA):
        raise BuildError("inputs.json.device_1 缺失或设备不支持")
    if d2 is not None and (not isinstance(d2, dict)
                           or d2.get("device_id") not in (NEWARE, DONGHUA)):
        raise BuildError("inputs.json.device_2 非法")
    ids = [d1.get("device_id")]
    if d2 is not None:
        ids.append(d2.get("device_id"))
    if len(set(ids)) != len(ids):
        raise BuildError("inputs.json 中两台设备相同")
    if report_type == "fusion":
        if set(ids) != {NEWARE, DONGHUA}:
            raise BuildError("fusion 报告需要且仅需要新威与东华两台设备")
    elif report_type == "single_neware":
        if ids != [NEWARE]:
            raise BuildError("single_neware 报告的 device_1 必须是新威且 device_2 为空")
    else:
        if ids != [DONGHUA]:
            raise BuildError("single_donghua 报告的 device_1 必须是东华且 device_2 为空")
    selection = inputs.get("selection")
    if not isinstance(selection, dict):
        raise BuildError("inputs.json.selection 缺失或不是对象")
    for dev_id in ids:
        if not isinstance(selection.get(dev_id), dict):
            raise BuildError("inputs.json.selection 缺少设备 %s 的快照" % dev_id)
    params = inputs.get("params")
    if not isinstance(params, dict):
        raise BuildError("inputs.json.params 缺失或不是对象")


def _report_devices(inputs: dict) -> tuple[bool, bool]:
    ids = [inputs["device_1"].get("device_id")]
    d2 = inputs.get("device_2")
    if isinstance(d2, dict):
        ids.append(d2.get("device_id"))
    return NEWARE in ids, DONGHUA in ids


def _donghua_set_payload(sel: dict) -> dict:
    raw_roles = sel.get("roles") if isinstance(sel.get("roles"), dict) else {}
    roles = {}
    for role in ("cv", "eis", "lsv"):
        roles[role] = {}
        for group in ("experimental", "control"):
            members = _dg(raw_roles, role, group, default=[]) or []
            ids = []
            if isinstance(members, list):
                for m in members:
                    if isinstance(m, str) and m:
                        ids.append(m)
                    elif isinstance(m, dict):
                        eid = m.get("experiment_id")
                        if isinstance(eid, str) and eid:
                            ids.append(eid)
            roles[role][group] = ids
    return {
        "id": sel.get("set_id"),
        "device_id": sel.get("device_id") or DONGHUA,
        "groups": copy.deepcopy(sel.get("groups") or {}),
        "params": copy.deepcopy(sel.get("params") or {}),
        "roles": roles,
    }


def _neware_roles(sel: dict) -> dict:
    raw_roles = sel.get("roles") if isinstance(sel.get("roles"), dict) else {}
    out = {}
    for role in ("a", "b", "c", "d"):
        item = raw_roles.get(role)
        if isinstance(item, dict):
            out[role] = {"dataset_id": item.get("dataset_id"), "entry": item}
        elif isinstance(item, str):
            out[role] = {"dataset_id": item, "entry": {}}
        else:
            out[role] = {"dataset_id": None, "entry": {}}
    return out


def _dataset_meta(dataset_id, entry) -> dict:
    parsed = {}
    try:
        import data_contract
        parsed = data_contract.parse_dataset_id(dataset_id) or {}
    except Exception:
        parsed = {}
    entry = entry if isinstance(entry, dict) else {}
    channel = entry.get("channel") or parsed.get("channel")
    testid = entry.get("testid") or parsed.get("testid")
    short = entry.get("short_channel") or ""
    if not short and channel:
        parts = str(channel).split("-")
        short = "-".join(parts[2:]) if len(parts) == 4 else str(channel)
    return {
        "dataset_id": dataset_id,
        "channel": channel,
        "short_channel": short or None,
        "testid": testid,
        "label": entry.get("name") or (("%s / %s" % (short, testid))
                                       if short and testid else dataset_id),
        "finished": entry.get("finished"),
        "unfinished": entry.get("unfinished"),
        "status": entry.get("status"),
        "cycles": entry.get("cycles"),
    }


def _donghua_member_ids(sel: dict, role: str, group: str) -> list:
    raw = _dg(sel, "roles", role, group, default=[]) or []
    out = []
    if isinstance(raw, list):
        for m in raw:
            if isinstance(m, str) and m:
                out.append(m)
            elif isinstance(m, dict) and m.get("experiment_id"):
                out.append(m["experiment_id"])
    return out


def _donghua_members(sel: dict, role: str, group: str) -> list:
    raw = _dg(sel, "roles", role, group, default=[]) or []
    out = []
    if isinstance(raw, list):
        for m in raw:
            if isinstance(m, dict):
                out.append(m)
            elif isinstance(m, str):
                out.append({"experiment_id": m})
    return out


# ---------------------------------------------------------------------------
# 程序算数（compute）
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# 图表元数据 / 渲染
# ---------------------------------------------------------------------------

def _format_param_value(field: str, value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if field == "cv_scan" and isinstance(value, dict):
        rates = value.get("rates_mv_s") or []
        win = value.get("window_v") or []
        return "扫描速率 %s mV·s⁻¹；窗口 %s V" % (
            " / ".join("%g" % float(x) for x in rates if _is_num(x)),
            "–".join("%g" % float(x) for x in win if _is_num(x)))
    if field == "eis_params" and isinstance(value, dict):
        freq = value.get("freq_hz") or []
        amp = value.get("amplitude_mv")
        return "频率 %s Hz；幅值 %s mV" % (
            "–".join("%g" % float(x) for x in freq if _is_num(x)),
            ("%g" % float(amp)) if _is_num(amp) else "—")
    if field == "lsv_params" and isinstance(value, dict):
        rate = value.get("rate_mv_s")
        return "扫描速率 %s mV·s⁻¹" % (("%g" % float(rate)) if _is_num(rate) else "—")
    if isinstance(value, (list, tuple)):
        if all(_is_num(x) for x in value):
            if len(value) == 2:
                return "%g–%g" % (float(value[0]), float(value[1]))
            return "、".join("%g" % float(x) for x in value)
        return "、".join(str(x) for x in value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "%g" % float(value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _unit_for(field: str) -> str:
    return {
        "active_mass_mg": " mg",
        "area_cm2": " cm²",
        "nominal_capacity_mah_g": " mAh·g⁻¹",
        "voltage_window_v": " V",
    }.get(field, "")


def _param_value_text(field: str, pctx: dict) -> str:
    val = pctx[field]["value"]
    txt = _format_param_value(field, val)
    return txt + _unit_for(field)


def _param_ref(field: str, pctx: dict) -> str:
    item = pctx.get(field) or {}
    return "%s（%s）" % (_param_value_text(field, pctx),
                        item.get("source_label", "默认假设"))


def _figure_meta(fid: str, pctx: dict, metrics: dict, report_type: str,
                 chart_data: dict) -> dict:
    fd = FIGURE_DEFS[fid]
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    mass_src = _param_ref("active_mass_mg", pctx)
    area_src = _param_ref("area_cm2", pctx)
    nominal_src = _param_ref("nominal_capacity_mah_g", pctx)
    n_cv_src = _param_ref("n_cv", pctx)
    n_eis_src = _param_ref("n_eis", pctx)
    n_lsv_src = _param_ref("n_lsv", pctx)
    cv_src = _param_ref("cv_scan", pctx)
    crate_src = _param_ref("c_rate_def", pctx)
    title = fd["title"]
    if fid == "01":
        caption = "图 1　首圈充放电电压-比容量曲线（含各样品首圈库仑效率）"
        ce_e = _dg(metrics, "neware", "first_cycle", "experimental", "ce")
        ce_c = _dg(metrics, "neware", "first_cycle", "control", "ce")
        foot = ("活性物质质量：%s %s、%s %s；单颗电芯（n=1）；"
                "首圈库仑效率＝首圈充电比容量÷首圈放电比容量×100%%"
                "（%s%% / %s%%）" % (exp_label, mass_src, ctl_label, mass_src,
                                   _fmt(ce_e, 2), _fmt(ce_c, 2)))
    elif fid == "02":
        caption = "图 2　还原 LSV + 氧化 LSV（n=%s 中位曲线，单样品尖峰不叠加）" \
            % _format_param_value("n_lsv", pctx["n_lsv"]["value"])
        foot = ("n=%s；电极面积 %s；还原平台窗口 %s V；氧化曲线 medfilt(9) 后取中位，"
                "未叠加单样品尖峰" % (n_lsv_src, area_src,
                                    "–".join("%g" % float(x) for x in LSV_RED_PLATEAU_WINDOW)))
    elif fid == "03":
        caption = "图 3　长循环放电比容量与库仑效率对比"
        foot = ("活性物质质量：%s %s、%s %s；基线为第 %d 圈；"
                "保持率＝末圈放电比容量÷第 %d 圈×100%%；单颗电芯（n=1）"
                % (exp_label, mass_src, ctl_label, mass_src,
                   BASELINE_CYCLE, BASELINE_CYCLE))
    elif fid == "04":
        rmse = _dg(metrics, "donghua", "eis", "max_rmse_rel")
        caption = "图 4　EIS 四个阶段 Nyquist 谱（n=%s 实测均值 + 三元 RQ 拟合标注）" \
            % _format_param_value("n_eis", pctx["n_eis"]["value"])
        foot = ("n=%s；三元 RQ 模型（Rs/Rf/Rct/R3）；状态：0.1C 第1圈、0.1C 第3圈、"
                "1C 第1圈、1C 第50圈；max_rmse_rel=%s；四个状态均在开路条件下测量"
                % (n_eis_src, _fmt(rmse, 4)))
    elif fid == "05":
        caption = "图 5　倍率实验样 vs 对比样"
        foot = ("C 倍率定义：%s；标称比容量 %s；活性物质质量：%s %s、%s %s；"
                "各档取该档最后一圈放电比容量；单颗电芯（n=1）"
                % (crate_src, nominal_src, exp_label, mass_src,
                   ctl_label, mass_src))
    elif fid == "06":
        caption = "图 6　CV 回线（%s / %s）与峰电流-扫描速率平方根关系（Randles–Sevcik）" % (
            ctl_label, exp_label)
        cv_fe = _dg(metrics, "donghua", "cv", "groups", "experimental", "fit") or {}
        cv_fc = _dg(metrics, "donghua", "cv", "groups", "control", "fit") or {}
        foot = ("%s；n=%s；电极面积 %s；K_a %s/%s，R²_a %s/%s；"
                "Dapp,a %s/%s cm²·s⁻¹，Dapp,c %s/%s cm²·s⁻¹"
                % (cv_src, n_cv_src, area_src,
                   _fmt(_cv_k_ma(cv_fe, "anodic"), 1),
                   _fmt(_cv_k_ma(cv_fc, "anodic"), 1),
                   _fmt(_dg(cv_fe, "anodic", "R2"), 3),
                   _fmt(_dg(cv_fc, "anodic", "R2"), 3),
                   _fmt_sci(cv_fe.get("Dapp_a")), _fmt_sci(cv_fc.get("Dapp_a")),
                   _fmt_sci(cv_fe.get("Dapp_c")), _fmt_sci(cv_fc.get("Dapp_c"))))
    elif fid == "07":
        caption = "图 7　充放电平均电压随循环变化（两者之差即 ΔV）"
        rng = _dg(metrics, "neware", "long_cycle", "experimental", "cycle_range")
        rng_txt = ("%s–%s" % (rng[0], rng[1])
                   if isinstance(rng, list) and len(rng) == 2 else "—")
        foot = ("平均电压＝该圈能量÷该圈容量；ΔV＝充电平均电压−放电平均电压；"
                "活性物质质量：%s %s、%s %s；有效圈数范围 %s；单颗电芯（n=1）"
                % (exp_label, mass_src, ctl_label, mass_src, rng_txt))
    else:
        exp_lbl = exp_label
        ctl_lbl = ctl_label
        caption = "图 8　%s 与 %s 多圈 dQ/dV 图谱" % (ctl_lbl, exp_lbl)
        drawn = _dg(metrics, "neware", "dqdv", "experimental", "cycles_drawn") or []
        missing = _dg(metrics, "neware", "dqdv", "experimental", "cycles_missing") or []

        def peak_txt(grp):
            by = _dg(metrics, "neware", "dqdv", grp, "peaks_by_cycle") or {}
            parts = []
            for cyc in sorted(by, key=lambda x: int(x)):
                pk = by.get(cyc) or {}
                dv = _dg(pk, "dis", "voltage_V")
                cv = _dg(pk, "chg", "voltage_V")
                if _is_num(dv) or _is_num(cv):
                    parts.append("第%s圈 %s/%s V" % (
                        cyc, _fmt(dv, 3), _fmt(cv, 3)))
            return "、".join(parts) or "—"

        foot = ("符号口径：还原（嵌入/放电）为正峰；已画圈：%s；未达圈：%s；"
                "主峰位（还原/氧化）：%s %s；%s %s；活性物质质量：%s %s、%s %s；"
                "单颗电芯（n=1）"
                % ("、".join(str(x) for x in drawn) or "—",
                   "、".join(str(x) for x in missing) or "无",
                   exp_label, peak_txt("experimental"),
                   ctl_label, peak_txt("control"),
                   exp_label, mass_src, ctl_label, mass_src))
    return {
        "id": fid,
        "file": fd["file"],
        "src": "figures/" + fd["file"],
        "title": title,
        "caption": caption,
        "footnote": foot,
    }


# ---------------------------------------------------------------------------
# matplotlib 渲染辅助（延迟导入，缺依赖 → BuildError）
# ---------------------------------------------------------------------------

def _import_plot_modules():
    try:
        import numpy as np
    except Exception as exc:
        raise BuildError("numpy 不可用，无法生成报告图：%s" % type(exc).__name__)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:
        try:
            import paths as _paths
            pkgs = Path(_paths.VENDOR_DIR) / "dh_pkgs"
            if pkgs.is_dir() and str(pkgs) not in sys.path:
                sys.path.append(str(pkgs))
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except Exception as exc2:
            raise BuildError("matplotlib 不可用，无法生成报告图：%s"
                             % type(exc2).__name__)
    try:
        import figures_mpl as FM
        import figures_data as FD
        import figures_charts as FC
        import figures_spec as FS
    except Exception as exc:
        raise BuildError("新威绘图模块不可用：%s" % type(exc).__name__)
    return np, plt, FM, FD, FC, FS


def _render_chart_spec_png(spec, out_path: Path, plt, FM, *, figsize=(12, None),
                           dpi=150):
    """把 figures_charts 的 ChartSpec 语义渲染为 PNG（适配层；复用其口径）。"""
    (x0, x1), (ly0, ly1), (ry0, ry1) = spec._ranges()
    cap_lines = [str(c) for c in spec.caption if str(c).strip()]
    if getattr(spec, "plot_notes", None):
        cap_lines = cap_lines + [str(n) for n in spec.plot_notes if str(n).strip()]
    n_lab = sum(1 for s in spec.left_series + spec.right_series if s.get("label"))
    ncol = n_lab if n_lab <= 6 else 4
    nrows = math.ceil(n_lab / ncol) if n_lab else 0
    plot_in = 4.6
    top_in = 0.45
    legend_in = 0.27 * nrows
    cap_in = 0.18 * len(cap_lines)
    bottom_in = 0.55 + legend_in + cap_in
    h_total = plot_in + top_in + bottom_in
    fig = plt.figure(figsize=(12, h_total))

    def pairs(s):
        return [(x, y) for x, y in zip(s["xs"], s["ys"]) if y is not None]

    ax1 = fig.add_axes([0.085, bottom_in / h_total, 0.83, plot_in / h_total])
    ax2 = ax1.twinx() if spec.right_series else None
    ax1.set_xlim(x0, x1)
    ax1.set_ylim(ly0, ly1)
    if ax2 is not None:
        ax2.set_ylim(ry0, ry1)
    all_x = [x for s in spec.left_series + spec.right_series for x in s["xs"]]
    cycle_axis = bool(all_x) and all(float(v).is_integer() for v in all_x)
    if ax2 is not None:
        for s in spec.right_series:
            p = pairs(s)
            if not p:
                ax2.plot([], [], color=s["color"],
                         label=s.get("label") or "_nolegend_")
                continue
            xs, ys = zip(*p)
            ax2.plot(xs, ys, color=s["color"], lw=1.0, ls="--",
                     mfc="none", mec=s["color"], mew=0.9,
                     label=s.get("label") or "_nolegend_",
                     **FM._marker_kw(len(p), s.get("marker"), cycle_axis))
    for s in spec.left_series:
        p = pairs(s)
        if not p:
            ax1.plot([], [], color=s["color"],
                     label=s.get("label") or "_nolegend_")
            continue
        xs, ys = zip(*p)
        ax1.plot(xs, ys, color=s["color"], lw=1.35, mfc="none",
                 mec=s["color"], mew=1.0,
                 label=s.get("label") or "_nolegend_",
                 **FM._marker_kw(len(p), s.get("marker"), cycle_axis))
    ax1.set_xlabel(FM._mathtext(spec.x_label))
    ax1.set_ylabel(FM._mathtext(spec.left_label))
    if ax2 is not None and spec.right_label:
        ax2.set_ylabel(FM._mathtext(spec.right_label))
    ax1.set_title(spec.title, fontsize=12, fontweight="bold", pad=10)
    from matplotlib.ticker import AutoMinorLocator, MaxNLocator, ScalarFormatter
    if spec.xticks_fixed:
        ticks = [t for t in spec.xticks_fixed if x0 <= t <= x1]
        ax1.set_xticks(ticks)
        ax1.xaxis.set_major_formatter(ScalarFormatter())
    elif cycle_axis and (x1 - x0) <= 12:
        ax1.set_xticks(list(range(int(math.floor(x0)), int(math.ceil(x1)) + 1)))
        ax1.xaxis.set_major_formatter(ScalarFormatter())
    else:
        ax1.xaxis.set_major_locator(MaxNLocator(nbins=8, integer=cycle_axis))
        ax1.xaxis.set_major_formatter(ScalarFormatter())
    ax1.yaxis.set_major_locator(MaxNLocator(nbins=6))
    ax1.yaxis.set_major_formatter(ScalarFormatter())
    if ax2 is not None:
        ax2.yaxis.set_major_locator(MaxNLocator(nbins=6))
        ax2.yaxis.set_major_formatter(ScalarFormatter())
    ax1.grid(False)
    for side in ("top", "right"):
        ax1.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax1.spines[side].set_color("black")
        ax1.spines[side].set_linewidth(1.15)
    ax1.tick_params(colors="black", direction="out", length=3.2, width=1.0)
    ax1.xaxis.set_minor_locator(AutoMinorLocator())
    ax1.yaxis.set_minor_locator(AutoMinorLocator())
    if ax2 is not None:
        ax2.spines["top"].set_visible(False)
        ax2.spines["left"].set_visible(False)
        ax2.spines["right"].set_color("black")
        ax2.spines["right"].set_linewidth(1.15)
        ax2.tick_params(colors="black", direction="out", length=3.2, width=1.0)
        ax2.yaxis.set_minor_locator(AutoMinorLocator())
    if spec.notes:
        warn = any(str(n).startswith("⚠") for n in spec.notes)
        ax1.text(0.012, 0.985, "\n".join(str(n) for n in spec.notes),
                 transform=ax1.transAxes, va="top", ha="left", fontsize=8.6,
                 color="#b42318" if warn else "#4a5563",
                 bbox=dict(boxstyle="round,pad=0.38", facecolor="white",
                           edgecolor="#d7dde5", alpha=0.93), zorder=10)
    for t in spec.texts:
        ha = {"middle": "center", "start": "left",
              "end": "right"}.get(str(t.get("anchor")), "center")
        if ha == "center":
            span = x1 - x0
            if span > 0 and t["x"] <= x0 + span * 0.04:
                ha = "left"
            elif span > 0 and t["x"] >= x1 - span * 0.04:
                ha = "right"
        ax1.text(t["x"], t["y"], str(t["text"]),
                 color=t.get("color") or "#4a5563",
                 fontsize=float(t.get("size", 16)) * 0.72,
                 ha=ha, va="center", zorder=9)
    if spec.anno:
        ax1.annotate("\n".join(str(x) for x in spec.anno["text"]),
                     xy=spec.anno["dst"], xytext=spec.anno["src"],
                     arrowprops=dict(arrowstyle="->", color="#777", lw=1.2,
                                     shrinkA=2, shrinkB=4),
                     fontsize=9.5, ha="center", va="bottom", color="#333333",
                     zorder=11)
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = (ax2.get_legend_handles_labels() if ax2 is not None else ([], []))
    handles = FM._row_major(list(h1) + list(h2), ncol)
    labels = FM._row_major(list(l1) + list(l2), ncol)
    if labels:
        fig.legend(handles, labels, loc="lower center",
                   bbox_to_anchor=(0.5, (cap_in + 0.06) / h_total),
                   ncol=ncol, frameon=False, handlelength=2.2,
                   columnspacing=1.6, handletextpad=0.6)
    if cap_lines:
        fig.text(0.012, 0.012, "\n".join(cap_lines), fontsize=8.3,
                 color="#5b6572", va="bottom", ha="left")
    fig.savefig(str(out_path), format="png", dpi=dpi)
    plt.close(fig)


def _render_dqdv_two_panel_png(specs, out_path: Path, plt, FM, dpi=150):
    """图 08：STD 与实验样多圈 dQ/dV 双面板（语义来自 chart_dqdv_sample）。"""
    n = len(specs)
    fig, axes = plt.subplots(n, 1, figsize=(11, 4.4 * n + 0.6), squeeze=False)
    axes = [row[0] for row in axes]
    cap_lines = []
    for ax, (lab, spec) in zip(axes, specs):
        (x0, x1), (ly0, ly1), _ = spec._ranges()
        ax.set_xlim(x0, x1)
        ax.set_ylim(ly0, ly1)
        seen = set()
        for s in spec.left_series:
            pts = [(x, y) for x, y in zip(s["xs"], s["ys"]) if y is not None]
            label = s.get("label")
            if not pts:
                continue
            xs, ys = zip(*pts)
            # 同一圈两支只挂一次图例
            if label and label in seen:
                label = None
            if label:
                seen.add(label)
            ax.plot(xs, ys, color=s["color"], lw=1.15, label=label or "_nolegend_")
        ax.set_xlabel(FM._mathtext(spec.x_label))
        ax.set_ylabel(FM._mathtext(spec.left_label))
        ax.set_title(spec.title, fontsize=12, fontweight="bold", pad=8)
        ax.grid(False)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color("black")
            ax.spines[side].set_linewidth(1.1)
        ax.tick_params(colors="black", direction="out", length=3.2, width=1.0)
        for t in spec.texts:
            ax.text(t["x"], t["y"], str(t["text"]),
                    color=t.get("color") or "#4a5563",
                    fontsize=8.5, ha="center", va="center", zorder=9)
        h, l = ax.get_legend_handles_labels()
        if l:
            ax.legend(h, l, loc="upper right", ncol=min(3, len(l)),
                      frameon=False, fontsize=7.8, handlelength=1.8)
        if spec.caption:
            cap_lines += [str(c) for c in spec.caption if str(c).strip()]
    if cap_lines:
        # 去重（同一条图注只写一次）
        uniq = []
        for c in cap_lines:
            if c not in uniq:
                uniq.append(c)
        fig.text(0.012, 0.012, "\n".join(uniq), fontsize=8.3,
                 color="#5b6572", va="bottom", ha="left")
        fig.subplots_adjust(left=0.09, right=0.98, top=0.95, bottom=0.16,
                            hspace=0.42)
    else:
        fig.subplots_adjust(left=0.09, right=0.98, top=0.95, bottom=0.08,
                            hspace=0.42)
    fig.savefig(str(out_path), format="png", dpi=dpi)
    plt.close(fig)


def _render_neware_figures(job_dir: Path, fid: str, chart_data: dict,
                           pctx: dict, np, plt, FM, FD, FC, FS,
                           fig_meta: dict) -> dict:
    figdir = Path(job_dir) / "figures"
    out = figdir / FIGURE_DEFS[fid]["file"]
    nw = chart_data.get("neware") or {}
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    mass_g = float(pctx["active_mass_mg"]["value"]) / 1000.0
    points_n = 0
    if fid == "01":
        fc = nw.get("first_cycle") or {}
        cells = []
        for grp, key in (("experimental", "e"), ("control", "c")):
            item = fc.get(grp) or {}
            cells.append({
                "label": item.get("label") or (exp_label if key == "e" else ctl_label),
                "role": "实验样" if key == "e" else "对比样",
                "curves": {
                    "charge": [tuple(p) for p in item.get("charge") or []],
                    "discharge": [tuple(p) for p in item.get("discharge") or []],
                    "ice": item.get("ice"),
                },
            })
        if not any(c["curves"]["charge"] or c["curves"]["discharge"] for c in cells):
            raise BuildError("图 01 缺少新威首圈曲线数据")
        spec = FC.chart_vq("%s vs %s　（首圈充放电）" % (exp_label, ctl_label),
                           cells, mass_g=mass_g)
        spec.set_caption([
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
            "单颗电芯（n=1）；首圈库仑效率＝首圈充电比容量÷首圈放电比容量×100%",
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(v) for c in cells for v in
                       (c["curves"]["charge"], c["curves"]["discharge"]))
    elif fid == "03":
        lc = nw.get("long_cycle") or {}
        cells = []
        for grp, role in (("experimental", "实验样"), ("control", "对比样")):
            item = lc.get(grp) or {}
            pts = item.get("points") or []
            if not pts:
                continue
            cs = [{"cycle": p.get("cycle"), "dis_sp": p.get("dis_sp"),
                   "chg_sp": p.get("chg_sp"), "ce": p.get("ce")} for p in pts]
            cells.append({"label": item.get("label") or
                          (exp_label if grp == "experimental" else ctl_label),
                          "role": role, "cs": cs})
        if len(cells) < 1:
            raise BuildError("图 03 缺少新威长循环数据")
        spec = FC.chart_long_cycle("%s vs %s　（长循环）" % (exp_label, ctl_label),
                                   cells, mass_g=mass_g)
        spec.set_caption([
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
            "基线：第 %d 圈；保持率＝末圈放电比容量÷第 %d 圈×100%%；单颗电芯（n=1）"
            % (BASELINE_CYCLE, BASELINE_CYCLE),
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(c["cs"]) for c in cells)
    elif fid == "05":
        rate = nw.get("rate") or {}
        cells = []
        for grp, role in (("experimental", "实验样"), ("control", "对比样")):
            item = rate.get(grp) or {}
            pts = item.get("points") or []
            if not pts:
                continue
            cs = [{"cycle": p.get("cycle"), "dis_sp": p.get("dis_sp")} for p in pts]
            cells.append({
                "label": item.get("label") or
                (exp_label if grp == "experimental" else ctl_label),
                "role": role, "cs": cs,
                "rates": item.get("rates") or [],
            })
        if len(cells) < 1:
            raise BuildError("图 05 缺少新威倍率数据")
        spec = FC.chart_rate("%s vs %s　（倍率）" % (exp_label, ctl_label),
                             cells, mass_g=mass_g)
        spec.set_caption([
            "C 倍率定义：%s（%s）" % (
                pctx["c_rate_def"]["value"], pctx["c_rate_def"]["source_label"]),
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
            "各档取该档最后一圈放电比容量；单颗电芯（n=1）",
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(c["cs"]) for c in cells)
    elif fid == "07":
        av = nw.get("avg_voltage") or {}
        cells = []
        for grp, role in (("experimental", "实验样"), ("control", "对比样")):
            item = av.get(grp) or {}
            pts = item.get("points") or []
            if not pts:
                continue
            cs = [{"cycle": p.get("cycle"), "chg": p.get("chg"),
                   "dis": p.get("dis"), "chg_eng": p.get("chg_eng"),
                   "dis_eng": p.get("dis_eng")} for p in pts]
            cells.append({"label": item.get("label") or
                          (exp_label if grp == "experimental" else ctl_label),
                          "role": role, "cs": cs})
        if len(cells) < 1:
            raise BuildError("图 07 缺少新威平均电压数据")
        spec = FC.chart_avgv("%s vs %s　（平均电压）" % (exp_label, ctl_label),
                             cells)
        spec.set_caption([
            "平均电压＝该圈能量÷该圈容量；ΔV＝充电平均电压−放电平均电压；单颗电芯（n=1）",
        ])
        _render_chart_spec_png(spec, out, plt, FM)
        points_n = sum(len(c["cs"]) for c in cells)
    elif fid == "08":
        dq = nw.get("dqdv") or {}
        specs = []
        cap_lines = []
        for grp, idx, role in (("experimental", 1, "实验样"),
                               ("control", 0, "对比样")):
            item = dq.get(grp) or {}
            multi_raw = item.get("multi") or {}
            multi = {}
            for cyc, brs in multi_raw.items():
                try:
                    multi[int(cyc)] = {
                        "chg": [tuple(p) for p in (brs.get("chg") or [])],
                        "dis": [tuple(p) for p in (brs.get("dis") or [])],
                    }
                except (TypeError, ValueError):
                    continue
            if not multi:
                continue
            label = item.get("label") or (exp_label if grp == "experimental"
                                          else ctl_label)
            spec = FC.chart_dqdv_sample(
                "%s　（dQ/dV 逐圈）" % label,
                {"label": label, "role": role, "dqdv_multi": multi},
                reduction_positive=True, idx=idx)
            spec.set_caption([
                "已画圈：%s；未达圈：%s" % (
                    "、".join("第 %d 圈" % c for c in item.get("cycles_drawn") or [])
                    or "无",
                    "、".join("第 %d 圈" % c for c in item.get("cycles_missing") or [])
                    or "无"),
            ])
            specs.append((label, spec))
            cap_lines.append("符号口径：还原（嵌入/放电）为正峰；主峰位取幅值最大点")
        if not specs:
            raise BuildError("图 08 缺少新威多圈 dQ/dV 数据")
        specs.sort(key=lambda pair: pair[0] == exp_label)
        # 顺序固定：STD（对比样）在上，实验样在下
        specs.sort(key=lambda pair: 0 if pair[0] == ctl_label else 1)
        # 把图注放到第一个 spec 上
        specs[0][1].set_caption(list(specs[0][1].caption) + [
            "活性物质质量：%s %g mg（%s）、%s %g mg（%s）" % (
                exp_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"],
                ctl_label, mass_g * 1000, pctx["active_mass_mg"]["source_label"]),
        ])
        _render_dqdv_two_panel_png(specs, out, plt, FM)
        points_n = sum(len(br) for _, sp in specs
                       for s in sp.left_series for br in [s["xs"]])
    else:
        raise BuildError("未知新威图号：%s" % fid)
    return {"id": fid, "file": FIGURE_DEFS[fid]["file"],
            "path": "figures/" + FIGURE_DEFS[fid]["file"],
            "points": points_n, "size_bytes": out.stat().st_size}


def _style_dh_ax(ax, xlabel, ylabel):
    from matplotlib.ticker import AutoMinorLocator
    ax.set_xlabel(xlabel, fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
    ax.tick_params(which="both", top=False, right=False, direction="out")
    ax.xaxis.set_minor_locator(AutoMinorLocator())
    ax.yaxis.set_minor_locator(AutoMinorLocator())
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("black")
        ax.spines[side].set_linewidth(1.15)


def _render_donghua_figures(job_dir: Path, fid: str, chart_data: dict,
                            pctx: dict, metrics: dict, np, plt) -> dict:
    figdir = Path(job_dir) / "figures"
    out = figdir / FIGURE_DEFS[fid]["file"]
    dh = chart_data.get("donghua") or {}
    exp_label = str(pctx["experimental_label"]["value"])
    ctl_label = str(pctx["control_label"]["value"])
    c_std = "#1F7FD4"
    c_pbsf = "#D64545"
    points_n = 0
    if fid == "02":
        fig, axes = plt.subplots(1, 2, figsize=(10.6, 4.4))
        ax_red, ax_ox = axes
        lsv = dh.get("lsv") or {}
        for key, ax, ylab, scale in (
                ("reduction", ax_red, "Current density (mA cm$^{-2}$)", 1.0),
                ("oxidation", ax_ox, "Current density (A cm$^{-2}$)", 1e-3)):
            block = lsv.get(key) or {}
            for grp, color, lab in (("control", c_std, ctl_label),
                                    ("experimental", c_pbsf, exp_label)):
                item = block.get(grp)
                if not item or not item.get("E_v"):
                    continue
                E = np.asarray(item.get("E_v") or [], dtype=float)
                I = np.asarray(item.get("I_ma_cm2") or [], dtype=float) * scale
                if key == "reduction":
                    ax.plot(E, I, color=color, lw=1.4, label=lab)
                else:
                    ax.plot(E, I, color=color, lw=1.6, label=lab)
                points_n += len(E)
            if key == "reduction":
                ax.set_xlim(0, 2.2)
                ax.set_ylim(-0.027, 0.003)
                ax.text(0.06, 0.06, "Reduction scanning\nn = %s, OCV → 0.01 V"
                        % (pctx["n_lsv"]["value"],), transform=ax.transAxes,
                        va="bottom", fontsize=7.8)
                ax.annotate("", xy=(1.15, -0.0085), xytext=(1.75, -0.0085),
                            arrowprops=dict(arrowstyle="->", lw=0.9,
                                            color="black"))
                ax.legend(loc="lower right", fontsize=8.5)
            else:
                ax.set_xlim(0, 5.6)
                ax.set_ylim(-0.002, 0.030)
                ax.text(0.28, 0.30, "Oxidation scanning\nmedian of n = %s, "
                                     "OCV → 5.5 V" % (pctx["n_lsv"]["value"],),
                        transform=ax.transAxes, va="bottom", fontsize=7.6)
                ax.annotate("", xy=(4.55, 0.0055), xytext=(2.55, 0.0055),
                            arrowprops=dict(arrowstyle="->", lw=0.9,
                                            color="black"))
                ax.legend(loc="upper left", fontsize=8.5)
            _style_dh_ax(ax, "Voltage (V)", ylab)
        fig.tight_layout()
        fig.savefig(str(out), dpi=180)
        plt.close(fig)
    elif fid == "04":
        fig, axes = plt.subplots(2, 2, figsize=(8.4, 6.4))
        eis = dh.get("eis") or {}
        states = eis.get("states") or {}
        for ax, state in zip(axes.ravel(), EIS_STATES):
            entry = states.get(state) or {}
            allz = []
            for grp, color, lab in (("control", c_std, ctl_label),
                                    ("experimental", c_pbsf, exp_label)):
                item = entry.get(grp)
                if not item:
                    continue
                zr = np.asarray(item.get("zre") or [], dtype=float)
                zi = np.asarray(item.get("zim") or [], dtype=float)
                if not len(zr):
                    continue
                ax.plot(zr, -zi, "-o", ms=2.2, lw=0.9, color=color,
                        mec="white", mew=0.3, label=lab)
                points_n += len(zr)
                if item.get("fit_zre"):
                    fz = np.asarray(item.get("fit_zre") or [], dtype=float)
                    fi = np.asarray(item.get("fit_zim") or [], dtype=float)
                    if len(fz) == len(fi) and len(fz):
                        ax.plot(fz, -fi, "--", lw=0.8, color=color, alpha=0.75)
                allz.append((zr, -zi))
            if allz:
                xmax = max(float(np.max(z[0])) for z in allz) * 1.06
                ymax = max(float(np.max(z[1])) for z in allz) * 1.10
                ax.set_xlim(0, xmax if xmax > 0 else 1.0)
                ax.set_ylim(0, ymax if ymax > 0 else 1.0)
            ax.text(0.04, 0.95, EIS_STATE_LABELS.get(state, state),
                    transform=ax.transAxes, va="top", fontsize=8.0,
                    bbox=dict(facecolor="white", alpha=0.85,
                              edgecolor="none", pad=0.8))
            ax.legend(loc="upper left", bbox_to_anchor=(0.03, 0.84),
                      fontsize=7.0, handlelength=1.4, labelspacing=0.2)
            txts = []
            for grp, color, lab in (("control", c_std, ctl_label),
                                    ("experimental", c_pbsf, exp_label)):
                item = entry.get(grp)
                if not item:
                    continue
                pr = item.get("params") or {}
                line = "%s  R$_s$=%s  R$_f$=%s  R$_{ct}$=%s" % (
                    lab, _fmt(pr.get("Rs"), 2), _fmt(pr.get("Rf"), 2),
                    _fmt(pr.get("Rct"), 0))
                if _is_num(pr.get("R3")):
                    line += "  R$_3$=%s" % _fmt(pr.get("R3"), 0)
                txts.append((color, line))
            for i, (color, line) in enumerate(txts):
                ax.text(0.97, 0.20 - i * 0.085, line, transform=ax.transAxes,
                        ha="right", va="top", color=color, fontsize=5.8,
                        bbox=dict(facecolor="white", alpha=0.85,
                                  edgecolor="none", pad=0.5))
            _style_dh_ax(ax, "Z′ (Ω)", "−Z″ (Ω)")
        fig.tight_layout(w_pad=1.2, h_pad=1.2)
        fig.savefig(str(out), dpi=180)
        plt.close(fig)
    elif fid == "06":
        cv = dh.get("cv") or {}
        fig = plt.figure(figsize=(7.4, 4.7))
        gs = fig.add_gridspec(2, 2, width_ratios=[1, 1.12],
                              height_ratios=[1, 1], wspace=0.46, hspace=0.45)
        ax_std = fig.add_subplot(gs[0, 0])
        ax_exp = fig.add_subplot(gs[1, 0])
        ax_rs = fig.add_subplot(gs[:, 1])
        cmap = plt.get_cmap("viridis")
        rates_all = []
        for grp in ("control", "experimental"):
            for loop in (cv.get(grp) or {}).get("loops") or []:
                rates_all.append(loop.get("rate_mv_s"))
        rates_sorted = sorted({r for r in rates_all if _is_num(r)})
        colors = [cmap(v) for v in np.linspace(0.05, 0.92, max(1, len(rates_sorted)))]
        color_map = {r: colors[i] for i, r in enumerate(rates_sorted)}
        for ax, grp, lab in ((ax_std, "control", ctl_label),
                             (ax_exp, "experimental", exp_label)):
            item = cv.get(grp) or {}
            for loop in item.get("loops") or []:
                rate = loop.get("rate_mv_s")
                E = loop.get("E") or []
                I = loop.get("I_ma") or []
                if not E:
                    continue
                ax.plot(E, I, color=color_map.get(rate, "#333333"), lw=0.9,
                        label="%g" % float(rate) if _is_num(rate) else None)
                points_n += len(E)
            ax.set_xlim(-0.03, 2.1)
            ax.set_ylim(-8.2, 8.2)
            ax.set_xticks([0, 0.5, 1.0, 1.5, 2.0])
            ax.set_yticks([-8, -4, 0, 4, 8])
            ax.text(0.04, 0.95, lab, transform=ax.transAxes, va="top",
                    fontsize=8.8, fontweight="normal" if grp == "control" else "bold")
            ax.legend(title="mV s$^{-1}$", loc="upper right", fontsize=6.2,
                      title_fontsize=6.4, labelspacing=0.16, handlelength=1.1,
                      borderaxespad=0.2, ncol=2, columnspacing=0.6)
            _style_dh_ax(ax, "Voltage (V vs. Na$^+$/Na)",
                         "Current density (mA cm$^{-2}$)")
        # Randles–Sevcik
        for grp, color, lab in (("control", c_std, ctl_label),
                                ("experimental", c_pbsf, exp_label)):
            rs = (cv.get(grp) or {}).get("rs") or {}
            rates = rs.get("rates") or []
            ipa = rs.get("ipa_ma") or []
            ipc = rs.get("ipc_ma") or []
            xs = [math.sqrt(float(r) * 1e-3) * 1000.0 for r in rates if _is_num(r)]
            ya = [v for v in ipa if _is_num(v)]
            yc = [v for v in ipc if _is_num(v)]
            if len(xs) == len(ya) and xs:
                ax_rs.plot(xs, ya, "o", ms=3.4, color=color, mec="white",
                           mew=0.5, zorder=3)
            if len(xs) == len(yc) and xs:
                ax_rs.plot(xs, yc, "o", ms=3.4, color=color, mec="white",
                           mew=0.5, zorder=3)
            k_a = _dg(rs, "K_ma", "anodic")
            b_a = _dg(rs, "b_ma", "anodic")
            k_c = _dg(rs, "K_ma", "cathodic")
            b_c = _dg(rs, "b_ma", "cathodic")
            if _is_num(k_a) and _is_num(b_a) and xs:
                xs_line = np.linspace(min(xs) * 0.9, max(xs) * 1.05, 50)
                ax_rs.plot(xs_line, k_a * xs_line / 1000.0 + b_a, color=color, lw=1.0)
            if _is_num(k_c) and _is_num(b_c) and xs:
                xs_line = np.linspace(min(xs) * 0.9, max(xs) * 1.05, 50)
                ax_rs.plot(xs_line, k_c * xs_line / 1000.0 + b_c, color=color, lw=1.0)
        ax_rs.set_xlim(8, 34)
        ax_rs.set_ylim(-9, 9)
        ax_rs.set_xticks([10, 15, 20, 25, 30, 35])
        ax_rs.set_yticks([-8, -4, 0, 4, 8])
        _style_dh_ax(ax_rs,
                     "Square root scan rate ($10^{-3}$ (V s$^{-1}$)$^{1/2}$)",
                     "Peak current (mA)")
        ax_rs.xaxis.label.set_size(8.6)
        from matplotlib.lines import Line2D
        handles = [
            Line2D([], [], color=c_std, marker="o", ms=3.2, lw=0.9, label=ctl_label),
            Line2D([], [], color=c_pbsf, marker="o", ms=3.2, lw=0.9, label=exp_label),
        ]
        ax_rs.legend(handles=handles, loc="upper left", fontsize=7.2,
                     handlelength=1.5, borderaxespad=0.35)
        ax_rs.text(0.97, 0.03, "Lines: linear fit", transform=ax_rs.transAxes,
                   ha="right", va="bottom", fontsize=6.4, color="#4A4A4A")
        fig.savefig(str(out), dpi=180, bbox_inches="tight")
        plt.close(fig)
    else:
        raise BuildError("未知东华图号：%s" % fid)
    return {"id": fid, "file": FIGURE_DEFS[fid]["file"],
            "path": "figures/" + FIGURE_DEFS[fid]["file"],
            "points": points_n, "size_bytes": out.stat().st_size}


def _generate_figures(job_dir: Path, report_type: str, inputs: dict,
                       pctx: dict, metrics: dict, chart_data: dict,
                       warnings: list) -> None:
    np, plt, FM, FD, FC, FS = _import_plot_modules()
    figdir = Path(job_dir) / "figures"
    figdir.mkdir(parents=True, exist_ok=True)
    for old in figdir.glob("*.png"):
        try:
            old.unlink()
        except OSError:
            pass
    expected = EXPECTED_FIGURES[report_type]
    metas = []
    for fid in expected:
        meta = _figure_meta(fid, pctx, metrics, report_type, chart_data)
        if FIGURE_DEFS[fid]["device"] == "neware":
            info = _render_neware_figures(job_dir, fid, chart_data, pctx, np,
                                          plt, FM, FD, FC, FS, meta)
        else:
            info = _render_donghua_figures(job_dir, fid, chart_data, pctx,
                                           metrics, np, plt)
        info.update({
            "id": fid,
            "file": FIGURE_DEFS[fid]["file"],
            "src": "figures/" + FIGURE_DEFS[fid]["file"],
            "caption": meta["caption"],
            "footnote": meta["footnote"],
        })
        if not (figdir / FIGURE_DEFS[fid]["file"]).is_file() or \
                (figdir / FIGURE_DEFS[fid]["file"]).stat().st_size <= 0:
            raise BuildError("图 %s 生成失败" % fid)
        info["size_bytes"] = (figdir / FIGURE_DEFS[fid]["file"]).stat().st_size
        metas.append(info)
    chart_data["figures"] = metas


# ---------------------------------------------------------------------------
# 块骨架（sections）
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# AI 撰写（mock / 真实本地模型）
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# 校验（§2.10）
# ---------------------------------------------------------------------------

# 科学计数法（含 ×10⁻¹³ / e-13）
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


def validate_job(job_dir: Path, inputs: dict | None = None) -> list:
    """校验已完成 sections/figures/metrics 的构建产物；返回错误列表（空=通过）。"""
    job_dir = Path(job_dir)
    errors = []
    if inputs is None:
        inputs = _load_inputs(job_dir)
    report_type = inputs.get("report_type")
    if report_type not in REPORT_TYPES:
        return ["invalid: report_type 非法"]
    metrics = _read_json(job_dir / "metrics.json")
    if not isinstance(metrics, dict):
        return ["missing: metrics.json 缺失或无法解析"]
    sections = _load_sections(job_dir)
    pctx, _ = _normalize_params(inputs.get("params") if isinstance(
        inputs.get("params"), dict) else {})
    whitelist = _build_whitelist(metrics, inputs.get("params") or {})

    required = list(REQUIRED_BLOCKS[report_type])
    missing = [bid for bid in required if bid not in sections]
    for bid in missing:
        errors.append("missing: 必需块缺失 %s" % bid)
    unexpected = [bid for bid in sections
                  if bid in ALL_BLOCK_IDS and bid not in required]
    for bid in unexpected:
        errors.append("invalid: 单设备报告不应包含跨设备块 %s" % bid)
    if report_type != "fusion":
        for bid in CROSS_DEVICE_BLOCKS:
            if bid in sections:
                errors.append("invalid: 单设备报告不应包含跨设备块 %s" % bid)

    # 占位符与术语（全部块）
    def check_any_text(bid, where, text):
        for hit in _placeholder_hits(text):
            errors.append("invalid: %s.%s 含%s" % (bid, where, hit))
        if ("库" + "伦") in str(text or ""):
            errors.append("invalid: %s.%s 术语不规范，应统一写作「库仑」"
                          % (bid, where))

    for bid, sec in sections.items():
        if not isinstance(sec, dict):
            errors.append("invalid: %s 结构非法" % bid)
            continue
        if sec.get("id") != bid:
            errors.append("invalid: %s.id 不一致" % bid)
        kind = sec.get("kind")
        if kind == "title":
            for key in ("title", "subtitle", "research", "control"):
                if not str(sec.get(key) or "").strip():
                    errors.append("invalid: TITLE.%s 为空" % key)
                check_any_text(bid, key, sec.get(key))
            lines = sec.get("title_lines")
            if not isinstance(lines, list) or not lines:
                errors.append("invalid: TITLE.title_lines 缺失或为空")
            else:
                for i, line in enumerate(lines):
                    check_any_text(bid, "title_lines[%d]" % i, line)
            for item in sec.get("param_sources") or []:
                check_any_text(bid, "param_sources",
                               str(item.get("value_text") or ""))
        elif kind == "program":
            for key in ("title",):
                if not str(sec.get(key) or "").strip():
                    errors.append("invalid: %s.%s 为空" % (bid, key))
            if bid == "1.2":
                items = sec.get("items") or []
                if len(items) != 4:
                    errors.append("invalid: 1.2 应有 4 条目标（实际 %d）" % len(items))
                for i, t in enumerate(items):
                    check_any_text(bid, "items[%d]" % i, t)
                    if not str(t).strip():
                        errors.append("invalid: 1.2.items[%d] 为空" % i)
            else:
                paras = sec.get("paragraphs") or []
                if not paras:
                    errors.append("invalid: %s 缺少正文段落" % bid)
                for i, t in enumerate(paras):
                    check_any_text(bid, "paragraphs[%d]" % i, t)
                    if not str(t).strip():
                        errors.append("invalid: %s.paragraphs[%d] 为空" % (bid, i))
        elif kind == "program_section" or kind == "section":
            if not str(sec.get("title") or "").strip():
                errors.append("invalid: %s 标题为空" % bid)
            paras = sec.get("program_paragraphs") or []
            if not paras:
                errors.append("invalid: %s 缺少程序段" % bid)
            for i, t in enumerate(paras):
                check_any_text(bid, "program_paragraphs[%d]" % i, t)
            check_any_text(bid, "ai_text", sec.get("ai_text") or "")
            expected_figs = SECTION_FIGURES.get(bid, {}).get(report_type) or []
            got_figs = [f.get("id") for f in (sec.get("figures") or [])
                        if isinstance(f, dict)]
            for fid in expected_figs:
                if fid not in got_figs:
                    errors.append("invalid: %s 缺少图位 %s" % (bid, fid))
            for fid in got_figs:
                if fid not in expected_figs:
                    errors.append("invalid: %s 含多余图位 %s" % (bid, fid))
        elif kind == "ai":
            text = str(sec.get("text") or "")
            if not text.strip():
                errors.append("invalid: AI 段 %s 为空" % bid)
            check_any_text(bid, "text", text)
        elif kind == "table":
            headers = sec.get("headers") or []
            columns = sec.get("columns") or []
            rows = sec.get("rows") or []
            if not headers or len(headers) != len(columns):
                errors.append("invalid: %s 表头/列定义不匹配" % bid)
            for row in rows:
                if not isinstance(row, dict):
                    errors.append("invalid: %s 行结构非法" % bid)
                    continue
                for col in columns:
                    val = row.get(col)
                    if val is None or not str(val).strip():
                        errors.append("invalid: %s.%s.%s 为空" % (
                            bid, row.get("key", "row"), col))
                    check_any_text(bid, "%s.%s" % (row.get("key", "row"), col),
                                   str(val or ""))
            # 行列数规格
            if bid == "TBL_MAIN":
                want_cols = 4 if report_type == "fusion" else 3
                if len(headers) != want_cols:
                    errors.append("invalid: TBL_MAIN 列数应为 %d（实际 %d）"
                                  % (want_cols, len(headers)))
                if len(rows) != 4:
                    errors.append("invalid: TBL_MAIN 行数应为 4（实际 %d）" % len(rows))
                keys = [r.get("key") for r in rows]
                if keys != TBL_MAIN_ROW_KEYS:
                    errors.append("invalid: TBL_MAIN 行键不符合式样")
            elif bid == "TBL_2_3":
                if report_type != "fusion":
                    errors.append("invalid: 单设备报告不应包含 TBL_2_3")
                else:
                    if len(headers) != 3 or len(rows) != 4:
                        errors.append("invalid: TBL_2_3 应为 3 列 × 4 行")
            elif bid == "TBL_3_5":
                if report_type != "fusion":
                    errors.append("invalid: 单设备报告不应包含 TBL_3_5")
                else:
                    if len(headers) != 5 or len(rows) != 4:
                        errors.append("invalid: TBL_3_5 应为 5 列 × 4 行")
            elif bid == "TBL_APPX":
                want_rows = 6 if report_type == "fusion" else 3
                if len(headers) != 3:
                    errors.append("invalid: TBL_APPX 列数应为 3（实际 %d）"
                                  % len(headers))
                if len(rows) != want_rows:
                    errors.append("invalid: TBL_APPX 行数应为 %d（实际 %d）"
                                  % (want_rows, len(rows)))
        else:
            errors.append("invalid: %s 类型未知：%r" % (bid, kind))

    # AI 段专属校验（数字白名单/展示精度/占位符/术语）
    errors.extend(_ai_section_errors(sections, report_type, whitelist))

    # 图位与 figures/*.png 对应
    fig_dir = job_dir / "figures"
    expected_files = {FIGURE_DEFS[fid]["file"] for fid in EXPECTED_FIGURES[report_type]}
    actual_files = set()
    if fig_dir.is_dir():
        actual_files = {p.name for p in fig_dir.glob("*.png") if p.is_file()}
    missing_png = sorted(expected_files - actual_files)
    extra_png = sorted(actual_files - expected_files)
    for name in missing_png:
        errors.append("missing: 图文件缺失 figures/%s" % name)
    for name in extra_png:
        errors.append("invalid: 存在多余图文件 figures/%s" % name)
    for name in sorted(expected_files & actual_files):
        p = fig_dir / name
        try:
            if p.stat().st_size <= 0:
                errors.append("invalid: 图文件为空 figures/%s" % name)
            with open(p, "rb") as fh:
                if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                    errors.append("invalid: 图文件不是 PNG figures/%s" % name)
        except OSError:
            errors.append("invalid: 图文件无法读取 figures/%s" % name)
    # chart_data / metrics 顶层键
    for key in ("neware", "donghua", "meta"):
        if key not in metrics:
            errors.append("missing: metrics.json 缺少顶层键 %s" % key)
    nw = metrics.get("neware") or {}
    dh = metrics.get("donghua") or {}
    for key in ("first_cycle", "long_cycle", "rate", "voltage", "dqdv"):
        if key not in nw:
            errors.append("missing: metrics.json.neware 缺少 %s" % key)
    for key in ("cv", "eis", "lsv"):
        if key not in dh:
            errors.append("missing: metrics.json.donghua 缺少 %s" % key)
    if not isinstance(_read_json(job_dir / "chart_data.json"), dict):
        errors.append("missing: chart_data.json 缺失或无法解析")
    return errors


# ---------------------------------------------------------------------------
# 渲染（render）
# ---------------------------------------------------------------------------

def _esc(text) -> str:
    return _html.escape(str(text if text is not None else ""), quote=True)


def _paragraphs_html(text) -> str:
    parts = [p.strip() for p in re.split(r"\n+", str(text or "")) if p.strip()]
    return "".join("<p>%s</p>" % _esc(p) for p in parts)


def _render_title(sec: dict) -> str:
    lines = sec.get("title_lines")
    if not isinstance(lines, list) or not lines:
        lines = [sec.get("title")]
    title_html = "<br>".join(_esc(x) for x in lines)
    parts = [
        '<header class="block report-title-block" data-block="TITLE">',
        '<h1 class="doc-title">%s</h1>' % title_html,
        '<p class="doc-subtitle">%s</p>' % _esc(sec.get("subtitle")),
        '<p class="doc-line">%s</p>' % _esc(sec.get("research")),
        '<p class="doc-line">%s</p>' % _esc(sec.get("control")),
        '<div class="footnote param-sources"><b>参数来源：</b>',
    ]
    items = []
    for item in sec.get("param_sources") or []:
        items.append("%s：%s（%s）" % (
            _esc(item.get("label")), _esc(item.get("value_text")),
            _esc(item.get("source_label"))))
    parts.append("；".join(items))
    parts.append("</div></header>")
    return "\n".join(parts)


def _render_table(sec: dict, table_no: int | None) -> str:
    bid = sec.get("id")
    headers = sec.get("headers") or []
    columns = sec.get("columns") or []
    rows = sec.get("rows") or []
    parts = ['<div class="block table-block" data-block="%s">' % _esc(bid)]
    if sec.get("show_heading") and sec.get("heading"):
        parts.append('<h2 class="sec" id="sec-%s">%s</h2>'
                     % (_esc(str(bid).lower().replace("_", "-")),
                        _esc(sec.get("heading"))))
    if table_no is not None:
        parts.append('<p class="table-cap">表 %d　%s</p>'
                     % (table_no, _esc(sec.get("title") or "")))
    parts.append('<table class="report-table" data-table="%s">' % _esc(bid))
    parts.append("<thead><tr>" + "".join("<th>%s</th>" % _esc(h)
                                         for h in headers) + "</tr></thead>")
    body = []
    for row in rows:
        cells = []
        for i, col in enumerate(columns):
            cls = ' class="c-l"' if i == 0 else ""
            cells.append("<td%s>%s</td>" % (cls, _esc(row.get(col, ""))))
        body.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("<tbody>" + "".join(body) + "</tbody></table></div>")
    return "\n".join(parts)


def _render_section(sec: dict) -> str:
    bid = sec.get("id")
    parts = ['<section class="block report-section" data-block="%s">' % _esc(bid),
             '<h2 class="sec" id="sec-%s">%s</h2>'
             % (_esc(str(bid).replace(".", "-")), _esc(sec.get("title")))]
    for p in sec.get("program_paragraphs") or []:
        parts.append(_paragraphs_html(p))
    for fig in sec.get("figures") or []:
        fid = _esc(fig.get("id"))
        src = _esc(fig.get("src") or ("figures/" + str(fig.get("file") or "")))
        parts.append(
            '<figure class="report-figure" data-figure="%s">'
            '<img src="%s" alt="%s">'
            '<figcaption>%s</figcaption>'
            '<p class="fig-footnote">%s</p></figure>' % (
                fid, src, _esc(fig.get("caption")), _esc(fig.get("caption")),
                _esc(fig.get("footnote"))))
    if str(sec.get("ai_text") or "").strip():
        parts.append('<div class="ai-text">%s</div>'
                     % _paragraphs_html(sec.get("ai_text")))
    parts.append("</section>")
    return "\n".join(parts)


def _render_block(bid: str, sec: dict, table_no) -> str:
    kind = sec.get("kind")
    if bid == "TITLE" or kind == "title":
        return _render_title(sec)
    if kind == "table":
        return _render_table(sec, table_no)
    if kind == "section":
        return _render_section(sec)
    if kind == "program":
        parts = ['<div class="block program-block" data-block="%s">' % _esc(bid)]
        if sec.get("title"):
            parts.append('<h2 class="sec" id="sec-%s">%s</h2>'
                         % (_esc(str(bid).replace(".", "-")),
                            _esc(sec.get("title"))))
        if bid == "1.2":
            items = sec.get("items") or []
            parts.append('<div class="goal-list">' + "".join(
                _paragraphs_html(x) for x in items) + "</div>")
        else:
            for p in sec.get("paragraphs") or []:
                parts.append(_paragraphs_html(p))
        parts.append("</div>")
        return "\n".join(parts)
    if kind == "ai":
        parts = ['<div class="block ai-block" data-block="%s">' % _esc(bid)]
        if sec.get("heading"):
            parts.append('<h2 class="sec" id="sec-%s">%s</h2>'
                         % (_esc(str(bid).replace(".", "-").replace("_", "-")),
                            _esc(sec.get("heading"))))
        text = str(sec.get("text") or "").strip()
        prefix = str(sec.get("prefix") or "")
        paras = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
        for i, p in enumerate(paras):
            pre = prefix if i == 0 else ""
            parts.append("<p>%s%s</p>" % (_esc(pre), _esc(p)))
        parts.append("</div>")
        return "\n".join(parts)
    return '<div class="block" data-block="%s"></div>' % _esc(bid)


def _assert_render_output_ok(html_text: str, report_type: str,
                             sections: dict, job_dir: Path) -> None:
    errors = []
    if re.search(r"<!--\s*BLOCK:", html_text):
        errors.append("HTML 仍有未替换块占位")
    if "{{" in html_text or "}}" in html_text:
        errors.append("HTML 含未替换 {{ }}")
    for hit in _placeholder_hits(html_text):
        errors.append("HTML 含%s" % hit)
    if re.search(r"[A-Za-z]:[\\/]", html_text) or "/home/" in html_text \
            or "/Users/" in html_text or "file://" in html_text:
        errors.append("HTML 含本机绝对路径")
    required = REQUIRED_BLOCKS[report_type]
    for bid in required:
        if ('data-block="%s"' % bid) not in html_text:
            errors.append("HTML 缺少块标记 %s" % bid)
    for bid in ALL_BLOCK_IDS:
        if bid not in required and ('data-block="%s"' % bid) in html_text:
            errors.append("HTML 不应出现跨设备块 %s" % bid)
    expected_tables = [b for b in ("TBL_MAIN", "TBL_2_3", "TBL_3_5", "TBL_APPX")
                       if b in sections]
    for bid in expected_tables:
        if ('data-table="%s"' % bid) not in html_text:
            errors.append("HTML 缺少表格 %s" % bid)
    fig_files = {f["file"] for f in FIGURE_DEFS.values()}
    imgs = re.findall(r'<img[^>]+src="([^"]+)"', html_text)
    for src in imgs:
        if not src.startswith("figures/"):
            errors.append("图片路径必须为相对 figures/：%s" % src)
        elif src[len("figures/"):] not in fig_files:
            errors.append("图片路径未对应已知图号：%s" % src)
        if not (Path(job_dir) / src).is_file():
            errors.append("图片文件不存在：%s" % src)
    for fid in EXPECTED_FIGURES[report_type]:
        name = FIGURE_DEFS[fid]["file"]
        if ("figures/" + name) not in html_text:
            errors.append("HTML 缺少图位 figures/%s" % name)
    if errors:
        raise BuildError("渲染结果校验失败：" + "；".join(errors[:12]))


def _render_report(job_dir: Path, inputs: dict, report_type: str) -> str:
    template_path = ROOT / "scaffold" / "报告渲染模板_融合.html"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BuildError("报告渲染模板读取失败：%s" % type(exc).__name__)
    sections = _load_sections(job_dir)
    table_order = [b for b in ("TBL_MAIN", "TBL_2_3", "TBL_3_5", "TBL_APPX")
                   if b in sections]
    table_no = {bid: i + 1 for i, bid in enumerate(table_order)}
    out = template
    placeholders = re.findall(r"<!--BLOCK:([^>]+?)-->", template)
    for bid in placeholders:
        if bid in sections:
            frag = _render_block(bid, sections[bid], table_no.get(bid))
        elif bid in ALL_BLOCK_IDS:
            frag = ""
        else:
            raise BuildError("模板含未知块占位：%s" % bid)
        out = out.replace("<!--BLOCK:%s-->" % bid, frag)
    _assert_render_output_ok(out, report_type, sections, job_dir)
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _merge_state_defaults(state: dict, job_dir: Path, inputs: dict | None) -> dict:
    st = dict(state) if isinstance(state, dict) else {}
    if not st.get("job_id"):
        st["job_id"] = ((inputs or {}).get("job_id") or Path(job_dir).name)
    if "stages" not in st or not isinstance(st.get("stages"), list):
        st["stages"] = list(STAGES)
    if not st.get("started_at"):
        st["started_at"] = _now_iso()
    if "pid" not in st:
        st["pid"] = os.getpid()
    if "error" not in st:
        st["error"] = None
    if "ended_at" not in st:
        st["ended_at"] = None
    if inputs and isinstance(inputs, dict) and inputs.get("report_type"):
        st["report_type"] = inputs.get("report_type")
    st["state"] = "running"
    st.setdefault("stage", STAGES[0])
    return st


def build_job(job_dir, data_dir, *, mock_ai: bool = False) -> int:
    job_dir = Path(job_dir)
    data_dir = Path(data_dir)
    try:
        job_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("构建失败：无法创建任务目录（%s）" % type(exc).__name__,
              file=sys.stderr)
        return 1
    try:
        (job_dir / "report.html").unlink()
    except OSError:
        pass
    state = _read_state(job_dir)
    inputs = None
    current_stage = "validate"

    def enter(stage: str, message: str) -> None:
        nonlocal current_stage
        current_stage = stage
        state["stage"] = stage
        state["state"] = "running"
        _write_state(job_dir, state)
        _append_log(job_dir, stage, message, data_dir=data_dir)

    try:
        state = _merge_state_defaults(state, job_dir, None)
        state["stage"] = "validate"
        _write_state(job_dir, state)
        _append_log(job_dir, "validate", "进入阶段 validate（开始读取 inputs.json）",
                    data_dir=data_dir)
        inputs = _load_inputs(job_dir)
        _validate_inputs(inputs)
        report_type = inputs.get("report_type")
        state = _merge_state_defaults(state, job_dir, inputs)
        _write_state(job_dir, state)
        _append_log(job_dir, "validate",
                    "inputs.json 校验通过：report_type=%s" % inputs.get("report_type"),
                    data_dir=data_dir)

        # ---- inputs ----
        enter("inputs", "整理参数来源与设备快照")
        pctx, param_warnings = _normalize_params(inputs.get("params") or {})
        warnings = list(param_warnings)
        has_neware, has_donghua = _report_devices(inputs)
        meta = {
            "schema_version": SCHEMA_VERSION,
            "build_version": BUILD_VERSION,
            "generated_at": _now_iso(),
            "report_type": inputs.get("report_type"),
            "job_id": state.get("job_id") or inputs.get("job_id"),
            "device_1": copy.deepcopy(inputs.get("device_1")),
            "device_2": copy.deepcopy(inputs.get("device_2")),
            "devices": {},
            "decoder_versions": {
                "fusion_report_build": BUILD_VERSION,
                "neware_report_pack": "report-evidence-v1 (report_pack_cells.load_cell)",
                "neware_figures_spec": "1.0",
                "donghua_metrics": "donghua-metrics/1.0",
                "donghua_pipeline_analyze": "replicated by donghua_metrics (cross-checked)",
            },
            "params_sources": {
                f: {"value": copy.deepcopy(pctx[f]["value"]),
                    "source": pctx[f]["source"],
                    "source_label": pctx[f]["source_label"]}
                for f in PARAM_ORDER
            },
            "params": {f: copy.deepcopy(pctx[f]["value"]) for f in PARAM_ORDER},
            "report_constants": {
                "retention_baseline_cycle": BASELINE_CYCLE,
                "dqdv_cycles": list(DQDV_CYCLES),
                "rate_program_c": list(RATE_PROGRAM_C),
                "lsv_oxidation_potentials_v": list(LSV_OX_POTENTIALS),
                "lsv_reduction_plateau_window_v": list(LSV_RED_PLATEAU_WINDOW),
                "eis_states": list(EIS_STATES),
                "neware_n_parallel": 1,
            },
            "warnings": warnings,
        }
        metrics = {
            "neware": {k: {} for k in ("first_cycle", "long_cycle", "rate",
                                       "voltage", "dqdv")},
            "donghua": {"cv": {}, "eis": {}, "lsv": {}},
            "meta": meta,
        }
        chart_data = {
            "schema_version": CHART_SCHEMA_VERSION,
            "generated_at": meta["generated_at"],
            "report_type": inputs.get("report_type"),
            "job_id": meta["job_id"],
            "neware": {},
            "donghua": {},
        }

        # ---- compute ----
        enter("compute", "程序算数（新威四角色 + 东华指标）")
        if has_neware:
            sel_nw = inputs["selection"][NEWARE]
            nw_metrics, nw_chart, nw_role_meta = _compute_neware(
                data_dir, sel_nw, pctx, warnings)
            metrics["neware"] = nw_metrics
            chart_data["neware"] = nw_chart
            meta["devices"][NEWARE] = {
                "present": True,
                "roles": nw_role_meta,
                "set_id": inputs["device_1"].get("report_set_id")
                if inputs["device_1"].get("device_id") == NEWARE
                else (inputs.get("device_2") or {}).get("report_set_id"),
            }
            _append_log(job_dir, "compute", "新威四角色指标完成",
                        data_dir=data_dir)
        if has_donghua:
            dh_metrics, dh_chart, dh_meta = _compute_donghua(
                data_dir, inputs, pctx, warnings)
            metrics["donghua"] = dh_metrics
            chart_data["donghua"] = dh_chart
            meta["donghua"] = dh_meta
            meta["devices"][DONGHUA] = {
                "present": True,
                "set_id": (inputs["device_1"].get("report_set_id")
                           if inputs["device_1"].get("device_id") == DONGHUA
                           else (inputs.get("device_2") or {}).get("report_set_id")),
                "sha256": (inputs["device_1"].get("report_set_sha256")
                           if inputs["device_1"].get("device_id") == DONGHUA
                           else (inputs.get("device_2") or {}).get("report_set_sha256")),
                "groups": _dg(inputs["selection"][DONGHUA], "groups"),
                "counts": {
                    role: {g: len(_donghua_member_ids(
                        inputs["selection"][DONGHUA], role, g))
                        for g in ("experimental", "control")}
                    for role in ("cv", "eis", "lsv")
                },
            }
            _append_log(job_dir, "compute", "东华指标完成（CV/EIS/LSV）",
                        data_dir=data_dir)
        metrics["meta"] = meta
        metrics = _clean_json(metrics, warnings)
        meta = metrics["meta"]
        chart_clean = _clean_json(chart_data, warnings)
        meta["warnings"] = warnings
        _atomic_write_json(job_dir / "metrics.json", metrics)
        _atomic_write_json(job_dir / "chart_data.json", chart_clean,
                           compact=True)

        # ---- figures ----
        enter("figures", "生成 %d 张报告图（%s）" % (
            len(EXPECTED_FIGURES[report_type]), report_type))
        _generate_figures(job_dir, report_type, inputs, pctx, metrics,
                          chart_data, warnings)
        chart_data["figures"] = _clean_json(chart_data.get("figures") or [],
                                            warnings)
        # 图表数据已清洗过一次，图元信息更新后再写一次
        _atomic_write_json(job_dir / "chart_data.json",
                           _clean_json(chart_data, warnings), compact=True)
        _append_log(job_dir, "figures", "图生成完成：%s"
                    % "、".join(EXPECTED_FIGURES[report_type]),
                    data_dir=data_dir)

        # ---- sections ----
        enter("sections", "生成块骨架 sections/*.json")
        sections = _build_sections(job_dir, report_type, inputs, pctx,
                                   metrics, chart_data)
        _write_sections(job_dir, sections)
        # chart_data 保留表数据的轻量副本（供渲染/校验/QA 追溯）
        chart_data["tables"] = {
            bid: {
                "headers": list(sec.get("headers") or []),
                "columns": list(sec.get("columns") or []),
                "rows": [dict(r) for r in (sec.get("rows") or [])],
            }
            for bid, sec in sections.items()
            if isinstance(sec, dict) and sec.get("kind") == "table"
        }
        _atomic_write_json(job_dir / "chart_data.json",
                           _clean_json(chart_data, warnings), compact=True)
        _append_log(job_dir, "sections", "块骨架生成完成：%d 个块" % len(sections),
                    data_dir=data_dir)

        # ---- ai ----
        enter("ai", "AI 判断段（%s）" % ("mock" if mock_ai else "local-model"))
        if mock_ai:
            payload = _mock_aim_texts(report_type)
            if report_type != "fusion":
                for bid in ("TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"):
                    payload.pop(bid, None)
            _validate_ai_payload(payload, report_type)
            _apply_ai_payload(sections, payload, report_type)
        else:
            digest = _metrics_digest(metrics, pctx, report_type)
            prompt = _build_ai_prompt(report_type, digest, pctx)
            _append_log(job_dir, "ai",
                        "提示词长度 %d 字符，调用本地模型（max_tokens=%d）"
                        % (len(prompt), AI_MAX_TOKENS), data_dir=data_dir)
            whitelist = _build_whitelist(metrics, inputs.get("params") or {})
            payload = None
            last_err = None
            for attempt in range(1, AI_MAX_ATTEMPTS + 1):
                attempt_prompt = prompt
                if attempt > 1 and last_err:
                    attempt_prompt = (
                        prompt + "\n\n【上次输出未通过校验】\n"
                        + last_err[:1200]
                        + "\n请严格按白名单与展示精度重写：只引用 digest 中原值，"
                          "不得自行计算、平均或折中任何数值（如不得由两个值写出"
                          "「均接近 99.5%」）；只输出一个 JSON 对象，顶层键直接是块 ID，"
                          "不要包裹在 blocks / schema_version / report_type 等外层对象中。")
                try:
                    raw = call_ai_model(
                        attempt_prompt,
                        job_id=str(state.get("job_id") or "fusion"))
                    candidate = _parse_ai_json(raw)
                    candidate = _normalize_ai_payload(candidate, report_type)
                    if report_type != "fusion":
                        for bid in ("TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2"):
                            candidate.pop(bid, None)
                    _validate_ai_payload(candidate, report_type)
                    trial = copy.deepcopy(sections)
                    _apply_ai_payload(trial, candidate, report_type)
                    ai_errs = _ai_section_errors(trial, report_type, whitelist)
                    if ai_errs:
                        raise BuildError(
                            "AI 段校验失败：%s" % "；".join(ai_errs[:8]))
                except BuildError as exc:
                    last_err = str(exc)
                    if attempt >= AI_MAX_ATTEMPTS:
                        _append_log(
                            job_dir, "ai",
                            "第 %d 次输出校验失败：%s（已达最大重试次数）"
                            % (attempt, last_err[:500]), data_dir=data_dir)
                        raise
                    _append_log(
                        job_dir, "ai",
                        "第 %d 次输出校验失败：%s，重试"
                        % (attempt, last_err[:500]), data_dir=data_dir)
                    continue
                payload = candidate
                if attempt > 1:
                    _append_log(job_dir, "ai",
                                "第 %d 次输出校验通过" % attempt,
                                data_dir=data_dir)
                break
            if payload is None:
                raise BuildError("AI 输出校验失败：%s"
                                 % (last_err or "未知错误"))
            _validate_ai_payload(payload, report_type)
            _apply_ai_payload(sections, payload, report_type)
        _write_sections(job_dir, sections)
        # 重新读取写入后的 sections 与图元信息（以落盘文件为准）
        sections = _load_sections(job_dir)
        _append_log(job_dir, "ai", "AI 判断段写入完成",
                    data_dir=data_dir)

        # ---- validate ----
        enter("validate", "校验块位/数字白名单/占位符/图表对应")
        errors = validate_job(job_dir, inputs)
        if errors:
            summary = "；".join(errors[:16])
            if len(errors) > 16:
                summary += "；…共 %d 项" % len(errors)
            raise BuildError("报告校验失败：%s" % summary)
        _append_log(job_dir, "validate", "校验通过", data_dir=data_dir)

        # ---- render ----
        enter("render", "确定性渲染 report.html")
        html_out = _render_report(job_dir, inputs, report_type)
        _atomic_write_text(job_dir / "report.html", html_out)
        state["state"] = "done"
        state["stage"] = "render"
        state["ended_at"] = _now_iso()
        state["error"] = None
        _write_state(job_dir, state)
        _append_log(job_dir, "render", "构建完成：report.html（%d 字节）"
                    % len(html_out.encode("utf-8")), data_dir=data_dir)
        return 0
    except Exception as exc:  # noqa: BLE001 - 顶层兜底：失败也必须写 state
        if isinstance(exc, BuildError):
            err = str(exc)
        else:
            err = "%s: %s" % (type(exc).__name__, exc)
        err = _sanitize_text(err, data_dir=data_dir, job_dir=job_dir)
        if len(err) > 2000:
            err = err[:1997] + "..."
        try:
            state = _merge_state_defaults(state, job_dir, inputs)
            state["state"] = "failed"
            state["stage"] = current_stage
            state["ended_at"] = _now_iso()
            state["error"] = err
            _write_state(job_dir, state)
        except OSError:
            pass
        try:
            (job_dir / "report.html").unlink()
        except OSError:
            pass
        _append_log(job_dir, current_stage, "失败：%s" % err, data_dir=data_dir)
        print("构建失败：%s" % err, file=sys.stderr)
        return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="融合/单设备报告构建子进程（读 inputs.json → 产物）")
    ap.add_argument("--job-dir", required=True)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--mock-ai", action="store_true",
                    help="不调用真实模型，使用确定性占位判断段")
    args = ap.parse_args(argv)
    try:
        return build_job(args.job_dir, args.data_dir, mock_ai=bool(args.mock_ai))
    except Exception as exc:  # pragma: no cover - 极端兜底
        print("构建失败：%s: %s" % (type(exc).__name__, str(exc)[:300]),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
