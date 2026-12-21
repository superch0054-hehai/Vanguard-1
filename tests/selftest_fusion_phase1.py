#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华 Phase 1 数据融合原型离线自检（不依赖真实实验数据、盒子或外网）。

    python tests/selftest_fusion_phase1.py
"""
from __future__ import annotations

import json
import struct
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

from _bootstrap import TMP, DONGHUA_DIR  # noqa: E402
from selftest_console import Checker  # noqa: E402

FUSION_DIR = DONGHUA_DIR / "fusion_phase1"
if str(FUSION_DIR) not in sys.path:
    sys.path.insert(0, str(FUSION_DIR))

import dh_phase1_local as core  # noqa: E402
import dh_read_adapter as adapter  # noqa: E402


DHSLN_XML = """<?xml version="1.0" encoding="utf-8"?>
<Root Version="1">
  <AnalysisItem>
    <MachineId>2</MachineId>
    <FileName>1</FileName>
  </AnalysisItem>
  <ExperimentParam ExperimentIndex="1">
    <ExperimentInfo>
      <BaseView ExperimentType="158" ExperimentName="循环伏安法(Multiple CV)" DefaultSignals="1" SupportSignals="1" />
      <UIParam ParamName="扫描速率(V/s)" ParamValue="0.1" />
    </ExperimentInfo>
  </ExperimentParam>
</Root>
"""


def make_lsv_dat(path: Path, n_records: int = 10) -> None:
    buf = bytearray(0x2000)
    for i in range(n_records):
        off = 0x400 + i * 142
        tA = 2.0 * i + 0.5
        tB = tA + 0.5
        eA = 1000.0 + i * 50.0
        eB = eA + 10.0
        iA = 1.0 + i * 0.1
        iB = iA + 0.05
        for pos, val in [(0, tA), (25, tB), (50, eA), (54, eB), (58, eA), (62, eB),
                         (66, iA), (70, iB), (90, 100.0), (94, 100.0)]:
            struct.pack_into("<f", buf, off + pos, val)
    path.write_bytes(bytes(buf))


def make_synthetic_inbox(root: Path) -> Path:
    inbox = root / "inbox"
    exp = inbox / "CV-TEST" / "sample"
    exp.mkdir(parents=True)
    (exp / "sample.dhsln").write_text(DHSLN_XML, encoding="utf-8")
    make_lsv_dat(exp / "1.dat")
    (exp / "sample(E,I)_3通道.txt").write_bytes(b"")
    return inbox


def _http_get(base: str, path: str):
    try:
        with urllib.request.urlopen(base + path, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def main() -> int:
    c = Checker()
    with tempfile.TemporaryDirectory(dir=str(TMP)) as td:
        root = Path(td)
        inbox = make_synthetic_inbox(root)
        out = root / "outbox_fusion"

        # ① Phase 1 构建：配对、解码、契约输出、认领
        rows = core.scan_and_build(inbox, out, "donghua_dh7006b")
        c.ok(len(rows) == 1 and rows[0]["status"] == "provisional",
             "合成实验构建为 provisional")
        eid = rows[0]["experiment_id"]
        c.ok(rows[0]["points"] == 20 and rows[0]["kind"] == "lsv",
             "LSV 合成样本解码 10 记录 = 20 点", str(rows[0]))
        ptr = json.loads((out / "current" / f"{eid}.json").read_text(encoding="utf-8"))
        exp = json.loads((out / ptr["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(exp["experiment_id"] == eid and exp["status"] == "provisional",
             "current 指针与 experiment.json 一致")
        provisional_rid = exp["revision_id"]
        rid_calc, _ = core.compute_revision_id(exp)
        c.ok(rid_calc == exp["revision_id"], "revision_id 可按 canonical JSON 复算")
        c.ok((out / "state" / "identity_claims" / "experiment" / f"{eid}.json").is_file(),
             "experiment_id 已写入身份认领")
        c.ok(exp["provenance"]["confirmation"]["confirmed_by"] is None,
             "无确认时 provenance.confirmation 为空")
        c.ok(core.verify_output(out)["ok"], "初始输出 verify 通过")

        # ② 完成确认、幂等与仲裁
        batch = core.export_confirmation_template(out, root / "confirm.json")
        c.ok(batch["confirmations"][0]["claimed_status"] == "completed",
             "有点实验默认确认模板为 completed")
        res = core.apply_confirmations(out, batch)
        c.ok(res[0]["status"] == "ready" and res[0]["completion"] == "confirmed",
             "确认完成后状态变为 ready")
        ptr2 = json.loads((out / "current" / f"{eid}.json").read_text(encoding="utf-8"))
        rev_count = len(list((out / "revisions").glob("*/*/experiment.json")))
        res2 = core.apply_confirmations(out, batch)
        rev_count2 = len(list((out / "revisions").glob("*/*/experiment.json")))
        c.ok(ptr2["revision_id"] == res2[0]["revision_id"] and rev_count2 == rev_count,
             "重复确认重放幂等，不产生新 revision")

        e = {"experiment_id": "DH-test", "core_sha1": "abc", "status": "provisional",
             "data_streams": [{"points": 10, "coverage": {"complete": True}}],
             "files": [], "completion": {"status": "not_confirmed", "evidence": [],
                                          "confirmed_by": None, "confirmed_at": None},
             "quality": {"status": "provisional", "reasons": [], "conflicts": [],
                         "checks": {"completion_evidence": False}},
             "provenance": {"confirmation": {"confirmed_by": None, "confirmed_at": None}}}

        def ev(cid, seq, claim, corrects=None):
            return {"type": "manual_confirm", "confirmation_id": cid, "seq": seq,
                    "claimed_status": claim, "corrects": corrects, "recorded_by": "tester",
                    "ts": "2026-12-21T00:00:00+08:00", "source_ref": "unit-test",
                    "bound_experiment_id": "DH-test", "bound_core_sha1": "abc", "ready_sha1": None}

        e["completion"]["evidence"] = [ev("C-1", 1, "completed")]
        core._apply_completion_state(e)
        c.ok(e["status"] == "ready", "单条 completed 证据 -> ready")
        e["completion"]["evidence"].append(ev("C-2", 2, "interrupted"))
        core._apply_completion_state(e)
        c.ok(e["status"] == "provisional" and e["completion"]["status"] == "conflict",
             "completed/interrupted 并存 -> conflict/provisional")
        e["completion"]["evidence"] = [ev("C-1", 1, "completed"), ev("C-2", 2, "interrupted", "C-1")]
        core._apply_completion_state(e)
        c.ok(e["status"] == "incomplete" and e["completion"]["status"] == "interrupted",
             "corrects 更正链生效 -> interrupted/incomplete")
        e["completion"]["evidence"] = [ev("C-1", 1, "completed")]
        e["core_sha1"] = "changed"
        core._apply_completion_state(e)
        c.ok(e["status"] == "provisional", "core_sha1 变化使旧证据失效")

        # ③ dataset 多版本 / 比较 / provisional 拒绝
        members = [{"role": "test_member", "experiment_id": eid,
                    "revision_id": ptr2["revision_id"], "stream_index": 0}]
        ds = core.build_dataset(out, "std_vs_pbsf_characterization", "1.0", members)
        ds2 = core.build_dataset(out, "std_vs_pbsf_characterization", "1.0", members)
        c.ok(ds["dataset_id"] == ds2["dataset_id"] and
             ds["dataset_revision"] == ds2["dataset_revision"],
             "dataset 同输入幂等（ID/版本稳定）")
        ds_calc, drev_calc, _ = core._dataset_id_and_rev(
            ds["instrument_id"], ds["dataset_kind"], ds["dataset_rule_version"], ds["members"])
        c.ok(ds_calc == ds["dataset_id"] and drev_calc == ds["dataset_revision"],
             "dataset_id/dataset_revision 可按公式复算")
        c.ok((out / "datasets" / "current" / f"{ds['dataset_id']}.json").is_file(),
             "dataset current 指针落盘")
        cmp_obj = core.compare_dataset(out, ds["dataset_id"])
        c.ok(len(cmp_obj["members"]) == 1 and
             cmp_obj["members"][0]["metrics"]["points"] == 20,
             "compare 返回成员摘要指标（20 点）")
        try:
            core.build_dataset(out, "x", "1.0", [{"role": "r", "experiment_id": eid,
                                                  "revision_id": provisional_rid, "stream_index": 0}])
            c.ok(False, "provisional 成员应被 dataset_not_ready 拒绝")
        except (ValueError, FileNotFoundError) as exc:
            c.ok("dataset_" in str(exc), "provisional 成员被拒绝", str(exc))
        # 用错误 revision 验证 missing 拒绝
        try:
            core.build_dataset(out, "x", "1.0", [{"role": "r", "experiment_id": eid,
                                                  "revision_id": "r-notexist", "stream_index": 0}])
            c.ok(False, "不存在 revision 应被拒绝")
        except FileNotFoundError as exc:
            c.ok("dataset_member_missing" in str(exc), "不存在成员 revision 被拒绝")

        # ④ run_boundary generation+1 与幂等
        rb = core.run_boundary(out, eid, "tester", "ref-1", "same path restart",
                               "2026-12-21T18:00:00+08:00")
        rb_ok = bool(rb["new_experiment_id"] and rb["generation"] == 1)
        c.ok(rb_ok and not rb.get("idempotent"), "run_boundary 创建 generation+1 新实例")
        new_p = json.loads((out / "current" / f"{rb['new_experiment_id']}.json").read_text(encoding="utf-8"))
        new_e = json.loads((out / new_p["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(new_e["lineage"]["generation"] == 1 and
             new_e["lineage"]["previous_experiment_id"] == eid and
             new_e["provenance"]["run_boundary_ref"] == rb["record"]["boundary_id"],
             "新实例 lineage/run_boundary_ref 正确")
        rb2 = core.run_boundary(out, eid, "tester", "ref-1", "same path restart",
                                "2026-12-21T18:00:00+08:00")
        c.ok(rb2.get("idempotent") is True, "run_boundary 重复提交幂等")
        c.ok(core.verify_output(out)["ok"], "边界后输出 verify 通过")

        # ⑤ 只读 REST 适配器原型
        srv = adapter.make_server(out, "127.0.0.1", 0)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            st, h = _http_get(base, "/health")
            c.ok(st == 200 and h.get("experiments") == 2, "适配器 /health 返回 2 个实例")
            st, lst = _http_get(base, f"/experiments?status=ready&limit=10")
            c.ok(st == 200 and lst.get("total") == 1, "适配器 /experiments 按状态筛选")
            st, pts = _http_get(base, f"/experiments/{eid}/points?stream=0&offset=0&limit=3")
            c.ok(st == 200 and len(pts.get("rows", [])) == 3 and pts.get("total") == 20,
                 "适配器点分页 limit=3 生效")
            st, bad = _http_get(base, f"/experiments/{eid}/points?stream=0&offset=999&limit=3")
            c.ok(st == 400 and bad.get("error") == "page_out_of_range",
                 "适配器越界分页返回 page_out_of_range")
            st, miss = _http_get(base, "/experiments/DH-notexist")
            c.ok(st == 404 and miss.get("error") == "unknown_experiment",
                 "适配器未知实验返回 unknown_experiment")
            st, gd = _http_get(base, f"/datasets/{ds['dataset_id']}")
            c.ok(st == 200 and gd.get("dataset", {}).get("dataset_id") == ds["dataset_id"],
                 "适配器 dataset 只读接口")
            st, cmp_http = _http_get(base, f"/compare?dataset={ds['dataset_id']}")
            c.ok(st == 200 and len(cmp_http.get("members", [])) == 1,
                 "适配器 compare 只读接口")
            st, stat = _http_get(base, "/status")
            c.ok(st == 200 and stat.get("reason") == "no_status_source",
                 "适配器无日志源时返回 no_status_source")
        finally:
            srv.shutdown()
            srv.server_close()

    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
