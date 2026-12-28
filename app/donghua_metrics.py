#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华指标计算层（W1/W2/W3，纯函数 / 只读 / 不写盘）。

对外契约（00 §2.7）：

  * ``eis_summary(points_doc) -> dict``
  * ``cv_summary(points_doc) -> dict``
  * ``lsv_summary(points_doc) -> dict``
  * ``report_metrics(data_dir, set_payload, params=None) -> dict``

口径来源（只读复用，不 import 现有 pipeline 模块以避免其全局 configure 副作用；
 公式/常量逐项对齐 ``donghua/app/pipeline/{analyze,dh_cv,dh_extract,make_figures}.py``）：

  * CV 峰电流：``dh_cv.cv_cycles`` + ``group_cycles`` 的扫描支/圈数口径；
    ``analyze.cv_peak_table`` 的峰值窗口（阳极 0.05–0.6 V，阴极 0.005–0.6 V）；
  * Randles–Sevcik：``analyze.rs_fit``（Ip = K·sqrt(v) + b，并给过原点 K0/R²_0）与
    ``analyze.d_app``（Ip=2.69e5·n^1.5·A·C·D^0.5·v^0.5，n=1、C=1.0）；
  * EIS：``analyze.fit_eis``（2RQ 差分进化，seed=7）再 ``analyze.fit_3rq``（3RQ 最小二乘）
    与 ``analyze._fit_curve`` 同模型的相对误差 ``rmse_rel``；
  * LSV：``analyze.lsv_curve``（E 升序、同一电位取中位数、mA/cm²）与
    ``analyze.lsv_summary`` 的还原/氧化特征；n=3 中位曲线沿用
    ``make_figures._median_curve``（氧化先 medfilt(9)，仅取中位曲线，不叠加单样品尖峰）。

说明：
  * 输入 ``points_doc`` 为 §2.3 ``points/<stream>.json`` 文档（SI：V/A/Ω/Hz/s）。
  * 输出均为纯 JSON 可序列化 dict，无 NaN/Inf（不可用值一律 None / 错误标记）。
  * ``report_metrics`` 顶层 ``{ok, cv, eis, lsv, errors, meta}``；子块含 ``ok`` /
    ``error`` / 数据字段；任何拟合失败/成员缺失/空点都在子块内表达，不抛未捕获异常。
  * 单位：基础字段保持 SI（A/V/Ω/Hz/s、CV 的 K 用 A/(V/s)^0.5、LSV 电流密度用 A/cm²）；
    额外提供带 ``_ma`` / ``_mv`` / ``_ma_cm2`` 后缀的显示口径字段，不改基础值。
"""
from __future__ import annotations

import importlib.util
import math
import re
from pathlib import Path

SCHEMA_VERSION = "donghua-metrics/1.0"

# ------------------------------------------------------------------ 口径常量
EIS_STATES = ("0.1C-1", "0.1C-3", "1C-1", "1C-50")
EIS_STATE_LABELS = {
    "0.1C-1": "0.1C 第1圈",
    "0.1C-3": "0.1C 第3圈",
    "1C-1": "1C 第1圈",
    "1C-50": "1C 第50圈",
}
EIS_MODEL = (
    "Z = Rs + Rf/(1+(j*w*tau_f)^alpha_f) + Rct/(1+(j*w*tau_ct)^alpha_ct)"
    " + R3/(1+(j*w*tau3)^alpha3)"
)
EIS_PARAM_KEYS = (
    "Rs", "Rf", "tau_f", "alpha_f", "Rct", "tau_ct", "alpha_ct",
    "R3", "tau3", "alpha3", "rmse_rel",
)

CV_RATES_DEFAULT = (0.1, 0.2, 0.4, 0.6, 0.8, 1.0)
CV_PEAK_WINDOWS_V = {"anodic": [0.05, 0.6], "cathodic": [0.005, 0.6]}
RS_MODEL = "Ip = K*sqrt(v) + b; Dapp = (|K|/(2.69e5*n^1.5*area*C))^2"
N_ELECTRONS = 1.0
CONCENTRATION_MOL_CM3 = 1.0
FARADAY_RS_COEF = 2.69e5

LSV_MAX_POINTS_CURVE = 200
LSV_MEDIAN_CURVE_GRID = 1400
LSV_OXIDATION_MEDFILT = 9
LSV_SPIKE_DETECT_MA_CM2 = 50.0  # 与旧 metrics_contract 的 spike_detected 阈值一致

DEFAULT_AREA_CM2 = 1.0
DEFAULT_N_CV = 1
DEFAULT_N_EIS = 2
DEFAULT_N_LSV = 3

CV_UNITS = {
    "rate": "mV/s",
    "ipa": "A",
    "ipc": "A",
    "epa": "V",
    "epc": "V",
    "K": "A/(V/s)^0.5",
    "b": "A",
    "Dapp": "cm2/s",
}
EIS_UNITS = {
    "R": "ohm",
    "tau": "s",
    "alpha": "1",
    "rmse_rel": "1",
    "freq": "Hz",
    "Z": "ohm",
}
LSV_UNITS = {
    "E": "V",
    "I_density": "A/cm2",
    "I_density_display": "mA/cm2",
    "area": "cm2",
}

_REP_RE = re.compile(r"-(\d+)\s*$")
_STATE_RES = (
    ("0.1C-1", re.compile(r"0\.1C\s*-\s*1\s*圈")),
    ("0.1C-3", re.compile(r"0\.1C\s*-\s*3\s*圈")),
    ("1C-1", re.compile(r"(?<!0\.)1C\s*-\s*1\s*圈")),
    ("1C-50", re.compile(r"(?<!0\.)1C\s*-\s*50\s*圈")),
)

_STORE = None


# ------------------------------------------------------------------ 通用工具
def _store_module():
    """按需加载 app/donghua_store.py（只读调用，避免循环 import）。"""
    global _STORE
    if _STORE is not None:
        return _STORE
    try:
        import donghua_store as store  # type: ignore
    except ImportError:
        path = Path(__file__).resolve().with_name("donghua_store.py")
        spec = importlib.util.spec_from_file_location("donghua_store", str(path))
        if spec is None or spec.loader is None:
            raise ImportError("cannot load donghua_store")
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)
    _STORE = store
    return store


def _safe_float(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _safe_int(value, default=None):
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def _clean_json(value):
    """递归清洗：numpy 标量转 Python 类型，NaN/Inf → None；纯 JSON 可序列化。"""
    if isinstance(value, dict):
        return {str(k): _clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_json(v) for v in value]
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _clean_json(item())
        except Exception:
            return None
    return value


def _mean(values):
    vals = [v for v in values if isinstance(v, float) and math.isfinite(v)]
    if not vals:
        return None
    return sum(vals) / len(vals)


def _median_upper(values):
    """与旧 metrics_contract.med 一致：排序后取 xs[len//2]（n=3 即中位）。"""
    vals = sorted(v for v in values if isinstance(v, float) and math.isfinite(v))
    if not vals:
        return None
    return vals[len(vals) // 2]


def _range(values):
    vals = [v for v in values if isinstance(v, float) and math.isfinite(v)]
    if not vals:
        return [None, None]
    return [min(vals), max(vals)]


def _ratio(exp_value, ctrl_value):
    if exp_value is None or ctrl_value is None:
        return None
    if not (math.isfinite(exp_value) and math.isfinite(ctrl_value)):
        return None
    if ctrl_value == 0:
        return None
    return exp_value / ctrl_value


def _ratio_pct(exp_value, ctrl_value, use_abs=False):
    if exp_value is None or ctrl_value is None:
        return None
    if use_abs:
        a, b = abs(exp_value), abs(ctrl_value)
        r = _ratio(a, b)
    else:
        r = _ratio(exp_value, ctrl_value)
    if r is None:
        return None
    value = (r - 1.0) * 100.0
    return value if math.isfinite(value) else None


def _col_index(columns, name):
    if not isinstance(columns, list):
        return None
    try:
        return columns.index(name)
    except ValueError:
        return None


def _numeric_column(rows, idx):
    if idx is None:
        return None
    out = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= idx:
            continue
        value = _safe_float(row[idx])
        if value is not None:
            out.append(value)
    return out


def _minmax(values):
    if not values:
        return None, None
    return min(values), max(values)


def _doc_points(doc, rows):
    if isinstance(doc, dict):
        p = doc.get("points")
        if isinstance(p, int) and not isinstance(p, bool) and p >= 0:
            return p
    if isinstance(rows, list):
        return len(rows)
    return None


def _base_summary(doc):
    out = {
        "ok": False,
        "kind": None,
        "points": None,
        "columns": [],
        "units": {},
        "error": None,
    }
    if not isinstance(doc, dict):
        out["error"] = "missing_document" if doc is None else "invalid_document"
        return out, None
    kind = doc.get("kind")
    out["kind"] = kind if isinstance(kind, str) else None
    columns = doc.get("columns")
    out["columns"] = list(columns) if isinstance(columns, list) else []
    units = doc.get("units")
    out["units"] = dict(units) if isinstance(units, dict) else {}
    raw_rows = doc.get("rows")
    rows = raw_rows if isinstance(raw_rows, list) else []
    out["points"] = _doc_points(doc, rows)
    if not isinstance(raw_rows, list):
        out["error"] = "empty" if out["points"] in (0, None) else "missing_rows"
        return out, None
    if not rows:
        out["error"] = "empty"
        return out, None
    return out, rows


# ------------------------------------------------------------------ 分析页摘要
def eis_summary(points_doc) -> dict:
    """EIS 基础摘要（分析页指标卡用）；对 None/空点/缺列返回字段为 None 的安全结构。"""
    out, rows = _base_summary(points_doc)
    out.update({
        "freq_min": None, "freq_max": None,
        "zre_min": None, "zre_max": None,
        "zim_min": None, "zim_max": None,
    })
    if rows is None:
        return _clean_json(out)
    columns = out["columns"]
    missing = []
    freq = _numeric_column(rows, _col_index(columns, "freq_hz"))
    zre = _numeric_column(rows, _col_index(columns, "z_re_ohm"))
    zim = _numeric_column(rows, _col_index(columns, "z_im_ohm"))
    for name, values in (("freq_hz", freq), ("z_re_ohm", zre), ("z_im_ohm", zim)):
        if values is None:
            missing.append(name)
    if freq:
        out["freq_min"], out["freq_max"] = _minmax(freq)
    if zre:
        out["zre_min"], out["zre_max"] = _minmax(zre)
    if zim:
        out["zim_min"], out["zim_max"] = _minmax(zim)
    if missing:
        out["error"] = "missing_columns:" + ",".join(missing)
    elif not (freq or zre or zim):
        out["error"] = "no_valid_points"
    else:
        out["ok"] = True
    return _clean_json(out)


def _curve_summary(points_doc) -> dict:
    out, rows = _base_summary(points_doc)
    out.update({
        "e_min": None, "e_max": None,
        "i_min": None, "i_max": None,
        "t_min": None, "t_max": None,
    })
    if rows is None:
        return _clean_json(out)
    columns = out["columns"]
    missing = []
    e_vals = _numeric_column(rows, _col_index(columns, "e_v"))
    i_vals = _numeric_column(rows, _col_index(columns, "i_a"))
    t_vals = _numeric_column(rows, _col_index(columns, "time_s"))
    for name, values in (("e_v", e_vals), ("i_a", i_vals), ("time_s", t_vals)):
        if values is None:
            missing.append(name)
    if e_vals:
        out["e_min"], out["e_max"] = _minmax(e_vals)
    if i_vals:
        out["i_min"], out["i_max"] = _minmax(i_vals)
    if t_vals:
        out["t_min"], out["t_max"] = _minmax(t_vals)
    if missing:
        out["error"] = "missing_columns:" + ",".join(missing)
    elif not (e_vals or i_vals or t_vals):
        out["error"] = "no_valid_points"
    else:
        out["ok"] = True
    return _clean_json(out)


def cv_summary(points_doc) -> dict:
    """CV 基础摘要（电位窗口 V / 电流极值 A / 时间范围 s）。"""
    return _curve_summary(points_doc)


def lsv_summary(points_doc) -> dict:
    """LSV 基础摘要（与 CV 同列结构）。"""
    return _curve_summary(points_doc)


# ------------------------------------------------------------------ 标签解析
def _parse_group(label):
    """组别：label 含 PBSF → experimental；含 STD → control；否则 None。"""
    text = str(label or "")
    if "PBSF" in text:
        return "experimental"
    if "STD" in text:
        return "control"
    return None


def _parse_rep(label):
    """重复编号：label 末尾 -1/-2/-3；无后缀按第 1 个处理。"""
    match = _REP_RE.search(str(label or ""))
    if not match:
        return 1
    try:
        value = int(match.group(1))
    except ValueError:
        return 1
    return value if value >= 1 else 1


def _parse_eis_state(label):
    text = str(label or "")
    for state, pattern in _STATE_RES:
        if pattern.search(text):
            return state
    return None


def _parse_lsv_direction(label):
    text = str(label or "")
    if "还原" in text:
        return "reduction"
    if "氧化" in text:
        return "oxidation"
    return None


# ------------------------------------------------------------------ 参数与角色
def _unwrap_param(value):
    if isinstance(value, dict) and "value" in value:
        return value.get("value")
    return value


def _merge_params(set_payload, params):
    merged = {}
    if isinstance(set_payload, dict) and isinstance(set_payload.get("params"), dict):
        for key, value in set_payload["params"].items():
            merged[key] = _unwrap_param(value)
    if isinstance(params, dict):
        for key, value in params.items():
            merged[key] = _unwrap_param(value)
    return merged


def _param_float(params, key, default, minimum=None):
    value = _safe_float(_unwrap_param(params.get(key)))
    if value is None:
        return default
    if minimum is not None and value < minimum:
        return default
    return value


def _param_int(params, key, default, minimum=1):
    value = _safe_int(_unwrap_param(params.get(key)), None)
    if value is None or value < minimum:
        return default
    return value


def _param_rates(params):
    raw = _unwrap_param(params.get("cv_rates_mv_s"))
    if not isinstance(raw, (list, tuple)):
        return None
    vals = []
    for item in raw:
        number = _safe_float(item)
        if number is not None and number > 0 and number not in vals:
            vals.append(number)
    if not vals:
        return None
    return sorted(vals)


def _role_map(set_payload, role):
    if not isinstance(set_payload, dict):
        return None
    roles = set_payload.get("roles")
    if not isinstance(roles, dict):
        return None
    mapping = roles.get(role)
    if not isinstance(mapping, dict):
        return None
    return mapping


def _role_ids(mapping, group):
    if not isinstance(mapping, dict):
        return []
    raw = mapping.get(group)
    if not isinstance(raw, list):
        return []
    ids = []
    for item in raw:
        if isinstance(item, str) and item and item not in ids:
            ids.append(item)
    ids.sort()
    return ids


def _group_label(set_payload, group):
    if isinstance(set_payload, dict):
        groups = set_payload.get("groups")
        if isinstance(groups, dict):
            item = groups.get(group)
            if isinstance(item, dict) and item.get("label"):
                return str(item.get("label"))
            if isinstance(item, str) and item:
                return item
    return group


def _parse_label_meta(experiment, role_group):
    label = experiment.get("label") if isinstance(experiment, dict) else None
    parsed_group = _parse_group(label)
    return {
        "label": label if isinstance(label, str) else None,
        "role_group": role_group,
        "parsed_group": parsed_group,
        "group": parsed_group or role_group,
        "rep": _parse_rep(label),
    }


def _load_member(store, data_dir, experiment_id, role_group):
    exp = store.get_experiment(data_dir, experiment_id)
    if not isinstance(exp, dict):
        return None, "experiment_not_found"
    doc = store.points(data_dir, experiment_id, 0)
    if not isinstance(doc, dict):
        return {"experiment": exp, "points": None, "experiment_id": experiment_id,
                "status": exp.get("status"), "raw_label": exp.get("label"),
                **_parse_label_meta(exp, role_group)}, "points_missing"
    return {
        "experiment": exp,
        "points": doc,
        "experiment_id": experiment_id,
        "status": exp.get("status"),
        "raw_label": exp.get("label"),
        **_parse_label_meta(exp, role_group),
    }, None


# ------------------------------------------------------------------ points 重建
def _points_to_t_e_i(doc, np):
    """points 文档 → (N,3) [t(s), E(mV), I(mA)]，物理过滤口径对齐 dh_cv._records。

    解码层会保留少量 E/I 为 denormal 的填充行（时间有效、E/I ≈ 0），按物理范围
    剔除（|E|<1e-9 V 且 |I|<1e-9 A），真实扫描点（E>10 mV）不受影响。
    """
    if not isinstance(doc, dict):
        return {"ok": False, "error": "missing_points"}
    columns = doc.get("columns")
    rows = doc.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list) or not rows:
        return {"ok": False, "error": "empty_points"}
    idx = {}
    for name in ("time_s", "e_v", "i_a"):
        pos = _col_index(columns, name)
        if pos is None:
            return {"ok": False, "error": "missing_column:" + name}
        idx[name] = pos
    need = max(idx.values())
    t_list = []
    e_list = []
    i_list = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= need:
            continue
        tv = _safe_float(row[idx["time_s"]])
        ev = _safe_float(row[idx["e_v"]])
        iv = _safe_float(row[idx["i_a"]])
        if tv is None or ev is None or iv is None:
            continue
        if not (0.0 <= tv < 1e6):
            continue
        e_mv = ev * 1000.0
        i_ma = iv * 1000.0
        if not (-100.0 < e_mv < 7000.0):
            continue
        if abs(i_ma) > 500.0:
            continue
        if abs(ev) < 1e-9 and abs(iv) < 1e-9:
            continue
        t_list.append(tv)
        e_list.append(e_mv)
        i_list.append(i_ma)
    if not t_list:
        return {"ok": False, "error": "no_valid_points"}
    pts = np.stack([
        np.asarray(t_list, dtype=float),
        np.asarray(e_list, dtype=float),
        np.asarray(i_list, dtype=float),
    ], axis=1)
    pts = pts[np.argsort(pts[:, 0], kind="stable")]
    keep = np.ones(len(pts), dtype=bool)
    if len(pts) > 1:
        keep[1:] = np.diff(pts[:, 0]) > 0
    return {"ok": True, "pts": pts[keep]}


# ------------------------------------------------------------------ CV 算法（对齐 dh_cv + analyze）
def _split_segments(pts, np, max_gap=300):
    t = pts[:, 0]
    dt = np.diff(t)
    cuts = np.where((dt < -100) | (dt > max_gap))[0] + 1
    bounds = [0] + list(cuts) + [len(pts)]
    return [pts[a:b] for a, b in zip(bounds[:-1], bounds[1:]) if b - a > 100]


def _split_branches(seg, np, find_peaks, prom_mv=40):
    E = seg[:, 1]
    k = 11
    Es = np.array([np.median(E[max(0, i - k):i + k + 1]) for i in range(len(E))])
    pk, _ = find_peaks(Es, prominence=prom_mv, distance=100)
    tr, _ = find_peaks(-Es, prominence=prom_mv, distance=100)
    turns = sorted([0] + list(pk) + list(tr) + [len(seg) - 1])
    out = []
    for a, b in zip(turns[:-1], turns[1:]):
        if b - a < 80:
            continue
        out.append(seg[a:b + 1])
    return out


def _cv_branches(pts, np, find_peaks):
    res = []
    for seg in _split_segments(pts, np):
        for br in _split_branches(seg, np, find_peaks):
            dt = np.diff(br[:, 0])
            g = dt > 0
            if g.sum() < 50:
                continue
            rate = np.median(np.abs(np.diff(br[:, 1])[g] / dt[g]))
            direction = 1 if br[-1, 1] > br[0, 1] else -1
            res.append((br, float(rate), direction))
    return res


def _cv_cycles(pts, np, find_peaks):
    brs = _cv_branches(pts, np, find_peaks)
    cycles = []
    for k in range(len(brs) - 1):
        b0, r0, d0 = brs[k]
        b1, r1, d1 = brs[k + 1]
        if d0 == -1 and d1 == 1 and abs(r0 - r1) < 0.08 * max(r0, r1):
            cycles.append({"rate": 0.5 * (r0 + r1), "down": b0, "up": b1})
    return cycles


def _group_cycles(cycles, rates):
    grouped = {rate: [] for rate in rates}
    for cycle in cycles:
        if not rates:
            break
        nearest = min(rates, key=lambda x: abs(x - cycle["rate"]))
        if abs(nearest - cycle["rate"]) < 0.1 * nearest:
            grouped[nearest].append(cycle)
    return {k: v for k, v in grouped.items() if v}


def _detect_cycle_rates(cycles):
    rates = sorted(float(c["rate"]) for c in cycles if c.get("rate", 0) > 0)
    clusters = []
    for rate in rates:
        if clusters and abs(rate - clusters[-1][-1]) < 0.1 * clusters[-1][-1]:
            clusters[-1].append(rate)
        else:
            clusters.append([rate])
    out = []
    for cluster in clusters:
        mean_rate = sum(cluster) / len(cluster)
        if mean_rate > 0:
            out.append(round(mean_rate, 6))
    return out


def _cv_peaks_from_cycles(grouped, np):
    rows = []
    for rate in sorted(grouped):
        cycle = grouped[rate][-1]
        up, down = cycle["up"], cycle["down"]
        up_mask = (up[:, 1] / 1000.0 > 0.05) & (up[:, 1] / 1000.0 < 0.6)
        down_mask = (down[:, 1] / 1000.0 > 0.005) & (down[:, 1] / 1000.0 < 0.6)
        if not up_mask.any():
            return {"ok": False, "error": "no_anodic_peak_points", "rate_mv_s": float(rate)}
        if not down_mask.any():
            return {"ok": False, "error": "no_cathodic_peak_points", "rate_mv_s": float(rate)}
        ia = up[up_mask, 2]
        ipa_ma = float(ia.max())
        epa_mv = float(up[up_mask, 1][int(np.argmax(ia))])
        ic = down[down_mask, 2]
        ipc_ma = float(ic.min())
        epc_mv = float(down[down_mask, 1][int(np.argmin(ic))])
        rows.append({
            "rate_mv_s": float(rate),
            "ipa": ipa_ma * 1e-3,
            "ipc": ipc_ma * 1e-3,
            "epa": epa_mv * 1e-3,
            "epc": epc_mv * 1e-3,
            "ipa_ma": ipa_ma,
            "ipc_ma": ipc_ma,
            "epa_mv": epa_mv,
            "epc_mv": epc_mv,
        })
    if not rows:
        return {"ok": False, "error": "no_peaks"}
    return {"ok": True, "rows": rows}


def _cv_member_metrics(doc, rates_target, np, find_peaks):
    built = _points_to_t_e_i(doc, np)
    if not built.get("ok"):
        return {"ok": False, "error": built.get("error")}
    pts = built["pts"]
    if len(pts) < 100:
        return {"ok": False, "error": "insufficient_points"}
    cycles = _cv_cycles(pts, np, find_peaks)
    if not cycles:
        return {"ok": False, "error": "no_cv_cycles_detected"}
    if rates_target:
        grouped = _group_cycles(cycles, rates_target)
        if not grouped:
            return {"ok": False, "error": "no_cycles_for_requested_rates"}
        rates_source = "params"
    else:
        grouped = _group_cycles(cycles, CV_RATES_DEFAULT)
        rates_source = "default"
        if not grouped:
            detected = _detect_cycle_rates(cycles)
            grouped = _group_cycles(cycles, detected)
            rates_source = "detected"
    if not grouped:
        return {"ok": False, "error": "no_cycles_grouped"}
    peaks = _cv_peaks_from_cycles(grouped, np)
    if not peaks.get("ok"):
        return peaks
    return {"ok": True, "rows": peaks["rows"], "rates_source": rates_source}


def _rs_fit_xy(xs, ys, np):
    if len(xs) < 2:
        return None
    x = np.asarray(xs, dtype=float)
    y = np.asarray(ys, dtype=float)
    if not (np.all(np.isfinite(x)) and np.all(np.isfinite(y))):
        return None
    try:
        A = np.vstack([x, np.ones_like(x)]).T
        k, b = np.linalg.lstsq(A, y, rcond=None)[0]
        yh = A @ np.array([k, b])
        ss_res = float(np.sum((y - yh) ** 2))
        ss_tot = float(np.sum((y - y.mean()) ** 2))
        r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else None
        denom = float(np.sum(x * x))
        k0 = float(np.sum(x * y) / denom) if denom > 0 else None
        if k0 is not None:
            ss_res0 = float(np.sum((y - k0 * x) ** 2))
            r2_0 = 1.0 - ss_res0 / ss_tot if ss_tot > 0 else None
        else:
            r2_0 = None
    except Exception:
        return None
    return {
        "K": _safe_float(k),
        "b": _safe_float(b),
        "R2": _safe_float(r2),
        "K0": _safe_float(k0),
        "R2_0": _safe_float(r2_0),
    }


def _d_app(K_si, area_cm2):
    if K_si is None or area_cm2 is None or area_cm2 <= 0:
        return None
    try:
        denom = FARADAY_RS_COEF * (N_ELECTRONS ** 1.5) * area_cm2 * CONCENTRATION_MOL_CM3
        value = (abs(K_si) / denom) ** 2
    except Exception:
        return None
    return _safe_float(value)


def _cv_fit_rows(rows, area_cm2, np):
    if len(rows) < 2:
        return {"ok": False, "error": "insufficient_rates"}
    rates = [r["rate_mv_s"] for r in rows]
    v = [rate * 1e-3 for rate in rates]
    x = [math.sqrt(val) for val in v]
    anodic = _rs_fit_xy(x, [r["ipa"] for r in rows], np)
    cathodic = _rs_fit_xy(x, [r["ipc"] for r in rows], np)
    if anodic is None or cathodic is None:
        return {"ok": False, "error": "rs_fit_failed"}
    for fit in (anodic, cathodic):
        fit["K_ma"] = _safe_float(fit["K"] * 1000.0) if fit.get("K") is not None else None
        fit["b_ma"] = _safe_float(fit["b"] * 1000.0) if fit.get("b") is not None else None
        fit["K0_ma"] = _safe_float(fit["K0"] * 1000.0) if fit.get("K0") is not None else None
        fit["Dapp"] = _d_app(fit.get("K"), area_cm2)
    return {
        "ok": True,
        "anodic": anodic,
        "cathodic": cathodic,
        "K": {"anodic": anodic.get("K"), "cathodic": cathodic.get("K")},
        "R2": {"anodic": anodic.get("R2"), "cathodic": cathodic.get("R2")},
        "Dapp_a": anodic.get("Dapp"),
        "Dapp_c": cathodic.get("Dapp"),
    }


def _empty_cv_block(error=None):
    return {
        "ok": False,
        "error": error,
        "units": dict(CV_UNITS),
        "meta": {},
        "rates_mv_s": [],
        "groups": {},
        "comparison": None,
    }


def _cv_block(data_dir, set_payload, cfg, errors):
    try:
        import numpy as np
    except ImportError:
        msg = "numpy_missing"
        errors.append("cv: " + msg)
        return _empty_cv_block(msg)
    try:
        from scipy.signal import find_peaks
    except ImportError:
        msg = "scipy_missing"
        errors.append("cv: " + msg)
        return _empty_cv_block(msg)

    block = {
        "ok": True,
        "error": None,
        "units": dict(CV_UNITS),
        "meta": {
            "n_expected": {"experimental": cfg["n_cv"], "control": cfg["n_cv"]},
            "area_cm2": cfg["area_cm2"],
            "cv_window_v": cfg["params"].get("cv_window_v"),
            "peak_window_v": {k: list(v) for k, v in CV_PEAK_WINDOWS_V.items()},
            "rs_model": RS_MODEL,
            "n_electrons": N_ELECTRONS,
            "concentration_mol_cm3": CONCENTRATION_MOL_CM3,
            "rates_source": None,
        },
        "rates_mv_s": [],
        "groups": {},
        "comparison": None,
    }
    role = _role_map(set_payload, "cv")
    if role is None:
        block["ok"] = False
        block["error"] = "missing_roles_cv"
        errors.append("cv: missing_roles_cv")
        return _clean_json(block)

    store = _store_module()
    members = {"experimental": [], "control": []}
    for role_group in ("experimental", "control"):
        for experiment_id in _role_ids(role, role_group):
            member, problem = _load_member(store, data_dir, experiment_id, role_group)
            if problem == "experiment_not_found":
                block["ok"] = False
                errors.append("cv: experiment not found: %s" % experiment_id)
                continue
            if problem:
                block["ok"] = False
                errors.append("cv: points missing: %s (%s)" % (experiment_id, member.get("label")))
                continue
            target_group = member["group"]
            if target_group not in members:
                block["ok"] = False
                errors.append("cv: unknown group for %s" % experiment_id)
                continue
            members[target_group].append(member)

    rates_source = None
    for group in ("experimental", "control"):
        group_out = {
            "label": cfg["groups"].get(group),
            "n": 0,
            "experiments": [],
            "rows": [],
            "fit": None,
        }
        items = sorted(
            members.get(group, []),
            key=lambda m: (str(m.get("label") or ""), str(m.get("experiment_id") or "")),
        )
        valid_items = []
        for item in items:
            result = _cv_member_metrics(item["points"], cfg["cv_rates"], np, find_peaks)
            if not result.get("ok"):
                block["ok"] = False
                errors.append(
                    "cv: %s %s: %s" % (group, item["experiment_id"], result.get("error"))
                )
                continue
            rates_source = result.get("rates_source")
            item_rows = result.get("rows") or []
            valid_items.append((item, {r["rate_mv_s"]: r for r in item_rows}))
            group_out["experiments"].append({
                "experiment_id": item["experiment_id"],
                "label": item.get("label"),
                "status": item.get("status"),
                "role_group": item.get("role_group"),
                "parsed_group": item.get("parsed_group"),
                "points": _doc_points(item["points"], item["points"].get("rows")),
                "rates_mv_s": [r["rate_mv_s"] for r in item_rows],
            })
        if len(valid_items) < cfg["n_cv"] or not valid_items:
            block["ok"] = False
            errors.append(
                "cv: missing %s member (expected %d, got %d)"
                % (group, cfg["n_cv"], len(valid_items))
            )
        elif len(valid_items) > cfg["n_cv"]:
            # 允许额外成员，按重复样本均值聚合；不视为缺失
            pass

        if valid_items:
            rate_sets = [set(table.keys()) for _, table in valid_items]
            common_rates = sorted(set.intersection(*rate_sets)) if rate_sets else []
            if len(common_rates) < len(rate_sets[0]):
                block["ok"] = False
                errors.append("cv: %s rate mismatch across members" % group)
            rows = []
            for rate in common_rates:
                values = [table[rate] for _, table in valid_items]
                ipa = _mean([v["ipa"] for v in values])
                ipc = _mean([v["ipc"] for v in values])
                epa = _mean([v["epa"] for v in values])
                epc = _mean([v["epc"] for v in values])
                rows.append({
                    "rate_mv_s": rate,
                    "ipa": ipa,
                    "ipc": ipc,
                    "epa": epa,
                    "epc": epc,
                    "ipa_ma": ipa * 1000.0 if ipa is not None else None,
                    "ipc_ma": ipc * 1000.0 if ipc is not None else None,
                    "epa_mv": epa * 1000.0 if epa is not None else None,
                    "epc_mv": epc * 1000.0 if epc is not None else None,
                })
            group_out["n"] = len(valid_items)
            group_out["rows"] = rows
            fit = _cv_fit_rows(rows, cfg["area_cm2"], np)
            if fit.get("ok"):
                group_out["fit"] = {
                    "anodic": fit["anodic"],
                    "cathodic": fit["cathodic"],
                    "K": fit["K"],
                    "R2": fit["R2"],
                    "Dapp_a": fit["Dapp_a"],
                    "Dapp_c": fit["Dapp_c"],
                }
            else:
                block["ok"] = False
                errors.append("cv: %s fit failed: %s" % (group, fit.get("error")))
        block["groups"][group] = group_out

    block["meta"]["rates_source"] = rates_source
    exp_rows = (block["groups"].get("experimental") or {}).get("rows") or []
    ctl_rows = (block["groups"].get("control") or {}).get("rows") or []
    all_rates = sorted({r["rate_mv_s"] for r in exp_rows} | {r["rate_mv_s"] for r in ctl_rows})
    block["rates_mv_s"] = all_rates
    block["comparison"] = _cv_comparison(block["groups"], all_rates, errors, block)
    return _clean_json(block)


def _cv_rows_by_rate(rows):
    return {r["rate_mv_s"]: r for r in (rows or [])}


def _cv_comparison(groups, all_rates, errors, block):
    exp_rows = _cv_rows_by_rate((groups.get("experimental") or {}).get("rows"))
    ctl_rows = _cv_rows_by_rate((groups.get("control") or {}).get("rows"))
    comparison = {
        "rates_mv_s": list(all_rates),
        "dipa_pct": [],
        "dipc_pct": [],
        "depa_mv": [],
        "depc_mv": [],
        "gap_control_mv": [],
        "gap_experimental_mv": [],
        "fit": None,
        "K": None,
        "R2": None,
        "Dapp_a": None,
        "Dapp_c": None,
    }
    def _gap_mv(row):
        if not row:
            return None
        if row.get("epa") is None or row.get("epc") is None:
            return None
        return (row["epa"] - row["epc"]) * 1000.0

    for rate in all_rates:
        exp = exp_rows.get(rate)
        ctl = ctl_rows.get(rate)
        if not exp or not ctl:
            comparison["dipa_pct"].append(None)
            comparison["dipc_pct"].append(None)
            comparison["depa_mv"].append(None)
            comparison["depc_mv"].append(None)
            comparison["gap_control_mv"].append(_gap_mv(ctl))
            comparison["gap_experimental_mv"].append(_gap_mv(exp))
            continue
        comparison["dipa_pct"].append(_ratio_pct(exp["ipa"], ctl["ipa"], use_abs=False))
        comparison["dipc_pct"].append(_ratio_pct(exp["ipc"], ctl["ipc"], use_abs=False))
        comparison["depa_mv"].append((exp["epa"] - ctl["epa"]) * 1000.0
                                     if exp["epa"] is not None and ctl["epa"] is not None else None)
        comparison["depc_mv"].append((exp["epc"] - ctl["epc"]) * 1000.0
                                     if exp["epc"] is not None and ctl["epc"] is not None else None)
        comparison["gap_control_mv"].append((ctl["epa"] - ctl["epc"]) * 1000.0
                                            if ctl["epa"] is not None and ctl["epc"] is not None else None)
        comparison["gap_experimental_mv"].append((exp["epa"] - exp["epc"]) * 1000.0
                                                 if exp["epa"] is not None and exp["epc"] is not None else None)

    exp_fit = (groups.get("experimental") or {}).get("fit")
    ctl_fit = (groups.get("control") or {}).get("fit")
    if exp_fit and ctl_fit:
        fit_cmp = {}
        for key in ("anodic", "cathodic"):
            a = exp_fit.get(key) or {}
            b = ctl_fit.get(key) or {}
            fit_cmp[key] = {
                "K": {
                    "experimental": a.get("K"),
                    "control": b.get("K"),
                    "diff_pct": _ratio_pct(a.get("K"), b.get("K"), use_abs=True),
                },
                "R2": {"experimental": a.get("R2"), "control": b.get("R2")},
                "Dapp": {
                    "experimental": a.get("Dapp"),
                    "control": b.get("Dapp"),
                    "ratio": _ratio(a.get("Dapp"), b.get("Dapp")),
                    "diff_pct": _ratio_pct(a.get("Dapp"), b.get("Dapp"), use_abs=True),
                },
            }
        comparison["fit"] = fit_cmp
        comparison["K"] = {
            "anodic": fit_cmp["anodic"]["K"],
            "cathodic": fit_cmp["cathodic"]["K"],
        }
        comparison["R2"] = {
            "anodic": fit_cmp["anodic"]["R2"],
            "cathodic": fit_cmp["cathodic"]["R2"],
        }
        comparison["Dapp_a"] = {
            "experimental": exp_fit.get("Dapp_a"),
            "control": ctl_fit.get("Dapp_a"),
            "ratio": _ratio(exp_fit.get("Dapp_a"), ctl_fit.get("Dapp_a")),
            "diff_pct": _ratio_pct(exp_fit.get("Dapp_a"), ctl_fit.get("Dapp_a"), use_abs=True),
        }
        comparison["Dapp_c"] = {
            "experimental": exp_fit.get("Dapp_c"),
            "control": ctl_fit.get("Dapp_c"),
            "ratio": _ratio(exp_fit.get("Dapp_c"), ctl_fit.get("Dapp_c")),
            "diff_pct": _ratio_pct(exp_fit.get("Dapp_c"), ctl_fit.get("Dapp_c"), use_abs=True),
        }
    return comparison


# ------------------------------------------------------------------ EIS 算法（对齐 analyze）
def _points_to_eis(doc, np):
    if not isinstance(doc, dict):
        return {"ok": False, "error": "missing_points"}
    columns = doc.get("columns")
    rows = doc.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list) or not rows:
        return {"ok": False, "error": "empty_points"}
    idx = {}
    for name in ("freq_hz", "z_re_ohm", "z_im_ohm"):
        pos = _col_index(columns, name)
        if pos is None:
            return {"ok": False, "error": "missing_column:" + name}
        idx[name] = pos
    need = max(idx.values())
    f_list = []
    zr_list = []
    zi_list = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= need:
            continue
        fv = _safe_float(row[idx["freq_hz"]])
        zrv = _safe_float(row[idx["z_re_ohm"]])
        ziv = _safe_float(row[idx["z_im_ohm"]])
        if fv is None or zrv is None or ziv is None:
            continue
        if fv <= 0:
            continue
        f_list.append(fv)
        zr_list.append(zrv)
        zi_list.append(ziv)
    if len(f_list) < 4:
        return {"ok": False, "error": "insufficient_points"}
    f = np.asarray(f_list, dtype=float)
    zr = np.asarray(zr_list, dtype=float)
    zi = np.asarray(zi_list, dtype=float)
    order = np.argsort(-f)
    return {"ok": True, "freq": f[order], "zre": zr[order], "zim": zi[order]}


def _fit_eis_2rq(f, zre, zim):
    """对齐 analyze.fit_eis：2RQ 差分进化全局搜索（seed=7）+ polish。"""
    import numpy as np
    from scipy.optimize import differential_evolution

    w = 2 * np.pi * f
    z = zre + 1j * zim

    def model(q):
        Rs, R1, t1, a1, R2, t2, a2 = q
        return Rs + R1 / (1 + (1j * w * t1) ** a1) + R2 / (1 + (1j * w * t2) ** a2)

    def cost(q):
        zz = model(q)
        return float(np.sqrt(np.mean(np.abs((zz - z) / np.abs(z)) ** 2)))

    bounds = [
        (0.1, 8), (0.1, 50), (1e-9, 1e-2), (0.3, 1.0),
        (10, 2e5), (1e-6, 100), (0.3, 1.0),
    ]
    try:
        de = differential_evolution(
            cost, bounds, tol=1e-10, popsize=20, maxiter=1500, polish=True, seed=7
        )
    except Exception:
        return None
    q = de.x
    result = {
        "Rs": float(q[0]),
        "Rf": float(q[1]),
        "Rct": float(q[4]),
        "tau_f": float(q[2]),
        "alpha_f": float(q[3]),
        "tau_ct": float(q[5]),
        "alpha_ct": float(q[6]),
        "rmse_rel": float(cost(q)),
    }
    if not all(math.isfinite(v) for v in result.values()):
        return None
    return result


def _fit_3rq(f, zr, zi, fit2):
    """对齐 analyze.fit_3rq：在 2RQ 结果上增加第三个 RQ 的正式模型。"""
    import numpy as np
    from scipy.optimize import least_squares

    w = 2 * np.pi * np.asarray(f, dtype=float)
    z = np.asarray(zr) + 1j * np.asarray(zi)

    def model(p):
        Rs, Rf, tf, af, Rct, tct, act, R3, t3, a3 = p
        return (
            Rs
            + Rf / (1 + (1j * w * tf) ** af)
            + Rct / (1 + (1j * w * tct) ** act)
            + R3 / (1 + (1j * w * t3) ** a3)
        )

    def res(p):
        d = (model(p) - z) / np.abs(z)
        return np.concatenate([d.real, d.imag])

    base = [
        fit2["Rs"], fit2["Rf"], fit2["tau_f"], fit2["alpha_f"],
        fit2["Rct"], fit2["tau_ct"], fit2["alpha_ct"], 10.0, 1.0, 0.8,
    ]
    lb = [0.1, 0.1, 1e-9, 0.3, 10, 1e-6, 0.3, 0.1, 1e-6, 0.3]
    ub = [8, 50, 1e-2, 1.0, 2e5, 100, 1.0, 2e5, 100, 1.0]
    try:
        r = least_squares(res, base, bounds=(lb, ub), max_nfev=20000)
        q = r.x
        zz = model(q)
        rel = float(np.sqrt(np.mean(np.abs((zz - z) / np.abs(z)) ** 2)))
        params = {
            "Rs": float(q[0]), "Rf": float(q[1]),
            "tau_f": float(q[2]), "alpha_f": float(q[3]),
            "Rct": float(q[4]), "tau_ct": float(q[5]),
            "alpha_ct": float(q[6]), "R3": float(q[7]),
            "tau3": float(q[8]), "alpha3": float(q[9]),
        }
        if not (all(math.isfinite(v) for v in params.values()) and math.isfinite(rel)):
            return None
        return {"params": params, "rmse_rel": rel}
    except Exception:
        return None


def _eis_member_fit(doc, np):
    built = _points_to_eis(doc, np)
    if not built.get("ok"):
        return {"ok": False, "error": built.get("error")}
    f, zr, zi = built["freq"], built["zre"], built["zim"]
    fit2 = _fit_eis_2rq(f, zr, zi)
    if fit2 is None:
        return {"ok": False, "error": "fit_2rq_failed", "freq": f}
    diag = _fit_3rq(f, zr, zi, fit2)
    if diag is not None:
        params = dict(diag["params"])
        params["rmse_rel"] = float(diag["rmse_rel"])
        return {
            "ok": True,
            "params": params,
            "rmse_2rq": _safe_float(fit2["rmse_rel"]),
            "freq": f,
            "fit_mode": "3rq",
        }
    params = {
        "Rs": fit2["Rs"], "Rf": fit2["Rf"],
        "tau_f": fit2["tau_f"], "alpha_f": fit2["alpha_f"],
        "Rct": fit2["Rct"], "tau_ct": fit2["tau_ct"],
        "alpha_ct": fit2["alpha_ct"],
        "R3": None, "tau3": None, "alpha3": None,
        "rmse_rel": _safe_float(fit2["rmse_rel"]),
    }
    return {
        "ok": False,
        "error": "fit_3rq_failed",
        "params": params,
        "rmse_2rq": _safe_float(fit2["rmse_rel"]),
        "freq": f,
        "fit_mode": "2rq_fallback",
    }


def _empty_eis_block(error=None):
    return {
        "ok": False,
        "error": error,
        "units": dict(EIS_UNITS),
        "model": EIS_MODEL,
        "states": list(EIS_STATES),
        "state_labels": dict(EIS_STATE_LABELS),
        "groups": {},
        "comparison": None,
        "max_rmse_rel": None,
        "fit_ok": False,
        "meta": {},
    }


def _eis_block(data_dir, set_payload, cfg, errors):
    try:
        import numpy as np
    except ImportError:
        msg = "numpy_missing"
        errors.append("eis: " + msg)
        return _empty_eis_block(msg)
    try:
        import scipy.optimize  # noqa: F401
    except ImportError:
        msg = "scipy_missing"
        errors.append("eis: " + msg)
        return _empty_eis_block(msg)

    block = {
        "ok": True,
        "error": None,
        "units": dict(EIS_UNITS),
        "model": EIS_MODEL,
        "states": list(EIS_STATES),
        "state_labels": dict(EIS_STATE_LABELS),
        "groups": {},
        "comparison": None,
        "max_rmse_rel": None,
        "fit_ok": False,
        "meta": {
            "n_expected": {"experimental": cfg["n_eis"], "control": cfg["n_eis"]},
            "fit_primary": "3rq (analyze.fit_3rq on 2rq differential_evolution seed=7)",
            "fit_ok_rmse_threshold": 0.10,
            "state_definition": "0.1C-1=0.1C 第1圈; 0.1C-3=0.1C 第3圈; 1C-1=1C 第1圈; 1C-50=1C 第50圈",
        },
    }
    role = _role_map(set_payload, "eis")
    if role is None:
        block["ok"] = False
        block["error"] = "missing_roles_eis"
        errors.append("eis: missing_roles_eis")
        return _clean_json(block)

    store = _store_module()
    members = {"experimental": [], "control": []}
    for role_group in ("experimental", "control"):
        for experiment_id in _role_ids(role, role_group):
            member, problem = _load_member(store, data_dir, experiment_id, role_group)
            if problem == "experiment_not_found":
                block["ok"] = False
                errors.append("eis: experiment not found: %s" % experiment_id)
                continue
            if problem:
                block["ok"] = False
                errors.append(
                    "eis: points missing: %s (%s)" % (experiment_id, member.get("label"))
                )
                continue
            state = _parse_eis_state(member.get("label"))
            if state is None:
                block["ok"] = False
                errors.append(
                    "eis: unrecognized state in label %s (%s)"
                    % (experiment_id, member.get("label"))
                )
                continue
            member["state"] = state
            target_group = member["group"]
            if target_group not in members:
                block["ok"] = False
                errors.append("eis: unknown group for %s" % experiment_id)
                continue
            members[target_group].append(member)

    for group in ("experimental", "control"):
        states_out = {}
        for state in EIS_STATES:
            states_out[state] = {
                "n": 0,
                "reps": [],
                "mean": None,
                "ranges": None,
            }
        items = sorted(
            members.get(group, []),
            key=lambda m: (m["state"], m["rep"], str(m.get("label") or ""),
                           str(m.get("experiment_id") or "")),
        )
        for item in items:
            state = item["state"]
            result = _eis_member_fit(item["points"], np)
            params = result.get("params")
            if not result.get("ok"):
                block["ok"] = False
                errors.append(
                    "eis: %s %s rep %s %s: %s"
                    % (group, state, item["rep"], item["experiment_id"], result.get("error"))
                )
            if not params:
                continue
            freq = result.get("freq")
            rep_entry = {
                "rep": item["rep"],
                "experiment_id": item["experiment_id"],
                "label": item.get("label"),
                "status": item.get("status"),
                "role_group": item.get("role_group"),
                "parsed_group": item.get("parsed_group"),
                "points": _doc_points(item["points"], item["points"].get("rows")),
                "freq_range_hz": [
                    _safe_float(float(freq.min())) if freq is not None and len(freq) else None,
                    _safe_float(float(freq.max())) if freq is not None and len(freq) else None,
                ],
                "rmse_2rq": result.get("rmse_2rq"),
                "fit_mode": result.get("fit_mode"),
            }
            for key in EIS_PARAM_KEYS:
                rep_entry[key] = _safe_float(params.get(key))
            states_out[state]["reps"].append(rep_entry)

        for state in EIS_STATES:
            entry = states_out[state]
            reps = sorted(
                entry["reps"],
                key=lambda r: (r.get("rep", 0), str(r.get("label") or ""),
                               str(r.get("experiment_id") or "")),
            )
            entry["reps"] = reps
            entry["n"] = len(reps)
            if len(reps) < cfg["n_eis"] or not reps:
                block["ok"] = False
                errors.append(
                    "eis: missing %s %s reps (expected %d, got %d)"
                    % (group, state, cfg["n_eis"], len(reps))
                )
            if reps:
                mean = {}
                ranges = {}
                for key in EIS_PARAM_KEYS:
                    values = [_safe_float(r.get(key)) for r in reps]
                    values = [v for v in values if v is not None]
                    if len(values) == len(reps) and values:
                        mean[key] = _mean(values)
                        ranges[key] = _range(values)
                    else:
                        mean[key] = None
                        ranges[key] = [None, None]
                if "rmse_2rq" not in mean:
                    rmse2 = [_safe_float(r.get("rmse_2rq")) for r in reps]
                    rmse2 = [v for v in rmse2 if v is not None]
                    mean["rmse_2rq"] = _mean(rmse2) if len(rmse2) == len(reps) else None
                entry["mean"] = mean
                entry["ranges"] = ranges
        block["groups"][group] = {
            "label": cfg["groups"].get(group),
            "states": states_out,
        }

    # 拟合质量（均值 rmse_rel 最大值）
    rmse_vals = []
    for group in ("experimental", "control"):
        for state in EIS_STATES:
            mean = ((block["groups"].get(group) or {}).get("states") or {}).get(state, {}).get("mean")
            if mean and mean.get("rmse_rel") is not None:
                rmse_vals.append(mean["rmse_rel"])
    block["max_rmse_rel"] = max(rmse_vals) if rmse_vals else None
    block["fit_ok"] = bool(
        block["ok"] and block["max_rmse_rel"] is not None
        and block["max_rmse_rel"] < 0.10
    )
    block["comparison"] = _eis_comparison(block["groups"], errors, block)
    return _clean_json(block)


def _param_cmp(exp_value, ctrl_value):
    ratio = _ratio(exp_value, ctrl_value)
    return {
        "experimental": exp_value,
        "control": ctrl_value,
        "ratio": ratio,
        "diff_pct": _ratio_pct(exp_value, ctrl_value, use_abs=False),
    }


def _eis_comparison(groups, errors, block):
    by_state = {}
    for state in EIS_STATES:
        exp_mean = (
            ((groups.get("experimental") or {}).get("states") or {}).get(state) or {}
        ).get("mean") or {}
        ctl_mean = (
            ((groups.get("control") or {}).get("states") or {}).get(state) or {}
        ).get("mean") or {}
        by_state[state] = {
            "Rf": _param_cmp(exp_mean.get("Rf"), ctl_mean.get("Rf")),
            "Rct": _param_cmp(exp_mean.get("Rct"), ctl_mean.get("Rct")),
            "Rs": _param_cmp(exp_mean.get("Rs"), ctl_mean.get("Rs")),
            "R3": _param_cmp(exp_mean.get("R3"), ctl_mean.get("R3")),
            "rmse_rel": {
                "experimental": exp_mean.get("rmse_rel"),
                "control": ctl_mean.get("rmse_rel"),
            },
        }
    pairs = (
        ("0.1C-1", "0.1C-3"),
        ("0.1C-1", "1C-1"),
        ("0.1C-1", "1C-50"),
        ("1C-1", "1C-50"),
    )
    evolution = {}
    for group in ("experimental", "control"):
        states_map = (groups.get(group) or {}).get("states") or {}
        evo = {}
        for param in ("Rf", "Rct"):
            values = {}
            for a_state, b_state in pairs:
                a_mean = (states_map.get(a_state) or {}).get("mean") or {}
                b_mean = (states_map.get(b_state) or {}).get("mean") or {}
                key = "%s_to_%s_pct" % (a_state, b_state)
                values[key] = _ratio_pct(
                    b_mean.get(param), a_mean.get(param), use_abs=False
                )
            evo[param] = values
        evolution[group] = evo
    return {"by_state": by_state, "evolution": evolution}


# ------------------------------------------------------------------ LSV 算法（对齐 analyze + make_figures）
def _lsv_curve_from_doc(doc, area_cm2, np):
    built = _points_to_t_e_i(doc, np)
    if not built.get("ok"):
        return {"ok": False, "error": built.get("error")}
    pts = built["pts"]
    if len(pts) < 10:
        return {"ok": False, "error": "insufficient_points"}
    E = pts[:, 1] / 1000.0
    I_ma_cm2 = pts[:, 2] / area_cm2
    order = np.argsort(E)
    E = E[order]
    I_ma_cm2 = I_ma_cm2[order]
    unique_e, inv = np.unique(np.round(E, 3), return_inverse=True)
    unique_i = np.array([
        np.median(I_ma_cm2[inv == k]) for k in range(len(unique_e))
    ])
    if not len(unique_e):
        return {"ok": False, "error": "empty_curve"}
    return {"ok": True, "E": unique_e, "I_ma_cm2": unique_i}


def _lsv_features(E, I_ma_cm2, direction, np):
    """单条 LSV 曲线特征（I 以 mA/cm² 计算，输出同时给 A/cm²）。"""
    features = {
        "E_min": _safe_float(float(E.min())) if len(E) else None,
        "E_max": _safe_float(float(E.max())) if len(E) else None,
    }
    if direction == "reduction":
        for v in (0.02, 0.1, 0.4, 0.6, 0.8, 0.85, 0.9):
            mask = np.abs(E - v) < 0.03
            features["I@%.2f" % v] = (
                _safe_float(float(np.median(I_ma_cm2[mask]))) if mask.any() else None
            )
        base_mask = (E > 0.1) & (E < 0.3)
        base = float(np.median(I_ma_cm2[base_mask])) if base_mask.any() else None
        features["I_plateau"] = _safe_float(base)
        features["E_plateau"] = 0.2
        if base is not None:
            thr = 0.1 * base
            idx = np.where(I_ma_cm2 < thr)[0]
            features["E_onset"] = _safe_float(float(E[idx].max())) if len(idx) else None
            half = 0.5 * base
            idxh = np.where(I_ma_cm2 <= half)[0]
            features["E_half"] = _safe_float(float(E[idxh].max())) if len(idxh) else None
        else:
            features["E_onset"] = None
            features["E_half"] = None
    else:
        for v in (4.0, 4.2, 4.5, 5.0, 5.4):
            mask = np.abs(E - v) < 0.03
            features["I@%.2f" % v] = (
                _safe_float(float(np.median(I_ma_cm2[mask]))) if mask.any() else None
            )
        mask_end = np.abs(E - 5.4) < 0.08
        features["I_end"] = (
            _safe_float(float(np.median(I_ma_cm2[mask_end]))) if mask_end.any() else None
        )
        idx = np.where(I_ma_cm2 > 0.5)[0]
        features["E_onset"] = _safe_float(float(E[idx].min())) if len(idx) else None
        features["spike_max"] = _safe_float(float(I_ma_cm2.max())) if len(I_ma_cm2) else None
    return features


def _lsv_median_curve(curves_ma, apply_medfilt, np):
    """对齐 make_figures._median_curve：同网格逐条插值后取中位曲线。"""
    if not curves_ma:
        return None
    prepared = []
    medfilt_used = 0
    for E, I_ma in curves_ma:
        if len(E) < 2:
            continue
        values = I_ma
        if apply_medfilt:
            try:
                from scipy.signal import medfilt
                if len(values) >= LSV_OXIDATION_MEDFILT:
                    values = medfilt(values, LSV_OXIDATION_MEDFILT)
                    medfilt_used = LSV_OXIDATION_MEDFILT
            except ImportError:
                medfilt_used = 0
        prepared.append((E, values))
    if not prepared:
        return None
    min_e = max(float(c[0].min()) for c in prepared)
    max_e = min(float(c[0].max()) for c in prepared)
    if not (max_e > min_e):
        return None
    grid = np.linspace(min_e, max_e, LSV_MEDIAN_CURVE_GRID)
    values = []
    for E, I_ma in prepared:
        values.append(np.interp(grid, E, I_ma))
    med = np.median(np.array(values), axis=0)
    idx = np.linspace(0, len(grid) - 1, min(LSV_MAX_POINTS_CURVE, len(grid))).astype(int)
    return {
        "E_v": [_safe_float(float(grid[i])) for i in idx],
        "I_a_cm2": [_safe_float(float(med[i]) * 1e-3) for i in idx],
        "I_ma_cm2": [_safe_float(float(med[i])) for i in idx],
        "grid_points": LSV_MEDIAN_CURVE_GRID,
        "points": int(len(idx)),
        "medfilt": medfilt_used,
        "n_curves": len(prepared),
    }


def _empty_lsv_block(error=None, area_cm2=None):
    def empty_dir():
        return {
            "label": None,
            "groups": {"experimental": None, "control": None},
            "comparison": None,
            "median_curve": {"experimental": None, "control": None},
        }
    return {
        "ok": False,
        "error": error,
        "units": dict(LSV_UNITS),
        "area_cm2": area_cm2,
        "meta": {},
        "reduction": empty_dir(),
        "oxidation": empty_dir(),
    }


def _lsv_block(data_dir, set_payload, cfg, errors):
    try:
        import numpy as np
    except ImportError:
        msg = "numpy_missing"
        errors.append("lsv: " + msg)
        return _empty_lsv_block(msg, cfg["area_cm2"])

    area = cfg["area_cm2"]
    block = {
        "ok": True,
        "error": None,
        "units": dict(LSV_UNITS),
        "area_cm2": area,
        "meta": {
            "n_expected": {"experimental": cfg["n_lsv"], "control": cfg["n_lsv"]},
            "direction_keys": {"还原": "reduction", "氧化": "oxidation"},
            "median_curve_grid": LSV_MEDIAN_CURVE_GRID,
            "median_curve_points": LSV_MAX_POINTS_CURVE,
            "oxidation_medfilt": LSV_OXIDATION_MEDFILT,
            "spike_detect_threshold_ma_cm2": LSV_SPIKE_DETECT_MA_CM2,
            "aggregation": {
                "reduction": "mean of per-rep features (Eh/Ipl/I85/onset) + range",
                "oxidation": "mean onset; median (upper-middle) of I@4.5/5.0/5.4 + range",
                "median_curve": "per-rep curve interpolated on common grid, pointwise median; oxidation medfilt(9) before median",
            },
        },
        "reduction": {
            "label": "还原 LSV",
            "groups": {},
            "comparison": None,
            "median_curve": {"experimental": None, "control": None},
        },
        "oxidation": {
            "label": "氧化 LSV",
            "groups": {},
            "comparison": None,
            "median_curve": {"experimental": None, "control": None},
        },
    }
    role = _role_map(set_payload, "lsv")
    if role is None:
        block["ok"] = False
        block["error"] = "missing_roles_lsv"
        errors.append("lsv: missing_roles_lsv")
        return _clean_json(block)

    store = _store_module()
    members = {
        "reduction": {"experimental": [], "control": []},
        "oxidation": {"experimental": [], "control": []},
    }
    for role_group in ("experimental", "control"):
        for experiment_id in _role_ids(role, role_group):
            member, problem = _load_member(store, data_dir, experiment_id, role_group)
            if problem == "experiment_not_found":
                block["ok"] = False
                errors.append("lsv: experiment not found: %s" % experiment_id)
                continue
            if problem:
                block["ok"] = False
                errors.append(
                    "lsv: points missing: %s (%s)" % (experiment_id, member.get("label"))
                )
                continue
            direction = _parse_lsv_direction(member.get("label"))
            if direction is None:
                block["ok"] = False
                errors.append(
                    "lsv: unrecognized direction in label %s (%s)"
                    % (experiment_id, member.get("label"))
                )
                continue
            target_group = member["group"]
            if target_group not in ("experimental", "control"):
                block["ok"] = False
                errors.append("lsv: unknown group for %s" % experiment_id)
                continue
            member["direction"] = direction
            members[direction][target_group].append(member)

    for direction in ("reduction", "oxidation"):
        direction_out = block[direction]
        for group in ("experimental", "control"):
            group_out = {
                "label": cfg["groups"].get(group),
                "n": 0,
                "experiments": [],
                "reps": [],
                "features": None,
                "display": None,
            }
            items = sorted(
                members[direction].get(group, []),
                key=lambda m: (m.get("rep", 0), str(m.get("label") or ""),
                               str(m.get("experiment_id") or "")),
            )
            curves_ma = []
            valid_items = []
            for item in items:
                curve = _lsv_curve_from_doc(item["points"], area, np)
                if not curve.get("ok"):
                    block["ok"] = False
                    errors.append(
                        "lsv: %s %s %s: %s"
                        % (group, direction, item["experiment_id"], curve.get("error"))
                    )
                    continue
                E = curve["E"]
                if direction == "reduction":
                    keep = E > 0.005
                    E_feat = E[keep]
                    I_feat = curve["I_ma_cm2"][keep]
                    if len(E_feat) == 0:
                        E_feat, I_feat = E, curve["I_ma_cm2"]
                    curve_for_median = (
                        E[keep] if keep.any() else E,
                        curve["I_ma_cm2"][keep] if keep.any() else curve["I_ma_cm2"],
                    )
                else:
                    E_feat = E
                    I_feat = curve["I_ma_cm2"]
                    curve_for_median = (E, I_feat)
                features = _lsv_features(E_feat, I_feat, direction, np)
                rep_entry = {
                    "rep": item["rep"],
                    "experiment_id": item["experiment_id"],
                    "label": item.get("label"),
                    "status": item.get("status"),
                    "role_group": item.get("role_group"),
                    "parsed_group": item.get("parsed_group"),
                    "points": _doc_points(item["points"], item["points"].get("rows")),
                }
                rep_entry.update(_lsv_rep_output(features, direction))
                group_out["reps"].append(rep_entry)
                group_out["experiments"].append({
                    "experiment_id": item["experiment_id"],
                    "label": item.get("label"),
                    "status": item.get("status"),
                    "points": rep_entry["points"],
                })
                valid_items.append(rep_entry)
                curves_ma.append(curve_for_median)

            group_out["reps"] = sorted(
                group_out["reps"],
                key=lambda r: (r.get("rep", 0), str(r.get("label") or ""),
                               str(r.get("experiment_id") or "")),
            )
            group_out["n"] = len(valid_items)
            if len(valid_items) < cfg["n_lsv"] or not valid_items:
                block["ok"] = False
                errors.append(
                    "lsv: missing %s %s reps (expected %d, got %d)"
                    % (group, direction, cfg["n_lsv"], len(valid_items))
                )
            if valid_items:
                agg = _lsv_aggregate(valid_items, direction)
                group_out["features"] = agg["features"]
                group_out["display"] = agg["display"]
            direction_out["groups"][group] = group_out
            if curves_ma:
                median_curve = _lsv_median_curve(
                    curves_ma, direction == "oxidation", np
                )
                direction_out["median_curve"][group] = median_curve

        direction_out["comparison"] = _lsv_comparison(direction_out["groups"], direction)
    return _clean_json(block)


def _lsv_rep_output(features, direction):
    """单条曲线特征 → 输出字段（基础 SI：V / A/cm²；另附 mA/cm² 显示值）。"""
    if direction == "reduction":
        return {
            "E_min_v": features.get("E_min"),
            "E_max_v": features.get("E_max"),
            "E_half_v": features.get("E_half"),
            "E_plateau_v": features.get("E_plateau"),
            "E_onset_v": features.get("E_onset"),
            "I_plateau_a_cm2": _scale(features.get("I_plateau"), 1e-3),
            "I_085_a_cm2": _scale(features.get("I@0.85"), 1e-3),
            "I_plateau_ma_cm2": features.get("I_plateau"),
            "I_085_ma_cm2": features.get("I@0.85"),
        }
    return {
        "E_min_v": features.get("E_min"),
        "E_max_v": features.get("E_max"),
        "E_onset_v": features.get("E_onset"),
        "I_4_5_a_cm2": _scale(features.get("I@4.50"), 1e-3),
        "I_5_0_a_cm2": _scale(features.get("I@5.00"), 1e-3),
        "I_5_4_a_cm2": _scale(features.get("I@5.40"), 1e-3),
        "I_end_a_cm2": _scale(features.get("I_end"), 1e-3),
        "spike_max_a_cm2": _scale(features.get("spike_max"), 1e-3),
        "I_4_5_ma_cm2": features.get("I@4.50"),
        "I_5_0_ma_cm2": features.get("I@5.00"),
        "I_5_4_ma_cm2": features.get("I@5.40"),
        "I_end_ma_cm2": features.get("I_end"),
        "spike_max_ma_cm2": features.get("spike_max"),
    }


def _scale(value, factor):
    if value is None:
        return None
    return _safe_float(value * factor)


def _lsv_aggregate(reps, direction):
    if direction == "reduction":
        specs = {
            "E_half_v": "E_half_v",
            "E_plateau_v": "E_plateau_v",
            "E_onset_v": "E_onset_v",
            "E_min_v": "E_min_v",
            "E_max_v": "E_max_v",
        }
        features = {}
        for out_key, rep_key in specs.items():
            vals = [r.get(rep_key) for r in reps]
            features[out_key] = _mean(vals)
            features[out_key + "_range"] = _range(vals)
        for out_key, rep_key in (
            ("I_plateau_a_cm2", "I_plateau_a_cm2"),
            ("I_085_a_cm2", "I_085_a_cm2"),
        ):
            vals = [r.get(rep_key) for r in reps]
            features[out_key] = _mean(vals)
            features[out_key + "_range"] = _range(vals)
        display = {
            "I_plateau_ma_cm2": _scale(features.get("I_plateau_a_cm2"), 1000.0),
            "I_plateau_ma_cm2_range": _range(
                [_scale(r.get("I_plateau_a_cm2"), 1000.0) for r in reps]
            ),
            "I_085_ma_cm2": _scale(features.get("I_085_a_cm2"), 1000.0),
            "I_085_ma_cm2_range": _range(
                [_scale(r.get("I_085_a_cm2"), 1000.0) for r in reps]
            ),
        }
        return {"features": features, "display": display}

    features = {}
    for out_key, rep_key, use_mean in (
        ("E_onset_v", "E_onset_v", True),
        ("E_min_v", "E_min_v", True),
        ("E_max_v", "E_max_v", True),
        ("I_4_5_a_cm2", "I_4_5_a_cm2", False),
        ("I_5_0_a_cm2", "I_5_0_a_cm2", False),
        ("I_5_4_a_cm2", "I_5_4_a_cm2", False),
        ("I_end_a_cm2", "I_end_a_cm2", False),
    ):
        vals = [r.get(rep_key) for r in reps]
        features[out_key] = _mean(vals) if use_mean else _median_upper(vals)
        features[out_key + "_range"] = _range(vals)
    spike_vals = [r.get("spike_max_a_cm2") for r in reps]
    spike_vals = [v for v in spike_vals if v is not None]
    spike_max_a = max(spike_vals) if spike_vals else None
    features["spike_max_a_cm2"] = spike_max_a
    display = {
        "I_4_5_ma_cm2": _scale(features.get("I_4_5_a_cm2"), 1000.0),
        "I_4_5_ma_cm2_range": _range(
            [_scale(r.get("I_4_5_a_cm2"), 1000.0) for r in reps]
        ),
        "I_5_0_ma_cm2": _scale(features.get("I_5_0_a_cm2"), 1000.0),
        "I_5_0_ma_cm2_range": _range(
            [_scale(r.get("I_5_0_a_cm2"), 1000.0) for r in reps]
        ),
        "I_5_4_ma_cm2": _scale(features.get("I_5_4_a_cm2"), 1000.0),
        "I_5_4_ma_cm2_range": _range(
            [_scale(r.get("I_5_4_a_cm2"), 1000.0) for r in reps]
        ),
        "I_end_ma_cm2": _scale(features.get("I_end_a_cm2"), 1000.0),
        "spike_max_ma_cm2": _scale(spike_max_a, 1000.0),
    }
    return {"features": features, "display": display}


def _lsv_comparison(groups, direction):
    exp = (groups.get("experimental") or {}).get("features") or {}
    ctl = (groups.get("control") or {}).get("features") or {}
    if direction == "reduction":
        return {
            "E_half_v": {
                "experimental": exp.get("E_half_v"),
                "control": ctl.get("E_half_v"),
            },
            "dE_half_mv": (
                (exp["E_half_v"] - ctl["E_half_v"]) * 1000.0
                if exp.get("E_half_v") is not None and ctl.get("E_half_v") is not None
                else None
            ),
            "dE_half_v": (
                exp["E_half_v"] - ctl["E_half_v"]
                if exp.get("E_half_v") is not None and ctl.get("E_half_v") is not None
                else None
            ),
            "I_plateau_a_cm2": {
                "experimental": exp.get("I_plateau_a_cm2"),
                "control": ctl.get("I_plateau_a_cm2"),
            },
            "dI_plateau_pct": _ratio_pct(
                exp.get("I_plateau_a_cm2"), ctl.get("I_plateau_a_cm2"), use_abs=True
            ),
            "ratio_I_plateau": _ratio(
                abs(exp["I_plateau_a_cm2"]) if exp.get("I_plateau_a_cm2") is not None else None,
                abs(ctl["I_plateau_a_cm2"]) if ctl.get("I_plateau_a_cm2") is not None else None,
            ),
            "I_085_a_cm2": {
                "experimental": exp.get("I_085_a_cm2"),
                "control": ctl.get("I_085_a_cm2"),
            },
            "dI_085_pct": _ratio_pct(
                exp.get("I_085_a_cm2"), ctl.get("I_085_a_cm2"), use_abs=True
            ),
            "ratio_I_085": _ratio(
                abs(exp["I_085_a_cm2"]) if exp.get("I_085_a_cm2") is not None else None,
                abs(ctl["I_085_a_cm2"]) if ctl.get("I_085_a_cm2") is not None else None,
            ),
        }

    comparison = {
        "E_onset_v": {
            "experimental": exp.get("E_onset_v"),
            "control": ctl.get("E_onset_v"),
        },
        "dE_onset_mv": (
            (exp["E_onset_v"] - ctl["E_onset_v"]) * 1000.0
            if exp.get("E_onset_v") is not None and ctl.get("E_onset_v") is not None
            else None
        ),
    }
    for key in ("I_4_5_a_cm2", "I_5_0_a_cm2", "I_5_4_a_cm2"):
        short = key.replace("I_", "").replace("_a_cm2", "")
        ratio = _ratio(exp.get(key), ctl.get(key))
        comparison[key] = {
            "experimental": exp.get(key),
            "control": ctl.get(key),
        }
        comparison["ratio_" + short] = ratio
        comparison["pct_" + short] = (
            (ratio - 1.0) * 100.0 if ratio is not None and math.isfinite(ratio) else None
        )
    spike_exp = exp.get("spike_max_a_cm2")
    spike_ma = spike_exp * 1000.0 if spike_exp is not None else None
    comparison["spike_max_a_cm2"] = spike_exp
    comparison["spike_max_ma_cm2"] = _safe_float(spike_ma)
    comparison["spike_detected"] = bool(
        spike_ma is not None and spike_ma > LSV_SPIKE_DETECT_MA_CM2
    )
    return comparison


# ------------------------------------------------------------------ 报告级入口
def report_metrics(data_dir, set_payload, params=None) -> dict:
    """报告级东华指标（CV / EIS / LSV），供 ``metrics.json.donghua`` 直接使用。

    约定：
      * ``set_payload`` 为 report-set payload（含 ``roles`` / ``params`` / ``groups``）；
      * ``params`` 可选覆盖（缺省取 ``set_payload["params"]``；支持 ``{value, source}``
        包装，亦支持扁平值）；
      * 返回顶层 ``{ok, cv, eis, lsv, errors, meta}``；子块含 ``ok`` / ``error`` /
        数据字段；拟合失败/成员缺失/空点只在该子块内用 ``ok=False`` + ``error`` 表达，
        绝不抛未捕获异常；纯只读（不写盘）且不修改入参。
    """
    errors = []
    merged = _merge_params(set_payload, params)
    area_cm2 = _param_float(merged, "area_cm2", DEFAULT_AREA_CM2, minimum=1e-12)
    cfg = {
        "params": dict(merged),
        "area_cm2": area_cm2,
        "cv_rates": _param_rates(merged),
        "n_cv": _param_int(merged, "n_cv", DEFAULT_N_CV),
        "n_eis": _param_int(merged, "n_eis", DEFAULT_N_EIS),
        "n_lsv": _param_int(merged, "n_lsv", DEFAULT_N_LSV),
        "groups": {
            "experimental": _group_label(set_payload, "experimental"),
            "control": _group_label(set_payload, "control"),
        },
    }
    meta = {
        "schema_version": SCHEMA_VERSION,
        "set_id": set_payload.get("id") if isinstance(set_payload, dict) else None,
        "device_id": set_payload.get("device_id") if isinstance(set_payload, dict) else None,
        "groups": dict(cfg["groups"]),
        "params_used": {
            "area_cm2": area_cm2,
            "cv_rates_mv_s": cfg["cv_rates"] if cfg["cv_rates"] else list(CV_RATES_DEFAULT),
            "cv_rates_source": "params" if cfg["cv_rates"] else "default/detected",
            "n_cv": cfg["n_cv"],
            "n_eis": cfg["n_eis"],
            "n_lsv": cfg["n_lsv"],
            "cv_window_v": cfg["params"].get("cv_window_v"),
            "hc_mg": cfg["params"].get("hc_mg"),
            "active_mass_mg": cfg["params"].get("active_mass_mg"),
            "nominal_capacity_mah_g": cfg["params"].get("nominal_capacity_mah_g"),
        },
        "units": {"cv": dict(CV_UNITS), "eis": dict(EIS_UNITS), "lsv": dict(LSV_UNITS)},
        "definitions": {
            "cv": {
                "peaks": "anodic window 0.05-0.6 V max current; cathodic window 0.005-0.6 V min current; last cycle per rate",
                "rs_fit": RS_MODEL,
                "n_electrons": N_ELECTRONS,
                "concentration_mol_cm3": CONCENTRATION_MOL_CM3,
                "peak_windows_v": {k: list(v) for k, v in CV_PEAK_WINDOWS_V.items()},
            },
            "eis": {
                "model": EIS_MODEL,
                "states": {k: EIS_STATE_LABELS[k] for k in EIS_STATES},
                "aggregation": "n=2 per state/group arithmetic mean of fitted params",
                "fit_ok_rmse_threshold": 0.10,
            },
            "lsv": {
                "current_density": "points i_a (A) * 1000 / area_cm2 = mA/cm2; base fields E/V and I/A-per-cm2, display fields mA/cm2",
                "reduction": "E_half = max E where I <= 0.5*I_plateau; I_plateau = median I in 0.1-0.3 V; E_onset = max E where I < 0.1*I_plateau",
                "oxidation": "E_onset = min E where I > 0.5 mA/cm2; I_4_5/I_5_0/I_5_4 = median within +/-0.03 V",
                "aggregation": "per-rep features then group aggregate (mean reduction/onset; upper-median oxidation currents)",
                "median_curve": "common grid pointwise median; oxidation applies medfilt(9) per curve; not stacking single-sample spikes",
            },
        },
    }

    try:
        cv_block = _cv_block(data_dir, set_payload, cfg, errors)
    except Exception as exc:  # 防御：任何异常转为子块错误标记
        cv_block = _empty_cv_block("exception:%s" % exc)
        errors.append("cv: exception:%s" % exc)
    try:
        eis_block = _eis_block(data_dir, set_payload, cfg, errors)
    except Exception as exc:
        eis_block = _empty_eis_block("exception:%s" % exc)
        errors.append("eis: exception:%s" % exc)
    try:
        lsv_block = _lsv_block(data_dir, set_payload, cfg, errors)
    except Exception as exc:
        lsv_block = _empty_lsv_block("exception:%s" % exc, area_cm2)
        errors.append("lsv: exception:%s" % exc)

    # 子块 error 与 errors 列表保持一致（去重）
    unique_errors = []
    for msg in errors:
        if msg not in unique_errors:
            unique_errors.append(msg)
    for prefix, block in (("cv", cv_block), ("eis", eis_block), ("lsv", lsv_block)):
        if isinstance(block, dict) and block.get("ok") is False and not block.get("error"):
            msgs = [str(m) for m in unique_errors if str(m).startswith(prefix + ":")]
            block["error"] = "; ".join(msgs) if msgs else "failed"
    ok = bool(cv_block.get("ok")) and bool(eis_block.get("ok")) and bool(lsv_block.get("ok"))
    result = {
        "ok": ok,
        "cv": cv_block,
        "eis": eis_block,
        "lsv": lsv_block,
        "errors": unique_errors,
        "meta": meta,
    }
    return _clean_json(result)
