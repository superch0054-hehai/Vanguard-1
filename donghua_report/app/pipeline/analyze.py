# -*- coding: utf-8 -*-
"""指标计算：CV 峰电流 / Randles-Sevcik、EIS 等效电路、LSV 特征值。

工作台用法：先用 configure() 绑定数据集根目录与三组文件，再 run()。
输出 metrics.json，供 metrics_contract.py 生成报告契约。
"""
import argparse
import json
import os
import sys

import numpy as np
from scipy.optimize import least_squares

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import dh_extract as X
import dh_cv

ROOT = X.ROOT
DATA = os.path.join(ROOT, "data")
CV_FILES = {}
EIS_DIR = None
LSV_DIR = None
AREA = 1.0  # cm²（设备参数"工作电极面积"）


def _noop(_event):
    pass


def _down(xs, n=60):
    """把序列降采样到 n 个点，用于实时预览。"""
    xs = list(xs)
    if len(xs) <= n:
        return xs
    step = max(1, len(xs) // n)
    return xs[::step][:n]


def _fit_curve(f, fit):
    """用拟合参数在同频率上算模型曲线，供前端叠加显示。"""
    w = 2 * np.pi * np.asarray(f, dtype=float)
    z = (fit["Rs"]
         + fit["Rf"] / (1 + (1j * w * fit["tau_f"]) ** fit["alpha_f"])
         + fit["Rct"] / (1 + (1j * w * fit["tau_ct"]) ** fit["alpha_ct"]))
    return [[round(float(z.real[i]), 4), round(float(-z.imag[i]), 4)]
            for i in range(len(f))]


def fit_3rq(f, zr, zi, fit2):
    """3RQ 主拟合：在 2RQ 结果上增加第三个 RQ，作为报告与运行台的正式模型。"""
    from scipy.optimize import least_squares
    w = 2 * np.pi * np.asarray(f, dtype=float)
    z = np.asarray(zr) + 1j * np.asarray(zi)

    def model(p):
        Rs, Rf, tf, af, Rct, tct, act, R3, t3, a3 = p
        return (Rs + Rf / (1 + (1j * w * tf) ** af)
                + Rct / (1 + (1j * w * tct) ** act)
                + R3 / (1 + (1j * w * t3) ** a3))

    def res(p):
        d = (model(p) - z) / np.abs(z)
        return np.concatenate([d.real, d.imag])

    base = [fit2["Rs"], fit2["Rf"], fit2["tau_f"], fit2["alpha_f"],
            fit2["Rct"], fit2["tau_ct"], fit2["alpha_ct"], 10.0, 1.0, 0.8]
    lb = [0.1, 0.1, 1e-9, 0.3, 10, 1e-6, 0.3, 0.1, 1e-6, 0.3]
    ub = [8, 50, 1e-2, 1.0, 2e5, 100, 1.0, 2e5, 100, 1.0]
    try:
        r = least_squares(res, base, bounds=(lb, ub), max_nfev=20000)
        q = r.x
        zz = model(q)
        rel = float(np.sqrt(np.mean(np.abs((zz - z) / np.abs(z)) ** 2)))
        return {
            "curve": [[round(float(zz.real[i]), 4), round(float(-zz.imag[i]), 4)]
                      for i in range(len(f))],
            "params": {"Rs": float(q[0]), "Rf": float(q[1]),
                       "tau_f": float(q[2]), "alpha_f": float(q[3]),
                       "Rct": float(q[4]), "tau_ct": float(q[5]),
                       "alpha_ct": float(q[6]), "R3": float(q[7]),
                       "tau3": float(q[8]), "alpha3": float(q[9])},
            "rmse_rel": rel,
        }
    except Exception:
        return None


def configure(root=None, cv_files=None, eis_dir=None, lsv_dir=None,
              area=None, data_dir=None):
    """绑定一次运行的数据集。路径可以是相对 root 的，也可以是绝对路径。"""
    global ROOT, DATA, CV_FILES, EIS_DIR, LSV_DIR, AREA
    if root:
        ROOT = X.set_root(root)
    if data_dir:
        DATA = os.path.abspath(data_dir)
    elif root:
        DATA = os.path.join(ROOT, "data")
    if cv_files is not None:
        CV_FILES = {k: (v if os.path.isabs(v) else os.path.join(ROOT, v))
                    for k, v in cv_files.items()}
    if eis_dir:
        EIS_DIR = eis_dir if os.path.isabs(eis_dir) else os.path.join(ROOT, eis_dir)
    if lsv_dir:
        LSV_DIR = lsv_dir if os.path.isabs(lsv_dir) else os.path.join(ROOT, lsv_dir)
    if area:
        AREA = float(area)


# ------------------------------------------------------------------ CV
def cv_peak_table(emit=None):
    emit = emit or _noop
    out = {}
    total = len(CV_FILES)
    for i, (name, path) in enumerate(CV_FILES.items(), 1):
        emit({"type": "work", "kind": "cv", "status": "start", "elec": name,
              "done": i - 1, "total": total})
        emit({"type": "log", "text": f"CV 解析：{name}"})
        cyc = dh_cv.group_cycles(dh_cv.cv_cycles(path))
        curves = []
        rows = []
        for rate in sorted(cyc):
            c = cyc[rate][-1]
            up, dn = c["up"], c["down"]
            # 阳极峰：0.05~0.6 V 内最大电流
            mu = (up[:, 1] / 1000 > 0.05) & (up[:, 1] / 1000 < 0.6)
            ia = up[mu, 2]
            ipa = ia.max()
            epa = up[mu, 1][np.argmax(ia)]
            # 阴极：0.005~0.6 V 内最小电流
            md = (dn[:, 1] / 1000 > 0.005) & (dn[:, 1] / 1000 < 0.6)
            ic = dn[md, 2]
            ipc = ic.min()
            epc = dn[md, 1][np.argmin(ic)]
            rows.append({"rate": rate, "ipa": float(ipa), "epa": float(epa),
                         "ipc": float(ipc), "epc": float(epc)})
            E = np.concatenate([c["down"][:, 1], c["up"][:, 1]]) / 1000.0
            I = np.concatenate([c["down"][:, 2], c["up"][:, 2]])
            idx = np.linspace(0, len(E) - 1, min(60, len(E))).astype(int)
            curves.append({"rate": float(rate),
                           "E": E[idx].round(4).tolist(),
                           "I": I[idx].round(5).tolist()})
        out[name] = rows
        emit({"type": "work", "kind": "cv", "status": "done", "elec": name,
              "curves": curves, "peaks": rows, "done": i, "total": total})
        emit({"type": "subprogress", "stage": "compute", "sub": "cv", "done": i, "total": total})
    return out


def rs_fit(rows, key):
    """Ip = K·sqrt(v)；返回斜率 K(mA/(V/s)^0.5)、截距、R²"""
    v = np.array([r["rate"] for r in rows]) * 1e-3
    y = np.array([r[key] for r in rows])
    x = np.sqrt(v)
    A = np.vstack([x, np.ones_like(x)]).T
    k, b = np.linalg.lstsq(A, y, rcond=None)[0]
    yh = A @ np.array([k, b])
    ss_res = np.sum((y - yh) ** 2)
    ss_tot = np.sum((y - y.mean()) ** 2)
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else np.nan
    # 过原点拟合，供 D 计算
    k0 = np.sum(x * y) / np.sum(x * x)
    ss_res0 = np.sum((y - k0 * x) ** 2)
    r2_0 = 1 - ss_res0 / ss_tot if ss_tot > 0 else np.nan
    return {"K": float(k), "b": float(b), "R2": float(r2),
            "K0": float(k0), "R2_0": float(r2_0)}


def d_app(k_mA, n=1, area=AREA, C=1.0):
    """Ip=2.69e5·n^1.5·A·C·D^0.5·v^0.5，K 单位换算成 A"""
    kA = abs(k_mA) * 1e-3
    return float((kA / (2.69e5 * n ** 1.5 * area * C)) ** 2)

# ------------------------------------------------------------------ EIS
def z_model(p, w):
    Rs, R1, t1, a1, R2, t2, a2 = p
    z1 = R1 / (1 + (1j * w * t1) ** a1)
    z2 = R2 / (1 + (1j * w * t2) ** a2)
    return Rs + z1 + z2


def fit_eis(f, zre, zim):
    """Z = Rs + Rf/(1+(jωτf)^αf) + Rct/(1+(jωτct)^αct)

    zim 为带符号虚部（本数据中为负）。先差分进化全局搜索，再最小二乘抛光。
    """
    from scipy.optimize import differential_evolution
    w = 2 * np.pi * f
    z = zre + 1j * zim

    def model(q):
        Rs, R1, t1, a1, R2, t2, a2 = q
        return Rs + R1 / (1 + (1j * w * t1) ** a1) + R2 / (1 + (1j * w * t2) ** a2)

    def cost(q):
        zz = model(q)
        return float(np.sqrt(np.mean(np.abs((zz - z) / np.abs(z)) ** 2)))

    bounds = [(0.1, 8), (0.1, 50), (1e-9, 1e-2), (0.3, 1.0),
              (10, 2e5), (1e-6, 100), (0.3, 1.0)]
    de = differential_evolution(cost, bounds, tol=1e-10, popsize=20,
                                maxiter=1500, polish=True, seed=7)
    q = de.x
    return {"Rs": float(q[0]), "Rf": float(q[1]), "Rct": float(q[4]),
            "tau_f": float(q[2]), "alpha_f": float(q[3]),
            "tau_ct": float(q[5]), "alpha_ct": float(q[6]),
            "rmse_rel": float(cost(q))}


def _eis_path(elec, rate, cyc, rep):
    if not EIS_DIR or not os.path.isdir(EIS_DIR):
        return None
    for d in os.listdir(EIS_DIR):
        if not d.startswith(f"EIS-HC-醚类（{elec}）"):
            continue
        body = d.replace("EIS-HC-醚类（", "").replace("）", "")
        parts = body.split("-")
        if len(parts) == 4 and parts[1:] == [rate, cyc, str(rep)]:
            sub = os.path.join(EIS_DIR, d)
            dat = [f for f in os.listdir(sub) if f.endswith(".dat")]
            if dat:
                return os.path.join(sub, dat[0])
    return None


def eis_metrics(emit=None):
    emit = emit or _noop
    if not EIS_DIR or not os.path.isdir(EIS_DIR):
        raise RuntimeError(f"EIS 目录不存在：{EIS_DIR}")
    states = {}
    dirs = sorted(d for d in os.listdir(EIS_DIR) if os.path.isdir(os.path.join(EIS_DIR, d)))
    fit_i = 0
    for i, d in enumerate(dirs, 1):
        sub = os.path.join(EIS_DIR, d)
        dat = [f for f in os.listdir(sub) if f.endswith(".dat")]
        if not dat:
            continue
        body = d.replace("EIS-HC-醚类（", "").replace("）", "")
        parts = body.split("-")
        if len(parts) != 4:
            continue
        elec, rate, cyc, rep = parts
        if (rate, cyc) not in [("0.1C", "1圈"), ("0.1C", "3圈"), ("1C", "1圈"), ("1C", "50圈")]:
            continue
        if rep not in ("1", "2"):
            continue
        emit({"type": "log", "text": f"EIS 拟合：{elec} {rate} {cyc} #{rep}"})
        r = X.dat_eis(os.path.join(sub, dat[0]))
        if r is None:
            continue
        f, zr, zi = r[0], r[1], r[2]
        label = f"{elec} · {rate} · {cyc} · #{rep}"
        points = [[round(float(zr[j]), 4), round(float(-zi[j]), 4)]
                  for j in range(len(f))]
        emit({"type": "work", "kind": "eis", "status": "start",
              "elec": elec, "rate": rate, "cyc": cyc, "rep": rep,
              "label": label, "points": points,
              "freq": [round(float(f.min()), 4), round(float(f.max()), 4)],
              "done": fit_i, "total": 16})
        fit = fit_eis(f, zr, zi)
        fit_i += 1
        diag = fit_3rq(f, zr, zi, fit)
        primary = dict(diag["params"]) if diag else dict(fit)
        primary["rmse_rel"] = diag["rmse_rel"] if diag else fit["rmse_rel"]
        primary["rmse_2rq"] = fit["rmse_rel"]
        primary["params_2rq"] = fit
        states.setdefault((elec, rate, cyc), []).append(primary)
        ev = {"type": "work", "kind": "eis", "status": "done",
              "elec": elec, "rate": rate, "cyc": cyc, "rep": rep,
              "label": label,
              "fit": _fit_curve(f, fit),
              "params": dict(primary, rmse=primary["rmse_rel"]),
              "done": fit_i, "total": 16}
        if diag:
            ev["diag_fit"] = diag["curve"]
            ev["diag_params"] = diag["params"]
            ev["diag_rmse"] = diag["rmse_rel"]
        emit(ev)
        emit({"type": "subprogress", "stage": "compute", "sub": "eis", "done": i, "total": len(dirs)})
    return states

# ------------------------------------------------------------------ LSV
def _lsv_path(elec, kind, rep):
    if not LSV_DIR:
        return None
    root = os.path.join(LSV_DIR, elec)
    if not os.path.isdir(root):
        return None
    for d in os.listdir(root):
        if d.startswith(f"{elec}-LSV（{kind}") and d.endswith(f"-{rep}"):
            sub = os.path.join(root, d)
            dat = [f for f in os.listdir(sub) if f.endswith(".dat")]
            if dat:
                return os.path.join(sub, dat[0])
    return None


def lsv_curve(path):
    """单条 LSV 曲线：E(V) 升序，同一电位取中位数电流（mA/cm²）"""
    a = dh_cv.dat_points(path)
    E = a[:, 1] / 1000.0
    I = a[:, 2] / AREA
    o = np.argsort(E)
    E, I = E[o], I[o]
    ue, inv = np.unique(np.round(E, 3), return_inverse=True)
    ui = np.array([np.median(I[inv == k]) for k in range(len(ue))])
    return ue, ui


def lsv_summary(emit=None):
    emit = emit or _noop
    out = {}
    jobs = [(e, k) for e in ["STD", "1%PBSF"] for k in ["还原", "氧化"]]
    lsv_i = 0
    for i, (elec, kind) in enumerate(jobs, 1):
        reps = []
        for rep in [1, 2, 3]:
            p = _lsv_path(elec, kind, rep)
            if not p:
                continue
            emit({"type": "log", "text": f"LSV 解析：{elec} {kind} #{rep}"})
            emit({"type": "work", "kind": "lsv", "status": "start",
                  "elec": elec, "direction": kind, "rep": rep,
                  "label": f"{elec} · {kind} · #{rep}",
                  "done": lsv_i, "total": 12})
            E, I = lsv_curve(p)
            r = {"rep": rep, "E_max": float(E.max()), "E_min": float(E.min())}
            if kind == "还原":
                for v in [0.02, 0.1, 0.4, 0.6, 0.8, 0.85, 0.9]:
                    m = np.abs(E - v) < 0.03
                    r[f"I@{v:.2f}"] = float(np.median(I[m])) if m.any() else None
                # 起始电位：电流降到平台值 10% 处（从高电位向低扫）
                base = np.median(I[(E > 0.1) & (E < 0.3)])
                thr = 0.1 * base
                m = np.where(I < thr)[0]
                r["onset"] = float(E[m].max()) if len(m) else None
                r["I_plateau"] = float(base)
                r["E_plateau"] = 0.2
                # 半波电位：电流达到平台电流 50% 的电位（与报告口径一致）
                half = 0.5 * base
                mh = np.where(I <= half)[0]
                r["E_half"] = float(E[mh].max()) if len(mh) else None
            else:
                for v in [4.0, 4.2, 4.5, 5.0, 5.4]:
                    m = np.abs(E - v) < 0.03
                    r[f"I@{v:.2f}"] = float(np.median(I[m])) if m.any() else None
                m = np.abs(E - 5.4) < 0.08
                r["I_end"] = float(np.median(I[m])) if m.any() else None
                # 起始电位：电流首次超过 0.5 mA/cm²
                m2 = np.where(I > 0.5)[0]
                r["onset"] = float(E[m2].min()) if len(m2) else None
            idx = np.linspace(0, len(E) - 1, min(70, len(E))).astype(int)
            lsv_i += 1
            emit({"type": "work", "kind": "lsv", "status": "done",
                  "elec": elec, "direction": kind, "rep": rep,
                  "label": f"{elec} · {kind} · #{rep}",
                  "curve": {"E": E[idx].round(4).tolist(),
                            "I": I[idx].round(5).tolist()},
                  "features": r, "done": lsv_i, "total": 12})
            reps.append(r)
        out[(elec, kind)] = reps
        emit({"type": "subprogress", "stage": "compute", "sub": "lsv", "done": i, "total": len(jobs)})
    return out


def run(data_dir=None, emit=None):
    """算全部指标并写 metrics.json，返回结果字典。"""
    global DATA
    emit = emit or _noop
    if data_dir:
        DATA = os.path.abspath(data_dir)
    os.makedirs(DATA, exist_ok=True)

    cv = cv_peak_table(emit)
    res = {"cv": cv, "cv_fit": {}}
    for name, rows in cv.items():
        res["cv_fit"][name] = {
            "anodic": rs_fit(rows, "ipa"), "cathodic": rs_fit(rows, "ipc"),
        }
        for key in ["anodic", "cathodic"]:
            f = res["cv_fit"][name][key]
            f["D_app"] = d_app(f["K"])

    eis = eis_metrics(emit)
    res["eis"] = {f"{e}|{r}|{c}": v for (e, r, c), v in eis.items()}
    res["lsv"] = {f"{e}|{k}": v for (e, k), v in lsv_summary(emit).items()}

    out = os.path.join(DATA, "metrics.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    emit({"type": "log", "text": f"指标已写入 metrics.json（{len(res['eis'])} 组 EIS、{len(res['lsv'])} 组 LSV）"})
    return res


def _load_profile(path):
    p = json.load(open(path, encoding="utf-8"))
    root = p.get("data_root") or os.path.join(HERE, "..", "..", "cache", p["id"])
    cfg = p["config"]
    configure(root=root, cv_files=cfg["cv_files"], eis_dir=cfg["eis_dir"],
              lsv_dir=cfg["lsv_dir"], area=cfg.get("area_cm2", 1.0))
    return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True, help="数据集档案 JSON")
    ap.add_argument("--data-root", help="覆盖档案里的 data_root")
    args = ap.parse_args()
    p = _load_profile(args.profile)
    if args.data_root:
        configure(root=args.data_root)
    res = run()
    print("CV fit", {k: {kk: round(vv["K"], 2) if kk == "K" else vv
                        for kk, vv in v.items()} for k, v in res["cv_fit"].items()})
    print("EIS groups", len(res["eis"]), "LSV groups", len(res["lsv"]))
