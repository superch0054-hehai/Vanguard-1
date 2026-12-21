#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 Phase 1 原型自检：只读 outputs/outbox_fusion 并验证契约关键不变量。"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dh_phase1_local as core  # noqa: E402


def load_current(out: Path):
    rows = []
    for ptr in sorted((out / "current").glob("*.json")):
        p = json.loads(ptr.read_text(encoding="utf-8"))
        e = json.loads((out / p["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        rows.append((p, e, out / p["revision_dir"]))
    return rows


def unit_arbitration_tests():
    """在内存中验证完成证据仲裁/更正，不写文件。"""
    e = {"experiment_id": "DH-test", "core_sha1": "abc", "status": "provisional",
         "data_streams": [{"points": 10, "coverage": {"complete": True}}],
         "files": [], "completion": {"status": "not_confirmed", "evidence": [],
                                      "confirmed_by": None, "confirmed_at": None},
         "quality": {"status": "provisional", "reasons": [], "conflicts": [],
                     "checks": {"completion_evidence": False}},
         "provenance": {"confirmation": {"confirmed_by": None, "confirmed_at": None}}}
    ev = lambda cid, seq, claim, corrects=None: {
        "type": "manual_confirm", "confirmation_id": cid, "seq": seq,
        "claimed_status": claim, "corrects": corrects, "recorded_by": "tester",
        "ts": "2026-12-21T00:00:00+08:00", "source_ref": "unit-test",
        "bound_experiment_id": "DH-test", "bound_core_sha1": "abc", "ready_sha1": None}
    e["completion"]["evidence"] = [ev("C-1", 1, "completed")]
    core._apply_completion_state(e)
    t1 = e["status"] == "ready" and e["completion"]["status"] == "confirmed"
    e["completion"]["evidence"].append(ev("C-2", 2, "interrupted"))
    core._apply_completion_state(e)
    t2 = e["status"] == "provisional" and e["completion"]["status"] == "conflict"
    e["completion"]["evidence"] = [ev("C-1", 1, "completed"), ev("C-2", 2, "interrupted", "C-1")]
    core._apply_completion_state(e)
    t3 = e["status"] == "incomplete" and e["completion"]["status"] == "interrupted"
    e["completion"]["evidence"] = [ev("C-1", 1, "completed")]
    e["core_sha1"] = "changed"
    core._apply_completion_state(e)
    t4 = e["status"] == "provisional"
    return {"ready_from_completed": t1, "conflict_on_opposing": t2,
            "correction_effective": t3, "core_change_unbinds": t4}


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Phase 1 原型输出自检")
    ap.add_argument("out", nargs="?", default=str(HERE / "outputs" / "outbox_fusion"))
    ap.add_argument("--inbox", default=None,
                    help="原始实验根目录（可选，用于 run_boundary 临时测试；缺省按原型相对位置查找）")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    rows = load_current(out)
    problems = []
    status_counts = Counter()
    kinds = Counter()
    points_by_kind = Counter()
    ids = {}
    for p, e, rev_dir in rows:
        status_counts[e["status"]] += 1
        eid = e["experiment_id"]
        ids[eid] = e
        calc, _ = core.compute_revision_id(e)
        if calc != e["revision_id"] or calc != p["revision_id"]:
            problems.append(f"{eid}: revision_id mismatch")
        # ID 可复算
        eid_calc = "DH-" + core.hashlib.sha1(
            f"{e['instrument_id']}::{e['source_path']}#g{e['lineage']['generation']}".encode("utf-8")
        ).hexdigest()[:8]
        if eid_calc != eid:
            problems.append(f"{eid}: experiment_id mismatch (calc {eid_calc})")
        for st in e["data_streams"]:
            kinds[st["kind"]] += 1
            points_by_kind[st["kind"]] += st["points"]
            pp = rev_dir / st["points_ref"]
            if not pp.is_file():
                problems.append(f"{eid}: missing points file")
            else:
                pts = json.loads(pp.read_text(encoding="utf-8"))
                if len(pts.get("rows", [])) != st["points"]:
                    problems.append(f"{eid}: point row count mismatch")
        if e["completion"]["evidence"]:
            for x in e["completion"]["evidence"]:
                if x.get("bound_experiment_id") != eid or x.get("bound_core_sha1") != e["core_sha1"]:
                    problems.append(f"{eid}: unbound evidence remains")
        # core/content sha1 在示例样本上核对
        if eid == "DH-47a99787":
            if e["content_sha1"] != "ce89a60c6452d1c588a745d31569ce2a33418195":
                problems.append("sample A content_sha1 mismatch")
            if e["core_sha1"] != "4d74180eeed98633d2ea096a3b6a7b598ce82b55":
                problems.append("sample A core_sha1 mismatch")
            if e["revision_id"] != "r-2658995f7fdd" and not (rev_dir.name == "r-2658995f7fdd"):
                # 当前若已确认，revision 为确认版本；只要历史 provisional 存在即可
                if not (out / "revisions" / eid / "r-2658995f7fdd" / "experiment.json").is_file():
                    problems.append("sample A provisional revision r-2658995f7fdd missing")
        if eid == "DH-6f1a4f63":
            if e["content_sha1"] != "013c583b0c5ecb44d4cc2ba387d25d13fc8bd0bb":
                problems.append("empty run content_sha1 mismatch")
            if e["core_sha1"] != "875da32242fddc9fcb114909a1cf338337e06db6":
                problems.append("empty run core_sha1 mismatch")

    manifest = []
    mf = out / "manifest.jsonl"
    if mf.is_file():
        for line in mf.read_text(encoding="utf-8").splitlines():
            if line.strip():
                manifest.append(json.loads(line))
    for p, e, _ in rows:
        if not any(m["experiment_id"] == e["experiment_id"] and m["revision_id"] == e["revision_id"]
                   for m in manifest):
            problems.append(f"{e['experiment_id']}: missing current revision in manifest")
    # 所有历史 revision 也能复算且不可变目录存在
    rev_count = 0
    for exp_dir in sorted((out / "revisions").iterdir()):
        if exp_dir.is_dir() and not exp_dir.name.startswith("."):
            for rev_dir in sorted(exp_dir.iterdir()):
                ep = rev_dir / "experiment.json"
                if ep.is_file():
                    rev_count += 1
                    e = json.loads(ep.read_text(encoding="utf-8"))
                    calc, _ = core.compute_revision_id(e)
                    if calc != e.get("revision_id"):
                        problems.append(f"history {ep}: revision_id mismatch")

    arb = unit_arbitration_tests()
    if not all(arb.values()):
        problems.append(f"arbitration unit tests failed: {arb}")

    # dataset 检查
    ds_info = {}
    ds_cur = out / "datasets" / "current"
    if ds_cur.is_dir():
        for ptr in sorted(ds_cur.glob("*.json")):
            p = json.loads(ptr.read_text(encoding="utf-8"))
            ds_file = out / "datasets" / p["dataset_id"] / f"{p['dataset_revision']}.json"
            if not ds_file.is_file():
                problems.append(f"dataset pointer file missing: {p['dataset_id']}")
                continue
            d = json.loads(ds_file.read_text(encoding="utf-8"))
            dsid, drid, _full = core._dataset_id_and_rev(
                d["instrument_id"], d["dataset_kind"], d["dataset_rule_version"],
                d["members"], d.get("source_dataset_id"))
            if dsid != d["dataset_id"] or drid != d["dataset_revision"]:
                problems.append(f"dataset id/rev mismatch: {d['dataset_id']}")
            try:
                cmp = core.compare_dataset(out, d["dataset_id"])
                ds_info[d["dataset_id"]] = {"revision": d["dataset_revision"],
                                            "members": len(cmp["members"])}
            except Exception as exc:
                problems.append(f"compare_dataset failed: {exc}")

    # identity claims 检查
    claims = 0
    for cf in (out / "state" / "identity_claims").glob("*/*.json") if (out / "state" / "identity_claims").is_dir() else []:
        c = json.loads(cf.read_text(encoding="utf-8"))
        claims += 1
        if core.hashlib.sha256(c["identity_input"].encode("utf-8")).hexdigest() != c["full_digest"]:
            problems.append(f"identity claim digest mismatch: {cf.name}")

    # run_boundary 临时副本测试（不修改正式输出）
    boundary_test = {}
    inbox_root = Path(args.inbox).resolve() if args.inbox else (HERE.parents[1] / "东华测试软件原数据")
    sample_src = inbox_root / "EIS-PBSF/PBSF/2026.9.29/EIS-HC-醚类（STD）-1C-50圈-1"
    if sample_src.is_dir():
        with tempfile.TemporaryDirectory() as td:
            inbox = Path(td) / "inbox"
            exp_dir = inbox / "EIS-PBSF/PBSF/2026.9.29/EIS-HC-醚类（STD）-1C-50圈-1"
            shutil.copytree(sample_src, exp_dir)
            t_out = Path(td) / "out"
            core.scan_and_build(inbox, t_out, "donghua_dh7006b")
            batch = core.export_confirmation_template(t_out, Path(td) / "confirm.json")
            core.apply_confirmations(t_out, batch)
            rb = core.run_boundary(t_out, "DH-47a99787", "tester", "ref-1", "same path restart",
                                   "2026-12-21T18:00:00+08:00")
            rb2 = core.run_boundary(t_out, "DH-47a99787", "tester", "ref-1", "same path restart",
                                    "2026-12-21T18:00:00+08:00")
            ptr = json.loads((t_out / "current" / f"{rb['new_experiment_id']}.json").read_text(encoding="utf-8"))
            ne = json.loads((t_out / ptr["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
            boundary_test = {
                "boundary_id": rb["record"]["boundary_id"],
                "new_experiment_id": rb["new_experiment_id"],
                "generation": ne["lineage"]["generation"],
                "previous_experiment_id": ne["lineage"]["previous_experiment_id"],
                "run_boundary_ref": ne["provenance"].get("run_boundary_ref"),
                "idempotent": bool(rb2.get("idempotent")),
                "verify_ok": core.verify_output(t_out)["ok"],
            }
            if not (boundary_test["generation"] == 1 and boundary_test["previous_experiment_id"] == "DH-47a99787"
                    and boundary_test["run_boundary_ref"] == boundary_test["boundary_id"]
                    and boundary_test["idempotent"] and boundary_test["verify_ok"]):
                problems.append(f"run_boundary test failed: {boundary_test}")

    if not boundary_test:
        boundary_test = {"skipped": "sample inbox not found"}
    report = {
        "ok": not problems,
        "problems": problems,
        "output": str(out),
        "experiment_count": len(rows),
        "status_counts": dict(status_counts),
        "stream_file_counts": dict(kinds),
        "points_by_kind": dict(points_by_kind),
        "points_total": sum(points_by_kind.values()),
        "current_revisions": len(rows),
        "all_revisions": rev_count,
        "sample_ids": {
            "sample_A": {"experiment_id": "DH-47a99787",
                         "provisional_revision": "r-2658995f7fdd",
                         "current_status": ids.get("DH-47a99787", {}).get("status")},
            "empty_run": {"experiment_id": "DH-6f1a4f63",
                          "content_sha1": ids.get("DH-6f1a4f63", {}).get("content_sha1"),
                          "current_status": ids.get("DH-6f1a4f63", {}).get("status")},
        },
        "arbitration_unit_tests": arb,
        "datasets": ds_info,
        "identity_claims": claims,
        "run_boundary_test": boundary_test,
        "manifest_rows": len(manifest),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
