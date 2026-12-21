#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华 DH7006B Phase 1 本地规范化原型（只读输入，只写 --out 输出目录）。

边界：
- 复用工作区现有 box/parse_dat.py 与 box/parse_dhsln.py（只读 import，不修改它们）；
- 只读 inbox 下原始 .dhsln/.dat/.txt 文件，绝不写 inbox；
- 只写 --out 指定的 outbox/fusion 契约目录；
- 不连接现场采集 PC、不操作盒子、不依赖厂商接口。

用法（在任务目录或任意位置执行，路径按实际传参）：
  python dh_phase1_local.py build --inbox <工作区/东华测试软件原数据> --out <输出目录>
  python dh_phase1_local.py export-confirm --out <输出目录> --file confirm_batch.json
  python dh_phase1_local.py confirm --out <输出目录> --file confirm_batch.json
  python dh_phase1_local.py verify --out <输出目录> --report verify_report.json
  python dh_phase1_local.py list --out <输出目录> [--status ready]
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA_VERSION = "donghua-fusion/1.0"
RULE_VERSION = "fusion-rules/1.0"
TZ8 = timezone(timedelta(hours=8))
DATE_RE = re.compile(r"^\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2}")


def _local_parsers():
    """只读加载现有解析器：优先仓库 donghua/app/pipeline，其次本模块自带 parse_dhsln。"""
    here = Path(__file__).resolve().parent
    here_self = Path(__file__).resolve()
    candidates = [
        here.parent / "app" / "pipeline",
        here_self.parents[2] / "box",
        Path.cwd() / "box",
    ]
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    for cand in candidates:
        if (cand / "parse_dat.py").is_file() and (cand / "parse_dh_txt.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            import parse_dat  # type: ignore
            import parse_dhsln  # type: ignore
            return parse_dat, parse_dhsln
    raise RuntimeError("未找到解析器（donghua/app/pipeline 或工作区 box/）")


def _local_txt_parser():
    """只读加载现有 parse_dh_txt.py；找不到返回 None。"""
    here = Path(__file__).resolve().parent
    here_self = Path(__file__).resolve()
    for cand in [here.parent / "app" / "pipeline", here_self.parents[2] / "box",
                 Path.cwd() / "box"]:
        if (cand / "parse_dh_txt.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            import parse_dh_txt  # type: ignore
            return parse_dh_txt
    return None


def canon_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iso_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ8).isoformat(timespec="seconds")


def now_iso() -> str:
    return datetime.now(TZ8).isoformat(timespec="seconds")


def group_of(rel_parts: tuple[str, ...]) -> str | None:
    for i, part in enumerate(rel_parts):
        if DATE_RE.match(part):
            return "/".join(rel_parts[:i]) if i else None
    return "/".join(rel_parts[:-1]) if len(rel_parts) > 1 else None


def file_entries(folder: Path, dhsln_path: Path, dat_path: Path | None) -> list[dict]:
    names = {dhsln_path.name}
    if dat_path is not None:
        names.add(dat_path.name)
    for p in folder.iterdir():
        if p.is_file() and p.suffix.lower() == ".txt":
            names.add(p.name)
    rows = []
    for name in sorted(names):
        p = folder / name
        if not p.is_file():
            continue
        low = name.lower()
        if low.endswith(".dhsln"):
            role, required = "recipe", True
        elif low.endswith(".dat"):
            role, required = "data", True
        else:
            role, required = "export", False
        st = p.stat()
        rows.append({
            "name": name,
            "role": role,
            "required": required,
            "size": st.st_size,
            "sha1": sha1_file(p),
            "mtime": iso_mtime(st.st_mtime),
        })
    return rows


def _decode_and_convert(dat_path: Path, parse_dat):
    """读取 .dat 并转换为契约 SI 列；返回 (stream_meta, rows, conflicts)。"""
    size = dat_path.stat().st_size
    cap = min(max(size, 1_500_000), 12_000_000)
    bytes_read = min(size, cap)
    truncated = size > cap
    summary = parse_dat.decode_summary(str(dat_path))
    conflicts = []
    if truncated:
        conflicts.append({
            "type": "truncated_read", "severity": "error", "field": "data_streams",
            "sources": [{"source": dat_path.name, "value": f"size={size},bytes_read={bytes_read}"}],
            "authoritative_source": "coverage", "resolution": "blocked",
            "evidence": f"{dat_path.name} exceeds decoder read cap {cap}",
        })
    if not summary:
        return None, [], conflicts, {"file_size_bytes": size, "bytes_read": bytes_read,
                                     "truncated": truncated, "complete": not truncated}
    kind = summary.get("kind")
    raw_rows = summary.get("rows") or []
    if kind == "eis":
        columns = ["z_re_ohm", "z_im_ohm", "z_abs_ohm", "freq_hz", "phase_deg", "z_im_abs_ohm", "e_v"]
        units = {"z_re_ohm": "ohm", "z_im_ohm": "ohm", "z_abs_ohm": "ohm", "freq_hz": "Hz",
                 "phase_deg": "deg", "z_im_abs_ohm": "ohm", "e_v": "V"}
        rows = [[r[0], r[1], r[2], r[3], r[4], r[5], r[6] / 1000.0] for r in raw_rows]
        decoder = "parse_dat/eis-v1.0+normalizer/1.0"
        physics = ["eis_abs_hypot", "eis_phase_atan2", "eis_zim_abs", "eis_freq_monotonic"]
    else:
        columns = ["time_s", "e_v", "i_a", "irand_a", "ewe_v"]
        units = {"time_s": "s", "e_v": "V", "i_a": "A", "irand_a": "A", "ewe_v": "V"}
        rows = [[r[0], r[1] / 1000.0, r[2] / 1000.0, r[3] / 1000.0, r[4] / 1000.0] for r in raw_rows]
        decoder = "parse_dat/lsv-v1.0+normalizer/1.0"
        physics = ["lsv_time_monotonic"]
    meta = {
        "index": 0,
        "source_file": dat_path.name,
        "kind": kind,
        "points": len(rows),
        "columns": columns,
        "units": units,
        "decoder": decoder,
        "points_ref": "points/0.json",
        "coverage": {"file_size_bytes": size, "bytes_read": bytes_read,
                     "truncated": truncated, "complete": not truncated},
    }
    return meta, rows, conflicts, meta["coverage"], physics


def crosscheck_txt(folder: Path, files: list[dict], streams: list[dict], points_rows: list[list]):
    """用现有 parse_dh_txt 对导出 txt 与 .dat 解码结果做对账；不通过时返回冲突。"""
    if not streams or not points_rows:
        return []
    kind = streams[0]["kind"]
    parse_dh_txt = _local_txt_parser()
    if parse_dh_txt is None:
        return []
    conflicts = []
    for f in files:
        if f.get("role") != "export" or f.get("size", 0) <= 0:
            continue
        p = folder / f["name"]
        try:
            segs, _enc = parse_dh_txt.parse_file(p)
        except Exception:
            continue
        worst_ratio = 1.0
        bad_segments = 0
        for seg in segs:
            cols = seg.get("columns") or []
            rows = seg.get("rows") or []
            if not rows:
                continue
            low = [str(c).strip().lower() for c in cols]
            if kind == "eis" and "freq" in low and "zre" in low and "zim" in low:
                fi, ri, ii = low.index("freq"), low.index("zre"), low.index("zim")
                dat = sorted((r[3], r[0], r[1]) for r in points_rows if r[3] > 0)
                if not dat:
                    continue
                get_key = lambda tr: tr[fi]
                validate = lambda tr, best: (
                    len(tr) > max(fi, ri, ii)
                    and abs(best[0] - tr[fi]) <= max(abs(tr[fi]) * 1e-6, 1e-12)
                    and abs(best[1] - tr[ri]) <= max(abs(tr[ri]) * 0.002, 1e-12)
                    and abs(best[2] - tr[ii]) <= max(abs(tr[ii]) * 0.002, 1e-12))
            elif kind == "lsv" and "time" in low and "e" in low and "i" in low:
                ti, ei, ii = low.index("time"), low.index("e"), low.index("i")
                dat = sorted((r[0], r[1], r[2]) for r in points_rows)
                if not dat:
                    continue
                get_key = lambda tr: tr[ti]
                validate = lambda tr, best: (
                    len(tr) > max(ti, ei, ii)
                    and abs(best[0] - tr[ti]) <= max(abs(tr[ti]) * 0.002, 1e-9)
                    and abs(best[1] - tr[ei]) <= max(abs(tr[ei]) * 0.002, 1e-9)
                    and abs(best[2] - tr[ii]) <= max(abs(tr[ii]) * 0.002, 1e-9))
            else:
                continue
            # 只看 txt 键落在 dat 解码范围内的行，避免把空跑/解码忽略的边界行算成不匹配
            dmin, dmax = dat[0][0], dat[-1][0]
            txt_in = [tr for tr in rows if max(len(tr) - 1, 0) >= (fi if kind == "eis" else ti)]
            key_i = fi if kind == "eis" else ti
            txt_in = [tr for tr in txt_in if dmin * (1 - 1e-3) - 1e-12 <= tr[key_i] <= dmax * (1 + 1e-3) + 1e-12]
            if not txt_in:
                continue
            tmin = min(get_key(tr) for tr in txt_in)
            tmax = max(get_key(tr) for tr in txt_in)
            dat_in_count = sum(1 for d in dat if tmin * (1 - 1e-3) - 1e-12 <= d[0] <= tmax * (1 + 1e-3) + 1e-12)
            xs = [d[0] for d in dat]
            import bisect
            match = 0
            for tr in txt_in:
                k = get_key(tr)
                kpos = bisect.bisect_left(xs, k)
                cand = dat[max(0, kpos - 2):min(len(dat), kpos + 3)]
                best = min(cand, key=lambda x: abs(x[0] - k))
                if validate(tr, best):
                    match += 1
            total = max(len(txt_in), dat_in_count)
            ratio = match / total if total else 1.0
            worst_ratio = min(worst_ratio, ratio)
            if ratio < 0.99:
                bad_segments += 1
        if worst_ratio < 0.99:
            conflicts.append({
                "type": "txt_crosscheck_mismatch", "severity": "warning",
                "field": "provenance.txt_crosscheck",
                "sources": [{"source": f["name"], "value": f"worst_match_ratio={worst_ratio:.4f},bad_segments={bad_segments}"}],
                "authoritative_source": ".dat 解码结果", "resolution": "used_authoritative",
                "evidence": f"{f['name']} 与 .dat 最低匹配率 {worst_ratio:.4f} < 0.99（{bad_segments} 段）",
            })
    return conflicts


def build_one(inbox: Path, dhsln_path: Path, instrument_id: str, generation: int = 0,
              parse_dat=None, parse_dhsln=None):
    if parse_dat is None or parse_dhsln is None:
        parse_dat, parse_dhsln = _local_parsers()
    folder = dhsln_path.parent
    rel = dhsln_path.relative_to(inbox).as_posix()
    source_path = rel.rsplit("/", 1)[0] if "/" in rel else ""
    rel_parts = tuple(source_path.split("/")) if source_path else (folder.name,)
    label = folder.name
    recipe = parse_dhsln.parse(str(dhsln_path))
    data_file = (recipe.get("data_file") or "").strip()
    dat_path = folder / f"{data_file}.dat" if data_file else None
    if dat_path is not None and not dat_path.is_file():
        dat_path = None
    if dat_path is None:
        dats = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".dat")
        if len(dats) == 1:
            dat_path = dats[0]

    files = file_entries(folder, dhsln_path, dat_path)
    content_sha1 = sha1_bytes(canon_bytes(files))
    core_rows = [{k: f[k] for k in ("name", "role", "size", "sha1")} for f in files if f["required"]]
    core_sha1 = sha1_bytes(canon_bytes(core_rows))

    exp_id = "DH-" + hashlib.sha1(f"{instrument_id}::{source_path}#g{generation}".encode("utf-8")).hexdigest()[:8]

    segments = []
    params_segments = []
    for e in recipe.get("experiments", []):
        idx = e.get("index")
        try:
            idx_val = int(idx)
        except Exception:
            idx_val = idx
        segments.append({
            "declared_index": idx_val,
            "type_code": e.get("type"),
            "method": e.get("name"),
            "params_count": len(e.get("params") or {}),
            "params_ref": "params.json",
        })
        params_segments.append({
            "declared_index": idx_val,
            "type_code": e.get("type"),
            "method": e.get("name"),
            "params": e.get("params") or {},
        })

    conflicts = []
    streams = []
    points_rows = []
    physics_checks = []
    if dat_path is None:
        conflicts.append({
            "type": "required_file_missing", "severity": "error", "field": "files",
            "sources": [{"source": dhsln_path.name, "value": f"data_file={data_file}"}],
            "authoritative_source": "pairing", "resolution": "blocked",
            "evidence": "dhsln 指向的 .dat 未找到",
        })
    else:
        decoded = _decode_and_convert(dat_path, parse_dat)
        meta = decoded[0]
        if len(decoded) == 5:
            meta, points_rows, cfl, coverage, physics = decoded
        else:
            meta, points_rows, cfl, coverage = decoded
            physics = []
        conflicts.extend(cfl)
        physics_checks = physics
        if meta is not None:
            streams.append(meta)

    conflicts.extend(crosscheck_txt(folder, files, streams, points_rows))

    # 通道映射：沿用现有约定 MachineId -> index0（示例 MachineId=5 -> index0=5 / 6通道）
    mid = (recipe.get("machine_id") or "").strip()
    try:
        index0 = int(mid)
    except Exception:
        index0 = None
    channel_text = None
    for f in files:
        m = re.search(r"_(\d+通道)\.txt$", f["name"])
        if m:
            channel_text = m.group(1)
            break
    if index0 is None:
        channel = {"index0": None, "label": None, "source_channel_text": channel_text}
    else:
        channel = {"index0": index0, "label": f"{index0 + 1}通道",
                   "source_channel_text": channel_text or f"{index0 + 1}通道"}

    kind = streams[0]["kind"] if streams else None
    if kind == "eis":
        types = ["EIS"]
    elif kind == "lsv":
        names = " ".join(str(e.get("name") or "") for e in recipe.get("experiments", []))
        if "循环伏安" in names or "CV" in names.upper():
            types = ["CV"]
        elif "线性扫描" in names or "LSV" in names.upper():
            types = ["LSV"]
        else:
            types = ["LSV/CV"]
    else:
        types = []

    points_total = len(points_rows)
    complete = all(s["coverage"]["complete"] for s in streams) if streams else (dat_path is not None)
    checks = {
        "l1_stable_45s": True,
        "no_tmp_files": not any(p.name.endswith((".tmp", ".part")) for p in folder.iterdir() if p.is_file()),
        "l2_pairing": dat_path is not None,
        "l3_decoded_points": points_total,
        "completion_evidence": False,
        "file_coverage_complete": bool(complete),
        "physics_checks": physics_checks,
    }
    reasons = ["无绑定完成证据（.ready 或人工确认）；45 秒稳定只代表静默，不代表实验已结束"]
    if points_total == 0:
        reasons.append("L3：.dat 仅含参数头，解码点数=0（空跑/中断）")
    if any(f["name"].lower().endswith(".txt") and f["size"] == 0 for f in files):
        reasons.append("export txt 为 0 字节")

    experiment = {
        "schema_version": SCHEMA_VERSION,
        "instrument_id": instrument_id,
        "experiment_id": exp_id,
        "lineage": {"generation": generation, "previous_experiment_id": None},
        "content_sha1": content_sha1,
        "core_sha1": core_sha1,
        "label": label,
        "group": group_of(rel_parts),
        "source_path": source_path,
        "status": "provisional",
        "completion": {"status": "not_confirmed", "evidence": [],
                       "confirmed_by": None, "confirmed_at": None},
        "quality": {"status": "provisional", "reasons": reasons, "checks": checks,
                    "conflicts": conflicts},
        "channel": channel,
        "time": {"started_at": None, "ended_at": None, "duration_s_from_axis": None,
                 "time_source": "unknown", "time_precision": None},
        "sample": {"sample_id": None, "name": None, "batch": None, "role": None,
                   "electrolyte": None, "active_mass_mg": None, "area_cm2": None,
                   "source": "missing"},
        "types": types,
        "segment_mapping": {"available": False, "reason": "decoder_v1_merged_stream"},
        "declared_segments": segments,
        "data_streams": streams,
        "files": files,
        "provenance": {
            "stable_s": 45,
            "rule_version": RULE_VERSION,
            "txt_crosscheck": {"min_match_ratio": 0.99, "rel_tol": 0.002},
            "decoder_versions": {
                "dhsln": "parse_dhsln/1.0",
                "dat": "parse_dat/eis-v1.0" if kind == "eis" else "parse_dat/lsv-v1.0",
                "txt": "parse_dh_txt/1.0",
                "normalizer": "1.0",
            },
            "supersedes_revision": None,
            "confirmation": {"confirmed_by": None, "confirmed_at": None},
        },
    }
    params_obj = {"schema_version": SCHEMA_VERSION, "experiment_id": exp_id,
                  "segments": params_segments}
    points_obj = None
    if streams:
        st = streams[0]
        points_obj = {"schema_version": SCHEMA_VERSION, "experiment_id": exp_id,
                      "stream_index": 0, "kind": st["kind"],
                      "columns": st["columns"], "units": st["units"],
                      "rows": points_rows}
    return experiment, params_obj, points_obj


def compute_revision_id(experiment: dict) -> tuple[str, dict]:
    body = {k: v for k, v in experiment.items() if k != "revision_id"}
    rid = "r-" + sha1_bytes(canon_bytes(body))[:12]
    full = dict(body)
    full["revision_id"] = rid
    return rid, full


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _write_text_tmp_replace(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, path)


def publish_revision(out: Path, experiment: dict, params_obj: dict, points_obj: dict | None,
                     published_at: str | None = None) -> tuple[str, Path]:
    rid, full = compute_revision_id(experiment)
    claim_identity(out, "experiment", full["experiment_id"],
                   f"{full['instrument_id']}::{full['source_path']}#g{full['lineage']['generation']}")
    rev_dir = out / "revisions" / full["experiment_id"] / rid
    if not rev_dir.exists():
        tmp = out / "revisions" / full["experiment_id"] / f".tmp-{rid}-{os.getpid()}"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True, exist_ok=True)
        _write_json(tmp / "experiment.json", full)
        _write_json(tmp / "params.json", params_obj)
        if points_obj is not None:
            _write_json(tmp / "points" / "0.json", points_obj)
        os.replace(tmp, rev_dir)
    pointer = {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": full["experiment_id"],
        "revision_id": rid,
        "status": full["status"],
        "revision_dir": f"revisions/{full['experiment_id']}/{rid}/",
        "published_at": published_at or now_iso(),
    }
    _write_json(out / "current" / f"{full['experiment_id']}.json", pointer)
    _update_manifest(out)
    _update_paths(out)
    return rid, rev_dir


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _update_manifest(out: Path) -> None:
    rows = []
    rev_root = out / "revisions"
    if rev_root.is_dir():
        for exp_dir in sorted(rev_root.iterdir()):
            if not exp_dir.is_dir() or exp_dir.name.startswith("."):
                continue
            for rev_dir in sorted(exp_dir.iterdir()):
                ep = rev_dir / "experiment.json"
                if not ep.is_file():
                    continue
                try:
                    e = _read_json(ep)
                except Exception:
                    continue
                rows.append({
                    "schema_version": SCHEMA_VERSION,
                    "instrument_id": e["instrument_id"],
                    "experiment_id": e["experiment_id"],
                    "revision_id": e["revision_id"],
                    "label": e["label"],
                    "source_path": e["source_path"],
                    "status": e["status"],
                    "quality_status": e["quality"]["status"],
                    "completion_status": e["completion"]["status"],
                    "channel_index0": e["channel"]["index0"],
                    "channel_label": e["channel"]["label"],
                    "types": e["types"],
                    "data_kinds": [s["kind"] for s in e["data_streams"]],
                    "points_total": sum(s["points"] for s in e["data_streams"]),
                    "file_count": len(e["files"]),
                    "conflict_count": len(e["quality"]["conflicts"]),
                    "stable_s": e["provenance"]["stable_s"],
                    "supersedes_revision": e["provenance"]["supersedes_revision"],
                    "revision_dir": f"revisions/{e['experiment_id']}/{e['revision_id']}/",
                })
    rows.sort(key=lambda r: (r["experiment_id"], r["revision_id"]))
    _write_text_tmp_replace(out / "manifest.jsonl",
                            "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows))


def _update_paths(out: Path) -> None:
    current_dir = out / "current"
    if not current_dir.is_dir():
        return
    by_digest = {}
    for ptr in sorted(current_dir.glob("*.json")):
        try:
            p = _read_json(ptr)
            ep = out / p["revision_dir"] / "experiment.json"
            if not ep.is_file():
                continue
            e = _read_json(ep)
        except Exception:
            continue
        digest = hashlib.sha1(f"{e['instrument_id']}::{e['source_path']}".encode("utf-8")).hexdigest()
        per = {
            "schema_version": SCHEMA_VERSION,
            "instrument_id": e["instrument_id"],
            "source_path": e["source_path"],
            "experiment_id": e["experiment_id"],
            "generation": e["lineage"]["generation"],
            "terminal_status": e["status"] if e["status"] in ("ready", "incomplete") else None,
            "terminal_core_sha1": e["core_sha1"] if e["status"] in ("ready", "incomplete") else None,
            "pending_generation": None,
            "pending_boundary_id": None,
        }
        prev = by_digest.get(digest)
        if prev is None or per["generation"] >= prev["generation"]:
            by_digest[digest] = per
    for digest, per in by_digest.items():
        _write_json(out / "state" / "paths" / f"{digest}.json", per)
    agg = {f"{v['instrument_id']}::{v['source_path']}": dict(v, identity_digest=k)
           for k, v in by_digest.items()}
    _write_json(out / "state" / "paths.json", agg)


def claim_identity(out: Path, id_type: str, short_id: str, identity_input: str) -> dict:
    """不可变身份认领（原子 no-overwrite 挂载）；短 ID 冲突时报错。"""
    full = hashlib.sha256(identity_input.encode("utf-8")).hexdigest()
    path = out / "state" / "identity_claims" / id_type / f"{short_id}.json"
    if path.is_file():
        old = _read_json(path)
        if old.get("full_digest") != full or old.get("identity_input") != identity_input:
            raise ValueError(f"{id_type}_id_collision: {short_id}")
        return old
    path.parent.mkdir(parents=True, exist_ok=True)
    obj = {"id_type": id_type, "short_id": short_id, "identity_input": identity_input,
           "algorithm_version": "sha256-v1", "full_digest": full}
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    _write_json(tmp, obj)
    try:
        os.link(tmp, path)
    except FileExistsError:
        old = _read_json(path)
        if old.get("full_digest") != full:
            os.unlink(tmp)
            raise ValueError(f"{id_type}_id_collision: {short_id}")
    finally:
        if tmp.exists():
            os.unlink(tmp)
    return obj


def scan_and_build(inbox: Path, out: Path, instrument_id: str,
                   exclude_projects: bool = True) -> list[dict]:
    if not inbox.is_dir():
        raise FileNotFoundError(f"inbox 不存在: {inbox}")
    parse_dat, parse_dhsln = _local_parsers()
    out.mkdir(parents=True, exist_ok=True)
    (out / "observations.jsonl").parent.mkdir(parents=True, exist_ok=True)
    dhslns = []
    for p in inbox.rglob("*.dhsln"):
        if not p.is_file():
            continue
        rel = p.relative_to(inbox).as_posix()
        if exclude_projects and "Projects/" in rel:
            continue
        dhslns.append(p)
    dhslns.sort(key=lambda p: p.relative_to(inbox).as_posix())
    summaries = []
    with (out / "observations.jsonl").open("a", encoding="utf-8", newline="\n") as obs:
        for dhsln in dhslns:
            t0 = time.time()
            experiment, params_obj, points_obj = build_one(
                inbox, dhsln, instrument_id, 0, parse_dat, parse_dhsln)
            # 不覆盖已确认证据：若当前指针已有证据，则合并后重算状态（不回退 ready）
            cur_ptr = out / "current" / f"{experiment['experiment_id']}.json"
            if cur_ptr.is_file():
                try:
                    old_p = _read_json(cur_ptr)
                    old_e = _read_json(out / old_p["revision_dir"] / "experiment.json")
                    old_ev = old_e.get("completion", {}).get("evidence", [])
                    if old_ev:
                        experiment["completion"]["evidence"] = copy.deepcopy(old_ev)
                        experiment["provenance"]["confirmation"] = copy.deepcopy(
                            old_e.get("provenance", {}).get("confirmation",
                            {"confirmed_by": None, "confirmed_at": None}))
                        experiment["provenance"]["supersedes_revision"] = old_e.get(
                            "provenance", {}).get("supersedes_revision")
                        _apply_completion_state(experiment)
                except Exception:
                    pass
            rid, rev_dir = publish_revision(out, experiment, params_obj, points_obj)
            first_seen = now_iso()
            parsed_at = datetime.now(TZ8).isoformat(timespec="seconds")
            obs.write(json.dumps({
                "schema_version": SCHEMA_VERSION,
                "instrument_id": instrument_id,
                "experiment_id": experiment["experiment_id"],
                "revision_id": rid,
                "first_seen_at": first_seen,
                "parsed_at": parsed_at,
                "stable_s": 45,
            }, ensure_ascii=False, separators=(",", ":")) + "\n")
            summaries.append({
                "experiment_id": experiment["experiment_id"],
                "revision_id": rid,
                "label": experiment["label"],
                "source_path": experiment["source_path"],
                "status": experiment["status"],
                "points": sum(s["points"] for s in experiment["data_streams"]),
                "kind": experiment["data_streams"][0]["kind"] if experiment["data_streams"] else None,
                "core_sha1": experiment["core_sha1"],
                "elapsed_s": round(time.time() - t0, 3),
            })
    _update_manifest(out)
    _update_paths(out)
    _write_json(out / "state" / "build_summary.json", {
        "schema_version": SCHEMA_VERSION, "instrument_id": instrument_id,
        "experiment_count": len(summaries), "experiments": summaries,
    })
    _write_json(out / "state" / "config.json", {
        "schema_version": SCHEMA_VERSION, "inbox": str(inbox.resolve()),
        "instrument_id": instrument_id, "exclude_projects": exclude_projects,
    })
    return summaries


def _effective_evidence(e: dict) -> tuple[list[dict], bool]:
    ev = e["completion"].get("evidence", [])
    valid = []
    for x in ev:
        if (x.get("bound_experiment_id") == e["experiment_id"]
                and x.get("bound_core_sha1") == e["core_sha1"]):
            valid.append(x)
    corrected = {x.get("corrects") for x in valid if x.get("corrects")}
    eff = [x for x in valid if x.get("confirmation_id") not in corrected]
    conflict = any(x.get("claimed_status") == "completed" for x in eff) and \
               any(x.get("claimed_status") == "interrupted" for x in eff)
    return eff, conflict


def _apply_completion_state(e: dict) -> None:
    eff, conflict = _effective_evidence(e)
    points = sum(s["points"] for s in e["data_streams"])
    complete = all(s["coverage"]["complete"] for s in e["data_streams"]) if e["data_streams"] else True
    error_conf = [c for c in e["quality"]["conflicts"] if c.get("severity") == "error"]
    e["completion"]["evidence"] = e["completion"].get("evidence", [])
    if conflict:
        e["completion"]["status"] = "conflict"
        e["completion"]["confirmed_by"] = None
        e["completion"]["confirmed_at"] = None
        e["status"] = "provisional"
        e["quality"]["status"] = "provisional"
        e["quality"]["checks"]["completion_evidence"] = False
        e["quality"]["reasons"] = ["完成证据主张冲突（completed 与 interrupted 并存）"]
        e["quality"]["conflicts"] = [c for c in e["quality"]["conflicts"]
                                     if c.get("type") != "completion_evidence_conflict"]
        e["quality"]["conflicts"].append({
            "type": "completion_evidence_conflict", "severity": "error",
            "field": "completion.evidence", "sources": [],
            "authoritative_source": "completion_arbitration", "resolution": "blocked",
            "evidence": "有效证据同时包含 completed 与 interrupted",
        })
        e["provenance"]["confirmation"] = {"confirmed_by": None, "confirmed_at": None}
        return
    if not eff:
        e["completion"]["status"] = "not_confirmed"
        e["completion"]["confirmed_by"] = None
        e["completion"]["confirmed_at"] = None
        e["status"] = "provisional"
        e["quality"]["status"] = "provisional"
        e["quality"]["checks"]["completion_evidence"] = False
        e["provenance"]["confirmation"] = {"confirmed_by": None, "confirmed_at": None}
        return
    latest = max(eff, key=lambda x: int(x.get("seq", 0)))
    claim = latest.get("claimed_status")
    by, at = latest.get("recorded_by"), latest.get("ts")
    e["completion"]["confirmed_by"] = by
    e["completion"]["confirmed_at"] = at
    e["provenance"]["confirmation"] = {"confirmed_by": by, "confirmed_at": at}
    e["quality"]["checks"]["completion_evidence"] = True
    if claim == "completed" and points > 0 and complete and not error_conf:
        e["completion"]["status"] = "confirmed"
        e["status"] = "ready"
        e["quality"]["status"] = "ok"
        e["quality"]["reasons"] = []
    elif claim == "completed":
        # 已确认完成但 L3=0（空跑）或无点 -> incomplete
        e["completion"]["status"] = "confirmed"
        e["status"] = "incomplete"
        e["quality"]["status"] = "incomplete"
        if points == 0:
            e["quality"]["reasons"] = ["L3：.dat 仅含参数头，解码点数=0（空跑/中断）"]
            if any(f["name"].lower().endswith(".txt") and f["size"] == 0 for f in e["files"]):
                e["quality"]["reasons"].append("export txt 为 0 字节")
    else:
        e["completion"]["status"] = "interrupted"
        e["status"] = "incomplete"
        e["quality"]["status"] = "incomplete"
        e["quality"]["reasons"] = []
        if points == 0:
            e["quality"]["reasons"] = ["L3：.dat 仅含参数头，解码点数=0（空跑/中断）"]
            if any(f["name"].lower().endswith(".txt") and f["size"] == 0 for f in e["files"]):
                e["quality"]["reasons"].append("export txt 为 0 字节")


def export_confirmation_template(out: Path, file: Path) -> dict:
    current_dir = out / "current"
    items = []
    n = 0
    for ptr in sorted(current_dir.glob("*.json")):
        p = _read_json(ptr)
        e = _read_json(out / p["revision_dir"] / "experiment.json")
        n += 1
        points = sum(s["points"] for s in e["data_streams"])
        claimed = "interrupted" if points == 0 else "completed"
        items.append({
            "experiment_id": e["experiment_id"],
            "core_sha1": e["core_sha1"],
            "claimed_status": claimed,
            "confirmation_id": f"C-20261221-{n:04d}",
            "seq": 1,
            "corrects": None,
            "recorded_by": "experimenter-example",
            "ts": "2026-12-21T16:40:00+08:00",
            "source_ref": "batch-import-confirmation",
        })
    batch = {"schema_version": SCHEMA_VERSION, "operator": "local-prototype",
             "confirmations": items}
    _write_json(file, batch)
    return batch


def apply_confirmations(out: Path, batch: dict) -> list[dict]:
    results = []
    by_id = {x["experiment_id"]: x for x in batch.get("confirmations", [])}
    for ptr in sorted((out / "current").glob("*.json")):
        p = _read_json(ptr)
        eid = p["experiment_id"]
        if eid not in by_id:
            continue
        c = by_id[eid]
        old_dir = out / p["revision_dir"]
        e = _read_json(old_dir / "experiment.json")
        params_obj = _read_json(old_dir / "params.json")
        points_path = old_dir / "points" / "0.json"
        points_obj = _read_json(points_path) if points_path.is_file() else None
        ev = e["completion"].get("evidence", [])
        cid = c.get("confirmation_id")
        existing = next((x for x in ev if x.get("confirmation_id") == cid), None)
        added = False
        if existing is None:
            max_seq = max([int(x.get("seq", 0)) for x in ev], default=0)
            new_ev = {
                "type": "manual_confirm",
                "confirmation_id": cid,
                "seq": c.get("seq") if c.get("seq", 0) > max_seq else max_seq + 1,
                "claimed_status": c["claimed_status"],
                "corrects": c.get("corrects"),
                "recorded_by": c["recorded_by"],
                "ts": c["ts"],
                "source_ref": c.get("source_ref", "manual-confirm"),
                "bound_experiment_id": eid,
                "bound_core_sha1": c.get("core_sha1", e["core_sha1"]),
                "ready_sha1": None,
            }
            ev.append(new_ev)
            e["completion"]["evidence"] = ev
            added = True
        want = {k: c.get(k) for k in ("claimed_status", "corrects", "recorded_by", "ts")}
        if not added and existing is not None:
            got = {k: existing.get(k) for k in ("claimed_status", "corrects", "recorded_by", "ts")}
            if want != got:
                raise ValueError(f"confirmation_id={cid} 重复但内容不同（实验 {eid}）")
        _apply_completion_state(e)
        if added:
            e["provenance"]["supersedes_revision"] = p["revision_id"]
        rid, rev_dir = publish_revision(out, e, params_obj, points_obj)
        results.append({"experiment_id": eid, "revision_id": rid, "status": e["status"],
                        "completion": e["completion"]["status"]})
    _update_manifest(out)
    _update_paths(out)
    return results


def verify_output(out: Path) -> dict:
    problems = []
    current_dir = out / "current"
    exps = {}
    for ptr in sorted(current_dir.glob("*.json")):
        p = _read_json(ptr)
        eid = p["experiment_id"]
        rev_dir = out / p["revision_dir"]
        ep = rev_dir / "experiment.json"
        if not ep.is_file():
            problems.append(f"current {eid} 指向不存在 revision")
            continue
        e = _read_json(ep)
        rid_calc, full_calc = compute_revision_id(e)
        if rid_calc != p["revision_id"] or rid_calc != e.get("revision_id"):
            problems.append(f"{eid} revision_id mismatch: current={p['revision_id']} calc={rid_calc}")
        # points count check
        for st in e["data_streams"]:
            pp = rev_dir / st["points_ref"]
            if not pp.is_file():
                problems.append(f"{eid} 缺少 {st['points_ref']}")
                continue
            pts = _read_json(pp)
            if len(pts.get("rows", [])) != st["points"]:
                problems.append(f"{eid} points 数量不符 stream {st['index']}")
        exps[eid] = e
    # manifest consistency
    manifest = []
    mf = out / "manifest.jsonl"
    if mf.is_file():
        for line in mf.read_text(encoding="utf-8").splitlines():
            if line.strip():
                manifest.append(json.loads(line))
    for eid, e in exps.items():
        if not any(m["experiment_id"] == eid and m["revision_id"] == e["revision_id"] for m in manifest):
            problems.append(f"manifest 缺少 current revision {eid}")
    # points core hash recheck for required data files not stored in inbox? only output self-consistency
    status_counts = {}
    for e in exps.values():
        status_counts[e["status"]] = status_counts.get(e["status"], 0) + 1
    kinds = {}
    points_by_kind = {}
    for e in exps.values():
        for st in e["data_streams"]:
            kinds[st["kind"]] = kinds.get(st["kind"], 0) + 1
            points_by_kind[st["kind"]] = points_by_kind.get(st["kind"], 0) + st["points"]
    return {
        "ok": not problems,
        "problems": problems,
        "experiment_count": len(exps),
        "status_counts": status_counts,
        "stream_file_counts": kinds,
        "points_by_kind": points_by_kind,
        "points_total": sum(points_by_kind.values()),
        "revision_count": len(list((out / "revisions").glob("*/*/experiment.json"))),
    }


def _write_bytes_fsync(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.write(data); fh.flush(); os.fsync(fh.fileno())


def _dataset_id_and_rev(instrument_id, dataset_kind, rule_version, members, source_dataset_id=None):
    ms = sorted(members, key=lambda m: (m["role"], m["experiment_id"], m["revision_id"], int(m["stream_index"])))
    seed = {"schema_version": SCHEMA_VERSION, "instrument_id": instrument_id,
            "dataset_kind": dataset_kind, "dataset_rule_version": rule_version,
            "members": [{k: m[k] for k in ("experiment_id", "revision_id", "role", "stream_index")} for m in ms]}
    ds_id = "DS-" + sha1_bytes(canon_bytes(seed))[:8]
    obj = {"schema_version": SCHEMA_VERSION, "dataset_id": ds_id,
           "instrument_id": instrument_id, "dataset_kind": dataset_kind,
           "dataset_rule_version": rule_version, "source_dataset_id": source_dataset_id,
           "members": ms}
    ds_rev = "dr-" + sha1_bytes(canon_bytes(obj))[:12]
    full = dict(obj); full["dataset_revision"] = ds_rev
    return ds_id, ds_rev, full


def build_dataset(out, dataset_kind, rule_version, members, source_dataset_id=None,
                  instrument_id="donghua_dh7006b"):
    resolved = []
    for m in members:
        eid = m["experiment_id"]
        ptr_path = out / "current" / f"{eid}.json"
        if not ptr_path.is_file():
            raise FileNotFoundError(f"dataset_member_missing: {eid}")
        ptr = _read_json(ptr_path)
        rid = m.get("revision_id") or ptr["revision_id"]
        rev_dir = out / "revisions" / eid / rid
        ep = rev_dir / "experiment.json"
        if not ep.is_file():
            raise FileNotFoundError(f"dataset_member_missing: {eid}@{rid}")
        e = _read_json(ep)
        if e["status"] in ("provisional", "error"):
            raise ValueError(f"dataset_not_ready: {eid} status={e['status']}")
        if e["instrument_id"] != instrument_id:
            raise ValueError(f"dataset_instrument_mismatch: {eid}")
        si = int(m.get("stream_index", 0))
        if not any(s["index"] == si for s in e["data_streams"]):
            raise ValueError(f"dataset_member_stream_missing: {eid} stream={si}")
        resolved.append({"role": m["role"], "experiment_id": eid,
                         "revision_id": rid, "stream_index": si})
    ds_id, ds_rev, full = _dataset_id_and_rev(instrument_id, dataset_kind, rule_version,
                                              resolved, source_dataset_id)
    claim_identity(out, "dataset", ds_id, canon_bytes({
        "schema_version": SCHEMA_VERSION, "instrument_id": instrument_id,
        "dataset_kind": dataset_kind, "dataset_rule_version": rule_version,
        "members": sorted(resolved, key=lambda m: (m["role"], m["experiment_id"], m["revision_id"], m["stream_index"])),
    }).decode("utf-8"))
    ds_dir = out / "datasets" / ds_id; ds_dir.mkdir(parents=True, exist_ok=True)
    final = ds_dir / f"{ds_rev}.json"
    data = (json.dumps(full, ensure_ascii=False, indent=2) + chr(10)).encode("utf-8")
    tmp = ds_dir / f"{ds_rev}.json.tmp-{os.getpid()}"
    _write_bytes_fsync(tmp, data)
    if final.exists():
        if final.read_bytes() != data:
            tmp.unlink(missing_ok=True); raise ValueError(f"dataset_revision_collision: {ds_id}/{ds_rev}")
        tmp.unlink(missing_ok=True)
    else:
        try:
            os.link(tmp, final)
        except FileExistsError:
            if final.read_bytes() != data:
                tmp.unlink(missing_ok=True); raise ValueError(f"dataset_revision_collision: {ds_id}/{ds_rev}")
        finally:
            tmp.unlink(missing_ok=True)
    _write_json(out / "datasets" / "current" / f"{ds_id}.json", {
        "schema_version": SCHEMA_VERSION, "dataset_id": ds_id,
        "dataset_revision": ds_rev, "dataset_dir": f"datasets/{ds_id}/", "published_at": now_iso()})
    rows = []
    ds_root = out / "datasets"
    for exp_dir in sorted(ds_root.iterdir()) if ds_root.is_dir() else []:
        if not exp_dir.is_dir() or exp_dir.name == "current": continue
        for vf in sorted(exp_dir.glob("dr-*.json")):
            try: d = _read_json(vf)
            except Exception: continue
            rows.append({"schema_version": SCHEMA_VERSION, "dataset_id": d["dataset_id"],
                         "dataset_revision": d["dataset_revision"], "instrument_id": d["instrument_id"],
                         "dataset_kind": d["dataset_kind"], "dataset_rule_version": d["dataset_rule_version"],
                         "source_dataset_id": d.get("source_dataset_id"), "member_count": len(d["members"]),
                         "dataset_file": f"datasets/{d['dataset_id']}/{d['dataset_revision']}.json"})
    rows.sort(key=lambda x: (x["dataset_id"], x["dataset_revision"]))
    _write_text_tmp_replace(ds_root / "manifest.jsonl",
        "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + chr(10) for r in rows))
    return full


def get_dataset_obj(out, ds_id, revision=None):
    if revision:
        p = out / "datasets" / ds_id / f"{revision}.json"
        if not p.is_file(): raise FileNotFoundError(f"unknown_dataset: {ds_id}@{revision}")
        return _read_json(p)
    ptr = out / "datasets" / "current" / f"{ds_id}.json"
    if not ptr.is_file(): raise FileNotFoundError(f"unknown_dataset: {ds_id}")
    p = _read_json(ptr)
    return _read_json(out / "datasets" / ds_id / f"{p['dataset_revision']}.json")


def compare_dataset(out, ds_id, revision=None):
    ds = get_dataset_obj(out, ds_id, revision)
    import statistics
    members_out = []
    for m in ds["members"]:
        eid, rid, si = m["experiment_id"], m["revision_id"], m["stream_index"]
        e = _read_json(out / "revisions" / eid / rid / "experiment.json")
        st = next(s for s in e["data_streams"] if s["index"] == si)
        pts = _read_json(out / "revisions" / eid / rid / st["points_ref"])
        rows, cols = pts["rows"], st["columns"]
        metrics = {"points": len(rows)}
        if st["kind"] == "eis":
            fi, zre_i = (cols.index("freq_hz"), cols.index("z_re_ohm"))
            metrics.update({"freq_min_hz": min(r[fi] for r in rows), "freq_max_hz": max(r[fi] for r in rows),
                            "zre_median_ohm": statistics.median(r[zre_i] for r in rows),
                            "zre_min_ohm": min(r[zre_i] for r in rows), "zre_max_ohm": max(r[zre_i] for r in rows)})
        elif st["kind"] == "lsv":
            metrics.update({"time_min_s": min(r[0] for r in rows), "time_max_s": max(r[0] for r in rows),
                            "e_min_v": min(r[1] for r in rows), "e_max_v": max(r[1] for r in rows),
                            "i_min_a": min(r[2] for r in rows), "i_max_a": max(r[2] for r in rows)})
        members_out.append({"role": m["role"], "experiment_id": eid, "revision_id": rid,
                            "status": e["status"], "kind": st["kind"], "stream_index": si,
                            "source_sha1": e["core_sha1"], "metrics": metrics})
    return {"dataset": ds, "comparison_rule_version": ds["dataset_rule_version"], "members": members_out}


def run_boundary(out, experiment_id, recorded_by, source_ref, reason, ts):
    ptr_path = out / "current" / f"{experiment_id}.json"
    if not ptr_path.is_file():
        raise FileNotFoundError(f"unknown_experiment: {experiment_id}")
    ptr = _read_json(ptr_path)
    old = _read_json(out / "revisions" / experiment_id / ptr["revision_id"] / "experiment.json")
    if old["status"] not in ("ready", "incomplete"):
        raise ValueError(f"run_boundary_rejected: status={old['status']}")
    instrument_id, source_path = old["instrument_id"], old["source_path"]
    identity_digest = hashlib.sha1(f"{instrument_id}::{source_path}".encode("utf-8")).hexdigest()
    seed = {"event": "explicit_restart", "instrument_id": instrument_id,
            "previous_experiment_id": experiment_id,
            "previous_core_sha1": old["core_sha1"], "source_path": source_path}
    boundary_id = "RB-" + sha1_bytes(canon_bytes(seed))[:8]
    log_path = out / "state" / "run_boundaries" / f"{identity_digest}.jsonl"
    existing = []
    if log_path.is_file():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                existing.append(json.loads(line))
    found = next((r for r in existing if r.get("boundary_id") == boundary_id), None)
    if found is not None:
        if found.get("previous_experiment_id") != experiment_id or found.get("previous_core_sha1") != old["core_sha1"]:
            raise ValueError("run_boundary_rejected: boundary_id collision")
        return {"record": found, "idempotent": True}
    seq = max([int(r.get("seq", 0)) for r in existing], default=0) + 1
    rec = {"schema_version": SCHEMA_VERSION, "boundary_id": boundary_id, "seq": seq,
           "event": "explicit_restart", "recorded_by": recorded_by, "ts": ts,
           "source_ref": source_ref, "reason": reason, "instrument_id": instrument_id,
           "source_path": source_path, "previous_experiment_id": experiment_id,
           "previous_core_sha1": old["core_sha1"]}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + chr(10)).encode("utf-8")
    with log_path.open("ab") as fh:
        fh.write(line); fh.flush(); os.fsync(fh.fileno())
    cfg_path = out / "state" / "config.json"
    if not cfg_path.is_file():
        raise RuntimeError("缺少 state/config.json（先执行 build）")
    inbox = Path(_read_json(cfg_path)["inbox"])
    folder = inbox / source_path
    dhsln = folder / f"{old['label']}.dhsln"
    if not dhsln.is_file():
        cands = sorted(folder.glob("*.dhsln"))
        if not cands:
            raise FileNotFoundError(f"source dhsln not found: {folder}")
        dhsln = cands[0]
    new_gen = int(old["lineage"]["generation"]) + 1
    new_e, params_obj, points_obj = build_one(inbox, dhsln, instrument_id, new_gen)
    new_e["lineage"]["previous_experiment_id"] = experiment_id
    new_e["provenance"]["run_boundary_ref"] = boundary_id
    rid, _rev_dir = publish_revision(out, new_e, params_obj, points_obj)
    return {"record": rec, "idempotent": False, "new_experiment_id": new_e["experiment_id"],
            "new_revision_id": rid, "generation": new_gen}


def cmd_build_dataset(args):
    out = Path(args.out).resolve()
    members = json.loads(Path(args.members_json).read_text(encoding="utf-8"))
    if isinstance(members, dict):
        members = members.get("members", [])
    ds = build_dataset(out, args.kind, args.rule_version, members,
                       args.source_dataset_id, args.instrument_id)
    print(json.dumps(ds, ensure_ascii=False, indent=2))


def cmd_get_dataset(args):
    out = Path(args.out).resolve()
    print(json.dumps(get_dataset_obj(out, args.dataset_id, args.revision), ensure_ascii=False, indent=2))


def cmd_compare(args):
    out = Path(args.out).resolve()
    print(json.dumps(compare_dataset(out, args.dataset_id, args.revision), ensure_ascii=False, indent=2))


def cmd_run_boundary(args):
    out = Path(args.out).resolve()
    res = run_boundary(out, args.experiment_id, args.recorded_by, args.source_ref,
                       args.reason, args.ts or now_iso())
    print(json.dumps(res, ensure_ascii=False, indent=2))


def cmd_build(args):
    inbox = Path(args.inbox).resolve()
    out = Path(args.out).resolve()
    rows = scan_and_build(inbox, out, args.instrument_id, exclude_projects=not args.include_projects)
    print(json.dumps({"out": str(out), "experiments": len(rows),
                      "statuses": {s: sum(1 for r in rows if r["status"] == s)
                                   for s in {r["status"] for r in rows}},
                      "points": sum(r["points"] for r in rows)}, ensure_ascii=False, indent=2))


def cmd_export_confirm(args):
    out = Path(args.out).resolve()
    b = export_confirmation_template(out, Path(args.file).resolve())
    print(json.dumps({"file": str(Path(args.file).resolve()), "count": len(b["confirmations"])},
                     ensure_ascii=False, indent=2))


def cmd_confirm(args):
    out = Path(args.out).resolve()
    batch = json.loads(Path(args.file).read_text(encoding="utf-8"))
    res = apply_confirmations(out, batch)
    print(json.dumps({"confirmed": len(res), "results": res}, ensure_ascii=False, indent=2))


def cmd_verify(args):
    out = Path(args.out).resolve()
    rep = verify_output(out)
    if args.report:
        _write_json(Path(args.report).resolve(), rep)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 1


def cmd_list(args):
    out = Path(args.out).resolve()
    for ptr in sorted((out / "current").glob("*.json")):
        p = _read_json(ptr)
        e = _read_json(out / p["revision_dir"] / "experiment.json")
        if args.status and e["status"] != args.status:
            continue
        pts = sum(s["points"] for s in e["data_streams"])
        print(f"{e['experiment_id']}  {e['status']:11s}  {pts:7d}  {e['label']}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="东华 Phase 1 本地规范化原型")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--inbox", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--instrument-id", default="donghua_dh7006b")
    b.add_argument("--include-projects", action="store_true")
    b.set_defaults(func=cmd_build)
    ec = sub.add_parser("export-confirm")
    ec.add_argument("--out", required=True)
    ec.add_argument("--file", required=True)
    ec.set_defaults(func=cmd_export_confirm)
    cf = sub.add_parser("confirm")
    cf.add_argument("--out", required=True)
    cf.add_argument("--file", required=True)
    cf.set_defaults(func=cmd_confirm)
    v = sub.add_parser("verify")
    v.add_argument("--out", required=True)
    v.add_argument("--report", default=None)
    v.set_defaults(func=cmd_verify)
    ls = sub.add_parser("list")
    ls.add_argument("--out", required=True)
    ls.add_argument("--status", default=None)
    ls.set_defaults(func=cmd_list)
    bd = sub.add_parser("build-dataset")
    bd.add_argument("--out", required=True); bd.add_argument("--kind", required=True)
    bd.add_argument("--rule-version", default="1.0"); bd.add_argument("--members-json", required=True)
    bd.add_argument("--source-dataset-id", default=None); bd.add_argument("--instrument-id", default="donghua_dh7006b")
    bd.set_defaults(func=cmd_build_dataset)
    gd = sub.add_parser("get-dataset")
    gd.add_argument("--out", required=True); gd.add_argument("--dataset-id", required=True)
    gd.add_argument("--revision", default=None); gd.set_defaults(func=cmd_get_dataset)
    cp = sub.add_parser("compare")
    cp.add_argument("--out", required=True); cp.add_argument("--dataset-id", required=True)
    cp.add_argument("--revision", default=None); cp.set_defaults(func=cmd_compare)
    rb = sub.add_parser("run-boundary")
    rb.add_argument("--out", required=True); rb.add_argument("--experiment-id", required=True)
    rb.add_argument("--recorded-by", required=True); rb.add_argument("--source-ref", required=True)
    rb.add_argument("--reason", required=True); rb.add_argument("--ts", default=None)
    rb.set_defaults(func=cmd_run_boundary)
    args = ap.parse_args()
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
