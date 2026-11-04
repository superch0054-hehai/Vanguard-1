# -*- coding: utf-8 -*-
"""把 metrics.json 重排成报告流水线的正式契约 metrics_v2.json。

不重跑 EIS 拟合；只做结构转换、均值/极差、sha1、flags。
调用前请先 configure analyze（绑定数据集）。
"""
import argparse
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import analyze as A
import dh_extract as X  # noqa: F401  （保持与旧版一致的导入面）


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(path, root):
    return os.path.relpath(path, root).replace("\\", "/")


def mean(xs):
    return sum(xs) / len(xs)


def rng(xs):
    return [min(xs), max(xs)]


def eis_states(d):
    states = ["0.1C-1", "0.1C-3", "1C-1", "1C-50"]
    keymap = {"0.1C-1": "0.1C|1圈", "0.1C-3": "0.1C|3圈",
              "1C-1": "1C|1圈", "1C-50": "1C|50圈"}
    out = []
    for st in states:
        row = {"state": st}
        for elec in ["STD", "1%PBSF"]:
            fits = d["eis"].get(f"{elec}|{keymap[st]}", [])
            if not fits:
                continue
            row["STD" if elec == "STD" else "PBSF"] = {
                "Rs": mean([f["Rs"] for f in fits]),
                "Rf": mean([f["Rf"] for f in fits]),
                "Rct": mean([f["Rct"] for f in fits]),
                "R3": mean([f["R3"] for f in fits]) if all("R3" in f for f in fits) else None,
                "alpha_ct": mean([f["alpha_ct"] for f in fits]),
                "alpha3": mean([f["alpha3"] for f in fits]) if all("alpha3" in f for f in fits) else None,
                "rmse": mean([f["rmse_rel"] for f in fits]),
                "rmse_2rq": mean([f.get("rmse_2rq", f["rmse_rel"]) for f in fits]),
            }
        out.append(row)
    return out


def lsv_red(d):
    out = {}
    for g in ["STD", "PBSF"]:
        rows = d["lsv"][f"{'1%PBSF' if g == 'PBSF' else 'STD'}|还原"]
        Eh = [r["E_half"] for r in rows]
        Ipl = [r["I_plateau"] for r in rows]
        I85 = [r["I@0.85"] for r in rows]
        out[g] = {"Eh": mean(Eh), "Eh_range": rng(Eh),
                  "Ipl": mean(Ipl), "Ipl_range": rng(Ipl),
                  "I85": mean(I85), "I85_range": rng(I85)}
    out["dEh_mV"] = (out["PBSF"]["Eh"] - out["STD"]["Eh"]) * 1000
    out["dIpl_pct"] = (abs(out["PBSF"]["Ipl"]) / abs(out["STD"]["Ipl"]) - 1) * 100
    out["dI85_pct"] = (abs(out["PBSF"]["I85"]) / abs(out["STD"]["I85"]) - 1) * 100
    return out


def lsv_ox(d):
    out = {}
    for g in ["STD", "PBSF"]:
        rows = d["lsv"][f"{'1%PBSF' if g == 'PBSF' else 'STD'}|氧化"]
        eox = [r["onset"] for r in rows]
        i45 = [r["I@4.50"] for r in rows]
        i50 = [r["I@5.00"] for r in rows]
        i54 = [r["I@5.40"] for r in rows]

        def med(xs):
            xs = sorted(xs)
            return xs[len(xs) // 2]
        out[g] = {"Eox": mean(eox), "Eox_range": rng(eox),
                  "I45": med(i45), "I45_range": rng(i45),
                  "I50": med(i50), "I50_range": rng(i50),
                  "I54": med(i54), "I54_range": rng(i54)}
    out["dEox_mV"] = (out["PBSF"]["Eox"] - out["STD"]["Eox"]) * 1000
    out["ratio45"] = out["PBSF"]["I45"] / out["STD"]["I45"]
    out["ratio50"] = out["PBSF"]["I50"] / out["STD"]["I50"]
    out["ratio54"] = out["PBSF"]["I54"] / out["STD"]["I54"]

    # 尖峰：从原始曲线取 PBSF 氧化三颗的最大电流
    spike = 0.0
    for rep in [1, 2, 3]:
        p = A._lsv_path("1%PBSF", "氧化", rep)
        if p:
            _E, I = A.lsv_curve(p)
            spike = max(spike, float(I.max()))
    out["spike_max"] = spike
    out["spike_min"] = 20.0
    out["spike_detected"] = spike > 50
    return out


def build(data_root, metrics_in, out_path, emit=None, report=None, source_map=None,
          source_files=None):
    emit = emit or (lambda _e: None)
    source_map = source_map or {}
    d = json.load(open(metrics_in, encoding="utf-8"))
    cv = d["cv"]
    rates = [r["rate"] for r in cv["STD"]]
    row = lambda g, k: [r[k] for r in cv[g]]
    ipa_std, epa_std = row("STD", "ipa"), row("STD", "epa")
    ipa_pbsf, epa_pbsf = row("PBSF", "ipa"), row("PBSF", "epa")
    ipc_std, epc_std = row("STD", "ipc"), row("STD", "epc")
    ipc_pbsf, epc_pbsf = row("PBSF", "ipc"), row("PBSF", "epc")
    dipa = [(b - a) / a * 100 for a, b in zip(ipa_std, ipa_pbsf)]
    depa = [b - a for a, b in zip(epa_std, epa_pbsf)]
    gap_std = [a - b for a, b in zip(epa_std, epc_std)]
    gap_pbsf = [a - b for a, b in zip(epa_pbsf, epc_pbsf)]

    files = []
    if source_files:
        for f in source_files:
            files.append({"kind": f.get("kind"), "path": f.get("rel"),
                          "sha1": f.get("sha1")})
    else:
        for kind, paths in [
            ("cv", [A.CV_FILES["STD"], A.CV_FILES["PBSF"]]),
            ("eis", [A._eis_path("STD", st.split("-")[0], st.split("-")[1] + "圈", rep)
                     for st in ["0.1C-1", "0.1C-3", "1C-1", "1C-50"] for rep in [1, 2]] +
                    [A._eis_path("1%PBSF", st.split("-")[0], st.split("-")[1] + "圈", rep)
                     for st in ["0.1C-1", "0.1C-3", "1C-1", "1C-50"] for rep in [1, 2]]),
            ("lsv", [A._lsv_path(e, k, r) for e in ["STD", "1%PBSF"] for k in ["还原", "氧化"] for r in [1, 2, 3]]),
        ]:
            for p in paths:
                if p and os.path.isfile(p):
                    local_rel = rel(p, data_root)
                    files.append({"kind": kind,
                                  "path": source_map.get(local_rel, local_rel),
                                  "sha1": sha1(p)})
    emit({"type": "log", "text": f"指标契约：记录 {len(files)} 个源文件的 sha1"})

    eis = eis_states(d)
    max_rmse = max(v["rmse"] for s in eis for k, v in s.items() if k in ("STD", "PBSF"))

    proj = {
        "title": "钠离子电池醚类电解液 PBSF 添加剂电化学性能测试分析报告",
        "subtitle": "硬碳负极 CV / EIS / LSV 表征 · 基础电解液（STD）vs 1% PBSF",
        "date": "2026-10",
        "system_cv_eis": "Na||HC 扣电",
        "system_lsv": "Na||不锈钢",
        "electrolytes": [
            {"id": "STD", "name": "基础醚类电解液", "additive_wt": 0},
            {"id": "PBSF", "name": "1% PBSF", "additive_wt": 1},
        ],
        "instrument": "东华 DH7006B",
        "temperature": "25±1 ℃",
        "humidity": "<10% RH",
        "area_cm2": 1.0,
        "hc_mg": 6.78,
    }
    proj.update(report or {})

    out = {
        "project": proj,
        "n": {"cv": 1, "eis": 2, "lsv": 3, "eis_total": 16},
        "cv": {
            "window_V": [0.01, 2.0],
            "rates": rates,
            "ipa_std": ipa_std, "epa_std": epa_std,
            "ipa_pbsf": ipa_pbsf, "epa_pbsf": epa_pbsf,
            "ipc_std": ipc_std, "ipc_pbsf": ipc_pbsf,
            "dipa_pct": dipa, "depa_mV": depa,
            "gap_std_mV": gap_std, "gap_pbsf_mV": gap_pbsf,
        },
        "cv_fit": {
            "anodic": {
                "K_std": d["cv_fit"]["STD"]["anodic"]["K"],
                "K_pbsf": d["cv_fit"]["PBSF"]["anodic"]["K"],
                "R2_std": d["cv_fit"]["STD"]["anodic"]["R2"],
                "R2_pbsf": d["cv_fit"]["PBSF"]["anodic"]["R2"],
                "D_std": d["cv_fit"]["STD"]["anodic"]["D_app"],
                "D_pbsf": d["cv_fit"]["PBSF"]["anodic"]["D_app"],
            },
            "cathodic": {
                "K_std": d["cv_fit"]["STD"]["cathodic"]["K"],
                "K_pbsf": d["cv_fit"]["PBSF"]["cathodic"]["K"],
                "R2_std": d["cv_fit"]["STD"]["cathodic"]["R2"],
                "R2_pbsf": d["cv_fit"]["PBSF"]["cathodic"]["R2"],
                "D_std": d["cv_fit"]["STD"]["cathodic"]["D_app"],
                "D_pbsf": d["cv_fit"]["PBSF"]["cathodic"]["D_app"],
            },
        },
        "eis": {"states": eis},
        "lsv": {"red": lsv_red(d), "ox": lsv_ox(d)},
        "files": files,
        "flags": {
            "fit_ok": max_rmse < 0.10,
            "max_rmse": max_rmse,
            "spike_detected": lsv_ox(d)["spike_detected"],
            "n_cv": 1, "n_eis": 2, "n_lsv": 3,
            "degraded": [],
        },
    }
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    emit({"type": "log", "text": f"契约已写入 metrics_v2.json（{len(files)} 文件，max RMSE {max_rmse:.1%}）"})
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--metrics-in", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    p = json.load(open(args.profile, encoding="utf-8"))
    cfg = p["config"]
    A.configure(root=args.data_root, cv_files=cfg["cv_files"], eis_dir=cfg["eis_dir"],
                lsv_dir=cfg["lsv_dir"], area=cfg.get("area_cm2", 1.0))
    build(args.data_root, args.metrics_in, args.out)
    print("written", args.out)
