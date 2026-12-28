#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""融合 / 单设备报告任务核心 + 构建器/进度页/报告库自检（A6 / T3-01、T3-02）。

    python tests/selftest_fusion_job.py
    bash scripts/check.sh --only selftest_fusion_job.py

全部使用临时 data-dir 与临时端口；不写 runtime/data、不启动真实构建子进程/AI。
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from _bootstrap import ROOT, APP_DIR  # noqa: E402

import data_contract  # noqa: E402
import donghua_parse as DH_PARSE  # noqa: E402
import donghua_store  # noqa: E402
import fusion_report as F  # noqa: E402
import report_datasets  # noqa: E402
import report_sets as R  # noqa: E402
import reports_service  # noqa: E402
from ui import layout  # noqa: E402
from ui.pages import fusion_report_page as PAGE  # noqa: E402
from selftest_console import (Checker, free_port, get_full, post_json,  # noqa: E402
                              WRITE_TOKEN, WRITE_TOKEN_PATH)

BAR = "=" * 66
SAMPLE_ROOT = ROOT / "东华测试软件原数据"
NEW = "neware_bts_188"
DH = "donghua_dh7006b"
STYLE_ATTR = re.compile(r"""style\s*=\s*["']""")
JOB_ID_RE = re.compile(r"^fj-\d{8}-\d{6}-[0-9a-f]{4}$")


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def _make_neware(data_dir: Path) -> dict:
    """最小新威数据（manifest + progress.json）；返回各角色 dataset_id。"""
    specs = [
        ("27-188-10-1", "447", True, 10),
        ("27-188-10-2", "448", True, 8),
        ("27-188-10-3", "449", True, 12),
        ("27-188-10-4", "450", True, 6),
        ("27-188-10-5", "451", True, 0),
        ("27-188-10-6", "452", False, 5),
    ]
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
    return {
        "a": data_contract.make_dataset_id(NEW, "27-188-10-1", "447"),
        "b": data_contract.make_dataset_id(NEW, "27-188-10-2", "448"),
        "c": data_contract.make_dataset_id(NEW, "27-188-10-3", "449"),
        "d": data_contract.make_dataset_id(NEW, "27-188-10-4", "450"),
        "zero": data_contract.make_dataset_id(NEW, "27-188-10-5", "451"),
        "unfinished": data_contract.make_dataset_id(NEW, "27-188-10-6", "452"),
    }


def _neware_set(set_id: str, ids: dict, *, status: str = "confirmed",
                roles: dict | None = None, params: dict | None = None) -> dict:
    if roles is None:
        roles = {role: {"dataset_id": ids[role]} for role in ("a", "b", "c", "d")}
    return {
        "schema_version": R.SCHEMA_VERSION,
        "id": set_id,
        "device_id": NEW,
        "name": "新威四角色组（自测）",
        "status": status,
        "groups": {role: {"label": R.NEWARE_ROLE_LABELS[role]} for role in ("a", "b", "c", "d")},
        "roles": roles,
        "params": copy.deepcopy(params or {}),
    }


def _clean_set(payload: dict) -> dict:
    return {k: copy.deepcopy(v) for k, v in payload.items()
            if k not in ("missing", "warnings")}


def _dh_experiment_path(data_dir: Path, experiment_id: str):
    exp = donghua_store.get_experiment(data_dir, experiment_id)
    rev = str(exp.get("revision_id") or "")
    return data_dir / "donghua" / "parsed" / experiment_id / rev / "experiment.json"


def _set_exp_status(data_dir: Path, experiment_id: str, status: str):
    path = _dh_experiment_path(data_dir, experiment_id)
    original = path.read_text(encoding="utf-8")
    doc = json.loads(original)
    doc["status"] = status
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    return path, original


def _restore_file(path: Path, original: str) -> None:
    path.write_text(original, encoding="utf-8", newline="\n")


class _Proc:
    def __init__(self, pid):
        self.pid = pid


def _make_spawn(captured: list, pid: int | None = None):
    def _spawn(cmd, cwd=None, log_path=None):
        captured.append({"cmd": list(cmd), "cwd": cwd,
                         "log": str(log_path) if log_path else None})
        return _Proc(os.getpid() if pid is None else pid)
    return _spawn


class _FakeHandler:
    """最小 handler：供 fusion_report.http_* 函数级测试（不启动 HTTP 服务）。"""

    def __init__(self, data_dir: Path, body: bytes):
        self.data_dir = data_dir
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.sent = []

    def _json(self, obj, code: int = 200):
        self.sent.append((code, obj))


def _set_state(data_dir: Path, job_id: str, **updates) -> dict:
    path = data_dir / "reports" / "fusion" / job_id / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(updates)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    return state


# ---------------------------------------------------------------------------
# ① 槽位校验矩阵
# ---------------------------------------------------------------------------

def test_validation_matrix(c: Checker, data_dir: Path, ids: dict, dh: dict) -> None:
    print(BAR); print("① 槽位校验矩阵（失败不创建目录/文件）"); print(BAR)
    c.ok(not (data_dir / "reports").exists(), "校验前：data-dir 下无 reports 目录")

    def single_neware(set_id="neware_ready", device=NEW):
        return {"device_1": {"device_id": device, "set_id": set_id}}

    def inline_neware(roles):
        return {"device_1": {"device_id": NEW, "roles": roles}}

    r = F.validate_selection(data_dir, single_neware())
    c.ok(r.get("ok") is True and r.get("report_type") == "single_neware",
         "单新威（已保存组）校验通过 → single_neware", str(r)[:160])
    c.ok(r.get("devices", [{}])[0].get("report_set_id") == "neware_ready",
         "单新威 devices[0].report_set_id 正确")

    r = F.validate_selection(data_dir, inline_neware(
        {role: {"dataset_id": ids[role]} for role in ("a", "b", "c", "d")}))
    c.ok(r.get("ok") is True and r.get("report_type") == "single_neware",
         "单新威（4 角色载荷）校验通过 → single_neware", str(r)[:160])
    c.ok(str(r.get("devices", [{}])[0].get("report_set_id") or "").startswith("neware_"),
         "单新威载荷派生 neware_<id> set_id")
    c.ok(len(r.get("devices", [{}])[0].get("report_set_sha256") or "") == 64,
         "单新威载荷 report_set_sha256 为 64 位哈希")

    r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
    c.ok(r.get("ok") is True and r.get("report_type") == "single_donghua",
         "单东华校验通过 → single_donghua", str(r)[:160])
    sel_dh = r.get("selection", {}).get(DH, {})
    c.ok(sel_dh.get("set_id") == "dh_pbsf_compare" and "roles" in sel_dh,
         "单东华 selection 展开含 set_id/roles")

    payload_dh_first = {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        "device_2": {"device_id": NEW, "set_id": "neware_ready"},
    }
    r = F.validate_selection(data_dir, payload_dh_first)
    c.ok(r.get("ok") is True and r.get("report_type") == "fusion",
         "融合（东华 × 新威）校验通过 → fusion", str(r)[:160])

    payload_nw_first = {
        "device_1": {"device_id": NEW, "set_id": "neware_ready"},
        "device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"},
    }
    r = F.validate_selection(data_dir, payload_nw_first)
    c.ok(r.get("ok") is True and r.get("report_type") == "fusion",
         "融合（新威 × 东华）任一在前均通过 → fusion", str(r)[:160])

    r = F.validate_selection(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_ready"},
        "device_2": {"device_id": NEW, "set_id": "neware_ready"},
    })
    c.ok(r.get("ok") is False and "同一台设备" in str(r.get("msg")),
         "槽 1/2 同设备被拒并说明", str(r.get("msg")))

    r = F.validate_selection(data_dir, {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        "device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"},
    })
    c.ok(r.get("ok") is False and "同一台设备" in str(r.get("msg")),
         "东华同设备被拒并说明", str(r.get("msg")))

    r = F.validate_selection(data_dir, {
        "device_1": {"device_id": "neware_bts_214", "set_id": "whatever"},
    })
    c.ok(r.get("ok") is False and "214" in str(r.get("msg"))
         and "不支持" in str(r.get("msg")),
         "214 被拒并给出原因", str(r.get("msg")))
    r = F.validate_selection(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_ready"},
        "device_2": {"device_id": "neware_bts_214", "set_id": "whatever"},
    })
    c.ok(r.get("ok") is False and "214" in str(r.get("msg")),
         "槽 2 选 214 被拒", str(r.get("msg")))

    r = F.validate_selection(data_dir, {"device_1": {"device_id": "nope", "set_id": "x"}})
    c.ok(r.get("ok") is False and "不支持" in str(r.get("msg")),
         "未知设备被拒并说明", str(r.get("msg")))

    r = F.validate_selection(data_dir, {"device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
    c.ok(r.get("ok") is False and "槽 1" in str(r.get("msg")),
         "槽 1 必选缺失被拒", str(r.get("msg")))

    r = F.validate_selection(data_dir, inline_neware({
        role: {"dataset_id": ids[role]} for role in ("a", "b", "c")}))
    c.ok(r.get("ok") is False and "缺少角色" in str(r.get("msg")) and "d" in str(r.get("msg")),
         "新威缺角色 d 被拒并指出具体角色", str(r.get("msg")))

    r = F.validate_selection(data_dir, inline_neware({
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": ids["c"]}, "d": {"dataset_id": ids["zero"]}}))
    c.ok(r.get("ok") is False and ("圈数" in str(r.get("msg")) or "0" in str(r.get("msg")))
         and "d" in str(r.get("msg")),
         "新威圈数 0 被拒并指出角色/原因", str(r.get("msg")))

    unfinished_roles = {
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": ids["unfinished"]}, "d": {"dataset_id": ids["d"]},
    }
    r = F.validate_selection(data_dir, inline_neware(unfinished_roles))
    c.ok(r.get("ok") is False and r.get("need_confirm") is True,
         "新威未完成数据集未确认 → need_confirm", str(r)[:160])
    r = F.validate_selection(data_dir, inline_neware(unfinished_roles), confirm_unfinished=True)
    c.ok(r.get("ok") is True and ids["unfinished"] in (
        r.get("selection", {}).get(NEW, {}).get("unfinished") or []),
         "新威未完成数据集确认后通过并标记 unfinished", str(r)[:200])

    r = F.validate_selection(data_dir, single_neware("neware_draft"))
    c.ok(r.get("ok") is False and "draft" in str(r.get("msg"))
         and not r.get("need_confirm"),
         "新威 draft 组被拒（非 need_confirm）", str(r.get("msg")))

    r = F.validate_selection(data_dir, single_neware("neware_missing_role"))
    c.ok(r.get("ok") is False and "缺少角色" in str(r.get("msg")),
         "已保存的新威缺角色组被拒", str(r.get("msg")))

    r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_not_exist"}})
    c.ok(r.get("ok") is False and "不存在" in str(r.get("msg")),
         "东华组不存在被拒", str(r.get("msg")))

    r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_draft_test"}})
    c.ok(r.get("ok") is False and "draft" in str(r.get("msg"))
         and not r.get("need_confirm"),
         "东华 draft 组被拒并提示先确认保存", str(r.get("msg")))

    r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_missing_member"}})
    c.ok(r.get("ok") is False and "成员不存在" in str(r.get("msg"))
         and "DH-00000000" in str(r.get("msg")),
         "东华组缺成员被拒并指出具体成员", str(r.get("msg")))

    r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_missing_role"}})
    c.ok(r.get("ok") is False and ("缺少角色" in str(r.get("msg"))
                                   or "无成员" in str(r.get("msg"))),
         "东华组缺角色被拒", str(r.get("msg")))

    exp_id = dh["roles"]["cv"]["experimental"][0]
    path, original = _set_exp_status(data_dir, exp_id, "provisional")
    try:
        r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
        c.ok(r.get("ok") is False and r.get("need_confirm") is True
             and ("provisional" in str(r.get("msg")) or "需确认" in str(r.get("msg"))),
             "东华成员 provisional 未确认 → need_confirm", str(r)[:180])
        r = F.validate_selection(
            data_dir, {"device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"}},
            confirm_unfinished=True)
        c.ok(r.get("ok") is True and exp_id in (
            r.get("selection", {}).get(DH, {}).get("unfinished") or []),
             "东华 provisional 确认后通过并标记 unfinished", str(r)[:180])
    finally:
        _restore_file(path, original)

    path, original = _set_exp_status(data_dir, exp_id, "incomplete")
    try:
        r = F.validate_selection(data_dir, {"device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
        c.ok(r.get("ok") is False
             and ("incomplete" in str(r.get("msg")) or "数据不完整" in str(r.get("msg")))
             and not r.get("need_confirm"),
             "东华成员 incomplete 一律拒绝（非 need_confirm）", str(r)[:180])
    finally:
        _restore_file(path, original)

    # 校验失败 start_job 不建目录（使用独立的小 data-dir）
    tiny = data_dir.parent / "tiny_data"
    _make_neware(tiny)
    r = F.start_job(tiny, {
        "device_1": {"device_id": NEW, "set_id": "neware_ready"},
        "device_2": {"device_id": NEW, "set_id": "neware_ready"},
    }, spawn=_make_spawn([]))
    c.ok(r.get("ok") is False and "同一台设备" in str(r.get("msg")),
         "start_job 校验失败返回明确原因", str(r.get("msg")))
    c.ok(not (tiny / "reports").exists(),
         "★ start_job 校验失败不创建 reports/fusion 目录/文件")
    r = F.start_job(tiny, {"device_1": {"device_id": NEW, "roles": {
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": ids["c"]}, "d": {"dataset_id": ids["zero"]}}}}, spawn=_make_spawn([]))
    c.ok(r.get("ok") is False and not (tiny / "reports").exists(),
         "★ 圈数 0 校验失败不建目录", str(r.get("msg")))

    c.ok(not (data_dir / "reports").exists(),
         "★ 全部校验失败后主 data-dir 仍无 reports 目录")


# ---------------------------------------------------------------------------
# ② 页面渲染（构建器 / 报告库空态 / 进度页）
# ---------------------------------------------------------------------------

def test_pages(c: Checker, data_dir: Path) -> None:
    print(BAR); print("② 页面渲染：构建器 / 报告库空态 / 进度页"); print(BAR)
    html = PAGE.render_builder(data_dir).decode("utf-8")
    markers = [
        "生成报告", "槽 1（必选）", "添加第二台设备", "新威 BTS 8 通道", "东华 DH7006B",
        "新威 214（80 通道）", "本期无支持组合", "长循环 · 实验样", "长循环 · 对比样",
        "倍率 · 实验样", "倍率 · 对比样", "生成草稿并预览", "保存为新威组",
        "报告参数", "生成报告", "frStart", "frBoot", "dh_pbsf_compare",
        "neware_ready", "CV 成员（2）", "EIS 成员（16）", "LSV 成员（12）",
        "数据集配置", "默认假设",
    ]
    missing = [m for m in markers if m not in html]
    c.ok(not missing, "构建器含槽位/设备卡片/角色下拉/报告组/草稿按钮/参数表单/生成按钮",
         str(missing))
    field_missing = [f for f in F.PARAM_DEFAULTS_KEYS
                     if ("id='frp_%s'" % f) not in html]
    c.ok(not field_missing, "参数表单含全部冻结字段（19 项）", str(field_missing))
    c.ok("active_mass_mg" in html and "默认假设：未在数据中实测时按 2 mg 计" in html,
         "参数表单标注 active_mass_mg 默认假设 2 mg")
    c.ok("暂未接入统一报告生成" not in html, "构建器无「暂未接入统一报告生成」")
    c.ok("为四个角色选择具体数据集" not in html, "新构建器不含旧四角色页文案")
    c.ok(not STYLE_ATTR.search(html), "构建器无内联 style=")
    c.ok(re.search(r"<script type='application/json' id='frBoot'>", html) is not None,
         "构建器内嵌 boot JSON 供 JS 使用")
    c.ok(html.count("fr-device on") == 0, "无参进入时槽 1 未预选设备")

    pre = PAGE.render_builder(data_dir, None, {"instrument": "donghua"}).decode("utf-8")
    c.ok("class='fr-device on'" in pre and "data-device='donghua_dh7006b'" in pre,
         "?instrument=donghua 预选东华设备")
    m = re.search(r"id='frpsrc_area_cm2'[^>]*data-source='([^']*)'", pre)
    c.ok(bool(m) and m.group(1) == "from_set", "预选东华时参数 area_cm2 来源=from_set")
    m = re.search(r"id='frp_area_cm2'[^>]*value='([^']*)'", pre)
    c.ok(bool(m) and m.group(1) == "1.0", "预选东华时参数 area_cm2 预填组参数 1.0")
    m = re.search(r"id='frpsrc_active_mass_mg'[^>]*data-source='([^']*)'", pre)
    c.ok(bool(m) and m.group(1) == "default", "active_mass_mg 来源=default（默认假设）")
    c.ok(not STYLE_ATTR.search(pre), "预选构建器无内联 style=")

    unknown = PAGE.render_builder(data_dir, None, {"instrument": "weird"}).decode("utf-8")
    c.ok("未识别的设备参数" in unknown, "未知 instrument 在构建器内给出提示")

    lib = PAGE.render_library(data_dir).decode("utf-8")
    c.ok("还没有报告任务" in lib and "/neware/reports/new" in lib,
         "报告库空态提示去生成报告")
    c.ok(not STYLE_ATTR.search(lib), "报告库无内联 style=")

    job_missing = PAGE.render_job(data_dir, "fj-20990101-000000-aaaa").decode("utf-8")
    c.ok("任务不存在" in job_missing and "返回报告库" in job_missing,
         "进度页：任务不存在友好提示")


# ---------------------------------------------------------------------------
# ③ start_job / inputs / state / status / get_job / list_jobs / serve_report
# ---------------------------------------------------------------------------

def test_start_and_status(c: Checker, data_dir: Path, ids: dict) -> dict:
    print(BAR); print("③ start_job / inputs.json / state.json / status / 报告库摘要"); print(BAR)
    old_env = os.environ.pop("BATTERYLAB_FUSION_MOCK_AI", None)
    nw_files_before = len(list((data_dir / "report_sets").glob("neware_*.json")))
    try:
        captured = []
        spawn = _make_spawn(captured)
        payload = {
            "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
            "device_2": {"device_id": NEW, "roles": {
                role: {"dataset_id": ids[role]} for role in ("a", "b", "c", "d")}},
            "params": {"report_title": "自定义标题", "area_cm2": 1.0},
        }
        r = F.start_job(data_dir, payload, spawn=spawn)
        c.ok(r.get("ok") is True and JOB_ID_RE.match(str(r.get("job_id") or "")),
             "start_job 融合任务成功并返回 fj-<日期>-<时间>-<4hex>", str(r)[:160])
        job1 = str(r.get("job_id") or "")
        job_dir = data_dir / "reports" / "fusion" / job1
        c.ok(job_dir.is_dir(), "任务目录 runtime/data/reports/fusion/<job_id>/ 已创建")
        c.ok((data_dir / "reports" / "fusion" / "state.lock").exists() is False,
             "start_job 结束已释放 state.lock")

        cmd = captured[0]["cmd"] if captured else []
        c.ok(len(cmd) >= 6 and cmd[0] == sys.executable
             and cmd[1].endswith("fusion_report_build.py"),
             "子进程命令：python app/fusion_report_build.py", str(cmd[:2]))
        c.ok("--job-dir" in cmd and str(job_dir) in cmd
             and "--data-dir" in cmd and str(data_dir) in cmd,
             "子进程参数含 --job-dir <dir> --data-dir <dir>")
        c.ok("--mock-ai" not in cmd, "默认不追加 --mock-ai")
        c.ok(captured and captured[0].get("log") == str(job_dir / "build.log"),
             "子进程输出重定向到 build.log")

        inputs = json.loads((job_dir / "inputs.json").read_text(encoding="utf-8"))
        c.ok(inputs.get("schema_version") == "fusion-inputs/1.0"
             and inputs.get("job_id") == job1
             and inputs.get("report_type") == "fusion",
             "inputs.json：schema_version/job_id/report_type 正确", str(inputs)[:160])
        c.ok("+08:00" in str(inputs.get("created_at") or ""),
             "inputs.json.created_at 带 +08:00 时区", str(inputs.get("created_at")))
        c.ok(set(inputs.keys()) >= {"schema_version", "job_id", "created_at", "report_type",
                                    "device_1", "device_2", "params", "selection"},
             "inputs.json 顶层键齐全", str(sorted(inputs.keys())))

        dh_saved = R.get_set(data_dir, "dh_pbsf_compare")
        c.ok(inputs["device_1"].get("device_id") == DH
             and inputs["device_1"].get("report_set_id") == "dh_pbsf_compare"
             and inputs["device_1"].get("report_set_sha256") == R.set_sha256(dh_saved),
             "device_1：东华组 id 与 set_sha256 一致")
        nw_id = str(inputs["device_2"].get("report_set_id") or "")
        nw_saved = R.get_set(data_dir, nw_id)
        c.ok(nw_id.startswith("neware_") and nw_saved is not None,
             "新威未保存组由 start_job 自动生成并保存 neware_<id>.json", nw_id)
        c.ok(nw_saved.get("status") == "confirmed", "自动生成的新威组 status=confirmed")
        c.ok(inputs["device_2"].get("report_set_sha256") == R.set_sha256(nw_saved),
             "device_2：report_set_sha256 与 set_sha256 一致")
        c.ok((data_dir / "report_sets" / (nw_id + ".json")).is_file()
             and len(list((data_dir / "report_sets").glob("neware_*.json"))) == nw_files_before + 1,
             "自动组落盘在 report_sets/neware_<id>.json（仅新增 1 个）")
        nw_files_after_first = len(list((data_dir / "report_sets").glob("neware_*.json")))

        params = inputs.get("params") or {}
        c.ok(set(params.keys()) == set(F.PARAM_DEFAULTS_KEYS),
             "params 含全部冻结字段（19 项）", str(sorted(params.keys())))
        c.ok(all(isinstance(v, dict) and set(v.keys()) == {"value", "source"}
                 and v.get("source") in ("from_set", "default", "user")
                 for v in params.values()),
             "params 每项均为 {value, source} 且 source 合法")
        sources = {v.get("source") for v in params.values()}
        c.ok(sources == {"from_set", "default", "user"},
             "params 三种来源（from_set/default/user）都出现", str(sources))
        c.ok(params["report_title"] == {"value": "自定义标题", "source": "user"},
             "用户改 report_title → user", str(params["report_title"]))
        c.ok(params["area_cm2"] == {"value": 1.0, "source": "from_set"},
             "用户传值等于组参数 area_cm2 → from_set", str(params["area_cm2"]))
        c.ok(params["active_mass_mg"] == {"value": 2.0, "source": "default"},
             "active_mass_mg 未给 → 默认假设 2.0", str(params["active_mass_mg"]))
        c.ok(params["experimental_label"].get("source") == "from_set"
             and params["experimental_label"].get("value") == "1 wt% PBSF",
             "experimental_label 来自东华组 groups", str(params["experimental_label"]))
        c.ok(params["n_cv"].get("source") == "default" and params["n_cv"].get("value") == 1,
             "n_cv 默认值 1 来源 default", str(params["n_cv"]))

        selection = inputs.get("selection") or {}
        c.ok(set(selection.keys()) == {DH, NEW}, "selection 含两台设备")
        dh_roles = selection.get(DH, {}).get("roles") or {}
        cv_exp = (dh_roles.get("cv") or {}).get("experimental") or []
        c.ok(bool(cv_exp) and all(
            k in cv_exp[0] for k in ("experiment_id", "label", "revision_id", "status", "types")),
             "selection 东华成员快照含 label/experiment_id/revision_id 等", str(cv_exp[:1])[:200])
        c.ok(len((dh_roles.get("eis") or {}).get("experimental") or []) == 8
             and len((dh_roles.get("lsv") or {}).get("control") or []) == 6,
             "selection 东华 EIS 8/组、LSV 6/组快照齐全")
        nw_roles = selection.get(NEW, {}).get("roles") or {}
        c.ok(set(nw_roles.keys()) == {"a", "b", "c", "d"}
             and nw_roles["a"].get("dataset_id") == ids["a"]
             and nw_roles["a"].get("cycles") == 10,
             "selection 新威四角色展开（dataset_id/圈数）", str(nw_roles)[:160])

        state = json.loads((job_dir / "state.json").read_text(encoding="utf-8"))
        c.ok(state.get("job_id") == job1 and state.get("state") == "running"
             and state.get("stage") == "validate",
             "初始 state.json：running / stage=validate")
        c.ok(state.get("stages") == F.STAGES, "state.json.stages 为 8 阶段列表", str(state.get("stages")))
        c.ok(state.get("pid") == os.getpid() and state.get("ended_at") is None
             and state.get("error") is None and state.get("report_type") == "fusion",
             "state.json 记录 pid/ended_at/error/report_type")

        # 并发：已有 running 任务 → 第二次拒绝
        before = len(list((data_dir / "reports" / "fusion").glob("fj-*")))
        r2 = F.start_job(data_dir, payload, spawn=spawn)
        c.ok(r2.get("ok") is False and "已有报告任务在运行" in str(r2.get("msg")),
             "已有融合任务 running → 第二次 start_job 被拒", str(r2.get("msg")))
        after = len(list((data_dir / "reports" / "fusion").glob("fj-*")))
        c.ok(after == before, "并发被拒时不创建新任务目录")

        # status 增量
        (job_dir / "build.log").write_text("line1\nline2\n", encoding="utf-8")
        st = F.status(data_dir, job1, 0)
        c.ok(st.get("ok") is True and st.get("lines") == ["line1", "line2"]
             and st.get("next") == 2 and st.get("done") is False,
             "status(since=0) 返回全部日志增量与 next=2", str(st))
        st = F.status(data_dir, job1, 2)
        c.ok(st.get("lines") == [] and st.get("next") == 2,
             "status(since=2) 返回空增量、next 不变")
        with open(job_dir / "build.log", "a", encoding="utf-8") as fh:
            fh.write("line3\n")
        st = F.status(data_dir, job1, 2)
        c.ok(st.get("lines") == ["line3"] and st.get("next") == 3,
             "status(since=2) 增量返回新增 line3", str(st))
        _set_state(data_dir, job1, stage="compute")
        st = F.status(data_dir, job1, 3)
        c.ok(st.get("stage") == "compute" and st.get("state") == "running",
             "status 反映 state.json 的 stage 变化")
        st = F.status(data_dir, job1, 999)
        c.ok(st.get("lines") == [] and st.get("next") == 3,
             "since 超过日志行数按末尾处理（不报错）")
        c.ok(F.status(data_dir, "fj-nope").get("ok") is False,
             "status 不存在的任务返回 ok=false")
        c.ok(F.status(data_dir, "../../etc/passwd").get("ok") is False,
             "status 非法 job_id（路径穿越）被拒")

        # 完成 + report.html
        _set_state(data_dir, job1, state="done", stage="render",
                   ended_at="2026-12-28T12:00:00+08:00", error=None)
        (job_dir / "report.html").write_text("<html>fusion-ok</html>", encoding="utf-8")
        st = F.status(data_dir, job1, 0)
        c.ok(st.get("state") == "done" and st.get("done") is True
             and st.get("error") is None and st.get("stage") == "render",
             "status 完成态：state=done / done=true / stage=render")
        c.ok(len(st.get("lines") or []) == 3, "完成态仍返回全部日志行")

        job = F.get_job(data_dir, job1)
        c.ok(isinstance(job, dict) and job.get("job_id") == job1,
             "get_job 返回任务摘要")
        c.ok(job.get("state") == "done" and job.get("report_type") == "fusion"
             and job.get("has_report") is True,
             "get_job 摘要含 state/report_type/has_report")
        c.ok("东华 DH7006B" in job.get("name", "") and "新威 BTS 8 通道" in job.get("name", ""),
             "get_job.name 含设备组合", str(job.get("name")))
        c.ok(len(job.get("devices") or []) == 2
             and job["devices"][0].get("report_set_id") == "dh_pbsf_compare",
             "get_job.devices 含设备/报告组", str(job.get("devices")))
        c.ok(F.get_job(data_dir, "fj-nope") is None
             and F.get_job(data_dir, "../x") is None,
             "get_job 不存在/非法 id 返回 None")

        # serve_report
        miss = F.serve_report(data_dir, "fj-nope")
        c.ok(miss.get("ok") is False and "报告尚未生成或已删除" in str(miss.get("msg")),
             "serve_report 缺失 → 明确错误文案", str(miss))
        ok = F.serve_report(data_dir, job1)
        c.ok(ok.get("ok") is True and ok.get("bytes") == b"<html>fusion-ok</html>"
             and ok.get("content_type") == "text/html; charset=utf-8",
             "serve_report 成功返回 report.html 字节")
        dl = F.serve_report(data_dir, job1, download=True)
        c.ok(dl.get("filename") == "融合报告_%s.html" % job1,
             "serve_report 下载文件名 融合报告_<job_id>.html", str(dl.get("filename")))

        # 新威在前 + mock_ai payload → 复用自动组、追加 --mock-ai
        payload_nw = {
            "device_1": {"device_id": NEW, "roles": {
                role: {"dataset_id": ids[role]} for role in ("a", "b", "c", "d")}},
            "device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"},
            "mock_ai": True,
        }
        captured.clear()
        r = F.start_job(data_dir, payload_nw, spawn=spawn)
        c.ok(r.get("ok") is True, "新威在前 + 东华在后融合任务成功", str(r)[:160])
        job2 = str(r.get("job_id") or "")
        inputs2 = json.loads((data_dir / "reports" / "fusion" / job2 / "inputs.json")
                             .read_text(encoding="utf-8"))
        c.ok(inputs2["device_1"].get("device_id") == NEW
             and inputs2["device_1"].get("report_set_id") == nw_id,
             "新威在前复用同一自动组 set_id（稳定派生）")
        c.ok(len(list((data_dir / "report_sets").glob("neware_*.json"))) == nw_files_after_first,
             "同一 4 角色选择再次启动不产生重复 neware 组文件")
        c.ok(captured and captured[-1]["cmd"][-1] == "--mock-ai",
             "payload.mock_ai=true 时命令末尾追加 --mock-ai", str(captured[-1]["cmd"] if captured else []))
        _set_state(data_dir, job2, state="done", stage="render",
                   ended_at="2026-12-28T12:01:00+08:00")
        (data_dir / "reports" / "fusion" / job2 / "report.html").write_text(
            "<html>fusion-2</html>", encoding="utf-8")

        # 环境变量 mock + 单东华
        os.environ["BATTERYLAB_FUSION_MOCK_AI"] = "1"
        captured.clear()
        r = F.start_job(data_dir, {
            "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        }, spawn=spawn)
        c.ok(r.get("ok") is True, "单东华任务成功", str(r)[:160])
        job3 = str(r.get("job_id") or "")
        inputs3 = json.loads((data_dir / "reports" / "fusion" / job3 / "inputs.json")
                             .read_text(encoding="utf-8"))
        c.ok(inputs3.get("report_type") == "single_donghua" and inputs3.get("device_2") is None,
             "单设备东华 report_type=single_donghua，device_2=null")
        c.ok(captured and captured[-1]["cmd"][-1] == "--mock-ai",
             "环境变量 BATTERYLAB_FUSION_MOCK_AI=1 时追加 --mock-ai")
        _set_state(data_dir, job3, state="done", stage="render",
                   ended_at="2026-12-28T12:02:00+08:00")
        (data_dir / "reports" / "fusion" / job3 / "report.html").write_text(
            "<html>dh-only</html>", encoding="utf-8")
        os.environ.pop("BATTERYLAB_FUSION_MOCK_AI", None)

        # 单新威（已保存组）
        captured.clear()
        r = F.start_job(data_dir, {
            "device_1": {"device_id": NEW, "set_id": "neware_ready"},
        }, spawn=spawn)
        c.ok(r.get("ok") is True, "单新威（已保存组）任务成功", str(r)[:160])
        job4 = str(r.get("job_id") or "")
        inputs4 = json.loads((data_dir / "reports" / "fusion" / job4 / "inputs.json")
                             .read_text(encoding="utf-8"))
        c.ok(inputs4.get("report_type") == "single_neware"
             and inputs4["device_1"].get("report_set_id") == "neware_ready"
             and inputs4.get("device_2") is None,
             "单设备新威 report_type=single_neware，device_2=null")
        _set_state(data_dir, job4, state="done", stage="render",
                   ended_at="2026-12-28T12:03:00+08:00")
        (data_dir / "reports" / "fusion" / job4 / "report.html").write_text(
            "<html>nw-only</html>", encoding="utf-8")

        # 确认未完成：新威未完成角色（inline）→ need_confirm → 确认后成功
        unfinished_payload = {
            "device_1": {"device_id": NEW, "roles": {
                "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
                "c": {"dataset_id": ids["unfinished"]}, "d": {"dataset_id": ids["d"]}}},
        }
        captured.clear()
        r = F.start_job(data_dir, unfinished_payload, spawn=spawn)
        c.ok(r.get("ok") is False and r.get("need_confirm") is True,
             "start_job 未完成数据集未确认 → need_confirm", str(r)[:160])
        r = F.start_job(data_dir, unfinished_payload, confirm_unfinished=True, spawn=spawn)
        c.ok(r.get("ok") is True, "start_job confirm_unfinished=true 通过", str(r)[:160])
        job5 = str(r.get("job_id") or "")
        _set_state(data_dir, job5, state="done", stage="render",
                   ended_at="2026-12-28T12:04:00+08:00")
        (data_dir / "reports" / "fusion" / job5 / "report.html").write_text(
            "<html>unfinished</html>", encoding="utf-8")

        # spawn 异常 → state failed + 释放锁（保留目录供排查）
        def boom_spawn(cmd, cwd=None, log_path=None):
            raise RuntimeError("boom")
        r = F.start_job(data_dir, {"device_1": {"device_id": NEW, "set_id": "neware_ready"}},
                        spawn=boom_spawn)
        c.ok(r.get("ok") is False and "启动构建进程失败" in str(r.get("msg")),
             "spawn 异常返回 ok=false 并说明", str(r.get("msg")))
        c.ok(not (data_dir / "reports" / "fusion" / "state.lock").exists(),
             "spawn 异常后锁已释放")
        failed_dirs = [p for p in (data_dir / "reports" / "fusion").glob("fj-*")
                       if p.is_dir() and (p / "state.json").is_file()
                       and json.loads((p / "state.json").read_text(encoding="utf-8")).get("state") == "failed"]
        c.ok(bool(failed_dirs), "spawn 异常保留任务目录且 state=failed（供排查）")
        if failed_dirs:
            fst = json.loads((failed_dirs[0] / "state.json").read_text(encoding="utf-8"))
            c.ok("boom" in str(fst.get("error")) and fst.get("ended_at"),
                 "失败 state.json 含 error 与 ended_at")
        return {"job1": job1, "job2": job2, "job3": job3, "job4": job4, "nw_id": nw_id}
    finally:
        if old_env is not None:
            os.environ["BATTERYLAB_FUSION_MOCK_AI"] = old_env
        else:
            os.environ.pop("BATTERYLAB_FUSION_MOCK_AI", None)


# ---------------------------------------------------------------------------
# ④ 并发锁 / 陈旧锁 / 旧 SOH 互查 / 取消
# ---------------------------------------------------------------------------

def test_locks_and_cancel(c: Checker, data_dir: Path, ids: dict) -> None:
    print(BAR); print("④ 并发锁 / 陈旧锁 / 旧 SOH 互查 / 取消"); print(BAR)
    fusion_root = data_dir / "reports" / "fusion"
    spawn = _make_spawn([])
    payload = {"device_1": {"device_id": NEW, "set_id": "neware_ready"}}

    # 活进程持有的锁 → 拒绝
    lock_path = fusion_root / "state.lock"
    lock_path.write_text(json.dumps({"pid": os.getpid(), "created_at": "2026-12-28T12:00:00+08:00"}),
                         encoding="utf-8")
    before = len(list(fusion_root.glob("fj-*")))
    r = F.start_job(data_dir, payload, spawn=spawn)
    c.ok(r.get("ok") is False and ("已有报告任务在运行" in str(r.get("msg"))
                                   or "锁" in str(r.get("msg"))),
         "锁被活进程持有时 start_job 被拒", str(r.get("msg")))
    c.ok(len(list(fusion_root.glob("fj-*"))) == before, "锁拒绝时不创建新任务目录")
    lock_path.unlink()

    # 陈旧锁（死 pid）→ 清理并继续
    lock_path.write_text(json.dumps({"pid": 9999999, "created_at": "2026-12-28T11:00:00+08:00"}),
                         encoding="utf-8")
    r = F.start_job(data_dir, payload, spawn=spawn)
    c.ok(r.get("ok") is True, "陈旧锁（死 pid）被清理后任务可启动", str(r)[:160])
    c.ok(not lock_path.exists(), "任务启动后锁已释放")
    stale_job = str(r.get("job_id") or "")
    _set_state(data_dir, stale_job, state="done", stage="render",
               ended_at="2026-12-28T12:10:00+08:00")

    # 旧 SOH running → 拒绝稍后
    log_p, state_p = reports_service.report_paths(data_dir)
    log_p.parent.mkdir(parents=True, exist_ok=True)
    log_p.write_text("正在跑旧报告...\n", encoding="utf-8")
    state_p.write_text(json.dumps({
        "state": "running", "pid": os.getpid(), "ch_a": "10-1", "ch_b": "10-2",
        "started_at": "2026-12-28T12:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    try:
        c.ok(reports_service.report_state(data_dir).get("state") == "running",
             "夹具：旧 SOH report_state 返回 running")
        before = len(list(fusion_root.glob("fj-*")))
        r = F.start_job(data_dir, payload, spawn=spawn)
        c.ok(r.get("ok") is False and "稍后" in str(r.get("msg")),
             "旧 SOH running 时拒绝新任务并提示稍后再试", str(r.get("msg")))
        c.ok(len(list(fusion_root.glob("fj-*"))) == before,
             "旧 SOH running 拒绝时不创建新任务目录")
    finally:
        state_p.unlink()
        log_p.unlink()

    # 取消：新建一个 running 任务（假 spawn pid=本进程，不真杀）
    r = F.start_job(data_dir, payload, spawn=spawn)
    c.ok(r.get("ok") is True, "取消测试用 running 任务已创建", str(r)[:120])
    job_id = str(r.get("job_id") or "")
    killed = []
    r = F.cancel(data_dir, job_id, _read_cmdline=lambda pid: None)
    c.ok(r.get("ok") is False and "无法核对" in str(r.get("msg")),
         "取消：读不到进程命令行 → 保守拒绝", str(r.get("msg")))
    r = F.cancel(data_dir, job_id,
                 _read_cmdline=lambda pid: ["python", "app/other_task.py"],
                 _kill=lambda pid: killed.append(pid))
    c.ok(r.get("ok") is False and "不是本次融合报告任务" in str(r.get("msg"))
         and not killed,
         "取消：cmdline 不匹配 → 拒绝且不发信号", str(r.get("msg")))
    r = F.cancel(data_dir, job_id, _verify=lambda pid: False, _kill=lambda pid: killed.append(pid))
    c.ok(r.get("ok") is False and not killed, "取消：注入 _verify=False → 拒绝")
    r = F.cancel(data_dir, job_id,
                 _read_cmdline=lambda pid: ["python", "-u", "app/fusion_report_build.py",
                                            "--job-dir", "x"],
                 _kill=lambda pid: killed.append(pid))
    c.ok(r.get("ok") is True and killed == [os.getpid()],
         "取消：cmdline 匹配 → 仅终止该 pid（注入 _kill 未真杀）", str(r))
    st = json.loads((fusion_root / job_id / "state.json").read_text(encoding="utf-8"))
    c.ok(st.get("state") == "cancelled" and st.get("ended_at"),
         "取消后 state.json：cancelled + ended_at")
    c.ok("已取消" in (fusion_root / job_id / "build.log").read_text(encoding="utf-8"),
         "取消后在 build.log 追加取消记录")
    r = F.cancel(data_dir, job_id)
    c.ok(r.get("ok") is False and "已结束" in str(r.get("msg")),
         "取消：已结束任务明确提示无需取消", str(r.get("msg")))
    r = F.cancel(data_dir, "fj-nope")
    c.ok(r.get("ok") is False and "不存在" in str(r.get("msg")),
         "取消：任务不存在明确提示", str(r.get("msg")))

    # 取消: pid 已死 → 明确提示并标记 failed
    dead_dir = fusion_root / "fj-20260101-000000-dead"
    dead_dir.mkdir(parents=True, exist_ok=True)
    (dead_dir / "inputs.json").write_text(json.dumps({
        "schema_version": "fusion-inputs/1.0", "job_id": dead_dir.name,
        "created_at": "2026-01-01T00:00:00+08:00", "report_type": "single_neware",
        "device_1": {"device_id": NEW, "report_set_id": "neware_ready",
                     "report_set_sha256": "0" * 64},
        "device_2": None, "params": {}, "selection": {},
    }), encoding="utf-8")
    (dead_dir / "state.json").write_text(json.dumps({
        "job_id": dead_dir.name, "state": "running", "stage": "compute",
        "stages": F.STAGES, "started_at": "2026-01-01T00:00:00+08:00",
        "ended_at": None, "pid": 9999999, "error": None, "report_type": "single_neware",
    }), encoding="utf-8")
    r = F.cancel(data_dir, dead_dir.name)
    c.ok(r.get("ok") is False and ("不在运行" in str(r.get("msg"))
                                   or "无需取消" in str(r.get("msg"))),
         "取消：pid 已不在 → 明确提示", str(r.get("msg")))
    st = json.loads((dead_dir / "state.json").read_text(encoding="utf-8"))
    c.ok(st.get("state") == "failed", "取消/状态读取：进程已退出的 running 回收为 failed")

    src = (APP_DIR / "fusion_report.py").read_text(encoding="utf-8")
    c.ok("pkill" not in src.lower(), "★ fusion_report.py 不含 pkill（禁止按命令行模糊杀进程）")
    c.ok("shell=True" not in src, "fusion_report.py 不用 shell=True 启动子进程")


# ---------------------------------------------------------------------------
# ⑤ 报告库列表排序 / 坏目录跳过 / 陈旧 running 状态回收
# ---------------------------------------------------------------------------

def test_list_jobs(c: Checker, data_dir: Path, ctx: dict) -> None:
    print(BAR); print("⑤ 报告库 list_jobs / get_job 摘要与坏目录容错"); print(BAR)
    fusion_root = data_dir / "reports" / "fusion"
    # 两个已知时间的任务用于排序断言
    for name, created, dev in (
        ("fj-20250101-000000-aaaa", "2025-01-01T00:00:00+08:00", "单设备分析报告（新威）"),
        ("fj-20250102-000000-bbbb", "2025-01-02T00:00:00+08:00", "单设备分析报告（东华）"),
    ):
        d = fusion_root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "inputs.json").write_text(json.dumps({
            "schema_version": "fusion-inputs/1.0", "job_id": name,
            "created_at": created, "report_type": "single_neware",
            "device_1": {"device_id": NEW, "report_set_id": "neware_ready",
                         "report_set_sha256": "0" * 64},
            "device_2": None, "params": {}, "selection": {},
        }), encoding="utf-8")
        (d / "state.json").write_text(json.dumps({
            "job_id": name, "state": "done", "stage": "render", "stages": F.STAGES,
            "started_at": created, "ended_at": created, "pid": None, "error": None,
            "report_type": "single_neware",
        }), encoding="utf-8")
        (d / "report.html").write_text("<html>old</html>", encoding="utf-8")
    # 坏目录 / 无关文件
    (fusion_root / "fj-baddir").mkdir(parents=True, exist_ok=True)
    (fusion_root / "fj-baddir" / "state.json").write_text("{bad json", encoding="utf-8")
    (fusion_root / "notes.txt").write_text("x", encoding="utf-8")
    (fusion_root / "fj-20250103-000000-cccc").mkdir(parents=True, exist_ok=True)
    (fusion_root / "fj-20250103-000000-cccc" / "inputs.json").write_text(
        "not a dict", encoding="utf-8")

    jobs = F.list_jobs(data_dir)
    ids = [j["job_id"] for j in jobs]
    c.ok(all(job_id != "fj-baddir" and job_id != "fj-20250103-000000-cccc" for job_id in ids),
         "list_jobs 跳过坏目录（无崩溃）", str(ids))
    c.ok("fj-20250102-000000-bbbb" in ids and "fj-20250101-000000-aaaa" in ids,
         "list_jobs 含正常任务")
    idx_new = ids.index("fj-20250102-000000-bbbb")
    idx_old = ids.index("fj-20250101-000000-aaaa")
    c.ok(idx_new < idx_old, "list_jobs 按创建时间倒序", str(ids))
    c.ok(F.list_jobs(data_dir / "no_such_dir") == [], "list_jobs 目录不存在返回 []")

    # 陈旧 running（pid 已死）在 status/get_job 时回收
    stale = fusion_root / "fj-20260101-000000-stal"
    stale.mkdir(parents=True, exist_ok=True)
    (stale / "state.json").write_text(json.dumps({
        "job_id": stale.name, "state": "running", "stage": "compute",
        "stages": F.STAGES, "started_at": "2026-01-01T00:00:00+08:00",
        "ended_at": None, "pid": 9999999, "error": None, "report_type": "single_neware",
    }), encoding="utf-8")
    st = F.status(data_dir, stale.name, 0)
    c.ok(st.get("ok") is True and st.get("state") == "failed" and st.get("done") is True
         and "进程已退出" in str(st.get("error")),
         "status 将 pid 已死的 running 回收为 failed", str(st))
    persisted = json.loads((stale / "state.json").read_text(encoding="utf-8"))
    c.ok(persisted.get("state") == "failed" and persisted.get("ended_at"),
         "回收结果写回 state.json")

    # 报告库页面渲染列表（有任务时）
    lib = PAGE.render_library(data_dir).decode("utf-8")
    c.ok(ctx["job1"] in lib and "东华 DH7006B" in lib and "打开" in lib and "下载" in lib,
         "报告库列表含任务名/设备/打开/下载链接")
    c.ok("/report/fusion/report?id=" + ctx["job1"] in lib
         and "dl=1" in lib,
         "报告库 done 任务含打开与下载链接")
    c.ok(not STYLE_ATTR.search(lib), "报告库列表无内联 style=")


# ---------------------------------------------------------------------------
# ⑥ 报告集草稿 / 保存接口（函数级 + HTTP handler 级）
# ---------------------------------------------------------------------------

def test_report_sets_api(c: Checker, data_dir: Path) -> None:
    print(BAR); print("⑥ /report-sets/draft 与 /report-sets/save（函数级 + handler 级）"); print(BAR)
    fresh = data_dir.parent / "sets_api_data"
    (fresh / "donghua").mkdir(parents=True, exist_ok=True)
    shutil.copytree(data_dir / "donghua", fresh / "donghua", dirs_exist_ok=True)
    sets_dir = fresh / "report_sets"
    c.ok(not sets_dir.exists(), "草稿测试前：report_sets 目录不存在")

    r = F.report_sets_draft(fresh, {"device_id": "donghua_dh7006b"})
    c.ok(r.get("ok") is True and isinstance(r.get("draft"), dict),
         "函数级草稿：ok=true 返回 draft", str(r)[:120])
    draft = r.get("draft") or {}
    total = sum(len(draft.get("roles", {}).get(role, {}).get(group, []))
                for role in ("cv", "eis", "lsv")
                for group in ("experimental", "control"))
    c.ok(total == 30 and len(draft["roles"]["cv"]["experimental"]) == 1
         and len(draft["roles"]["eis"]["experimental"]) == 8
         and len(draft["roles"]["lsv"]["control"]) == 6,
         "草稿 CV2/EIS16/LSV12 = 30 个实验", str(total))
    c.ok(draft.get("status") == "draft" and "missing" in draft and "warnings" in draft,
         "草稿带 status=draft / missing / warnings")
    c.ok(not (fresh / "report_sets").exists(),
         "★ /report-sets/draft 默认不落盘（report_sets 目录未创建）")

    # save 剔除 missing/warnings 并保存 confirmed
    payload = _clean_set(draft)
    payload["status"] = "confirmed"
    payload["missing"] = [{"x": 1}]
    payload["warnings"] = ["w1"]
    r = F.report_sets_save(fresh, payload)
    c.ok(r.get("ok") is True and r.get("set_id") == "dh_pbsf_compare",
         "函数级保存：ok=true set_id=dh_pbsf_compare", str(r)[:160])
    saved = R.get_set(fresh, "dh_pbsf_compare")
    c.ok(saved is not None and saved.get("status") == "confirmed",
         "保存后可读回 confirmed 组")
    c.ok("missing" not in saved and "warnings" not in saved,
         "★ 保存前剔除 missing / warnings 键")
    c.ok((fresh / "report_sets" / "dh_pbsf_compare.json").is_file(),
         "保存落盘 report_sets/dh_pbsf_compare.json")

    # 非法 payload
    r = F.report_sets_save(fresh, {"schema_version": "bad"})
    c.ok(r.get("ok") is False and r.get("msg"), "非法 payload 返回 ok=false + msg", str(r))
    r = F.report_sets_save(fresh, {"schema_version": R.SCHEMA_VERSION, "id": "../evil",
                                   "device_id": DH, "name": "x", "status": "confirmed",
                                   "roles": {}})
    c.ok(r.get("ok") is False, "非法 id（路径穿越）被拒", str(r))
    bad_member = _clean_set(draft)
    bad_member["id"] = "dh_bad_member"
    bad_member["status"] = "confirmed"
    bad_member["roles"]["cv"]["experimental"] = ["DH-00000000"]
    r = F.report_sets_save(fresh, bad_member)
    c.ok(r.get("ok") is False and "成员不存在" in str(r.get("msg")),
         "confirmed 组合法性校验：成员不存在被拒", str(r.get("msg")))
    c.ok(not (fresh / "report_sets" / "dh_bad_member.json").exists(),
         "被拒不落盘")

    # save=true 草稿保存
    fresh2 = data_dir.parent / "sets_api_save"
    (fresh2 / "donghua").mkdir(parents=True, exist_ok=True)
    shutil.copytree(data_dir / "donghua", fresh2 / "donghua", dirs_exist_ok=True)
    r = F.report_sets_draft(fresh2, {"device_id": "donghua_dh7006b", "save": True})
    c.ok(r.get("ok") is True and r.get("set_id") == "dh_pbsf_compare",
         "draft save=true → 保存 confirmed 组并返回 set_id", str(r)[:160])
    saved2 = R.get_set(fresh2, "dh_pbsf_compare")
    c.ok(saved2 is not None and saved2.get("status") == "confirmed"
         and "missing" not in saved2 and "warnings" not in saved2,
         "save=true 落盘 confirmed 且无 missing/warnings")

    # handler 级（伪 handler，不启 HTTP）
    h = _FakeHandler(fresh2, json.dumps({"device_id": "donghua_dh7006b"}).encode("utf-8"))
    F.http_report_sets_draft(h)
    c.ok(h.sent and h.sent[-1][0] == 200 and h.sent[-1][1].get("ok") is True
         and "draft" in h.sent[-1][1],
         "http_report_sets_draft：200 + {ok, draft}", str(h.sent[-1:])[:160])
    h = _FakeHandler(fresh2, b"{not json")
    F.http_report_sets_draft(h)
    c.ok(h.sent and h.sent[-1][0] == 400 and h.sent[-1][1].get("ok") is False,
         "非法 JSON 草稿请求 → 400 {ok:false,msg}（不 500）", str(h.sent[-1:])[:160])
    h = _FakeHandler(fresh2, b"[]")
    F.http_report_sets_save(h)
    c.ok(h.sent and h.sent[-1][0] == 400 and h.sent[-1][1].get("ok") is False,
         "非对象 JSON 保存请求 → 400 {ok:false,msg}")
    h = _FakeHandler(fresh2, json.dumps({"id": "x"}).encode("utf-8"))
    F.http_report_sets_save(h)
    c.ok(h.sent and h.sent[-1][0] == 200 and h.sent[-1][1].get("ok") is False,
         "保存非法 payload → 200 {ok:false,msg}")

    # 静态检查：do_POST 统一写认证在 4 个新 POST 之前，且 _write_allowed 无新豁免
    src = (APP_DIR / "console.py").read_text(encoding="utf-8")
    start_idx = src.index("    def do_POST(self):")
    end_idx = src.index("    def do_DELETE(self):", start_idx)
    post_src = src[start_idx:end_idx]
    auth_idx = post_src.index("self._write_allowed(u0.path)")
    for route in ("/report/fusion/start", "/report/fusion/cancel",
                  "/report-sets/draft", "/report-sets/save"):
        c.ok(('u0.path == "%s"' % route) in post_src, "console.do_POST 含 POST %s" % route)
        idx = post_src.index('u0.path == "%s"' % route)
        c.ok(idx > auth_idx, "★ POST %s 位于 _write_allowed 统一写认证之后" % route)
    wa_start = src.index("def _write_allowed(self, path: str)")
    wa_end = src.index("def _write_page(self)", wa_start)
    wa_src = src[wa_start:wa_end]
    for route in ("/report/fusion/start", "/report/fusion/cancel",
                  "/report-sets/draft", "/report-sets/save"):
        c.ok(route not in wa_src, "★ %s 未加入 _write_allowed 豁免" % route)


# ---------------------------------------------------------------------------
# ⑦ 导航 / 东华卡片 / 静态契约
# ---------------------------------------------------------------------------

def test_nav_and_cards(c: Checker, data_dir: Path) -> None:
    print(BAR); print("⑦ 导航「报告→融合」与 report_datasets 东华卡片"); print(BAR)
    reports_item = next(item for item in layout.NAV_TREE if item.get("key") == "reports")
    children = reports_item.get("children") or []
    hrefs = [child.get("href") for child in children]
    c.ok(hrefs == ["/neware/reports", "/neware/reports/donghua", "/neware/reports/fusion"],
         "NAV_TREE 报告 children = 新威/东华/融合", str(hrefs))
    c.ok(children[-1].get("label") == "融合", "侧栏「报告」最后一项为 融合")
    devices_item = next(item for item in layout.NAV_TREE if item.get("key") == "devices")
    c.ok([ch.get("href") for ch in devices_item.get("children") or []]
         == ["/neware/devices/bts", "/neware/devices/bts214"],
         "A5 已删的设备→东华未恢复")
    nav_html = layout.page(data_dir, "导航", "<p>x</p>", "/neware").decode("utf-8")
    c.ok('href="/neware/reports/fusion"' in nav_html and ">融合</a>" in nav_html,
         "渲染页面侧栏含 报告→融合")

    cards = report_datasets.device_cards(data_dir)
    by_id = {card["instrument_id"]: card for card in cards}
    dh_card = by_id.get("donghua") or {}
    c.ok(dh_card.get("instrument_id") == "donghua"
         and dh_card.get("supported") is True
         and dh_card.get("selectable") is True,
         "东华卡片：supported/selectable=true（有数据）", str(dh_card))
    c.ok(dh_card.get("dataset_count") == 30,
         "东华卡片 dataset_count=30（ready 实验数）", str(dh_card.get("dataset_count")))
    c.ok("暂未接入" not in str(dh_card.get("reason") or ""),
         "东华卡片不再出现「暂未接入统一报告生成」")
    c.ok(dh_card.get("href") == "/neware/reports/new?instrument=donghua",
         "东华卡片 href 指向新构建器（预选 donghua）")
    c.ok(by_id.get("neware_bts_188", {}).get("selectable") is True,
         "新威 8 通道卡片逻辑保留")

    empty_dir = data_dir.parent / "empty_cards_data"
    empty_dir.mkdir(parents=True, exist_ok=True)
    cards2 = {card["instrument_id"]: card for card in report_datasets.device_cards(empty_dir)}
    dh2 = cards2.get("donghua") or {}
    c.ok(dh2.get("supported") is True and dh2.get("selectable") is False
         and "还没有东华数据" in str(dh2.get("reason") or ""),
         "无东华数据时卡片：supported=true / selectable=false / 无数据文案", str(dh2))

    # 静态：路由与页面契约
    console_src = (APP_DIR / "console.py").read_text(encoding="utf-8")
    for route in ("/neware/reports/fusion", "/neware/reports/fusion/job",
                  "/report/fusion/status", "/report/fusion/report"):
        c.ok(('"%s"' % route) in console_src, "console.py 含 GET 路由 %s" % route)
    page_src = (APP_DIR / "ui" / "pages" / "fusion_report_page.py").read_text(encoding="utf-8")
    c.ok("style=" not in page_src or not STYLE_ATTR.search(page_src),
         "fusion_report_page.py 无内联 style=")
    c.ok("report_sets" in page_src and "fusion_report" in page_src,
         "页面模块只调用 fusion_report / report_sets 公开接口")
    c.ok("donghua_metrics" not in page_src,
         "页面不直接调用 donghua_metrics（A7 负责算数）")


# ---------------------------------------------------------------------------
# ⑧ 临时 console：GET/POST 路由、写认证与旧 SOH 回归
# ---------------------------------------------------------------------------

def _http_post_no_token(url: str, payload: dict):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw}


def test_http_routes(c: Checker, data_dir: Path, ctx: dict) -> None:
    print(BAR); print("⑧ 临时 console：GET 路由 / 写认证 / 旧 SOH 模式回归"); print(BAR)
    share = data_dir.parent / "share"
    share.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(os.environ)
    env["WRITE_TOKEN_FILE"] = str(WRITE_TOKEN_PATH)
    env["BATTERYLAB_LOGS_DIR"] = str(data_dir.parent / "console_logs")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"),
         "--data-dir", str(data_dir), "--share-dir", str(share), "--port", str(port)],
        cwd=str(APP_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    try:
        ready = False
        for _ in range(60):
            try:
                code, _h, _b = get_full(base + "/health")
                if code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        c.ok(ready, "临时 console 启动")
        if not ready:
            return

        code, _h, body = get_full(base + "/neware/reports/new")
        c.ok(code == 200 and "添加第二台设备" in body and "报告参数" in body,
             "GET /neware/reports/new 无参 → 新构建器", str(code))
        c.ok("为四个角色选择具体数据集" not in body, "无参页面不再是旧四角色页")
        code, _h, body = get_full(base + "/neware/reports/new?instrument=donghua")
        c.ok(code == 200 and "添加第二台设备" in body
             and "class='fr-device on'" in body,
             "GET /neware/reports/new?instrument=donghua → 新构建器（东华预选）", str(code))
        code, _h, body = get_full(base + "/neware/reports/new?instrument=neware_bts_188")
        c.ok(code == 200 and "为四个角色选择具体数据集" in body and "id='ds_a'" in body,
             "GET ?instrument=neware_bts_188（无 mode）兼容旧四角色页", str(code))
        code, _h, body = get_full(
            base + "/neware/reports/new?instrument=neware_bts_188&mode=soh")
        c.ok(code == 200 and "为四个角色选择具体数据集" in body and "id='ds_a'" in body,
             "GET ?instrument=neware_bts_188&mode=soh 仍走旧四角色页（SOH 回归）", str(code))
        c.ok("添加第二台设备" not in body, "mode=soh 页面不含新构建器内容")
        code, _h, body = get_full(
            base + "/neware/reports/new?instrument=neware_bts_214")
        c.ok(code == 200 and "生成报告 · 不可用" in body
             and "这台设备暂时不能生成报告" in body
             and "添加第二台设备" not in body,
             "GET ?instrument=neware_bts_214 仍走旧不可用页（给出原因）", str(code))

        code, _h, body = get_full(base + "/neware/reports/fusion")
        c.ok(code == 200 and "报告 · 融合" in body and ctx["job1"] in body,
             "GET /neware/reports/fusion → 融合报告库", str(code))
        code, _h, body = get_full(
            base + "/neware/reports/fusion/job?id=" + ctx["job1"])
        c.ok(code == 200 and ctx["job1"] in body and "打开报告" in body
             and "frCancel" in body,
             "GET /neware/reports/fusion/job?id= → 进度页（done 含打开报告/取消按钮）", str(code))
        code, _h, body = get_full(base + "/neware/reports/fusion/job?id=fj-nope")
        c.ok(code == 200 and "任务不存在" in body, "进度页任务不存在友好提示", str(code))

        code, _h, body = get_full(
            base + "/report/fusion/status?id=%s&since=0" % ctx["job1"])
        payload = json.loads(body)
        c.ok(code == 200 and payload.get("ok") is True and payload.get("state") == "done"
             and payload.get("done") is True,
             "GET /report/fusion/status JSON 正常", str(payload)[:160])
        code, _h, body = get_full(
            base + "/report/fusion/status?id=%s&since=abc" % ctx["job1"])
        c.ok(code == 200 and json.loads(body).get("ok") is True,
             "status since 非整数按 0 处理（不 500）")
        code, _h, body = get_full(base + "/report/fusion/status?id=fj-nope")
        c.ok(code == 200 and json.loads(body).get("ok") is False,
             "status 任务不存在返回 ok=false JSON")

        code, headers, body = get_full(base + "/report/fusion/report?id=" + ctx["job1"])
        ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
        c.ok(code == 200 and body == "<html>fusion-ok</html>"
             and "text/html" in ctype,
             "GET /report/fusion/report 打开 HTML", str(code))
        code, headers, body = get_full(
            base + "/report/fusion/report?id=%s&dl=1" % ctx["job1"])
        disp = next((v for k, v in headers.items() if k.lower() == "content-disposition"), "")
        c.ok(code == 200 and "attachment" in disp and "UTF-8" in disp
             and ("%E8%9E%8D%E5%90%88%E6%8A%A5%E5%91%8A" in disp or "融合报告" in disp),
             "GET /report/fusion/report&dl=1 带下载头（融合报告_<job_id>.html）", disp)
        code, _h, body = get_full(base + "/report/fusion/report?id=fj-nope")
        c.ok(code == 404 and "报告尚未生成或已删除" in body,
             "报告不存在 → 404 文案「报告尚未生成或已删除」", str(code))
        code, _h, body = get_full(base + "/report/fusion/report?id=../x")
        c.ok(code == 404 and "报告尚未生成或已删除" in body,
             "报告 id 非法 → 404 同上文案", str(code))

        # 写认证：4 个新 POST 未解锁一律 401，且不产生副作用
        sets_before = sorted(p.name for p in (data_dir / "report_sets").glob("*.json"))
        jobs_before = sorted(p.name for p in (data_dir / "reports" / "fusion").glob("fj-*"))
        for route, body_obj in (
            ("/report/fusion/start", {"device_1": {"device_id": NEW, "set_id": "neware_ready"}}),
            ("/report/fusion/cancel", {"id": ctx["job1"]}),
            ("/report-sets/draft", {"device_id": DH}),
            ("/report-sets/save", {"schema_version": "bad"}),
        ):
            code, res = _http_post_no_token(base + route, body_obj)
            c.ok(code == 401 and res.get("ok") is False,
                 "POST %s 未解锁写操作 → 401" % route, str(code))
        c.ok(sorted(p.name for p in (data_dir / "report_sets").glob("*.json")) == sets_before,
             "未认证 POST 不写任何报告集文件")
        c.ok(sorted(p.name for p in (data_dir / "reports" / "fusion").glob("fj-*"))
             == jobs_before, "未认证 POST 不创建任何任务目录")

        # 已解锁写操作
        code, res = post_json(base + "/report-sets/draft",
                              json.dumps({"device_id": DH}).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is True and isinstance(res.get("draft"), dict),
             "POST /report-sets/draft（已认证）→ {ok, draft}", str(res)[:120])
        draft = res.get("draft") or {}
        total = sum(len(draft.get("roles", {}).get(role, {}).get(group, []))
                    for role in ("cv", "eis", "lsv")
                    for group in ("experimental", "control"))
        c.ok(total == 30, "HTTP 草稿返回 30 实验映射", str(total))
        c.ok(sorted(p.name for p in (data_dir / "report_sets").glob("*.json")) == sets_before,
             "HTTP 草稿默认不落盘")

        http_payload = _clean_set(draft)
        http_payload["id"] = "dh_http_saved"
        http_payload["status"] = "confirmed"
        http_payload["missing"] = []
        http_payload["warnings"] = []
        code, res = post_json(base + "/report-sets/save",
                              json.dumps(http_payload, ensure_ascii=False).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is True and res.get("set_id") == "dh_http_saved",
             "POST /report-sets/save（已认证）→ {ok, set_id}", str(res)[:160])
        saved_http = R.get_set(data_dir, "dh_http_saved")
        c.ok(saved_http is not None and saved_http.get("status") == "confirmed"
             and "missing" not in saved_http and "warnings" not in saved_http,
             "HTTP 保存剔除 missing/warnings 并落盘 confirmed")

        code, res = post_json(base + "/report-sets/save", b"{bad",
                              ctype="application/json")
        c.ok(code == 400 and res.get("ok") is False,
             "POST /report-sets/save 非法 JSON → 400 {ok:false}", str(res)[:120])
        code, res = post_json(base + "/report-sets/save",
                              json.dumps({"schema_version": "bad"}).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is False and res.get("msg"),
             "POST /report-sets/save 非法结构 → {ok:false,msg}", str(res)[:120])

        code, res = post_json(base + "/report-sets/draft",
                              json.dumps({"device_id": DH, "save": True}).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is True and res.get("set_id") == "dh_pbsf_compare",
             "POST /report-sets/draft save=true → 保存 confirmed", str(res)[:140])

        code, res = post_json(base + "/report/fusion/start",
                              json.dumps({"device_1": {"device_id": "neware_bts_214"}}).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is False and "214" in str(res.get("msg")),
             "POST /report/fusion/start 非法组合 → {ok:false,msg}（校验失败不建目录）", str(res)[:140])
        code, res = post_json(base + "/report/fusion/start", b"{bad",
                              ctype="application/json")
        c.ok(code == 400 and res.get("ok") is False,
             "POST /report/fusion/start 非法 JSON → 400 {ok:false}")

        code, res = post_json(base + "/report/fusion/cancel",
                              json.dumps({"id": "fj-nope"}).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is False and "不存在" in str(res.get("msg")),
             "POST /report/fusion/cancel 不存在任务 → {ok:false,msg}", str(res)[:140])
        code, res = post_json(base + "/report/fusion/cancel", b"{bad",
                              ctype="application/json")
        c.ok(code == 400 and res.get("ok") is False,
             "POST /report/fusion/cancel 非法 JSON → 400 {ok:false}")

        # 取消正在运行的假任务（pid=本测试进程，cmdline 不含 fusion_report_build.py）→ 拒绝且不误杀
        fake_running = F.start_job(data_dir, {
            "device_1": {"device_id": NEW, "set_id": "neware_ready"}},
            spawn=_make_spawn([]))
        c.ok(fake_running.get("ok") is True, "HTTP 取消测试：假 running 任务已建", str(fake_running)[:120])
        run_id = str(fake_running.get("job_id") or "")
        # 让 pid 是本次测试进程（真实 start_job 中假 spawn 已返回本进程 pid）
        code, res = post_json(base + "/report/fusion/cancel",
                              json.dumps({"id": run_id}).encode("utf-8"),
                              ctype="application/json")
        c.ok(code == 200 and res.get("ok") is False
             and ("不是本次融合报告任务" in str(res.get("msg"))
                  or "无法核对" in str(res.get("msg"))),
             "POST /report/fusion/cancel 对非构建进程 pid 拒绝（不误杀）", str(res)[:160])
        c.ok(os.getpid() > 0, "取消拒绝后本测试进程仍存活")
        # 清理假 running 任务，避免残留
        _set_state(data_dir, run_id, state="cancelled",
                   ended_at="2026-12-28T12:30:00+08:00")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main() -> int:
    c = Checker()
    if not SAMPLE_ROOT.is_dir():
        print("SKIP 本地样本目录不存在：%s" % SAMPLE_ROOT)
        return 0
    root = Path(tempfile.mkdtemp(prefix="fusion_job_selftest_"))
    try:
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        ids = _make_neware(data_dir)
        DH_PARSE.build_all_from_root(SAMPLE_ROOT, data_dir)

        draft = R.draft_donghua_set(data_dir, "donghua/datasets/pbsf_compare.json")
        confirmed = _clean_set(draft)
        confirmed["status"] = "confirmed"
        R.save_set(data_dir, confirmed)

        R.save_set(data_dir, _neware_set("neware_ready", ids))
        R.save_set(data_dir, _neware_set(
            "neware_unfinished", ids,
            roles={
                "a": {"dataset_id": ids["a"]},
                "b": {"dataset_id": ids["b"]},
                "c": {"dataset_id": ids["unfinished"]},
                "d": {"dataset_id": ids["d"]},
            }))
        R.save_set(data_dir, _neware_set(
            "neware_zero", ids,
            roles={
                "a": {"dataset_id": ids["a"]},
                "b": {"dataset_id": ids["b"]},
                "c": {"dataset_id": ids["c"]},
                "d": {"dataset_id": ids["zero"]},
            }))
        miss_role = _neware_set("neware_missing_role", ids)
        del miss_role["roles"]["d"]
        R.save_set(data_dir, miss_role)
        R.save_set(data_dir, _neware_set("neware_draft", ids, status="draft"))

        dh_draft = copy.deepcopy(confirmed)
        dh_draft["id"] = "dh_draft_test"
        dh_draft["status"] = "draft"
        R.save_set(data_dir, dh_draft)
        dh_missing = copy.deepcopy(confirmed)
        dh_missing["id"] = "dh_missing_member"
        dh_missing["roles"]["cv"]["experimental"] = ["DH-00000000"]
        R.save_set(data_dir, dh_missing)
        dh_missing_role = copy.deepcopy(confirmed)
        dh_missing_role["id"] = "dh_missing_role"
        dh_missing_role["roles"].pop("cv", None)
        R.save_set(data_dir, dh_missing_role)

        test_validation_matrix(c, data_dir, ids, confirmed)
        test_pages(c, data_dir)
        ctx = test_start_and_status(c, data_dir, ids)
        test_locks_and_cancel(c, data_dir, ids)
        test_list_jobs(c, data_dir, ctx)
        test_report_sets_api(c, data_dir)
        test_nav_and_cards(c, data_dir)
        test_http_routes(c, data_dir, ctx)
        return c.report()
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
