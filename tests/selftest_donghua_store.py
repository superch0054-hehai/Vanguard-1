#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华解析与存储自检（A2 / T1-01，纯标准库，临时 data-dir 不污染 runtime/data）。

    python tests/selftest_donghua_store.py
    bash scripts/check.sh --only selftest_donghua_store.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402

import donghua_recipe  # noqa: E402
import donghua_parse as P  # noqa: E402
import donghua_store as S  # noqa: E402

BAR = "=" * 66
SAMPLE_ROOT = ROOT / "东华测试软件原数据"
SAMPLE_A_REL = "EIS-PBSF/PBSF/2026.9.29/EIS-HC-醚类（STD）-1C-50圈-1"
EMPTY_REL = "LSV-PBSF/PBSF/2026.9.28/1%PBSF/1%PBSF-LSV（还原0.01V）-0.5mVs"
CV_PBSF_REL = "CV-自做HC（PBSF）/自做HC（PBSF）/2026.9.23（变速CV）/自作HC（6.78mg）-醚类（1%PBSF）-变速CV-1"
LSV_OX_REL = "LSV-PBSF/PBSF/2026.9.28/1%PBSF/1%PBSF-LSV（氧化5.5V）-0.5mVs-1"

EIS_COLUMNS = [
    "z_re_ohm", "z_im_ohm", "z_abs_ohm", "freq_hz",
    "phase_deg", "z_im_abs_ohm", "e_v",
]
EIS_UNITS = {
    "z_re_ohm": "ohm", "z_im_ohm": "ohm", "z_abs_ohm": "ohm",
    "freq_hz": "Hz", "phase_deg": "deg", "z_im_abs_ohm": "ohm", "e_v": "V",
}
LSV_COLUMNS = ["time_s", "e_v", "i_a", "irand_a", "ewe_v"]
LSV_UNITS = {"time_s": "s", "e_v": "V", "i_a": "A", "irand_a": "A", "ewe_v": "V"}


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


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        digest.update(fh.read())
    return digest.hexdigest()


def _canon_sha1(obj) -> str:
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _recompute_revision(exp: dict) -> str:
    body = {key: value for key, value in exp.items() if key != "revision_id"}
    return "r-" + _canon_sha1(body)[:12]


def _points_file(data_dir: Path, exp: dict) -> Path:
    return (
        data_dir / "donghua" / "parsed" / exp["experiment_id"]
        / exp["revision_id"] / "points" / "0.json"
    )


def main() -> int:
    c = Checker()
    if not SAMPLE_ROOT.is_dir():
        print("SKIP 本地样本目录不存在：%s" % SAMPLE_ROOT)
        return 0

    sample_a_dir = SAMPLE_ROOT / SAMPLE_A_REL
    empty_dir = SAMPLE_ROOT / EMPTY_REL
    cv_dir = SAMPLE_ROOT / CV_PBSF_REL
    lsv_ox_dir = SAMPLE_ROOT / LSV_OX_REL

    with tempfile.TemporaryDirectory(prefix="dh_store_selftest_") as td:
        tmp = Path(td)

        # ------------------------------------------------------------ ① 配方
        c.section("① .dhsln 配方解析（迁入 XML 解析）")
        recipe = donghua_recipe.parse_recipe(sample_a_dir / "EIS-HC-醚类（STD）-1C-50圈-1.dhsln")
        c.ok(
            isinstance(recipe, dict)
            and {"file", "machine_id", "data_file", "experiments"}.issubset(recipe),
            "真实 .dhsln 解析出契约顶层键",
            str(type(recipe)),
        )
        if isinstance(recipe, dict):
            c.ok(
                recipe["file"] == "EIS-HC-醚类（STD）-1C-50圈-1.dhsln"
                and "/" not in recipe["file"] and "\\" not in recipe["file"],
                "file 仅 basename（不泄露绝对路径）",
                str(recipe.get("file")),
            )
            c.ok(
                recipe["machine_id"] == "5" and recipe["data_file"] == "6",
                "machine_id=5 / data_file=6",
                "%r / %r" % (recipe.get("machine_id"), recipe.get("data_file")),
            )
            exps = recipe["experiments"]
            names = [e.get("name") for e in exps]
            c.ok(len(exps) == 4 and "控制电位EIS" in names, "解析出 4 段配方方法名", str(names))
            c.ok(
                all(set(e.keys()) == {"index", "type", "name", "signals", "params"} for e in exps),
                "experiments 项字段严格为 index/type/name/signals/params",
            )
            c.ok(
                all(isinstance(e.get("params"), dict) and e["params"] for e in exps),
                "每段配方参数非空",
            )
        bad_xml = tmp / "bad.dhsln"
        bad_xml.write_text("<root><unclosed>", encoding="utf-8")
        c.ok(donghua_recipe.parse_recipe(bad_xml) is None, "坏 XML 返回 None（不抛）")
        c.ok(donghua_recipe.parse_recipe(tmp / "missing.dhsln") is None, "缺失文件返回 None（不抛）")

        # ------------------------------------------------------------ ② 发现与全量解析
        c.section("② 实验发现与全量解析（31 实验）")
        items = P.discover_experiments(SAMPLE_ROOT)
        c.ok(len(items) == 31, "发现 31 个实验目录", str(len(items)))
        c.ok(
            all(
                "\\" not in it["rel_path"]
                and not it["rel_path"].startswith("/")
                and ".." not in it["rel_path"].split("/")
                for it in items
            ),
            "source_rel_path 均为相对安全路径",
        )
        rel_map = {it["rel_path"]: it for it in items}
        c.ok(SAMPLE_A_REL in rel_map and EMPTY_REL in rel_map, "样例 A 与空跑路径均在发现结果")
        c.ok(P.experiment_id_for(SAMPLE_A_REL) == "DH-47a99787", "样例 A experiment_id=DH-47a99787")
        c.ok(P.experiment_id_for(EMPTY_REL) == "DH-6f1a4f63", "空跑 experiment_id=DH-6f1a4f63")

        data_dir = tmp / "data"
        started = time.time()
        results = P.build_all_from_root(SAMPLE_ROOT, data_dir)
        elapsed = time.time() - started
        print("  解析 31 实验耗时：%.2fs" % elapsed)
        c.ok(len(results) == 31, "build_experiment 返回 31 个实验", str(len(results)))
        rows = S.list_experiments(data_dir)
        c.ok(len(rows) == 31, "manifest 行数 31", str(len(rows)))

        ready_rows = [r for r in rows if r["status"] == "ready"]
        incomplete_rows = [r for r in rows if r["status"] == "incomplete"]
        provisional_rows = [r for r in rows if r["status"] == "provisional"]
        eis_rows = [r for r in rows if r["types"] == ["EIS"]]
        cv_rows = [r for r in rows if r["types"] == ["CV"]]
        lsv_rows = [r for r in rows if r["types"] == ["LSV"]]
        unknown_rows = [r for r in rows if r["types"] == ["unknown"]]
        c.ok(len(ready_rows) == 30 and len(incomplete_rows) == 1 and len(provisional_rows) == 0,
             "状态 30 ready + 1 incomplete", "%d/%d/%d" % (len(ready_rows), len(incomplete_rows), len(provisional_rows)))
        c.ok(len(eis_rows) == 16, "EIS 16 份", str(len(eis_rows)))
        c.ok(len(cv_rows) == 2 and len(lsv_rows) == 12, "CV 2 份 / LSV 12 份（LSV·CV 共 14）",
             "%d/%d" % (len(cv_rows), len(lsv_rows)))
        c.ok(
            len(unknown_rows) == 1 and unknown_rows[0]["experiment_id"] == "DH-6f1a4f63",
            "空跑类型标 unknown 且为 incomplete",
        )
        eis_points = sum(r["points"] for r in eis_rows)
        lsv_cv_points = sum(r["points"] for r in cv_rows + lsv_rows)
        total_points = sum(r["points"] for r in rows)
        c.ok(eis_points == 1088, "EIS 点数 1,088", str(eis_points))
        c.ok(lsv_cv_points == 258856, "LSV/CV 点数 258,856", str(lsv_cv_points))
        c.ok(total_points == 259944, "总点数 259,944", str(total_points))

        # 缺配方 / 坏配方不阻断 .dat
        synth = tmp / "synth"
        dat_only_dir = synth / "DATONLY-1"
        dat_only_dir.mkdir(parents=True)
        shutil.copy2(sample_a_dir / "6.dat", dat_only_dir / "6.dat")
        dat_only_items = P.discover_experiments(synth)
        c.ok(
            len(dat_only_items) == 1 and dat_only_items[0]["rel_path"] == "DATONLY-1",
            "无 .dhsln 但有 .dat 的目录也建实验",
        )
        dat_only_exp = P.build_experiment(dat_only_dir, rel_path="DATONLY-1", data_dir=tmp / "data_synth")
        c.ok(
            dat_only_exp["status"] == "ready"
            and dat_only_exp["quality"]["checks"]["files_complete"] is False
            and any("缺少配方" in r for r in dat_only_exp["quality"]["reasons"]),
            "缺配方：files_complete=False 且 reason 标缺配方，不阻断 .dat 解析",
            str(dat_only_exp.get("quality")),
        )
        c.ok(
            not (tmp / "data_synth" / "donghua" / "parsed" / dat_only_exp["experiment_id"]
                 / dat_only_exp["revision_id"] / "params.json").exists(),
            "缺配方时不写 params.json",
        )
        bad_recipe_dir = synth / "BADRECIPE-1"
        bad_recipe_dir.mkdir(parents=True)
        shutil.copy2(sample_a_dir / "6.dat", bad_recipe_dir / "6.dat")
        (bad_recipe_dir / "BADRECIPE-1.dhsln").write_text("<not-valid-xml", encoding="utf-8")
        bad_recipe_exp = P.build_experiment(bad_recipe_dir, rel_path="BADRECIPE-1", data_dir=tmp / "data_synth")
        c.ok(
            bad_recipe_exp["status"] == "ready"
            and bad_recipe_exp["quality"]["checks"]["points"] == 68
            and any("配方文件 .dhsln 解析失败" in r for r in bad_recipe_exp["quality"]["reasons"]),
            "坏配方返回 None 并记 reason，不阻断 .dat 解析",
            str(bad_recipe_exp.get("quality")),
        )

        # ------------------------------------------------------------ ③ 样例 A
        c.section("③ 样例 A：DH-47a99787 / EIS / SI 归一 / 哈希")
        exp_a = S.get_experiment(data_dir, "DH-47a99787")
        c.ok(isinstance(exp_a, dict), "get_experiment 取到样例 A")
        if isinstance(exp_a, dict):
            c.ok(
                exp_a["schema_version"] == "donghua-experiment/1.0"
                and exp_a["instrument_id"] == "donghua_dh7006b",
                "schema_version / instrument_id 正确",
            )
            c.ok(
                exp_a["label"] == "EIS-HC-醚类（STD）-1C-50圈-1"
                and exp_a["source_path"] == SAMPLE_A_REL,
                "label / source_path 正确",
            )
            c.ok(exp_a["status"] == "ready" and exp_a["types"] == ["EIS"], "status=ready / types=[EIS]")
            c.ok(exp_a["channel"] == {"source_channel_text": "6通道"}, "channel.source_channel_text=6通道")
            c.ok(
                exp_a["started_at"] is None and exp_a["ended_at"] is None
                and isinstance(exp_a["synced_at"], str) and exp_a["synced_at"].endswith("+08:00"),
                "started_at/ended_at=null；synced_at 带 +08:00",
            )
            checks = exp_a["quality"]["checks"]
            c.ok(
                set(checks) == {"files_complete", "points", "stable", "truncated"}
                and checks["files_complete"] is True
                and checks["points"] == 68
                and checks["stable"] is True
                and checks["truncated"] is False,
                "quality.checks 四项正确（68 点/稳定/未截断/文件齐全）",
                str(checks),
            )
            c.ok(len(exp_a["data_streams"]) == 1, "data_streams 1 条")
            stream = exp_a["data_streams"][0]
            c.ok(
                stream["index"] == 0 and stream["source_file"] == "6.dat"
                and stream["kind"] == "eis" and stream["points"] == 68
                and stream["points_ref"] == "points/0.json",
                "data_stream 元信息正确",
                str(stream),
            )
            c.ok(stream["columns"] == EIS_COLUMNS and stream["units"] == EIS_UNITS,
                 "EIS 列名与 SI 单位映射正确")
            c.ok(
                stream["coverage"] == {
                    "file_size_bytes": 117229,
                    "bytes_read": 117229,
                    "truncated": False,
                    "complete": True,
                },
                "coverage 记录完整读取（117229/117229）",
                str(stream["coverage"]),
            )
            files_by_name = {f["name"]: f for f in exp_a["files"]}
            dat_entry = files_by_name.get("6.dat")
            recipe_entry = files_by_name.get("EIS-HC-醚类（STD）-1C-50圈-1.dhsln")
            txt_entry = files_by_name.get("EIS-HC-醚类（STD）-1C-50圈-1(Freq,Zre,Zim,Z,phase)_6通道.txt")
            c.ok(
                dat_entry is not None and dat_entry["role"] == "data"
                and dat_entry["size"] == 117229
                and dat_entry["sha1"] == "76dd6a72f006c65ad89d6a9019a078552c53bceb"
                and isinstance(dat_entry.get("mtime"), str),
                "6.dat 角色/大小/sha1/mtime 正确",
                str(dat_entry),
            )
            c.ok(
                recipe_entry is not None and recipe_entry["role"] == "recipe"
                and recipe_entry["size"] == 649797
                and recipe_entry["sha1"] == "0d22aa1a866b016f966ac627906fcdd8074545e1",
                ".dhsln 角色/大小/sha1 正确",
                str(recipe_entry),
            )
            c.ok(
                txt_entry is not None and txt_entry["role"] == "export"
                and txt_entry["sha1"] == "0e2c739e0699b5bb7b2d6d0da1803e4850d47499",
                "导出 .txt 以 role=export 登记",
                str(txt_entry),
            )
            c.ok(
                all({"name", "role", "size", "sha1", "mtime"}.issubset(f) for f in exp_a["files"]),
                "files[] 字段齐全（name/role/size/sha1/mtime）",
            )
            c.ok(
                exp_a["content_sha1"] == _canon_sha1(exp_a["files"]),
                "content_sha1 按 files canonical JSON 复算一致",
            )
            c.ok(
                exp_a["revision_id"] == _recompute_revision(exp_a)
                and exp_a["revision_id"].startswith("r-")
                and len(exp_a["revision_id"]) == 14,
                "revision_id 按去 revision_id 后 canonical JSON 复算一致",
                exp_a["revision_id"],
            )
            prov = exp_a.get("provenance") or {}
            c.ok(
                isinstance(prov.get("decoder_versions"), dict) and prov["decoder_versions"]
                and prov.get("txt_crosscheck") == "present"
                and prov.get("supersedes_revision") is None,
                "provenance：decoder_versions / txt_crosscheck=present / supersedes=null",
                str(prov),
            )
            rev_dir_a = data_dir / "donghua" / "parsed" / "DH-47a99787" / exp_a["revision_id"]
            params_path = rev_dir_a / "params.json"
            params_ok = False
            if params_path.is_file():
                params_obj = json.loads(params_path.read_text(encoding="utf-8"))
                params_ok = (
                    params_obj.get("file") == "EIS-HC-醚类（STD）-1C-50圈-1.dhsln"
                    and params_obj.get("machine_id") == "5"
                    and params_obj.get("data_file") == "6"
                    and len(params_obj.get("experiments") or []) == 4
                )
            c.ok(params_ok, "params.json 来自配方解析契约结构")
            exp_text = (rev_dir_a / "experiment.json").read_text(encoding="utf-8")
            c.ok(
                str(SAMPLE_ROOT) not in exp_text and str(data_dir) not in exp_text
                and "\\" not in exp_a["source_path"],
                "experiment.json 不含本机绝对路径/反斜杠",
            )

        doc_a = S.points(data_dir, "DH-47a99787")
        c.ok(isinstance(doc_a, dict), "points() 读取样例 A 逐点文档")
        if isinstance(doc_a, dict):
            c.ok(
                doc_a["schema_version"] == "donghua-points/1.0"
                and doc_a["stream"] == 0 and doc_a["kind"] == "eis"
                and doc_a["points"] == 68 and len(doc_a["rows"]) == 68,
                "points 文档结构与点数（68 行）正确",
            )
            c.ok(
                doc_a["columns"] == EIS_COLUMNS and doc_a["units"] == EIS_UNITS,
                "points 文档 columns/units 与 stream 一致",
            )
            raw_a = P._load_parse_dat().decode_summary(str(sample_a_dir / "6.dat"))
            raw_rows = raw_a.get("rows") if isinstance(raw_a, dict) else None
            conv_ok = bool(raw_rows) and len(raw_rows) == 68
            if conv_ok:
                for index, row in enumerate(doc_a["rows"]):
                    raw = raw_rows[index]
                    if (
                        len(row) != 7
                        or abs(row[6] - raw[6] / 1000.0) > 1e-9
                        or any(abs(row[k] - raw[k]) > 1e-9 for k in range(6))
                    ):
                        conv_ok = False
                        break
            c.ok(conv_ok, "EIS 列值一致且 e_v = 原始 E_mV / 1000")

        # ------------------------------------------------------------ ④ 空跑
        c.section("④ 空跑：DH-6f1a4f63（incomplete）")
        exp_e = S.get_experiment(data_dir, "DH-6f1a4f63")
        c.ok(isinstance(exp_e, dict), "get_experiment 取到空跑")
        if isinstance(exp_e, dict):
            c.ok(
                exp_e["label"] == "1%PBSF-LSV（还原0.01V）-0.5mVs"
                and exp_e["source_path"] == EMPTY_REL,
                "空跑 label / source_path 正确",
            )
            c.ok(
                exp_e["status"] == "incomplete" and exp_e["types"] == ["unknown"],
                "空跑 status=incomplete / types=[unknown]",
                "%s %s" % (exp_e["status"], exp_e["types"]),
            )
            checks_e = exp_e["quality"]["checks"]
            c.ok(
                checks_e["points"] == 0 and checks_e["files_complete"] is True
                and checks_e["stable"] is True and checks_e["truncated"] is False,
                "空跑 checks：0 点 / 文件齐全 / 稳定 / 未截断",
                str(checks_e),
            )
            c.ok(exp_e["data_streams"] == [], "空跑 data_streams=[]")
            c.ok(bool(exp_e["quality"]["reasons"]), "空跑 quality.reasons 非空")
            c.ok(exp_e["revision_id"] == _recompute_revision(exp_e), "空跑 revision_id 复算一致")
            c.ok(exp_e["provenance"]["supersedes_revision"] is None, "空跑首次 supersedes=null")
        c.ok(S.points(data_dir, "DH-6f1a4f63") is None, "空跑无逐点文档时 points() 返回 None")
        chart_e = S.points_for_chart(data_dir, "DH-6f1a4f63")
        c.ok(
            chart_e["series"] == [] and chart_e["meta"].get("error") == "points_missing",
            "空跑 points_for_chart 返回空 series + error 标记",
            str(chart_e.get("meta")),
        )

        # ------------------------------------------------------------ ⑤ LSV/CV
        c.section("⑤ LSV / CV 类型判定与 SI 值")
        exp_l = S.get_experiment(data_dir, P.experiment_id_for(LSV_OX_REL))
        c.ok(isinstance(exp_l, dict), "get_experiment 取到 LSV 样例")
        if isinstance(exp_l, dict):
            c.ok(
                exp_l["types"] == ["LSV"] and exp_l["status"] == "ready",
                "LSV 类型判定（LSV）",
                str(exp_l.get("types")),
            )
            stream_l = exp_l["data_streams"][0]
            c.ok(
                stream_l["kind"] == "lsv" and stream_l["columns"] == LSV_COLUMNS
                and stream_l["units"] == LSV_UNITS,
                "LSV 解码家族 kind=lsv，列/单位正确",
            )
            c.ok(
                exp_l["provenance"]["txt_crosscheck"] == "not_run",
                "无导出 txt 时 txt_crosscheck=not_run",
            )
            doc_l = S.points(data_dir, exp_l["experiment_id"])
            raw_l = P._load_parse_dat().decode_summary(str(lsv_ox_dir / stream_l["source_file"]))
            raw_l_rows = raw_l.get("rows") if isinstance(raw_l, dict) else None
            rows_l = doc_l["rows"] if isinstance(doc_l, dict) else []
            conv_ok = bool(raw_l_rows) and len(rows_l) == len(raw_l_rows)
            if conv_ok:
                for row, raw in zip(rows_l, raw_l_rows):
                    if (
                        len(row) != 5
                        or abs(row[0] - raw[0]) > 1e-6
                        or abs(row[1] - raw[1] / 1000.0) > 1e-9
                        or abs(row[2] - raw[2] / 1000.0) > 1e-9
                        or abs(row[3] - raw[3] / 1000.0) > 1e-9
                        or abs(row[4] - raw[4] / 1000.0) > 1e-9
                    ):
                        conv_ok = False
                        break
            c.ok(conv_ok, "LSV 列值一致且 mV→V、mA→A 换算正确")

        exp_c = S.get_experiment(data_dir, P.experiment_id_for(CV_PBSF_REL))
        c.ok(isinstance(exp_c, dict), "get_experiment 取到 CV 样例")
        if isinstance(exp_c, dict):
            c.ok(
                exp_c["types"] == ["CV"] and exp_c["status"] == "ready"
                and exp_c["data_streams"][0]["kind"] == "lsv"
                and exp_c["data_streams"][0]["points"] > 90000,
                "CV 由文件名区分（types=[CV]、kind=lsv、>90k 点）",
                "%s %s" % (exp_c.get("types"), exp_c["data_streams"][0]["points"]),
            )

        # ------------------------------------------------------------ ⑥ manifest
        c.section("⑥ manifest 结构 / 重建 / 过滤")
        manifest_path = data_dir / "donghua" / "manifest.jsonl"
        raw_bytes = manifest_path.read_bytes()
        c.ok(
            b"\r\n" not in raw_bytes and raw_bytes.endswith(b"\n")
            and not raw_bytes.startswith(b"\xef\xbb\xbf"),
            "manifest UTF-8 无 BOM、LF 行尾",
        )
        manifest_lines = [json.loads(line) for line in raw_bytes.decode("utf-8").splitlines() if line.strip()]
        need_keys = {
            "experiment_id", "revision_id", "label", "source_path",
            "types", "status", "points", "channel", "synced_at", "content_sha1",
        }
        c.ok(
            len(manifest_lines) == 31 and all(need_keys.issubset(row) for row in manifest_lines),
            "manifest 每行含契约字段（31 行）",
        )
        ids_in_manifest = [row["experiment_id"] for row in manifest_lines]
        c.ok(ids_in_manifest == sorted(ids_in_manifest), "manifest 按 experiment_id 确定性排序")
        manifest_text = raw_bytes.decode("utf-8")
        c.ok(
            str(SAMPLE_ROOT) not in manifest_text and str(data_dir) not in manifest_text
            and "F:\\" not in manifest_text and "F:/" not in manifest_text,
            "manifest 不含本机绝对路径",
        )
        c.ok(
            len(S.list_experiments(data_dir)) == 31
            and len(S.list_experiments(data_dir, None)) == 31
            and len(S.list_experiments(data_dir, "")) == 31
            and len(S.list_experiments(data_dir, "all")) == 31,
            "state 缺省/空/all 返回 31",
        )
        c.ok(
            len(S.list_experiments(data_dir, "ready")) == 30
            and len(S.list_experiments(data_dir, "incomplete")) == 1
            and len(S.list_experiments(data_dir, "provisional")) == 0,
            "state 过滤：ready 30 / incomplete 1 / provisional 0",
        )
        original_ids = sorted(row["experiment_id"] for row in manifest_lines)
        manifest_path.unlink()
        c.ok(not manifest_path.exists(), "删除 manifest.jsonl")
        rebuilt_list = S.list_experiments(data_dir)
        c.ok(
            len(rebuilt_list) == 31 and manifest_path.is_file()
            and sorted(row["experiment_id"] for row in rebuilt_list) == original_ids
            and len(manifest_path.read_text(encoding="utf-8").splitlines()) == 31,
            "删 manifest 后 list_experiments 自动重建恢复 31 条",
        )
        rebuilt_rows = P.rebuild_manifest(data_dir)
        c.ok(
            len(rebuilt_rows) == 31
            and sorted(row["experiment_id"] for row in rebuilt_rows) == original_ids,
            "rebuild_manifest 返回 31 行且 id 集合一致",
        )

        # ------------------------------------------------------------ ⑦ 幂等 / 内容变化
        c.section("⑦ 幂等与内容变化：新 revision、旧 revision 保留")
        idem_data = tmp / "data_idem"
        idem_src = tmp / "src_idem" / sample_a_dir.name
        shutil.copytree(sample_a_dir, idem_src)
        idem_rel = "IDEM-TEST/EIS-HC-醚类（STD）-1C-50圈-1"
        e1 = P.build_experiment(idem_src, rel_path=idem_rel, data_dir=idem_data)
        rev_path_1 = idem_data / "donghua" / "parsed" / e1["experiment_id"] / e1["revision_id"] / "experiment.json"
        bytes_1 = rev_path_1.read_bytes()
        e2 = P.build_experiment(idem_src, rel_path=idem_rel, data_dir=idem_data)
        bytes_2 = rev_path_1.read_bytes()
        c.ok(
            e1["revision_id"] == e2["revision_id"] and bytes_1 == bytes_2,
            "同输入重跑 revision_id 与 experiment.json 字节不变",
        )
        rev_dirs = [p for p in (idem_data / "donghua" / "parsed" / e1["experiment_id"]).iterdir() if p.is_dir()]
        c.ok(len(rev_dirs) == 1, "同输入重跑不新建 revision 目录", str(len(rev_dirs)))
        with open(idem_src / "6.dat", "ab") as fh:
            fh.write(b"\x00\x00\x00\x00")
        e3 = P.build_experiment(idem_src, rel_path=idem_rel, data_dir=idem_data)
        c.ok(e3["revision_id"] != e1["revision_id"], "改 .dat 字节后产生新 revision")
        rev_dirs_after = [p for p in (idem_data / "donghua" / "parsed" / e1["experiment_id"]).iterdir() if p.is_dir()]
        c.ok(len(rev_dirs_after) == 2, "新旧 revision 目录共存", str(len(rev_dirs_after)))
        old_still = json.loads(rev_path_1.read_text(encoding="utf-8"))
        c.ok(
            old_still["revision_id"] == e1["revision_id"]
            and old_still["revision_id"] == _recompute_revision(old_still),
            "旧 revision 保留且内容可复算",
        )
        c.ok(
            e3["provenance"]["supersedes_revision"] == e1["revision_id"],
            "新 revision 的 supersedes_revision 指向旧 revision",
            str(e3["provenance"].get("supersedes_revision")),
        )
        current_after = S.get_experiment(idem_data, e1["experiment_id"])
        c.ok(
            current_after is not None and current_after["revision_id"] == e3["revision_id"],
            "current 指针指向新 revision",
        )

        # ------------------------------------------------------------ ⑧ 稳定性 / 状态分支
        c.section("⑧ 稳定门 provisional 与 validate_selection 分支")
        stab_data = tmp / "data_stab"
        stab_src = tmp / "src_stab" / sample_a_dir.name
        shutil.copytree(sample_a_dir, stab_src)
        stab_rel = "STAB/EIS-HC-醚类（STD）-1C-50圈-1"
        ep = P.build_experiment(stab_src, rel_path=stab_rel, data_dir=stab_data, stability_ok=False)
        c.ok(
            ep["status"] == "provisional" and ep["quality"]["checks"]["stable"] is False
            and any("稳定门" in r for r in ep["quality"]["reasons"]),
            "stability_ok=False 产出 provisional（checks.stable=False）",
            str(ep.get("quality")),
        )
        ok_p, reason_p, item_p = S.validate_selection(stab_data, ep["experiment_id"])
        c.ok(
            ok_p is False and reason_p == "provisional_needs_confirm"
            and item_p is not None and item_p["experiment_id"] == ep["experiment_id"],
            "validate_selection：provisional 默认拒绝需确认",
            "%s %s" % (ok_p, reason_p),
        )
        ok_pa, reason_pa, _ = S.validate_selection(stab_data, ep["experiment_id"], allow_unfinished=True)
        c.ok(ok_pa is True and reason_pa == "provisional_allowed", "validate_selection：provisional + allow_unfinished 通过")
        c.ok(
            len([r for r in S.list_experiments(stab_data, "provisional")]) == 1,
            "manifest 可按 provisional 过滤",
        )
        es = P.build_experiment(stab_src, rel_path=stab_rel, data_dir=stab_data, stability_ok=True)
        c.ok(
            es["status"] == "ready" and es["revision_id"] != ep["revision_id"]
            and es["provenance"]["supersedes_revision"] == ep["revision_id"],
            "稳定后生成 ready 新 revision 且 supersedes 旧 provisional",
        )
        ep_again = P.build_experiment(stab_src, rel_path=stab_rel, data_dir=stab_data, stability_ok=False)
        c.ok(
            ep_again["revision_id"] == es["revision_id"] and ep_again["status"] == "ready",
            "stability_ok=False 不降级已有稳定 revision",
        )
        stab_revs = [p for p in (stab_data / "donghua" / "parsed" / ep["experiment_id"]).iterdir() if p.is_dir()]
        c.ok(len(stab_revs) == 2, "provisional 与稳定 revision 均保留", str(len(stab_revs)))

        ok_r, reason_r, item_r = S.validate_selection(data_dir, "DH-47a99787")
        c.ok(
            ok_r is True and reason_r == "ready"
            and item_r is not None and item_r["label"] == "EIS-HC-醚类（STD）-1C-50圈-1",
            "validate_selection：ready 通过并返回 item",
        )
        ok_i, reason_i, item_i = S.validate_selection(data_dir, "DH-6f1a4f63")
        c.ok(
            ok_i is False and reason_i == "incomplete"
            and item_i is not None and item_i["experiment_id"] == "DH-6f1a4f63",
            "validate_selection：incomplete 拒绝",
        )
        ok_ia, reason_ia, _ = S.validate_selection(data_dir, "DH-6f1a4f63", allow_unfinished=True)
        c.ok(ok_ia is False and reason_ia == "incomplete", "validate_selection：incomplete 即使 allow_unfinished 也拒绝")
        ok_n, reason_n, item_n = S.validate_selection(data_dir, "DH-00000000")
        c.ok(ok_n is False and reason_n == "not_found" and item_n is None, "validate_selection：不存在拒绝")
        ok_bad, reason_bad, item_bad = S.validate_selection(data_dir, "../escape")
        c.ok(
            ok_bad is False and reason_bad == "invalid_experiment_id" and item_bad is None,
            "validate_selection：非法 id 拒绝",
        )

        # ------------------------------------------------------------ ⑨ 截断
        c.section("⑨ 截断标记（读取上限）")
        trunc_data = tmp / "data_trunc"
        old_max = P.MAX_READ_BYTES
        try:
            P.MAX_READ_BYTES = 1_000_000
            trunc_rel = "TRUNC-TEST/" + cv_dir.name
            exp_t = P.build_experiment(cv_dir, rel_path=trunc_rel, data_dir=trunc_data)
        finally:
            P.MAX_READ_BYTES = old_max
        c.ok(
            exp_t["quality"]["checks"]["truncated"] is True
            and any("截断" in r for r in exp_t["quality"]["reasons"]),
            "超读取上限时 quality.checks.truncated=True 且 reason 标截断",
            str(exp_t.get("quality")),
        )
        c.ok(len(exp_t["data_streams"]) >= 1, "截断读取仍尽量解码数据流")
        if exp_t["data_streams"]:
            cov = exp_t["data_streams"][0]["coverage"]
            expected_size = (cv_dir / exp_t["data_streams"][0]["source_file"]).stat().st_size
            c.ok(
                cov["truncated"] is True and cov["complete"] is False
                and cov["bytes_read"] == 1_000_000 and cov["file_size_bytes"] == expected_size,
                "stream coverage 标记 truncated/complete/bytes_read",
                str(cov),
            )

        # ------------------------------------------------------------ ⑩ 抽稀
        c.section("⑩ points_for_chart：抽稀、保极值、不改磁盘")
        chart_a = S.points_for_chart(data_dir, "DH-47a99787")
        c.ok(
            chart_a["kind"] == "eis" and chart_a["meta"]["points_total"] == 68
            and chart_a["meta"]["points_returned"] == 68
            and chart_a["meta"]["truncated"] is False,
            "EIS 图数据不足 4000 点不抽稀",
            str(chart_a.get("meta")),
        )
        series_ids = [s["id"] for s in chart_a["series"]]
        c.ok(series_ids == ["nyquist", "bode_abs", "bode_phase"], "EIS 提供 Nyquist / Bode |Z| / Bode phase 序列", str(series_ids))
        if chart_a["series"] and isinstance(doc_a, dict):
            nyq = chart_a["series"][0]
            c.ok(
                nyq["x"] == "z_re_ohm" and nyq["y"] == "z_im_ohm"
                and len(nyq["points"]) == 68
                and nyq["points"][0] == [doc_a["rows"][0][0], doc_a["rows"][0][1]],
                "Nyquist 序列 (z_re,z_im) 与原始行一致",
            )
        cv_id = exp_c["experiment_id"]
        cv_points_path = _points_file(data_dir, exp_c)
        before_sha = _sha1_file(cv_points_path)
        before_size = cv_points_path.stat().st_size
        chart_cv = S.points_for_chart(data_dir, cv_id, max_points=4000)
        cv_full = S.points(data_dir, cv_id)
        full_rows = cv_full["rows"] if isinstance(cv_full, dict) else []
        full_ys = [row[2] for row in full_rows]
        c.ok(
            chart_cv["kind"] == "cv" and len(chart_cv["series"]) == 1
            and chart_cv["series"][0]["id"] == "curve",
            "大 CV 返回 curve 序列（kind=cv）",
        )
        returned_points = chart_cv["series"][0]["points"] if chart_cv["series"] else []
        returned_ys = [point[1] for point in returned_points]
        c.ok(
            0 < len(returned_points) <= 4000 and len(returned_points) < len(full_rows),
            "大 CV 服务端抽稀为 <=4000 点",
            "%d / %d" % (len(returned_points), len(full_rows)),
        )
        c.ok(
            chart_cv["meta"]["truncated"] is True
            and chart_cv["meta"]["points_total"] == len(full_rows)
            and chart_cv["meta"]["points_returned"] == len(returned_points),
            "meta 记录 points_total/points_returned/truncated",
            str(chart_cv.get("meta")),
        )
        c.ok(
            full_ys and min(full_ys) in returned_ys and max(full_ys) in returned_ys,
            "抽稀保留全量电流 min/max 极值",
        )
        after_sha = _sha1_file(cv_points_path)
        after_size = cv_points_path.stat().st_size
        c.ok(
            before_sha == after_sha and before_size == after_size,
            "points_for_chart 不修改磁盘逐点文件",
        )
        chart_small = S.points_for_chart(data_dir, cv_id, max_points=10)
        small_pts = chart_small["series"][0]["points"] if chart_small["series"] else []
        small_ys = [point[1] for point in small_pts]
        c.ok(
            len(small_pts) <= 10 and min(full_ys) in small_ys and max(full_ys) in small_ys,
            "max_points=10 仍 <=10 且保极值",
            str(len(small_pts)),
        )
        chart_l = S.points_for_chart(data_dir, exp_l["experiment_id"])
        c.ok(
            chart_l["kind"] == "lsv" and chart_l["series"]
            and chart_l["series"][0]["id"] == "curve"
            and len(chart_l["series"][0]["points"]) <= 4000,
            "LSV 图数据 <=4000 点",
        )
        chart_missing = S.points_for_chart(data_dir, "DH-00000000")
        c.ok(
            chart_missing["kind"] is None and chart_missing["series"] == []
            and chart_missing["meta"].get("error") == "not_found",
            "不存在实验的图数据安全降级",
        )

        # ------------------------------------------------------------ ⑪ 安全
        c.section("⑪ 非法 id / 目录穿越安全")
        bad_ids = ["../manifest", "..\\manifest", "DH-../../x", "/etc/passwd", "DH-zzzzzzzz", "", None]
        bad_ok = True
        for bad in bad_ids:
            try:
                if S.get_experiment(data_dir, bad) is not None:
                    bad_ok = False
                    break
            except Exception:
                bad_ok = False
                break
        c.ok(bad_ok, "get_experiment 拒绝非法/穿越 id（返回 None 不抛）")
        c.ok(S.points(data_dir, "../x") is None, "points 拒绝穿越 id")
        c.ok(S.points(data_dir, "DH-47a99787", stream="0/../x") is None, "points 拒绝非法 stream")
        c.ok(S.points(data_dir, "DH-47a99787", stream=-1) is None, "points 拒绝负 stream")
        c.ok(S.points(data_dir, "DH-47a99787", stream=99) is None, "points 不存在 stream 返回 None")
        tamper_eid = "DH-00000000"
        current_dir = data_dir / "donghua" / "current"
        current_dir.mkdir(parents=True, exist_ok=True)
        (current_dir / (tamper_eid + ".json")).write_text(
            json.dumps({"schema_version": "donghua-current/1.0", "experiment_id": tamper_eid,
                        "revision_id": "../../../../etc/passwd"}),
            encoding="utf-8",
        )
        c.ok(S.get_experiment(data_dir, tamper_eid) is None, "篡改 current 指针不能越界读取")
        raised = False
        try:
            P.build_experiment(sample_a_dir, rel_path="../escape", data_dir=tmp / "data_bad")
        except ValueError:
            raised = True
        c.ok(raised, "build_experiment 拒绝穿越 rel_path")
        c.ok(not (tmp / "data_bad").exists(), "非法 rel_path 不落盘")

        # ------------------------------------------------------------ ⑫ sync_status
        c.section("⑫ sync_status")
        empty_status = S.sync_status(tmp / "no_such_data")
        c.ok(
            empty_status == {
                "last_ok_at": None, "last_scan_at": None,
                "errors": [], "remote_root": None, "files": {},
            },
            "sync.json 缺失返回空结构",
            str(empty_status),
        )
        sync_path = data_dir / "donghua" / "state" / "sync.json"
        sync_payload = {
            "last_ok_at": "2026-12-28T00:00:00+08:00",
            "last_scan_at": "2026-12-28T00:01:00+08:00",
            "remote_root": "D:\\测试数据\\HK",
            "files": {"a/b.dat": {"size": 10}},
            "errors": ["示例错误"],
        }
        sync_path.write_text(json.dumps(sync_payload, ensure_ascii=False), encoding="utf-8")
        status = S.sync_status(data_dir)
        c.ok(
            status["last_ok_at"] == sync_payload["last_ok_at"]
            and status["last_scan_at"] == sync_payload["last_scan_at"]
            and status["remote_root"] == sync_payload["remote_root"]
            and status["files"] == sync_payload["files"]
            and status["errors"] == sync_payload["errors"],
            "sync_status 读取约定字段",
            str(status),
        )
        sync_path.write_text("{bad json", encoding="utf-8")
        bad_status = S.sync_status(data_dir)
        c.ok(
            bad_status["last_ok_at"] is None and bad_status["errors"] == []
            and bad_status["files"] == {},
            "sync.json 损坏不抛、返回空结构",
        )
        try:
            sync_path.unlink()
        except OSError:
            pass

        # ------------------------------------------------------------ ⑬ 临时残留
        c.section("⑬ 原子写/临时文件残留检查")
        leftovers = []
        for path in data_dir.rglob("*"):
            name = path.name
            if name.endswith(".part") or ".tmp-" in name or name.startswith(".tmp-"):
                leftovers.append(str(path.relative_to(data_dir)))
        c.ok(not leftovers, "数据目录无 .tmp/.part 残留", ", ".join(leftovers[:5]))
        for root_name in ("current", "parsed", "state"):
            c.ok((data_dir / "donghua" / root_name).is_dir(), "目录存在：donghua/" + root_name)

    return c.report()


if __name__ == "__main__":
    sys.exit(main())
