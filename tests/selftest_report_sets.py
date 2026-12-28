#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告数据集组自检（A3 / T1-03，纯标准库，临时 data-dir 不污染 runtime/data）。

    python tests/selftest_report_sets.py
    bash scripts/check.sh --only selftest_report_sets.py
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402

import data_contract  # noqa: E402
import donghua_parse as P  # noqa: E402
import donghua_store as S  # noqa: E402
import report_sets as R  # noqa: E402

BAR = "=" * 66
SAMPLE_ROOT = ROOT / "东华测试软件原数据"
LEGACY_CONFIG = ROOT / "donghua" / "datasets" / "pbsf_compare.json"
CLI_SCRIPT = ROOT / "app" / "report_sets.py"
SAMPLE_A_REL = "EIS-PBSF/PBSF/2026.9.29/EIS-HC-醚类（STD）-1C-50圈-1"
EMPTY_RUN_ID = "DH-6f1a4f63"

# 期望映射（本地样本核对点）
EXPECT_CV = {"DH-391ccebc": ("cv", "control"), "DH-c691180b": ("cv", "experimental")}
EXPECT_EIS_SAMPLE = {
    "DH-47a99787": ("eis", "control"),      # STD 1C-50圈-1
    "DH-09d867fa": ("eis", "experimental"), # 1%PBSF 0.1C-1圈-1
}
EXPECT_LSV_SAMPLE = {
    "DH-4cdf4a15": ("lsv", "control"),      # STD 还原-1
    "DH-600995f8": ("lsv", "experimental"), # 1%PBSF 还原-1
    "DH-9fba050a": ("lsv", "experimental"), # 1%PBSF 氧化-1
    "DH-6cbdafaa": ("lsv", "control"),      # STD 氧化-1
}


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.failures = []

    def section(self, title: str) -> None:
        print(BAR)
        print(title)
        print(BAR)

    def ok(self, cond, label: str, extra: str = "") -> bool:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
            return True
        self.failed += 1
        self.failures.append(label)
        print("  FAIL  " + label + ("   <- " + str(extra) if extra else ""))
        return False

    def report(self) -> int:
        print("-" * 66)
        print("通过 %d 项，失败 %d 项" % (self.passed, self.failed))
        if self.failures:
            print("失败列表：")
            for name in self.failures:
                print("  - " + name)
        return 0 if self.failed == 0 else 1


def _neware_fixture(data_dir: Path, specs) -> None:
    """最小新威运行时数据：manifest.jsonl + channel=.../testid=.../progress.json。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for channel, testid, finished, cycles in specs:
        ddir = data_dir / ("channel=%s" % channel) / ("testid=%s" % testid)
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / "progress.json").write_text(json.dumps({
            "testid": testid, "rows_collected": 1, "total_on_device": 1,
            "finished": finished, "updated_at": "2026-12-20T10:00:00",
        }), encoding="utf-8")
        lines.append(json.dumps({
            "key": "%s|%s" % (channel, testid),
            "channel": channel,
            "testid": testid,
            "barcode": "",
            "collected_at": "2026-12-20T10:00:00",
            "upload_complete": finished,
            "dir": str(ddir),
            "soh": {"available": True, "cycle_count": cycles},
        }, ensure_ascii=False))
    with open(data_dir / "manifest.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _all_role_ids(payload: dict) -> list:
    ids = []
    for role in R.DONGHUA_ROLES:
        role_obj = payload.get("roles", {}).get(role, {})
        for group in R.DONGHUA_GROUPS:
            ids.extend(role_obj.get(group) or [])
    return ids


def main() -> int:
    c = Checker()
    if not SAMPLE_ROOT.is_dir():
        print("SKIP 本地样本目录不存在：%s" % SAMPLE_ROOT)
        return 0

    with tempfile.TemporaryDirectory(prefix="dh_report_sets_selftest_") as td:
        tmp = Path(td)
        data_dir = tmp / "data"
        started = time.time()
        results = P.build_all_from_root(SAMPLE_ROOT, data_dir)
        print("  解析 31 实验耗时：%.2fs" % (time.time() - started))
        c.ok(len(results) == 31, "临时 data-dir 建库 31 个实验")

        # ------------------------------------------------------------ ① 草稿
        c.section("① 草稿生成：dh_pbsf_compare（CV2 / EIS16 / LSV12）")
        draft = R.draft_donghua_set(data_dir, LEGACY_CONFIG)
        c.ok(
            draft.get("schema_version") == "report-set/1.0"
            and draft.get("id") == "dh_pbsf_compare"
            and draft.get("device_id") == "donghua_dh7006b"
            and draft.get("name") == "PBSF vs STD 电化学表征集"
            and draft.get("status") == "draft"
            and draft.get("source_config") == "donghua/datasets/pbsf_compare.json",
            "草稿顶层字段符合契约",
            str({k: draft.get(k) for k in ("schema_version", "id", "device_id", "name", "status")}),
        )
        c.ok(
            isinstance(draft.get("updated_at"), str)
            and draft["updated_at"].endswith("+08:00")
            and "T" in draft["updated_at"],
            "updated_at 为带 +08:00 的 ISO 时间",
            str(draft.get("updated_at")),
        )
        c.ok(
            draft.get("groups") == {
                "experimental": {"label": "1 wt% PBSF"},
                "control": {"label": "STD"},
            },
            "groups 标签正确",
            str(draft.get("groups")),
        )
        roles = draft.get("roles", {})
        counts = {}
        for role in R.DONGHUA_ROLES:
            counts[role] = (
                len(roles.get(role, {}).get("experimental", [])),
                len(roles.get(role, {}).get("control", [])),
            )
        c.ok(counts["cv"] == (1, 1), "CV 2 = experimental 1 / control 1", str(counts["cv"]))
        c.ok(counts["eis"] == (8, 8), "EIS 16 = experimental 8 / control 8", str(counts["eis"]))
        c.ok(counts["lsv"] == (6, 6), "LSV 12 = experimental 6 / control 6", str(counts["lsv"]))
        all_ids = _all_role_ids(draft)
        c.ok(len(all_ids) == 30 and len(set(all_ids)) == 30, "共 30 个成员且无重复", str(len(all_ids)))
        c.ok(EMPTY_RUN_ID not in all_ids, "空跑 DH-6f1a4f63 未进入任何角色")
        manifest_rows = S.list_experiments(data_dir)
        ready_ids = {row["experiment_id"] for row in manifest_rows if row["status"] == "ready"}
        c.ok(set(all_ids) == ready_ids, "入组成员 = manifest 全部 30 个 ready 实验（无遗漏/无多余）")
        c.ok(
            all(row.get("types") in (["CV"], ["EIS"], ["LSV"]) for row in manifest_rows
                if row["experiment_id"] in set(all_ids)),
            "入组实验类型均为明确类型（不含 unknown）",
        )
        for eid, (role, group) in list(EXPECT_CV.items()) + list(EXPECT_EIS_SAMPLE.items()) + list(EXPECT_LSV_SAMPLE.items()):
            c.ok(
                eid in roles.get(role, {}).get(group, []),
                "样例映射 %s → %s.%s" % (eid, role, group),
            )
        # 稳定排序：按 label/source_path
        row_map = {row["experiment_id"]: row for row in manifest_rows}
        sorted_ok = True
        for role in R.DONGHUA_ROLES:
            for group in R.DONGHUA_GROUPS:
                ids = roles.get(role, {}).get(group, [])
                keys = [
                    (str(row_map[i].get("label") or ""), str(row_map[i].get("source_path") or ""))
                    for i in ids if i in row_map
                ]
                if keys != sorted(keys):
                    sorted_ok = False
        c.ok(sorted_ok, "各角色×组别成员按 label/source_path 稳定排序")
        draft2 = R.draft_donghua_set(data_dir, LEGACY_CONFIG)
        c.ok(
            draft2.get("roles") == roles
            and draft2.get("params") == draft.get("params")
            and draft2.get("missing") == draft.get("missing")
            and draft2.get("warnings") == draft.get("warnings"),
            "重复生成草稿的映射/参数/缺失/警告一致（确定性）",
        )
        params = draft.get("params", {})
        c.ok(params.get("area_cm2") == 1.0, "params.area_cm2=1.0（来自旧配置）", str(params.get("area_cm2")))
        c.ok(params.get("hc_mg") == 6.78, "params.hc_mg=6.78（来自 CV 实验名 6.78mg）", str(params.get("hc_mg")))
        c.ok(
            params.get("nominal_capacity_mah_g") == 300.0
            and params.get("cv_window_v") == [0.01, 2.0]
            and params.get("cv_rates_mv_s") == [0.1, 0.2, 0.4, 0.6, 0.8, 1.0]
            and params.get("eis_freq_hz") == [0.01, 100000]
            and params.get("eis_amplitude_mv") == 5
            and params.get("lsv_rate_mv_s") == 0.5,
            "params 默认值按 00 §2.6 示例带入",
            str(params),
        )
        c.ok(draft.get("missing") == [] and draft.get("warnings") == [],
             "完整样本无 missing/warnings", str(draft.get("warnings"))[:120])

        # ------------------------------------------------------------ ② 缺成员
        c.section("② 缺成员：删掉一个 EIS 实验 → 列 missing/warnings 不静默补人")
        manifest_path = data_dir / "donghua" / "manifest.jsonl"
        orig_manifest = manifest_path.read_bytes()
        kept_lines = []
        removed = 0
        for line in orig_manifest.decode("utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("experiment_id") == "DH-47a99787":
                removed += 1
                continue
            kept_lines.append(line)
        c.ok(removed == 1, "从 manifest 移除 DH-47a99787 一行")
        with open(manifest_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(kept_lines) + "\n")
        draft_missing = R.draft_donghua_set(data_dir, LEGACY_CONFIG)
        roles_m = draft_missing.get("roles", {})
        c.ok(
            len(roles_m["eis"]["experimental"]) == 8 and len(roles_m["eis"]["control"]) == 7
            and len(_all_role_ids(draft_missing)) == 29,
            "EIS 少 1 个（15），总成员 29，其余不变",
            str({k: (len(v["experimental"]), len(v["control"])) for k, v in roles_m.items()}),
        )
        c.ok("DH-47a99787" not in _all_role_ids(draft_missing), "缺失 id 未入组")
        missing_eis = [
            item for item in draft_missing.get("missing", [])
            if isinstance(item, dict) and item.get("role") == "eis"
            and item.get("reason") == "not_found"
        ]
        c.ok(
            any(item.get("experiment") == "EIS-HC-醚类（STD）-1C-50圈-1" for item in missing_eis),
            "missing 指出具体缺失实验名",
            str(draft_missing.get("missing")),
        )
        c.ok(
            any("EIS" in str(w) and ("16" in str(w) or "15" in str(w))
                for w in draft_missing.get("warnings", [])),
            "warnings 记 EIS 成员数与期望不一致",
            str(draft_missing.get("warnings")),
        )
        manifest_path.write_bytes(orig_manifest)
        draft_restored = R.draft_donghua_set(data_dir, LEGACY_CONFIG)
        c.ok(
            len(_all_role_ids(draft_restored)) == 30
            and draft_restored.get("missing") == []
            and draft_restored.get("warnings") == [],
            "恢复 manifest 后草稿回到 30 成员且无缺失",
        )

        # ------------------------------------------------------------ ③ draft / 保存 / 读取
        c.section("③ draft 不可用于报告；保存/读取/哈希/幂等")
        ok, msg, resolved = R.validate_set(data_dir, draft)
        c.ok(
            ok is False and "draft" in msg and "confirmed" in msg and resolved is None,
            "validate_set 对草案 payload 返回 ok=False 并说明需 confirmed",
            msg,
        )
        saved_draft = R.save_set(data_dir, draft)
        set_path = data_dir / "report_sets" / "dh_pbsf_compare.json"
        raw = set_path.read_bytes()
        c.ok(
            raw.endswith(b"\n") and b"\r\n" not in raw and not raw.startswith(b"\xef\xbb\xbf"),
            "落盘 JSON：UTF-8 无 BOM、LF、末尾换行",
        )
        text = raw.decode("utf-8")
        c.ok(
            '\n  "schema_version": "report-set/1.0"' in text
            and "PBSF vs STD 电化学表征集" in text,
            "JSON 缩进 2 且 ensure_ascii=False（中文原样）",
        )
        c.ok(saved_draft.get("status") == "draft", "保存后仍为 draft（不自动 confirmed）")
        loaded_draft = R.get_set(data_dir, "dh_pbsf_compare")
        c.ok(loaded_draft == saved_draft, "get_set 读回字段与 save_set 一致")
        ok, msg, resolved = R.validate_set(data_dir, "dh_pbsf_compare")
        c.ok(
            ok is False and "draft" in msg and resolved is None,
            "已保存的 draft 仍不可用于报告",
            msg,
        )
        listed_dh = R.list_sets(data_dir, R.DONGHUA_DEVICE_ID)
        c.ok(
            len(listed_dh) == 1 and listed_dh[0]["id"] == "dh_pbsf_compare",
            "list_sets(device_id=donghua_dh7006b) 列出草稿",
        )
        c.ok(R.list_sets(data_dir, "neware_bts_188") == [], "list_sets 按 device_id 过滤（不含新威）")

        p1 = {"b": 2, "a": [1, {"y": 1, "x": 2}]}
        p2 = {"a": [1, {"x": 2, "y": 1}], "b": 2}
        expected_hash = hashlib.sha256(
            json.dumps(p1, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        c.ok(
            R.set_sha256(p1) == R.set_sha256(p2) == expected_hash and len(expected_hash) == 64,
            "set_sha256 对 key 顺序稳定且为 canonical JSON 的 sha256",
        )
        c.ok(
            R.set_sha256({"x": "醚类"})
            == hashlib.sha256('{"x":"醚类"}'.encode("utf-8")).hexdigest(),
            "set_sha256 使用 ensure_ascii=False（中文不转义）",
        )

        confirmed = copy.deepcopy(draft)
        confirmed["status"] = "confirmed"
        confirmed["updated_at"] = "2026-12-28T00:00:00+08:00"
        confirmed.pop("missing", None)
        confirmed.pop("warnings", None)
        saved_confirmed = R.save_set(data_dir, confirmed)
        c.ok(saved_confirmed == confirmed, "confirmed 保存返回与提交一致")
        got_confirmed = R.get_set(data_dir, "dh_pbsf_compare")
        c.ok(got_confirmed == confirmed, "get_set 读回 confirmed 字段一致")
        bytes_conf = set_path.read_bytes()
        saved_again = R.save_set(data_dir, confirmed)
        c.ok(
            saved_again == confirmed and set_path.read_bytes() == bytes_conf,
            "同一 confirmed payload 重复保存字节幂等",
        )
        ok, msg, resolved = R.validate_set(data_dir, "dh_pbsf_compare")
        c.ok(
            ok is True and "校验通过" in msg and isinstance(resolved, dict),
            "confirmed 通过 validate_set",
            msg,
        )
        if isinstance(resolved, dict):
            c.ok(
                resolved.get("sha256") == R.set_sha256(confirmed)
                and resolved.get("set_id") == "dh_pbsf_compare"
                and resolved.get("device_id") == R.DONGHUA_DEVICE_ID,
                "resolved 带 set_sha256 / set_id / device_id",
            )
            res_roles = resolved.get("roles", {})
            c.ok(
                len(res_roles.get("cv", {}).get("experimental", [])) == 1
                and len(res_roles.get("eis", {}).get("control", [])) == 8
                and len(res_roles.get("lsv", {}).get("experimental", [])) == 6,
                "resolved.roles 展开 CV2/EIS16/LSV12",
            )
            sample_item = next(
                (item for item in res_roles.get("eis", {}).get("control", [])
                 if item.get("experiment_id") == "DH-47a99787"),
                None,
            )
            exp_a = S.get_experiment(data_dir, "DH-47a99787")
            c.ok(
                isinstance(sample_item, dict)
                and sample_item.get("label") == "EIS-HC-醚类（STD）-1C-50圈-1"
                and sample_item.get("types") == ["EIS"]
                and sample_item.get("status") == "ready"
                and sample_item.get("points") == 68
                and sample_item.get("revision_id") == (exp_a or {}).get("revision_id")
                and sample_item.get("role") == "eis"
                and sample_item.get("group") == "control",
                "resolved 成员详情含 experiment_id/label/types/status/points/revision_id",
                str(sample_item),
            )
            c.ok(resolved.get("unfinished") == [], "全部 ready 时 resolved.unfinished 为空")
        c.ok(
            R.get_set(data_dir, "../dh_pbsf_compare") is None
            and R.get_set(data_dir, "no_such_set") is None,
            "get_set 对非法/不存在 set_id 返回 None",
        )

        # ------------------------------------------------------------ ④ 校验分支
        c.section("④ 组校验分支：provisional / incomplete / 成员不存在 / 类型不符 / 缺角色")
        prov_src = tmp / "prov_src" / "EIS-PROV-1"
        shutil.copytree(SAMPLE_ROOT / SAMPLE_A_REL, prov_src)
        prov_exp = P.build_experiment(
            prov_src, rel_path="PROV/EIS-PROV-1", data_dir=data_dir, stability_ok=False
        )
        prov_id = prov_exp["experiment_id"]
        c.ok(
            prov_exp.get("status") == "provisional" and "EIS" in prov_exp.get("types", []),
            "构造 provisional EIS 实验",
            "%s %s" % (prov_exp.get("status"), prov_exp.get("types")),
        )
        prov_payload = copy.deepcopy(confirmed)
        prov_payload["roles"]["eis"]["experimental"] = (
            [prov_id] + prov_payload["roles"]["eis"]["experimental"][1:]
        )
        ok, msg, resolved = R.validate_set(data_dir, prov_payload)
        c.ok(
            ok is False and "provisional" in msg and "需确认" in msg
            and prov_id in msg and resolved is None,
            "provisional 默认拒绝并指出成员",
            msg,
        )
        ok_u, msg_u, resolved_u = R.validate_set(
            data_dir, prov_payload, allow_unfinished=True
        )
        c.ok(
            ok_u is True and isinstance(resolved_u, dict)
            and prov_id in (resolved_u.get("unfinished") or []),
            "provisional + allow_unfinished=True 通过并标 unfinished",
            msg_u,
        )
        prov_item = next(
            (item for item in resolved_u.get("roles", {}).get("eis", {}).get("experimental", [])
             if item.get("experiment_id") == prov_id),
            None,
        ) if isinstance(resolved_u, dict) else None
        c.ok(
            isinstance(prov_item, dict) and prov_item.get("status") == "provisional",
            "resolved 保留 provisional 成员详情",
        )

        inc_payload = copy.deepcopy(confirmed)
        inc_payload["roles"]["lsv"]["control"] = (
            [EMPTY_RUN_ID] + inc_payload["roles"]["lsv"]["control"][1:]
        )
        ok, msg, _ = R.validate_set(data_dir, inc_payload)
        c.ok(
            ok is False and EMPTY_RUN_ID in msg and "incomplete" in msg,
            "incomplete 成员被拒并指出 id",
            msg,
        )
        ok, msg, _ = R.validate_set(data_dir, inc_payload, allow_unfinished=True)
        c.ok(
            ok is False and EMPTY_RUN_ID in msg,
            "incomplete 即使 allow_unfinished=True 也拒绝",
            msg,
        )

        miss_payload = copy.deepcopy(confirmed)
        miss_payload["roles"]["cv"]["control"] = ["DH-00000000"]
        ok, msg, _ = R.validate_set(data_dir, miss_payload)
        c.ok(
            ok is False and "DH-00000000" in msg and "不存在" in msg,
            "成员不存在指出具体 id",
            msg,
        )

        type_payload = copy.deepcopy(confirmed)
        type_payload["roles"]["cv"]["control"] = ["DH-47a99787"]
        ok, msg, _ = R.validate_set(data_dir, type_payload)
        c.ok(
            ok is False and "DH-47a99787" in msg and "类型" in msg,
            "成员类型与角色不符被拒",
            msg,
        )

        no_role_payload = copy.deepcopy(confirmed)
        del no_role_payload["roles"]["lsv"]
        ok, msg, _ = R.validate_set(data_dir, no_role_payload)
        c.ok(
            ok is False and "lsv" in msg and "缺少角色" in msg,
            "缺角色指出具体角色",
            msg,
        )
        empty_payload = copy.deepcopy(confirmed)
        empty_payload["roles"]["cv"]["control"] = []
        ok, msg, _ = R.validate_set(data_dir, empty_payload)
        c.ok(
            ok is False and "cv/control" in msg,
            "角色×组别无成员被拒",
            msg,
        )
        badid_payload = copy.deepcopy(confirmed)
        badid_payload["roles"]["cv"]["control"] = ["../escape"]
        ok, msg, _ = R.validate_set(data_dir, badid_payload)
        c.ok(
            ok is False and "非法" in msg,
            "成员 id 非法被拒",
            msg,
        )
        ok, msg, _ = R.validate_set(data_dir, confirmed, device_id="neware_bts_188")
        c.ok(
            ok is False and "device_id" in msg,
            "指定 device_id 不匹配被拒",
            msg,
        )

        # ------------------------------------------------------------ ⑤ 路径安全 / 坏文件
        c.section("⑤ 路径安全 / 坏文件跳过 / list_sets 排序过滤")
        bad_ids = ["../escape", "..\\escape", "a/b", "..", "a..b", "", None, "x" * 200]
        rejected = True
        for bad in bad_ids:
            bad_payload = copy.deepcopy(confirmed)
            bad_payload["id"] = bad
            try:
                R.save_set(data_dir, bad_payload)
                rejected = False
                break
            except ValueError:
                continue
        c.ok(rejected, "save_set 拒绝非法 set_id（穿越/分隔符/空/超长）")
        c.ok(
            not (tmp / "escape.json").exists()
            and not (data_dir / "escape.json").exists()
            and not (data_dir / "report_sets" / "escape.json").exists(),
            "未写出 report_sets 目录之外",
        )
        c.ok(
            R.get_set(data_dir, "../escape") is None
            and R.validate_set(data_dir, "../escape")[0] is False,
            "get_set / validate_set 拒绝非法 set_id",
        )
        bad_file = data_dir / "report_sets" / "broken_set.json"
        bad_file.write_text("{not-json", encoding="utf-8")
        c.ok(R.get_set(data_dir, "broken_set") is None, "get_set 坏 JSON 返回 None（不抛）")
        c.ok(
            all(item.get("id") != "broken_set" for item in R.list_sets(data_dir)),
            "list_sets 跳过坏文件（不抛）",
        )
        bad_schema = data_dir / "report_sets" / "bad_schema.json"
        bad_schema.write_text(json.dumps({
            "schema_version": "report-set/0.9",
            "id": "bad_schema",
            "device_id": R.DONGHUA_DEVICE_ID,
            "name": "bad",
            "status": "draft",
            "roles": {},
        }, ensure_ascii=False), encoding="utf-8")
        c.ok(R.get_set(data_dir, "bad_schema") is None, "get_set 结构不合法返回 None")
        bad_file.unlink()
        bad_schema.unlink()
        other = copy.deepcopy(confirmed)
        other["id"] = "dh_other"
        other["name"] = "other"
        other["updated_at"] = "2026-12-29T00:00:00+08:00"
        R.save_set(data_dir, other)
        listed = R.list_sets(data_dir)
        listed_ids = [item["id"] for item in listed]
        c.ok(
            listed_ids == ["dh_other", "dh_pbsf_compare"],
            "list_sets 按 updated_at 降序 + id 升序稳定排序",
            str(listed_ids),
        )
        c.ok(
            [item["id"] for item in R.list_sets(data_dir, R.DONGHUA_DEVICE_ID)] == listed_ids,
            "device_id 过滤保留东华集合",
        )
        (data_dir / "report_sets" / "dh_other.json").unlink()

        # ------------------------------------------------------------ ⑥ 原子写
        c.section("⑥ 原子写：先临时文件后 os.replace；失败不产生半截/旧文件保留")
        calls = []
        orig_replace = os.replace

        def spy_replace(src, dst):
            calls.append((str(src), str(dst)))
            return orig_replace(src, dst)

        payload_v2 = copy.deepcopy(confirmed)
        payload_v2["name"] = confirmed["name"] + " v2"
        R.os.replace = spy_replace
        try:
            R.save_set(data_dir, payload_v2)
        finally:
            R.os.replace = orig_replace
        c.ok(
            len(calls) == 1
            and calls[0][0] != calls[0][1]
            and Path(calls[0][0]).parent == Path(calls[0][1]).parent
            and Path(calls[0][0]).name.startswith(".")
            and not Path(calls[0][0]).exists(),
            "save_set 先写同目录临时文件再 os.replace 到目标",
            str(calls),
        )
        c.ok(
            R.get_set(data_dir, "dh_pbsf_compare").get("name") == payload_v2["name"],
            "spy 替换后内容为 v2",
        )
        before_fail = set_path.read_bytes()

        def boom_replace(src, dst):
            raise OSError("simulated replace failure")

        R.os.replace = boom_replace
        raised = False
        try:
            payload_v3 = copy.deepcopy(confirmed)
            payload_v3["name"] = "should-not-land"
            R.save_set(data_dir, payload_v3)
        except OSError:
            raised = True
        finally:
            R.os.replace = orig_replace
        c.ok(
            raised and set_path.read_bytes() == before_fail,
            "os.replace 失败时旧文件保持完整（无半截 JSON）",
        )
        leftovers = [
            p.name for p in (data_dir / "report_sets").iterdir()
            if ".tmp-" in p.name or p.name.endswith(".tmp")
        ]
        c.ok(not leftovers, "失败后无临时文件残留", str(leftovers))

        # ------------------------------------------------------------ ⑦ 新威四角色组
        c.section("⑦ 新威四角色组：保存/校验/缺角色/圈数 0/roles 缺字段")
        neware_data = tmp / "neware_data"
        specs = [
            ("27-188-10-1", "447", True, 10),
            ("27-188-10-2", "448", True, 8),
            ("27-188-10-3", "449", True, 12),
            ("27-188-10-4", "450", True, 6),
            ("27-188-10-5", "451", True, 0),
            ("27-188-10-6", "452", False, 5),
        ]
        _neware_fixture(neware_data, specs)
        ids = {
            "a": data_contract.make_dataset_id("neware_bts_188", "27-188-10-1", "447"),
            "b": data_contract.make_dataset_id("neware_bts_188", "27-188-10-2", "448"),
            "c": data_contract.make_dataset_id("neware_bts_188", "27-188-10-3", "449"),
            "d": data_contract.make_dataset_id("neware_bts_188", "27-188-10-4", "450"),
            "zero": data_contract.make_dataset_id("neware_bts_188", "27-188-10-5", "451"),
            "unfinished": data_contract.make_dataset_id("neware_bts_188", "27-188-10-6", "452"),
        }
        neware_payload = {
            "schema_version": "report-set/1.0",
            "id": "neware_demo",
            "device_id": "neware_bts_188",
            "name": "新威四角色组（自测）",
            "status": "confirmed",
            "groups": {
                role: {"label": R.NEWARE_ROLE_LABELS[role]} for role in R.NEWARE_ROLES
            },
            "roles": {role: {"dataset_id": ids[role]} for role in R.NEWARE_ROLES},
            "params": {"active_mass_mg": 2.0},
            "updated_at": "2026-12-28T00:00:00+08:00",
        }
        saved_n = R.save_set(neware_data, neware_payload)
        c.ok(
            (neware_data / "report_sets" / "neware_demo.json").is_file(),
            "新威组落盘 report_sets/neware_demo.json",
        )
        c.ok(R.get_set(neware_data, "neware_demo") == saved_n, "新威组 get_set 读回一致")
        ok, msg, resolved = R.validate_set(neware_data, "neware_demo", "neware_bts_188")
        c.ok(
            ok is True and "校验通过" in msg and isinstance(resolved, dict),
            "新威四角色组校验通过",
            msg,
        )
        if isinstance(resolved, dict):
            res_roles = resolved.get("roles", {})
            expected_cycles = {"a": 10, "b": 8, "c": 12, "d": 6}
            c.ok(
                all(
                    isinstance(res_roles.get(role), dict)
                    and res_roles[role].get("dataset_id") == ids[role]
                    and res_roles[role].get("cycles") == expected_cycles[role]
                    for role in R.NEWARE_ROLES
                ),
                "resolved 展开四角色 dataset_id 与圈数（10/8/12/6）",
                str(res_roles),
            )
            c.ok(
                resolved.get("sha256") == R.set_sha256(saved_n),
                "新威 resolved.sha256 一致",
            )
        c.ok(
            [item["id"] for item in R.list_sets(neware_data, "neware_bts_188")] == ["neware_demo"],
            "list_sets 按新威 device_id 过滤",
        )
        c.ok(R.list_sets(neware_data, R.DONGHUA_DEVICE_ID) == [], "新威目录不混入东华过滤")

        miss_role = copy.deepcopy(neware_payload)
        del miss_role["roles"]["d"]
        ok, msg, resolved = R.validate_set(neware_data, miss_role)
        c.ok(
            ok is False and "缺少角色" in msg and "d" in msg and resolved is None,
            "新威缺角色 d 被拒并指出具体角色",
            msg,
        )
        miss_role["id"] = "neware_missing_role"
        saved_miss_role = R.save_set(neware_data, miss_role)
        c.ok(
            R.get_set(neware_data, "neware_missing_role") == saved_miss_role,
            "缺角色新威组可保存（四角色齐由 validate_set 把关）",
        )
        ok, msg, resolved = R.validate_set(neware_data, "neware_missing_role")
        c.ok(
            ok is False and "缺少角色" in msg and "d" in msg,
            "已保存的缺角色新威组 validate 拒绝并指出 d",
            msg,
        )
        bad_role = copy.deepcopy(neware_payload)
        bad_role["roles"]["b"] = {"label": "缺 dataset_id"}
        raised = False
        try:
            R.save_set(neware_data, bad_role)
        except ValueError as exc:
            raised = "b" in str(exc) and "dataset_id" in str(exc)
        c.ok(raised, "save_set 拒绝缺 dataset_id 的畸形角色值")

        no_roles = copy.deepcopy(neware_payload)
        del no_roles["roles"]
        ok, msg, resolved = R.validate_set(neware_data, no_roles)
        c.ok(
            ok is False and "roles" in msg and resolved is None,
            "roles 缺字段（整段缺失）被拒",
            msg,
        )
        no_did = copy.deepcopy(neware_payload)
        no_did["roles"]["b"] = {"label": "缺 dataset_id"}
        ok, msg, resolved = R.validate_set(neware_data, no_did)
        c.ok(
            ok is False and "b" in msg and "dataset_id" in msg,
            "角色缺 dataset_id 字段被拒",
            msg,
        )
        zero_payload = copy.deepcopy(neware_payload)
        zero_payload["id"] = "neware_zero"
        zero_payload["roles"]["d"] = {"dataset_id": ids["zero"]}
        R.save_set(neware_data, zero_payload)
        ok, msg, resolved = R.validate_set(neware_data, "neware_zero")
        c.ok(
            ok is False and "d" in msg and ("0" in msg or "圈数" in msg),
            "新威圈数 0 被拒并指出角色",
            msg,
        )
        missing_ds = copy.deepcopy(neware_payload)
        missing_ds["roles"]["a"] = {"dataset_id": "neware_bts_188:27-188-10-9:999"}
        ok, msg, resolved = R.validate_set(neware_data, missing_ds)
        c.ok(
            ok is False and "不存在" in msg and "neware_bts_188:27-188-10-9:999" in msg,
            "新威成员数据集不存在被拒并指出 id",
            msg,
        )
        unfinished_payload = copy.deepcopy(neware_payload)
        unfinished_payload["roles"]["c"] = {"dataset_id": ids["unfinished"]}
        ok, msg, resolved = R.validate_set(neware_data, unfinished_payload)
        c.ok(
            ok is False and "未完成" in msg and ids["unfinished"] in msg,
            "新威未完成数据集默认拒绝需确认",
            msg,
        )
        ok_u, msg_u, resolved_u = R.validate_set(
            neware_data, unfinished_payload, allow_unfinished=True
        )
        c.ok(
            ok_u is True and isinstance(resolved_u, dict)
            and ids["unfinished"] in (resolved_u.get("unfinished") or []),
            "新威未完成数据集 + allow_unfinished=True 通过",
            msg_u,
        )
        draft_neware = copy.deepcopy(neware_payload)
        draft_neware["id"] = "neware_draft"
        draft_neware["status"] = "draft"
        ok, msg, resolved = R.validate_set(neware_data, draft_neware)
        c.ok(
            ok is False and "draft" in msg and resolved is None,
            "新威 draft 不可用于报告",
            msg,
        )

        # ------------------------------------------------------------ ⑧ CLI
        c.section("⑧ CLI：draft 预览 / --save / validate / show / confirmed 保护")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

        def run_cli(*args):
            return subprocess.run(
                [sys.executable, str(CLI_SCRIPT)] + list(args),
                cwd=str(ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", env=env,
            )

        cli_source = "donghua/datasets/pbsf_compare.json"
        res = run_cli("draft", "--data-dir", str(data_dir), "--source", cli_source)
        out = res.stdout or ""
        c.ok(
            res.returncode == 0
            and "CV: 2" in out and "EIS: 16" in out and "LSV: 12" in out
            and "总计: 30" in out,
            "CLI draft 预览输出 CV2/EIS16/LSV12 与总计 30",
            (out[:200] + " | " + (res.stderr or "")[:120]),
        )
        c.ok(
            EMPTY_RUN_ID not in out and "missing: 0" in out and "warnings: 0" in out,
            "CLI 预览不含空跑、无缺失/警告",
            out[-200:],
        )
        before_refuse = set_path.read_bytes()
        res = run_cli(
            "draft", "--data-dir", str(data_dir), "--source", cli_source, "--save"
        )
        c.ok(
            res.returncode != 0
            and "confirmed" in ((res.stderr or "") + (res.stdout or ""))
            and set_path.read_bytes() == before_refuse,
            "CLI --save 遇已存在 confirmed 无助 --force 拒绝覆盖",
            (res.stderr or "")[:160],
        )
        res = run_cli("validate", "dh_pbsf_compare", "--data-dir", str(data_dir))
        c.ok(
            res.returncode == 0 and (res.stdout or "").startswith("OK:")
            and "校验通过" in (res.stdout or ""),
            "CLI validate 对 confirmed 返回成功",
            (res.stdout or "")[:120] + (res.stderr or "")[:120],
        )

        cli_data = tmp / "cli_data"
        (cli_data / "donghua").mkdir(parents=True)
        shutil.copy2(manifest_path, cli_data / "donghua" / "manifest.jsonl")
        res = run_cli(
            "draft", "--data-dir", str(cli_data), "--source", cli_source, "--save"
        )
        cli_set_path = cli_data / "report_sets" / "dh_pbsf_compare.json"
        c.ok(
            res.returncode == 0 and cli_set_path.is_file(),
            "CLI --save 在空目录写出 dh_pbsf_compare.json",
            (res.stderr or "")[:160],
        )
        cli_payload = R.get_set(cli_data, "dh_pbsf_compare")
        c.ok(
            isinstance(cli_payload, dict) and cli_payload.get("status") == "draft",
            "CLI --save 落盘保持 draft（不自动 confirmed）",
        )
        res = run_cli("validate", "dh_pbsf_compare", "--data-dir", str(cli_data))
        c.ok(
            res.returncode != 0 and "draft" in (res.stdout or ""),
            "CLI validate 对 draft 返回失败说明",
            (res.stdout or "")[:160],
        )
        res = run_cli(
            "draft", "--data-dir", str(cli_data), "--source", cli_source, "--save"
        )
        c.ok(
            res.returncode == 0 and R.get_set(cli_data, "dh_pbsf_compare") is not None,
            "已存在 draft 时 CLI --save 可直接重新生成",
            (res.stderr or "")[:160],
        )
        cli_confirmed = copy.deepcopy(R.get_set(cli_data, "dh_pbsf_compare"))
        cli_confirmed["status"] = "confirmed"
        cli_confirmed["updated_at"] = "2026-12-28T00:00:00+08:00"
        R.save_set(cli_data, cli_confirmed)
        cli_bytes = cli_set_path.read_bytes()
        res = run_cli("draft", "--data-dir", str(cli_data), "--source", cli_source, "--save")
        c.ok(
            res.returncode == 2 and cli_set_path.read_bytes() == cli_bytes
            and R.get_set(cli_data, "dh_pbsf_compare")["status"] == "confirmed",
            "CLI --save 对 confirmed 拒绝覆盖（保持原文件）",
            (res.stderr or "")[:160],
        )
        res = run_cli(
            "draft", "--data-dir", str(cli_data), "--source", cli_source, "--save", "--force"
        )
        after_force = R.get_set(cli_data, "dh_pbsf_compare")
        c.ok(
            res.returncode == 0 and isinstance(after_force, dict)
            and after_force.get("status") == "draft",
            "CLI --save --force 覆盖 confirmed 后仍写为 draft",
            (res.stderr or "")[:160],
        )
        res = run_cli("show", "dh_pbsf_compare", "--data-dir", str(cli_data))
        c.ok(
            res.returncode == 0 and '"status": "draft"' in (res.stdout or ""),
            "CLI show 输出报告集 JSON",
            (res.stdout or "")[:100] + (res.stderr or "")[:100],
        )
        res = run_cli("show", "../escape", "--data-dir", str(cli_data))
        c.ok(
            res.returncode != 0,
            "CLI show 拒绝非法 set_id",
            (res.stderr or "")[:120],
        )

        # ------------------------------------------------------------ ⑨ 临时残留
        c.section("⑨ 临时文件残留检查")
        leftover = []
        for path in tmp.rglob("*"):
            if path.is_file() and (".tmp-" in path.name or path.name.endswith(".tmp")):
                leftover.append(str(path.relative_to(tmp)))
        c.ok(not leftover, "临时 data-dir 无 .tmp 残留", ", ".join(leftover[:5]))

    return c.report()


if __name__ == "__main__":
    sys.exit(main())
