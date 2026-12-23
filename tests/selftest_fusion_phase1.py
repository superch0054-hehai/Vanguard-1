#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华 Phase 1 数据融合原型离线自检（不依赖真实实验数据、盒子或外网）。

    python tests/selftest_fusion_phase1.py
"""
from __future__ import annotations

import json
import re
import struct
import sys
import tempfile
import threading
import time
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
    <MachineId>0</MachineId>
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

        # ② 第二次快照满足 L1 后确认、幂等与仲裁
        rows_l1 = core.scan_and_build(inbox, out, "donghua_dh7006b",
                                      now_ts=time.time() + 60)
        c.ok(rows_l1[0]["status"] == "provisional",
             "仅满足 L1 但无完成证据仍为 provisional")
        cur_l1 = json.loads((out / "current" / f"{eid}.json").read_text(encoding="utf-8"))
        exp_l1 = json.loads((out / cur_l1["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(exp_l1["quality"]["checks"]["l1_stable_45s"] is True,
             "第二次扫描在 >=45s 后 L1 为 true")
        batch = core.export_confirmation_template(out, root / "confirm.json")
        c.ok(batch["confirmations"][0]["claimed_status"] == "completed",
             "有点实验默认确认模板为 completed")
        c.ok(bool(re.match(r"^C-\d{8}-\d{4}$", batch["confirmations"][0]["confirmation_id"])),
             "确认模板日期/ID 动态生成")
        c.ok(not batch["confirmations"][0]["ts"].startswith("2026-12-21T16:40"),
             "确认模板 ts 非硬编码")
        res = core.apply_confirmations(out, batch)
        c.ok(res[0]["status"] == "ready" and res[0]["completion"] == "confirmed",
             "确认完成后状态变为 ready")
        bad_batch = json.loads(json.dumps(batch))
        bad_batch["confirmations"][0]["claimed_status"] = "done"
        n_rev_before_bad = len(list((out / "revisions").glob("*/*/experiment.json")))
        try:
            core.apply_confirmations(out, bad_batch)
            c.ok(False, "非法 claimed_status 应被拒绝")
        except ValueError as exc:
            c.ok("claimed_status" in str(exc), "非法 claimed_status 被拒绝", str(exc))
        c.ok(len(list((out / "revisions").glob("*/*/experiment.json"))) == n_rev_before_bad,
             "非法确认批次不产生半写入")
        ptr_ready = json.loads((out / "current" / f"{eid}.json").read_text(encoding="utf-8"))
        exp_ready = json.loads((out / ptr_ready["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(bool(exp_ready["completion"]["evidence"][0].get("evidence_digest")) and
             exp_ready["completion"]["evidence"][0]["evidence_digest"] ==
             core.evidence_digest(exp_ready["completion"]["evidence"][0]),
             "确认证据保存且可复算 evidence_digest")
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
                         "checks": {"completion_evidence": False, "l1_stable_45s": True,
                                    "l2_pairing": True}},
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
        e["core_sha1"] = "abc"
        bad_ev = ev("C-1", 1, "completed")
        bad_ev["evidence_digest"] = "0" * 64
        e["completion"]["evidence"] = [bad_ev]
        core._apply_completion_state(e)
        c.ok(e["status"] == "provisional" and e["completion"]["status"] == "conflict",
             "evidence_digest 不一致 -> conflict/provisional")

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
                                                  "revision_id": "r-000000000000", "stream_index": 0}])
            c.ok(False, "不存在 revision 应被拒绝")
        except FileNotFoundError as exc:
            c.ok("dataset_member_missing" in str(exc), "不存在成员 revision 被拒绝")
        # ID 白名单/路径穿越拒绝
        for label, fn in [
            ("dataset_id 穿越", lambda: core.get_dataset_obj(out, "../current")),
            ("dataset_revision 穿越", lambda: core.get_dataset_obj(out, ds["dataset_id"], "../x")),
            ("成员 experiment_id 穿越", lambda: core.build_dataset(
                out, "x", "1.0", [{"role": "r", "experiment_id": "../current/x", "stream_index": 0}])),
            ("成员 revision 非法", lambda: core.build_dataset(
                out, "x", "1.0", [{"role": "r", "experiment_id": eid,
                                   "revision_id": "../x", "stream_index": 0}])),
            ("run_boundary id 穿越", lambda: core.run_boundary(
                out, "../x", "tester", "ref", "bad", "2026-12-21T18:00:00+08:00")),
        ]:
            try:
                fn()
                c.ok(False, f"{label} 应被拒绝")
            except ValueError:
                c.ok(True, f"{label} 被拒绝")

        # ④ run_boundary 故障注入后可补建（roll-forward）与幂等
        orig_build_one = core.build_one
        state = {"n": 0}

        def flaky_build_one(*a, **k):
            if state["n"] == 0:
                state["n"] += 1
                raise RuntimeError("injected-build-failure")
            return orig_build_one(*a, **k)

        core.build_one = flaky_build_one
        try:
            try:
                core.run_boundary(out, eid, "tester", "ref-1", "same path restart",
                                  "2026-12-21T18:00:00+08:00")
                c.ok(False, "故障注入应使首次 run_boundary 失败")
            except RuntimeError as exc:
                c.ok("injected-build-failure" in str(exc), "日志提交后建实例失败被暴露")
        finally:
            core.build_one = orig_build_one
        log_files = list((out / "state" / "run_boundaries").glob("*.jsonl"))
        c.ok(len(log_files) == 1 and len(log_files[0].read_text(encoding="utf-8").splitlines()) == 1,
             "首次失败仍保留唯一已提交边界日志")
        rb = core.run_boundary(out, eid, "tester", "ref-1", "same path restart",
                               "2026-12-21T18:00:00+08:00")
        rb_ok = bool(rb["new_experiment_id"] and rb["generation"] == 1)
        c.ok(rb_ok and rb.get("rolled_forward") is True and not rb.get("idempotent"),
             "run_boundary 重试补建缺失目标实例")
        new_p = json.loads((out / "current" / f"{rb['new_experiment_id']}.json").read_text(encoding="utf-8"))
        new_e = json.loads((out / new_p["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(new_e["lineage"]["generation"] == 1 and
             new_e["lineage"]["previous_experiment_id"] == eid and
             new_e["provenance"]["run_boundary_ref"] == rb["record"]["boundary_id"],
             "新实例 lineage/run_boundary_ref 正确")
        c.ok(rb["record"]["seq"] == 1, "重试补建不新增 seq")
        rb2 = core.run_boundary(out, eid, "tester", "ref-1", "same path restart",
                                "2026-12-21T18:00:00+08:00")
        c.ok(rb2.get("idempotent") is True and rb2.get("new_experiment_id") == rb["new_experiment_id"],
             "run_boundary 目标存在后重复提交幂等")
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
            st, miss = _http_get(base, "/experiments/DH-00000000")
            c.ok(st == 404 and miss.get("error") == "unknown_experiment",
                 "适配器未知实验返回 unknown_experiment")
            st, badid = _http_get(base, "/experiments/..%2F..%2Fetc")
            c.ok(st == 400 and badid.get("error") == "invalid_experiment_id",
                 "适配器拒绝路径穿越 experiment_id")
            st, badq = _http_get(base, "/experiments?limit=abc")
            c.ok(st == 400 and badq.get("error") == "invalid_query",
                 "适配器非法查询参数返回 400")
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
        rep = adapter.selftest(out)
        c.ok(rep.get("ok") is True, "适配器 selftest 基于动态样本通过", str(rep.get("problems")))

        # ⑤b .ready 绑定 + instance_change_unconfirmed + run_boundary 放行
        ready_root = root / "ready_case"
        ready_inbox = make_synthetic_inbox(ready_root)
        ready_out = ready_root / "out"
        r1 = core.scan_and_build(ready_inbox, ready_out, "donghua_dh7006b")
        r_eid = r1[0]["experiment_id"]
        rp = json.loads((ready_out / "current" / f"{r_eid}.json").read_text(encoding="utf-8"))
        rexp = json.loads((ready_out / rp["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        ready_file = ready_inbox / "CV-TEST" / "sample" / "sample.ready"
        ready_payload = json.dumps({"experiment_id": r_eid, "core_sha1": rexp["core_sha1"]}).encode("utf-8")
        ready_file.write_bytes(ready_payload)
        r2 = core.scan_and_build(ready_inbox, ready_out, "donghua_dh7006b",
                                 now_ts=time.time() + 60)
        c.ok(r2[0]["status"] == "ready", ".ready 在 L1 达标后绑定并推进为 ready")
        rp2 = json.loads((ready_out / "current" / f"{r_eid}.json").read_text(encoding="utf-8"))
        rexp2 = json.loads((ready_out / rp2["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        dot_ev = rexp2["completion"]["evidence"][0]
        c.ok(dot_ev["type"] == "dot_ready" and dot_ev["claimed_status"] == "completed" and
             dot_ev["ready_sha1"] == core.sha1_bytes(ready_payload) and
             dot_ev["evidence_digest"] == core.evidence_digest(dot_ev),
             ".ready 证据含 ready_sha1 与 evidence_digest")
        # 修改必选 .dat 的 core 内容（仍可解码），触发 instance_change_unconfirmed
        dat_p = ready_inbox / "CV-TEST" / "sample" / "1.dat"
        b = bytearray(dat_p.read_bytes())
        b[-1] ^= 1
        dat_p.write_bytes(bytes(b))
        r3 = core.scan_and_build(ready_inbox, ready_out, "donghua_dh7006b",
                                 now_ts=time.time() + 120)
        rp3 = json.loads((ready_out / "current" / f"{r_eid}.json").read_text(encoding="utf-8"))
        rexp3 = json.loads((ready_out / rp3["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(r3[0]["status"] == "provisional" and
             any(x.get("type") == "instance_change_unconfirmed"
                 for x in rexp3["quality"]["conflicts"]),
             "终态 core 变化触发 instance_change_unconfirmed 并回 provisional")
        rb3 = core.run_boundary(ready_out, r_eid, "tester", "ref-2", "changed source",
                                "2026-12-21T19:00:00+08:00")
        c.ok(bool(rb3.get("new_experiment_id")) and rb3.get("generation") == 1,
             "instance_change_unconfirmed 状态下 run_boundary 被接受")
        c.ok(core.verify_output(ready_out)["ok"], ".ready/改动路径输出 verify 通过")

        # ⑤c 通道错配 -> status=error
        bad_root = root / "bad_channel"
        bad_inbox = make_synthetic_inbox(bad_root)
        bad_dhsln = bad_inbox / "CV-TEST" / "sample" / "sample.dhsln"
        bad_xml = DHSLN_XML.replace("<MachineId>0</MachineId>", "<MachineId>2</MachineId>")
        bad_dhsln.write_text(bad_xml, encoding="utf-8")
        bad_out = bad_root / "out"
        b_rows = core.scan_and_build(bad_inbox, bad_out, "donghua_dh7006b")
        bp = json.loads((bad_out / "current" / f"{b_rows[0]['experiment_id']}.json").read_text(encoding="utf-8"))
        bexp = json.loads((bad_out / bp["revision_dir"] / "experiment.json").read_text(encoding="utf-8"))
        c.ok(b_rows[0]["status"] == "error" and bexp["status"] == "error" and
             bexp["data_streams"] == [] and bexp["channel"]["index0"] == 2,
             "通道错配产出 status=error 且无有效 data_streams")
        c.ok(any(x.get("type") == "channel_mapping_mismatch" and x.get("severity") == "error"
                 for x in bexp["quality"]["conflicts"]),
             "通道错配记录 channel_mapping_mismatch error")

        # ⑤d HTTP 500 不回显内部异常文本
        leak_out = root / "leak_out"
        (leak_out / "current").mkdir(parents=True)
        (leak_out / "revisions" / "DH-00000001" / "r-000000000001").mkdir(parents=True)
        (leak_out / "current" / "DH-00000001.json").write_text(json.dumps({
            "experiment_id": "DH-00000001", "revision_id": "r-000000000001",
            "revision_dir": "revisions/DH-00000001/r-000000000001/"}), encoding="utf-8")
        (leak_out / "revisions" / "DH-00000001" / "r-000000000001" / "experiment.json").write_text(
            json.dumps({"experiment_id": "DH-00000001", "revision_id": "r-000000000001"}),
            encoding="utf-8")
        srv2 = adapter.make_server(leak_out, "127.0.0.1", 0)
        th2 = threading.Thread(target=srv2.serve_forever, daemon=True)
        th2.start()
        base2 = f"http://127.0.0.1:{srv2.server_address[1]}"
        try:
            st, err = _http_get(base2, "/experiments")
            c.ok(st == 500 and err.get("error") == "internal_error" and
                 err.get("message") == "internal server error" and
                 "schema_version" not in json.dumps(err),
                 "HTTP 500 不回显内部异常文本")
        finally:
            srv2.shutdown()
            srv2.server_close()

    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
