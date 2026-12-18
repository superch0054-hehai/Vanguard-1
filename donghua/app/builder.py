# -*- coding: utf-8 -*-
"""从 inbox 全量目录构建 STD vs 1% PBSF 数据集档案。

报告结构固定，所以只接受这套角色：
  CV: 2 个（STD / 1%PBSF）
  EIS: 4 状态 × 2 平行 × 2 电解液 = 16
  LSV: 2 方向 × 3 平行 × 2 电解液 = 12
"""
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

ELECS = ["STD", "1%PBSF"]
STATES = [("0.1C", "1圈"), ("0.1C", "3圈"), ("1C", "1圈"), ("1C", "50圈")]
KINDS = ["还原", "氧化"]
EIS_RE = re.compile(r"EIS-HC-醚类（(STD|1%PBSF)）-([^-]+)-([^-]+)-(\d+)")
LSV_RE = re.compile(r"(STD|1%PBSF)-LSV（(还原|氧化)[^）]*）-0\.5mVs-(\d+)")


def expected_roles():
    rows = []
    for e in ELECS:
        rows.append(("cv:" + e, f"CV · {'基础电解液' if e == 'STD' else '1% PBSF'}"))
    for e in ELECS:
        for rate, cyc in STATES:
            for rep in (1, 2):
                key = f"eis:{e}:{rate}:{cyc}:{rep}"
                rows.append((key, f"EIS · {e} · {rate} · {cyc} · #{rep}"))
    for e in ELECS:
        for kind in KINDS:
            for rep in (1, 2, 3):
                key = f"lsv:{e}:{kind}:{rep}"
                rows.append((key, f"LSV · {e} · {kind} · #{rep}"))
    return rows


EXPECTED = expected_roles()


def _pick(files, predicate):
    """同一角色有多个候选时，优先 .dat、体积大的，再按路径排序。"""
    cands = [f for f in files if f["rel"].endswith(".dat") and predicate(f["rel"])]
    if not cands:
        return None
    cands.sort(key=lambda f: (-f["size"], f["rel"]))
    return cands[0]["rel"]


def match_roles(files):
    roles = {}
    # CV：路径里带（STD）/（1%PBSF）
    for e in ELECS:
        tag = "（STD）" if e == "STD" else "（1%PBSF）"
        rel = _pick(files, lambda r, tag=tag: tag in r)
        if rel:
            roles["cv:" + e] = rel
    # EIS：父目录名 EIS-HC-醚类（STD）-0.1C-1圈-1
    for f in files:
        if not f["rel"].endswith(".dat"):
            continue
        parent = os.path.dirname(f["rel"]).split("/")[-1]
        m = EIS_RE.search(parent)
        if m:
            e, rate, cyc, rep = m.groups()
            key = f"eis:{e}:{rate}:{cyc}:{rep}"
            old = roles.get(key)
            if old is None or f["size"] > next((x["size"] for x in files if x["rel"] == old), 0):
                roles[key] = f["rel"]
    # LSV：父目录名 STD-LSV（还原0.01V）-0.5mVs-1
    for f in files:
        if not f["rel"].endswith(".dat"):
            continue
        parent = os.path.dirname(f["rel"]).split("/")[-1]
        m = LSV_RE.search(parent)
        if m:
            e, kind, rep = m.groups()
            key = f"lsv:{e}:{kind}:{rep}"
            old = roles.get(key)
            if old is None or f["size"] > next((x["size"] for x in files if x["rel"] == old), 0):
                roles[key] = f["rel"]
    return roles


def canonical(key):
    """角色 → 本地规范路径 + 允许计算引擎直接扫描的目录名。"""
    typ = key.split(":")[0]
    if typ == "cv":
        e = key.split(":")[1]
        return f"roles/cv/{e}.dat"
    if typ == "eis":
        _, e, rate, cyc, rep = key.split(":")
        return f"roles/eis/EIS-HC-醚类（{e}）-{rate}-{cyc}-{rep}/source.dat"
    _, e, kind, rep = key.split(":")
    token = "还原0.01V" if kind == "还原" else "氧化5.5V"
    return f"roles/lsv/{e}/{e}-LSV（{token}）-0.5mVs-{rep}/source.dat"


def _ssh_args(cfg):
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new"]
    key = cfg.get("ssh_key")
    if key:
        args += ["-i", os.path.expanduser(key), "-o", "IdentitiesOnly=yes"]
    args.append(cfg.get("box_ssh") or "ty1200")
    return args


def _known_hashes(datasets_dir):
    """复用已有数据集档案里的 rel -> sha1/size，避免每次保存都 SSH 算一遍。"""
    known = {}
    for p in Path(datasets_dir).glob("*.json"):
        if p.name in ("metrics_v2.json", "report_data.json"):
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for f in d.get("files") or []:
            rel, sha1 = f.get("rel"), f.get("sha1")
            if rel and sha1:
                known.setdefault(rel, {"sha1": sha1, "size": f.get("size")})
    return known


def remote_hashes(rels, cfg):
    """一次 SSH 批量取 SHA1 + 大小；比逐个文件执行 60 条命令快很多。"""
    inbox = cfg.get("box_inbox") or "/home/admin/dh-lab/inbox"
    paths = [inbox.rstrip("/") + "/" + rel for rel in rels]
    quoted = " ".join(shlex.quote(p) for p in paths)
    script = f"set -e\nsha1sum -- {quoted}\nstat -c '%s' -- {quoted}\n"
    r = subprocess.run(_ssh_args(cfg) + ["bash", "-s"],
                       input=script.encode("utf-8"),
                       capture_output=True, timeout=30)
    if r.returncode != 0:
        msg = r.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(msg or "SSH 返回非零状态")
    out = r.stdout.decode("utf-8", "replace").splitlines()
    if len(out) < 2 * len(rels):
        raise RuntimeError("盒子返回的文件校验结果不完整")
    res = {}
    n = len(rels)
    for i, rel in enumerate(rels):
        size = int(out[n + i].strip())
        res[rel] = {"sha1": out[i].split(None, 1)[0], "size": size}
    return res



def _safe_dataset_out(datasets_dir, did):
    """校验数据集 id 并返回限定在 datasets_dir 内的输出 JSON 路径。"""
    if not isinstance(did, str) or not did:
        raise ValueError("数据集 id 非法：不能为空")
    if "\x00" in did:
        raise ValueError("数据集 id 非法：包含 NUL 字符")
    if Path(did).is_absolute() or os.path.isabs(did):
        raise ValueError("数据集 id 非法：不能是绝对路径")
    if "/" in did or "\\" in did:
        raise ValueError("数据集 id 非法：不能包含路径分隔符")
    if ".." in did:
        raise ValueError("数据集 id 非法：不能包含 ..")
    if Path(did).name != did:
        raise ValueError("数据集 id 非法：必须是单个文件名")
    base = Path(datasets_dir).resolve()
    out = (base / (did + ".json")).resolve()
    if out.parent != base:
        raise ValueError("数据集 id 非法：目标路径不在数据集目录内")
    return out


def build(spec, catalog, cfg, datasets_dir, dry_run=True):
    roots = {t: (spec.get(t) or "").strip() for t in ("cv_root", "eis_root", "lsv_root")}
    files = []
    for t, root in roots.items():
        if not root:
            raise ValueError(f"缺少 {t}")
        got = catalog.files_under(root)
        if not got:
            raise ValueError(f"{t} 目录没有文件：{root}")
        files.extend(got)

    roles = match_roles(files)
    auto_roles = dict(roles)
    overrides = spec.get("overrides") or {}
    roles.update({k: v for k, v in overrides.items() if v})

    missing = [{"key": k, "label": lab} for k, lab in EXPECTED if k not in roles]

    table = []
    for key, label in EXPECTED:
        rel = roles.get(key)
        table.append({"key": key, "label": label, "rel": rel,
                      "auto_rel": auto_roles.get(key),
                      "local": canonical(key) if rel else None,
                      "status": "ok" if rel else "missing"})

    if dry_run:
        candidates = [{"rel": f["rel"], "size": f["size"]}
                      for f in files if f["rel"].endswith(".dat")]
        return {"ok": not missing, "missing": missing, "roles": table,
                "candidates": candidates,
                "totals": {"expected": len(EXPECTED), "matched": len(EXPECTED) - len(missing)}}

    if missing:
        raise ValueError("角色不完整：" + "；".join(m["label"] for m in missing))

    name = spec.get("name") or "电化学表征数据集"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    did = spec.get("id") or ("pbsf-" + stamp)
    out = _safe_dataset_out(datasets_dir, did)

    sizes = {f["rel"]: f["size"] for f in files}
    known = _known_hashes(datasets_dir)
    hashes = {}
    need_hash = []
    for key, _label in EXPECTED:
        rel = roles[key]
        k = known.get(rel)
        if k and (k.get("size") is None or k.get("size") == sizes.get(rel)):
            hashes[rel] = k
        elif rel not in need_hash:
            need_hash.append(rel)
    if need_hash:
        try:
            hashes.update(remote_hashes(need_hash, cfg))
        except Exception as e:
            raise RuntimeError(
                f"保存失败：还有 {len(need_hash)} 个文件没有可复用的 SHA1，"
                f"连接盒子校验时出错（{e}）。请恢复盒子连接后重试。") from e
    files_out = []
    for key, _label in EXPECTED:
        rel = roles[key]
        local = canonical(key)
        h = hashes[rel]
        files_out.append({
            "kind": key.split(":")[0],
            "electrolyte": key.split(":")[1],
            "role": key,
            "rel": rel,
            "local": local,
            "sha1": h["sha1"],
            "size": h["size"],
        })

    report = {
        "title": "钠离子电池醚类电解液 PBSF 添加剂电化学性能测试分析报告",
        "subtitle": "硬碳负极 CV / EIS / LSV 表征 · 基础电解液（STD）vs 1% PBSF",
        "date": spec.get("date") or time.strftime("%Y-%m"),
        "system_cv_eis": "Na||HC 扣电",
        "system_lsv": "Na||不锈钢",
        "instrument": "东华 DH7006B",
        "temperature": "25±1 ℃",
        "humidity": "<10% RH",
        "area_cm2": float(spec.get("area_cm2") or 1.0),
        "hc_mg": float(spec.get("hc_mg") or 6.78),
    }
    report.update(spec.get("report") or {})

    profile = {
        "id": did,
        "name": name,
        "description": f"{roots['cv_root']} · {roots['eis_root']} · {roots['lsv_root']}",
        "box_root": cfg.get("box_inbox") or "/home/admin/dh-lab/inbox",
        "report": report,
        "groups": [
            {"id": "cv", "name": "变速 CV", "files": 2, "electrolytes": ["STD", "1%PBSF"]},
            {"id": "eis", "name": "EIS", "files": 16, "electrolytes": ["STD", "1%PBSF"]},
            {"id": "lsv", "name": "LSV", "files": 12, "electrolytes": ["STD", "1%PBSF"]},
        ],
        "config": {
            # 计算引擎里 CV 的键固定是 STD / PBSF；EIS/LSV 的目录名用 1%PBSF。
            "cv_files": {"STD": canonical("cv:STD"),
                         "PBSF": canonical("cv:1%PBSF")},
            "eis_dir": "roles/eis",
            "lsv_dir": "roles/lsv",
            "area_cm2": report["area_cm2"],
        },
        "files": files_out,
        "source_map": {f["local"]: f["rel"] for f in files_out},
        "total_bytes": sum(f["size"] for f in files_out),
        "roots": roots,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(profile, ensure_ascii=False, indent=1), encoding="utf-8")
    return profile
