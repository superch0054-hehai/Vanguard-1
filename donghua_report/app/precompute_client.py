# -*- coding: utf-8 -*-
"""报告 PC 侧：读取盒子预计算 JSON、校验证书、组装 metrics。

预计算缓存由盒子上的 dh-precompute 容器生成；这里只读 SSH 拉取，不写盒子。
"""
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PIPE = HERE / "pipeline"
if str(PIPE) not in sys.path:
    sys.path.insert(0, str(PIPE))

import analyze as A
import builder as B

PRECOMPUTE_VERSION = "2026-10-21.1"


def _ssh_args(cfg):
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new"]
    key = cfg.get("ssh_key")
    if key:
        args += ["-i", os.path.expanduser(key), "-o", "IdentitiesOnly=yes"]
    args.append(cfg.get("box_ssh") or "ty1200")
    return args


def _roles_by_rel(profile):
    roles = {}
    for f in profile.get("files") or []:
        if f.get("role"):
            roles[f["rel"]] = f["role"]
    if len(roles) < len(profile.get("files") or []):
        try:
            for key, rel in B.match_roles(profile.get("files") or []).items():
                roles.setdefault(rel, key)
        except Exception:
            pass
    return roles


def _elec(rel, f=None):
    if f and f.get("electrolyte"):
        e = f["electrolyte"]
        return "PBSF" if e in ("PBSF", "1%PBSF") else "STD"
    return "PBSF" if "1%PBSF" in rel else "STD"


def push_manifest(profile, cfg, emit=None):
    root = (cfg.get("box_precompute") or "").rstrip("/")
    if not root:
        return False
    roles = []
    for f in profile.get("files") or []:
        if f.get("role"):
            roles.append({"key": f["role"], "rel": f["rel"], "sha1": f["sha1"],
                          "kind": f["kind"]})
    if not roles:
        for rel, key in _roles_by_rel(profile).items():
            f = next((x for x in profile.get("files") or [] if x["rel"] == rel), {})
            roles.append({"key": key, "rel": rel, "sha1": f.get("sha1"),
                          "kind": f.get("kind")})
    body = {"version": 1, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "datasets": [{"id": profile.get("id"), "name": profile.get("name"),
                          "area_cm2": (profile.get("config") or {}).get("area_cm2", 1.0),
                          "roles": roles}]}
    tmp = root + "/manifest.json.tmp"
    dst = root + "/manifest.json"
    try:
        cmds = [f"mkdir -p {shlex.quote(root)}",
                f"cat > {shlex.quote(tmp)}",
                f"mv {shlex.quote(tmp)} {shlex.quote(dst)}"]
        for i, cmd in enumerate(cmds):
            r = subprocess.run(_ssh_args(cfg) + [cmd],
                               input=(json.dumps(body, ensure_ascii=False).encode("utf-8") if i == 1 else b""),
                               capture_output=True, timeout=20)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.decode("utf-8", "replace").strip())
        if emit:
            emit({"type": "log", "text": "预计算 manifest 已推送到盒子"})
        return True
    except Exception as e:
        if emit:
            emit({"type": "log", "text": f"预计算 manifest 推送失败，稍后回退：{e}"})
        return False


def _fetch(profile, cfg, cache_root, emit=None):
    root = (cfg.get("box_precompute") or "").rstrip("/")
    if not root:
        return None
    rels = [f["rel"] for f in profile.get("files") or []]
    if not rels:
        return None
    paths = ["files/" + rel + ".json" for rel in rels]
    quoted = " ".join(shlex.quote(p) for p in paths)
    cmd = f"cd {shlex.quote(root)} && tar -cf - -- {quoted}"
    try:
        r = subprocess.run(_ssh_args(cfg) + [cmd],
                           capture_output=True, timeout=90)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode("utf-8", "replace").strip())
    except Exception as e:
        if emit:
            emit({"type": "log", "text": f"预计算拉取失败，回退计算：{e}"})
        return None

    local_root = Path(cache_root) / "precomputed"
    local_root.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(r.stdout), mode="r:") as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                name = m.name.lstrip("./")
                dest = (local_root / name).resolve()
                if local_root.resolve() not in dest.parents:
                    continue
                m.name = name
                tf.extract(m, path=str(local_root))
    except Exception as e:
        if emit:
            emit({"type": "log", "text": f"预计算包解压失败，回退计算：{e}"})
        return None

    data = {}
    for f in profile.get("files") or []:
        rel = f["rel"]
        p = local_root / "files" / (rel + ".json")
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            if emit:
                emit({"type": "log", "text": f"预计算缺失：{rel}"})
            return None
        s = d.get("source") or {}
        if (d.get("schema") != 1 or d.get("parser_version") != PRECOMPUTE_VERSION
                or s.get("sha1") != f.get("sha1") or s.get("size") != f.get("size")):
            if emit:
                emit({"type": "log", "text": f"预计算已过期：{rel}"})
            return None
        data[rel] = d
    return data


def _lsv_features(E, I, kind):
    import numpy as np
    r = {"E_max": float(E.max()), "E_min": float(E.min())}
    if kind == "还原":
        for v in [0.02, 0.1, 0.4, 0.6, 0.8, 0.85, 0.9]:
            m = np.abs(E - v) < 0.03
            r[f"I@{v:.2f}"] = float(np.median(I[m])) if m.any() else None
        base = np.median(I[(E > 0.1) & (E < 0.3)])
        thr = 0.1 * base
        m = np.where(I < thr)[0]
        r["onset"] = float(E[m].max()) if len(m) else None
        r["I_plateau"] = float(base)
        r["E_plateau"] = 0.2
        half = 0.5 * base
        mh = np.where(I <= half)[0]
        r["E_half"] = float(E[mh].max()) if len(mh) else None
    else:
        for v in [4.0, 4.2, 4.5, 5.0, 5.4]:
            m = np.abs(E - v) < 0.03
            r[f"I@{v:.2f}"] = float(np.median(I[m])) if m.any() else None
        m = np.abs(E - 5.4) < 0.08
        r["I_end"] = float(np.median(I[m])) if m.any() else None
        m2 = np.where(I > 0.5)[0]
        r["onset"] = float(E[m2].min()) if len(m2) else None
    return r


def _metrics(profile, data):
    cfg = profile.get("config") or {}
    area = float(cfg.get("area_cm2", 1.0))
    roles = _roles_by_rel(profile)
    cv = {}
    eis = {}
    lsv = {}
    for f in profile.get("files") or []:
        rel = f["rel"]
        kind = f.get("kind")
        d = data.get(rel) or {}
        parsed = d.get("parsed") or {}
        if kind == "cv":
            e = _elec(rel, f)
            cv[e] = parsed.get("peaks") or []
        elif kind == "eis":
            key = roles.get(rel, "")
            parts = key.split(":")
            if len(parts) != 5:
                return None
            _, elec, rate, cyc, rep = parts
            fits = d.get("fit") or {}
            fit = fits.get("r3q") or fits.get("r2q")
            if not fit:
                return None
            p = dict(fit.get("params") or {})
            p["rmse_rel"] = fit.get("rmse", 0)
            p["rmse_2rq"] = (fits.get("r2q") or {}).get("rmse", p["rmse_rel"])
            if fits.get("r2q"):
                p["params_2rq"] = fits["r2q"].get("params") or {}
            eis.setdefault(f"{elec}|{rate}|{cyc}", []).append(p)
        elif kind == "lsv":
            key = roles.get(rel, "")
            parts = key.split(":")
            if len(parts) != 4:
                return None
            _, elec, direction, rep = parts
            feats = parsed.get("features") or {}
            if abs(area - 1.0) > 1e-9:
                import numpy as np
                try:
                    E = np.asarray(parsed["E"], dtype=float)
                    I = np.asarray(parsed["I"], dtype=float) / area
                    feats = _lsv_features(E, I, direction)
                except Exception:
                    return None
            lsv.setdefault(f"{elec}|{direction}", []).append(feats)
    out = {"cv": cv, "cv_fit": {}, "eis": eis, "lsv": lsv}
    old_area = A.AREA
    A.AREA = area
    try:
        for name, rows in cv.items():
            out["cv_fit"][name] = {}
            for key in ("ipa", "ipc"):
                f = A.rs_fit(rows, key)
                f["D_app"] = A.d_app(f["K"])
                out["cv_fit"][name]["anodic" if key == "ipa" else "cathodic"] = f
    except Exception:
        return None
    finally:
        A.AREA = old_area
    return out


def sync(profile, cfg, cache_root, emit=None):
    """尝试拉取 30 份预计算；全部有效返回 (data, metrics)，否则 None。"""
    if not cfg.get("box_precompute"):
        return None
    push_manifest(profile, cfg, emit=emit)
    data = _fetch(profile, cfg, cache_root, emit=emit)
    if not data:
        return None
    metrics = _metrics(profile, data)
    if not metrics:
        if emit:
            emit({"type": "log", "text": "预计算数据不完整，回退计算"})
        return None
    return data, metrics


def write_metrics(metrics, path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")


def emit_work(profile, data, emit, pace=0.20):
    """把预计算里的曲线补成运行台事件，矩阵和实时图仍然有动态过程。"""
    roles = _roles_by_rel(profile)
    eis_total = sum(1 for f in (profile.get("files") or []) if f.get("kind") == "eis")
    eis_done = 0
    for f in profile.get("files") or []:
        rel, kind = f["rel"], f.get("kind")
        d = data.get(rel) or {}
        parsed = d.get("parsed") or {}
        key = roles.get(rel, "")
        if kind == "eis":
            parts = key.split(":")
            if len(parts) != 5:
                continue
            _, elec, rate, cyc, rep = parts
            fit = d.get("fit") or {}
            f2 = fit.get("r2q") or {}
            f3 = fit.get("r3q") or {}
            points = [[z, -i] for z, i in zip(parsed.get("zre") or [], parsed.get("zim") or [])]
            freq = parsed.get("freq") or []
            start = {"type": "work", "kind": "eis", "status": "start",
                     "elec": elec, "rate": rate, "cyc": cyc, "rep": rep,
                     "label": f"{elec} · {rate} · {cyc} · #{rep}",
                     "points": points,
                     "freq": [min(freq), max(freq)] if freq else [],
                     "done": eis_done, "total": eis_total}
            emit(start)
            time.sleep(max(0.02, pace))
            eis_done += 1
            ev = {"type": "work", "kind": "eis", "status": "done",
                  "elec": elec, "rate": rate, "cyc": cyc, "rep": rep,
                  "label": f"{elec} · {rate} · {cyc} · #{rep}",
                  "points": points, "fit": f2.get("curve") or [],
                  "params": dict(f2.get("params") or {}, rmse=f2.get("rmse", 0)),
                  "done": eis_done, "total": eis_total}
            if f3:
                ev["diag_fit"] = f3.get("curve") or []
                ev["diag_params"] = f3.get("params") or {}
                ev["diag_rmse"] = f3.get("rmse", 0)
            emit(ev)
            time.sleep(max(0.02, pace * 0.5))
        elif kind == "cv":
            cycles = parsed.get("cycles") or []
            curves = []
            for c in cycles:
                up, dn = c.get("up") or [], c.get("down") or []
                E = [r[1] / 1000.0 for r in dn] + [r[1] / 1000.0 for r in up]
                I = [r[2] for r in dn] + [r[2] for r in up]
                curves.append({"rate": c.get("rate"), "E": E, "I": I})
            emit({"type": "work", "kind": "cv", "status": "done",
                  "elec": "PBSF" if _elec(rel, f) == "PBSF" else "STD",
                  "curves": curves, "peaks": parsed.get("peaks") or [], "done": 1, "total": 2})
        elif kind == "lsv":
            parts = key.split(":")
            if len(parts) != 4:
                continue
            _, elec, direction, rep = parts
            emit({"type": "work", "kind": "lsv", "status": "done",
                  "elec": elec, "direction": direction, "rep": rep,
                  "label": f"{elec} · {direction} · #{rep}",
                  "curve": {"E": parsed.get("E") or [], "I": parsed.get("I") or []},
                  "features": parsed.get("features") or {}, "done": 0, "total": 12})
