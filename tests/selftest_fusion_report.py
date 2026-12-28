#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M3 Gate 端到端验收测试（A8 / qa-verify，独立于开发自测）。

覆盖（00 开发总方案 §9.3 M3 Gate + 修改方案 §10.1）：
  ① 独立槽位校验矩阵（单/双/同设备/214/未知/组不存在/draft/缺成员/缺角色/
     incomplete/provisional 未确认与已确认/新威缺角色/圈数 0/失败不建目录）；
  ② 真实端到端：A6 start_job → 真实子进程 fusion_report_build.py --mock-ai →
     轮询状态 → 报告产物与 report.html；三类任务：
       single_neware（经 HTTP POST /report/fusion/start 启动）、
       single_donghua、fusion（东华×新威）；
  ③ 报告产物与 HTML 块位独立抽检：33/28/28 块、4/2/2 表行列、8/5/4 图位、
     单设备条件块、无跨设备块、式样 2.0 版式要素、无占位/本机绝对路径；
  ④ 数字与 metrics.json 独立对账（东华 CV Dapp_a / EIS max_rmse_rel / LSV 4.5V、
     新威首圈 CE / 长循环保持率 / 倍率），AI mock 段无白名单外数字；
  ⑤ 参数来源脚注（默认假设/数据集配置/用户提供）与 sections/TITLE 来源核对；
  ⑥ 页面/接口（临时 console + 临时 data-dir + 随机端口）：
     构建器关键元素/无内联 style、报告库空态与列表、进度页轮询字段、
     /neware/reports/new 分流、旧四角色 SOH 回归、新威页面回归、
     status/report/dl/404、4 个新增 POST 的写认证与非法 JSON 400、源码顺序；
  ⑦ 失败路径：缺 inputs/坏 JSON/坏 job-dir 子进程失败、AI 段 TBD/{{/越界数字/
     缺必需块校验失败（注入 stub 走真实 build_job）；
  ⑧ 取消语义独立复核（pid/cmdline 匹配/不匹配/已结束）、静态红线（无 pkill/
     shell=True、提示词 30 文件与白名单声明、模板 33 占位、新威文件与 HEAD 一致）；
  ⑨ 运行时卫生：不写 runtime/data，runtime/logs 无 QA 产物，临时目录清理。

纯标准库优先；不调用真实 AI；不写 runtime/data；临时目录/临时进程用完清理。
"""
from __future__ import annotations

import atexit
import copy
import html as html_lib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_QA_TMP = Path(tempfile.mkdtemp(prefix="fusion_report_qa_"))
os.environ["BATTERYLAB_LOGS_DIR"] = str(_QA_TMP / "logs")
os.environ["BATTERYLAB_STATE_DIR"] = str(_QA_TMP / "state")
os.environ["BATTERYLAB_DATA_DIR"] = str(_QA_TMP / "unused_data")


def _remove_tree(path: Path) -> None:
    for _ in range(6):
        shutil.rmtree(path, ignore_errors=True)
        if not Path(path).exists():
            return
        time.sleep(0.25)


def _cleanup_qa_tmp() -> None:
    _remove_tree(_QA_TMP)


atexit.register(_cleanup_qa_tmp)

from _bootstrap import ROOT, APP_DIR  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

import donghua_parse as DP  # noqa: E402
import donghua_store as DH_STORE  # noqa: E402
import fusion_report as F  # noqa: E402
import fusion_report_build as B  # noqa: E402
import report_sets as R  # noqa: E402
import reports_service  # noqa: E402

BAR = "=" * 66
SAMPLE_DH = ROOT / "东华测试软件原数据"
NEW = "neware_bts_188"
DH = "donghua_dh7006b"
STYLE_ATTR = re.compile(r"""style\s*=\s*["']""")
JOB_ID_RE = re.compile(r"^fj-\d{8}-\d{6}-[0-9a-f]{4}$")
SAMPLE_TOKEN = "qa-fusion-report-token-0123456789"

# 独立于实现的块位清单（00 §2.10 / §8.2）
ALL_BLOCKS = [
    "TITLE", "SUM1", "SUM2", "SUM3", "TBL_MAIN",
    "1.1", "1.2", "2.1", "2.2", "TBL_2_3",
    "3.1", "3.2", "3.3", "3.4", "TBL_3_5",
    "4.1_1", "4.1_2", "4.1_3",
    "4.2_1", "4.2_2", "4.2_3", "4.2_4",
    "4.3_1", "4.3_2",
    "4.4_1", "4.4_2", "4.4_3", "4.4_4", "4.4_5",
    "5.1_1", "5.1_2", "5.2", "TBL_APPX",
]
CROSS_BLOCKS = ("TBL_2_3", "TBL_3_5", "4.3_1", "4.3_2")
EXPECTED_BLOCKS = {
    "fusion": list(ALL_BLOCKS),
    "single_neware": [b for b in ALL_BLOCKS
                      if b not in CROSS_BLOCKS and b != "2.2"],
    "single_donghua": [b for b in ALL_BLOCKS
                       if b not in CROSS_BLOCKS and b != "2.1"],
}
EXPECTED_FIG_FILES = {
    "fusion": [
        "01_first_cycle.png", "02_lsv_reduction_oxidation.png",
        "03_long_cycle.png", "04_eis_nyquist_4states.png",
        "05_rate.png", "06_cv_rs.png", "07_avg_voltage_dv.png",
        "08_dqdv_multicycle.png",
    ],
    "single_neware": [
        "01_first_cycle.png", "03_long_cycle.png", "05_rate.png",
        "07_avg_voltage_dv.png", "08_dqdv_multicycle.png",
    ],
    "single_donghua": [
        "02_lsv_reduction_oxidation.png", "04_eis_nyquist_4states.png",
        "06_cv_rs.png",
    ],
}
STAGES_ORDER = ["validate", "inputs", "compute", "figures", "sections", "ai",
                "validate", "render"]


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.failures: list[str] = []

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


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path: Path, obj) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8", newline="\n")


def _clean_set(payload: dict) -> dict:
    return {k: copy.deepcopy(v) for k, v in payload.items()
            if k not in ("missing", "warnings")}


def _fmt_qa(v, nd=2, suffix=""):
    if v is None:
        return "—"
    try:
        return ("%%.%df%%s" % nd) % (float(v), suffix)
    except (TypeError, ValueError):
        return "—"


def _sup_qa(n: int) -> str:
    sup_map = {"-": "⁻", "+": "⁺"}
    digits = "⁰¹²³⁴⁵⁶⁷⁸⁹"
    return "".join(sup_map.get(c, c) if c in "-+" else digits[int(c)]
                   for c in str(n))


def _fmt_sci_qa(v, sig=2):
    if v is None:
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "—"
    if x == 0:
        return "0"
    import math
    exp = int(math.floor(math.log10(abs(x))))
    mant = x / (10 ** exp)
    return ("%%.%df×10%%s" % sig) % (mant, _sup_qa(exp))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _http_get(url: str, timeout: float = 20):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read().decode(
                "utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode(
            "utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - 连不上也是失败
        return 0, {}, "HTTP_ERROR: %s: %s" % (type(exc).__name__, exc)


def _http_post(base: str, path: str, body: bytes, token: str | None = None,
               timeout: float = 60):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Lab-Write-Token"] = token
    req = urllib.request.Request(base + path, data=body, method="POST",
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read().decode(
                "utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode(
            "utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, {}, "HTTP_ERROR: %s: %s" % (type(exc).__name__, exc)


def _json_or_none(text: str):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _header(headers: dict, name: str) -> str:
    want = name.lower()
    for k, v in (headers or {}).items():
        if str(k).lower() == want:
            return str(v)
    return ""


def _runtime_snapshot():
    def snap(path: Path):
        if not path.exists():
            return None
        out = []
        try:
            entries = sorted(path.iterdir(), key=lambda p: p.name)
        except OSError:
            return []
        for entry in entries:
            try:
                st = entry.stat()
                out.append((entry.name, entry.is_dir(), int(st.st_size),
                            int(st.st_mtime)))
            except OSError:
                out.append((entry.name, None, None, None))
        return out
    return snap(ROOT / "runtime" / "data"), snap(ROOT / "runtime" / "logs")


# ---------------------------------------------------------------------------
# 夹具：新威 4 角色（从 dev_data 复制）+ 东华样本解析 + 报告集
# ---------------------------------------------------------------------------

def _make_neware_fixture(data_dir: Path) -> dict:
    src = ROOT / "tests" / "fixtures" / "dev_data" / "channel=27-188-10-4" / "testid=266"
    manifest_src = ROOT / "tests" / "fixtures" / "dev_data" / "manifest.jsonl"
    rec0 = json.loads(manifest_src.read_text(encoding="utf-8").splitlines()[0])
    specs = [("a", "27-188-10-1", "447"), ("b", "27-188-10-2", "448"),
             ("c", "27-188-10-3", "449"), ("d", "27-188-10-4", "450")]
    lines = []
    ids = {}
    for role, channel, testid in specs:
        ddir = data_dir / ("channel=%s" % channel) / ("testid=%s" % testid)
        shutil.copytree(src, ddir)
        rec = dict(rec0)
        rec.update({"channel": channel, "testid": testid,
                    "key": "%s|%s" % (channel, testid), "dir": str(ddir)})
        lines.append(json.dumps(rec, ensure_ascii=False))
        ids[role] = "%s:%s:%s" % (NEW, channel, testid)
    extra = {}
    for tag, channel, testid, cycles, finished in (
            ("zero", "27-188-10-5", "451", 0, True),
            ("unfinished", "27-188-10-6", "452", 5, False)):
        ddir = data_dir / ("channel=%s" % channel) / ("testid=%s" % testid)
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / "progress.json").write_text(json.dumps({
            "testid": testid, "rows_collected": 1, "total_on_device": 1,
            "finished": finished, "updated_at": "2026-12-20T10:00:00",
        }), encoding="utf-8")
        rec = dict(rec0)
        rec.update({
            "channel": channel, "testid": testid,
            "key": "%s|%s" % (channel, testid), "dir": str(ddir),
            "upload_complete": finished,
            "soh": {"available": True, "cycle_count": cycles},
        })
        lines.append(json.dumps(rec, ensure_ascii=False))
        extra[tag] = "%s:%s:%s" % (NEW, channel, testid)
    (data_dir / "manifest.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return {"ids": ids, "extra": extra}


def _neware_set(set_id: str, ids: dict, *, status: str = "confirmed",
                roles: dict | None = None, params: dict | None = None) -> dict:
    if roles is None:
        roles = {role: {"dataset_id": ids[role]} for role in ("a", "b", "c", "d")}
    return {
        "schema_version": R.SCHEMA_VERSION,
        "id": set_id,
        "device_id": NEW,
        "name": "新威四角色组（QA）",
        "status": status,
        "groups": {role: {"label": R.NEWARE_ROLE_LABELS[role]}
                   for role in ("a", "b", "c", "d")},
        "roles": roles,
        "params": copy.deepcopy(params or {}),
    }


def _build_fixture(temp_root: Path) -> dict:
    data_dir = temp_root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    nw = _make_neware_fixture(data_dir)
    ids = nw["ids"]
    extra = nw["extra"]

    DP.build_all_from_root(SAMPLE_DH, data_dir)
    draft = R.draft_donghua_set(data_dir, "donghua/datasets/pbsf_compare.json")
    dh_set = _clean_set(draft)
    dh_set["status"] = "confirmed"
    R.save_set(data_dir, dh_set)

    R.save_set(data_dir, _neware_set(
        "neware_qa", ids,
        params={"area_cm2": 1.0, "nominal_capacity_mah_g": 300.0}))
    R.save_set(data_dir, _neware_set("neware_draft", ids, status="draft"))
    miss_role = _neware_set("neware_missing_role", ids)
    del miss_role["roles"]["d"]
    R.save_set(data_dir, miss_role)
    R.save_set(data_dir, _neware_set(
        "neware_zero", ids, roles={
            "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
            "c": {"dataset_id": ids["c"]}, "d": {"dataset_id": extra["zero"]},
        }))
    R.save_set(data_dir, _neware_set(
        "neware_unfinished", ids, roles={
            "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
            "c": {"dataset_id": extra["unfinished"]}, "d": {"dataset_id": ids["d"]},
        }))
    dh_draft = copy.deepcopy(dh_set)
    dh_draft["id"] = "dh_draft_test"
    dh_draft["status"] = "draft"
    R.save_set(data_dir, dh_draft)
    dh_missing = copy.deepcopy(dh_set)
    dh_missing["id"] = "dh_missing_member"
    dh_missing["roles"]["cv"]["experimental"] = ["DH-00000000"]
    R.save_set(data_dir, dh_missing)
    dh_missing_role = copy.deepcopy(dh_set)
    dh_missing_role["id"] = "dh_missing_role"
    dh_missing_role["roles"].pop("cv", None)
    R.save_set(data_dir, dh_missing_role)

    return {
        "data_dir": data_dir,
        "ids": ids,
        "extra": extra,
        "dh_set": dh_set,
        "dh_exp_cv": dh_set["roles"]["cv"]["experimental"][0],
    }


# ---------------------------------------------------------------------------
# ① 独立槽位校验矩阵
# ---------------------------------------------------------------------------

def _dh_exp_path(data_dir: Path, exp_id: str) -> Path:
    exp = DH_STORE.get_experiment(data_dir, exp_id)
    rev = str((exp or {}).get("revision_id") or "")
    return data_dir / "donghua" / "parsed" / exp_id / rev / "experiment.json"


def _mutate_exp_status(data_dir: Path, exp_id: str, status: str):
    path = _dh_exp_path(data_dir, exp_id)
    original = path.read_text(encoding="utf-8")
    doc = json.loads(original)
    doc["status"] = status
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    return path, original


class _Proc:
    def __init__(self, pid: int):
        self.pid = pid


def _spawn_spy(captured: list):
    def _spawn(cmd, cwd=None, log_path=None):
        captured.append(list(cmd))
        return _Proc(os.getpid())
    return _spawn


def test_validation_matrix(c: Checker, fx: dict) -> None:
    c.section("① 槽位校验矩阵（独立交叉验证；失败不建任务目录）")
    data_dir = fx["data_dir"]
    ids = fx["ids"]
    extra = fx["extra"]
    c.ok(not (data_dir / "reports").exists(),
         "校验/夹具阶段：data-dir 下尚无 reports 目录")

    def vsel(payload, confirm=False):
        return F.validate_selection(data_dir, payload, confirm_unfinished=confirm)

    def single_neware(set_id="neware_qa"):
        return {"device_1": {"device_id": NEW, "set_id": set_id}}

    def single_dh(set_id="dh_pbsf_compare"):
        return {"device_1": {"device_id": DH, "set_id": set_id}}

    def inline_nw(roles):
        return {"device_1": {"device_id": NEW, "roles": roles}}

    r = vsel(single_neware())
    c.ok(r.get("ok") is True and r.get("report_type") == "single_neware",
         "单设备新威（已保存组）通过 → single_neware", str(r)[:160])
    c.ok(r.get("devices", [{}])[0].get("report_set_id") == "neware_qa"
         and len(r.get("devices", [{}])[0].get("report_set_sha256") or "") == 64,
         "单设备新威 report_set_id/sha256 正确")

    nw_roles_inline = {role: {"dataset_id": ids[role]}
                       for role in ("a", "b", "c", "d")}
    r = vsel(inline_nw(nw_roles_inline))
    c.ok(r.get("ok") is True and r.get("report_type") == "single_neware"
         and str(r.get("devices", [{}])[0].get("report_set_id") or "").startswith("neware_"),
         "单设备新威（4 角色载荷）通过并派生 neware_<id>", str(r)[:160])

    r = vsel(single_dh())
    c.ok(r.get("ok") is True and r.get("report_type") == "single_donghua",
         "单设备东华通过 → single_donghua", str(r)[:160])
    sel_dh = r.get("selection", {}).get(DH, {})
    roles_dh = sel_dh.get("roles") or {}
    counts = {(role, grp): len((roles_dh.get(role) or {}).get(grp) or [])
              for role in ("cv", "eis", "lsv")
              for grp in ("experimental", "control")}
    c.ok(counts == {("cv", "experimental"): 1, ("cv", "control"): 1,
                    ("eis", "experimental"): 8, ("eis", "control"): 8,
                    ("lsv", "experimental"): 6, ("lsv", "control"): 6},
         "东华 selection 展开 30 成员（CV2/EIS16/LSV12）", str(counts))
    member = ((roles_dh.get("cv") or {}).get("experimental") or [{}])[0]
    c.ok(all(k in member for k in ("experiment_id", "revision_id", "label",
                                   "status", "types"))
         and member.get("status") == "ready",
         "东华成员快照字段齐全且 ready", str(member)[:180])

    r = vsel({
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        "device_2": {"device_id": NEW, "set_id": "neware_qa"},
    })
    c.ok(r.get("ok") is True and r.get("report_type") == "fusion",
         "融合（东华 × 新威）通过 → fusion", str(r)[:140])
    r = vsel({
        "device_1": {"device_id": NEW, "set_id": "neware_qa"},
        "device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"},
    })
    c.ok(r.get("ok") is True and r.get("report_type") == "fusion",
         "融合（新威 × 东华，顺序相反）通过 → fusion", str(r)[:140])

    r = vsel({"device_1": {"device_id": NEW, "set_id": "neware_qa"},
              "device_2": {"device_id": NEW, "set_id": "neware_qa"}})
    c.ok(r.get("ok") is False and "同一台设备" in str(r.get("msg")),
         "槽 1/槽 2 同为 Neware 被拒", str(r.get("msg")))
    r = vsel({"device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
              "device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
    c.ok(r.get("ok") is False and "同一台设备" in str(r.get("msg")),
         "槽 1/槽 2 同为东华被拒", str(r.get("msg")))

    r = vsel({"device_1": {"device_id": "neware_bts_214", "set_id": "x"}})
    c.ok(r.get("ok") is False and "214" in str(r.get("msg"))
         and "不支持" in str(r.get("msg")),
         "槽 1 选新威 214 被拒并给原因", str(r.get("msg")))
    r = vsel({"device_1": {"device_id": NEW, "set_id": "neware_qa"},
              "device_2": {"device_id": "neware_bts_214", "set_id": "x"}})
    c.ok(r.get("ok") is False and "214" in str(r.get("msg")),
         "槽 2 选新威 214 被拒", str(r.get("msg")))
    r = vsel({"device_1": {"device_id": "unknown_dev", "set_id": "x"}})
    c.ok(r.get("ok") is False and "不支持" in str(r.get("msg")),
         "未知设备被拒并说明", str(r.get("msg")))
    r = vsel({"device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
    c.ok(r.get("ok") is False and "槽 1" in str(r.get("msg")),
         "槽 1 缺失被拒", str(r.get("msg")))

    r = vsel(single_dh("dh_not_exists"))
    c.ok(r.get("ok") is False and "不存在" in str(r.get("msg")),
         "不存在的东华组被拒", str(r.get("msg")))
    r = vsel(single_dh("dh_draft_test"))
    c.ok(r.get("ok") is False and "draft" in str(r.get("msg"))
         and not r.get("need_confirm"),
         "东华 draft 组被拒（非 need_confirm）", str(r.get("msg")))
    r = vsel(single_dh("dh_missing_member"))
    c.ok(r.get("ok") is False and "成员不存在" in str(r.get("msg"))
         and "DH-00000000" in str(r.get("msg")),
         "东华组缺成员被拒并指出成员", str(r.get("msg")))
    r = vsel(single_dh("dh_missing_role"))
    c.ok(r.get("ok") is False
         and ("缺少角色" in str(r.get("msg")) or "无成员" in str(r.get("msg"))),
         "东华组缺角色被拒", str(r.get("msg")))

    r = vsel(single_neware("neware_not_exists"))
    c.ok(r.get("ok") is False and "不存在" in str(r.get("msg")),
         "不存在的新威组被拒", str(r.get("msg")))
    r = vsel(single_neware("neware_draft"))
    c.ok(r.get("ok") is False and "draft" in str(r.get("msg"))
         and not r.get("need_confirm"),
         "新威 draft 组被拒", str(r.get("msg")))
    r = vsel(single_neware("neware_missing_role"))
    c.ok(r.get("ok") is False and "缺少角色" in str(r.get("msg"))
         and "d" in str(r.get("msg")),
         "新威已保存组缺角色 d 被拒", str(r.get("msg")))
    r = vsel(inline_nw({
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": ids["c"]}}))
    c.ok(r.get("ok") is False and "缺少角色" in str(r.get("msg"))
         and "d" in str(r.get("msg")),
         "新威内联角色缺 d 被拒", str(r.get("msg")))
    r = vsel(inline_nw({
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": ids["c"]}, "d": {"dataset_id": extra["zero"]}}))
    c.ok(r.get("ok") is False
         and ("圈数" in str(r.get("msg")) or "0" in str(r.get("msg")))
         and "d" in str(r.get("msg")),
         "新威圈数 0 被拒并指出角色", str(r.get("msg")))
    r = vsel(single_neware("neware_zero"))
    c.ok(r.get("ok") is False and "圈数" in str(r.get("msg")),
         "已保存新威圈数 0 组被拒", str(r.get("msg")))

    r = vsel(inline_nw({
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": extra["unfinished"]}, "d": {"dataset_id": ids["d"]}}))
    c.ok(r.get("ok") is False and r.get("need_confirm") is True,
         "新威未完成数据集未确认 → need_confirm", str(r)[:160])
    r = vsel(inline_nw({
        "a": {"dataset_id": ids["a"]}, "b": {"dataset_id": ids["b"]},
        "c": {"dataset_id": extra["unfinished"]}, "d": {"dataset_id": ids["d"]}}),
        confirm=True)
    c.ok(r.get("ok") is True and extra["unfinished"] in (
        r.get("selection", {}).get(NEW, {}).get("unfinished") or []),
         "新威未完成数据集确认后通过并标记 unfinished", str(r)[:160])
    r = vsel(single_neware("neware_unfinished"))
    c.ok(r.get("ok") is False and r.get("need_confirm") is True,
         "已保存新威未完成组未确认 → need_confirm", str(r)[:160])

    exp_id = fx["dh_exp_cv"]
    path, original = _mutate_exp_status(data_dir, exp_id, "provisional")
    try:
        r = vsel(single_dh())
        c.ok(r.get("ok") is False and r.get("need_confirm") is True
             and ("provisional" in str(r.get("msg")) or "需确认" in str(r.get("msg"))),
             "东华 provisional 成员未确认 → need_confirm", str(r)[:180])
        r = vsel(single_dh(), confirm=True)
        c.ok(r.get("ok") is True and exp_id in (
            r.get("selection", {}).get(DH, {}).get("unfinished") or []),
             "东华 provisional 成员确认后通过并标记 unfinished", str(r)[:180])
    finally:
        path.write_text(original, encoding="utf-8", newline="\n")

    path, original = _mutate_exp_status(data_dir, exp_id, "incomplete")
    try:
        r = vsel(single_dh())
        c.ok(r.get("ok") is False and not r.get("need_confirm")
             and ("incomplete" in str(r.get("msg"))
                  or "数据不完整" in str(r.get("msg"))),
             "东华 incomplete 成员一律拒绝（非 need_confirm）", str(r)[:180])
        captured = []
        res = F.start_job(data_dir, single_dh(),
                          spawn=_spawn_spy(captured))
        c.ok(res.get("ok") is False and not captured,
             "incomplete 成员 start_job 失败且不启动子进程", str(res)[:160])
    finally:
        path.write_text(original, encoding="utf-8", newline="\n")

    # start_job 校验失败不建任务目录（同设备 / 214 / 未知 / draft）
    captured = []
    for payload in (
            {"device_1": {"device_id": NEW, "set_id": "neware_qa"},
             "device_2": {"device_id": NEW, "set_id": "neware_qa"}},
            {"device_1": {"device_id": "neware_bts_214", "set_id": "x"}},
            {"device_1": {"device_id": "weird", "set_id": "x"}},
            single_dh("dh_draft_test")):
        res = F.start_job(data_dir, payload, spawn=_spawn_spy(captured))
        c.ok(res.get("ok") is False, "start_job 非法槽位被拒：%s" % str(payload)[:50],
             str(res.get("msg")))
    c.ok(not captured, "校验失败不启动构建子进程")
    c.ok(not (data_dir / "reports").exists(),
         "全部校验失败后 data-dir 仍无 reports 目录（无副作用）")

    # 独立小目录：同设备失败不建目录
    nodir = data_dir.parent / "nodir_data"
    nodir.mkdir(parents=True, exist_ok=True)
    res = F.start_job(nodir, {
        "device_1": {"device_id": NEW, "set_id": "x"},
        "device_2": {"device_id": NEW, "set_id": "x"},
    }, spawn=_spawn_spy([]))
    c.ok(res.get("ok") is False and not (nodir / "reports").exists(),
         "独立 data-dir：校验失败不创建 reports/fusion 目录", str(res.get("msg")))


def _make_min_neware(data_dir: Path) -> dict:
    rec0 = json.loads(
        (ROOT / "tests" / "fixtures" / "dev_data" / "manifest.jsonl"
         ).read_text(encoding="utf-8").splitlines()[0])
    specs = [("a", "27-188-10-1", "447"), ("b", "27-188-10-2", "448"),
             ("c", "27-188-10-3", "449"), ("d", "27-188-10-4", "450")]
    lines = []
    ids = {}
    for role, channel, testid in specs:
        ddir = data_dir / ("channel=%s" % channel) / ("testid=%s" % testid)
        ddir.mkdir(parents=True, exist_ok=True)
        (ddir / "progress.json").write_text(json.dumps({
            "testid": testid, "rows_collected": 1, "total_on_device": 1,
            "finished": True, "updated_at": "2026-12-20T10:00:00",
        }), encoding="utf-8")
        rec = dict(rec0)
        rec.update({
            "channel": channel, "testid": testid,
            "key": "%s|%s" % (channel, testid), "dir": str(ddir),
            "upload_complete": True,
            "soh": {"available": True, "cycle_count": 10},
        })
        lines.append(json.dumps(rec, ensure_ascii=False))
        ids[role] = "%s:%s:%s" % (NEW, channel, testid)
    (data_dir / "manifest.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return ids


def test_concurrency_and_old_soh(c: Checker, temp_root: Path) -> None:
    c.section("①-B 并发锁 / 旧 SOH 运行互查（独立轻量 data-dir）")
    conc = temp_root / "conc_data"
    conc.mkdir(parents=True, exist_ok=True)
    ids = _make_min_neware(conc)
    R.save_set(conc, _neware_set("neware_conc", ids))
    payload = {"device_1": {"device_id": NEW, "set_id": "neware_conc"}}
    res = F.start_job(conc, payload, spawn=_spawn_spy([]))
    c.ok(res.get("ok") is True and JOB_ID_RE.match(str(res.get("job_id") or "")),
         "首任务创建成功（脚本化 spawn，不真实启动）", str(res)[:120])
    job_id = str(res.get("job_id") or "")
    fusion_root = conc / "reports" / "fusion"
    before = sorted(p.name for p in fusion_root.glob("fj-*"))
    res2 = F.start_job(conc, payload, spawn=_spawn_spy([]))
    c.ok(res2.get("ok") is False
         and "已有报告任务在运行" in str(res2.get("msg")),
         "已有 running 融合任务 → 第二次 start_job 被拒", str(res2.get("msg")))
    c.ok(sorted(p.name for p in fusion_root.glob("fj-*")) == before,
         "并发被拒时不创建新任务目录")

    if job_id:
        state_path = fusion_root / job_id / "state.json"
        st = _read_json(state_path)
        st.update({"state": "done", "stage": "render",
                   "ended_at": "2026-12-28T01:00:00+08:00"})
        _write_json(state_path, st)
    log_p, state_p = reports_service.report_paths(conc)
    log_p.parent.mkdir(parents=True, exist_ok=True)
    log_p.write_text("旧四角色 SOH 报告运行中\n", encoding="utf-8")
    state_p.write_text(json.dumps({
        "state": "running", "pid": os.getpid(),
        "started_at": "2026-12-28T00:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    try:
        count_before = sorted(p.name for p in fusion_root.glob("fj-*"))
        res3 = F.start_job(conc, payload, spawn=_spawn_spy([]))
        c.ok(res3.get("ok") is False and "稍后" in str(res3.get("msg")),
             "旧 SOH 流程 running 时新任务被拒并提示稍后再试",
             str(res3.get("msg")))
        c.ok(sorted(p.name for p in fusion_root.glob("fj-*")) == count_before,
             "旧 SOH 拒绝时不创建新任务目录")
    finally:
        for p in (state_p, log_p):
            try:
                p.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# ② 取消语义 + 静态红线
# ---------------------------------------------------------------------------

def test_cancel_and_static(c: Checker, temp_root: Path) -> None:
    c.section("② 取消语义（注入核对）与静态红线")
    cd = temp_root / "cancel_data"
    job_id = "fj-20261228-000000-aaaa"
    job_dir = cd / "reports" / "fusion" / job_id
    job_dir.mkdir(parents=True)
    _write_json(job_dir / "inputs.json", {
        "schema_version": "fusion-inputs/1.0", "job_id": job_id,
        "created_at": "2026-12-28T00:00:00+08:00",
        "report_type": "single_neware",
        "device_1": {"device_id": NEW, "report_set_id": "neware_qa",
                     "report_set_sha256": "0" * 64},
        "device_2": None, "params": {}, "selection": {},
    })
    _write_json(job_dir / "state.json", {
        "job_id": job_id, "state": "running", "stage": "compute",
        "stages": list(STAGES_ORDER), "started_at": "2026-12-28T00:00:00+08:00",
        "ended_at": None, "pid": os.getpid(), "error": None,
        "report_type": "single_neware",
    })

    r = F.cancel(cd, job_id, _read_cmdline=lambda pid: None)
    c.ok(r.get("ok") is False and "无法核对" in str(r.get("msg")),
         "取消：读不到 cmdline → 保守拒绝", str(r.get("msg")))
    killed = []
    r = F.cancel(cd, job_id,
                 _read_cmdline=lambda pid: ["python", "app/other_task.py"],
                 _kill=lambda pid: killed.append(pid))
    c.ok(r.get("ok") is False and "不是本次融合报告任务" in str(r.get("msg"))
         and not killed,
         "取消：pid/cmdline 不匹配 → 拒绝且不发信号", str(r.get("msg")))
    r = F.cancel(cd, job_id,
                 _read_cmdline=lambda pid: [
                     "python", "app/fusion_report_build.py", "--job-dir", "x"],
                 _kill=lambda pid: killed.append(pid))
    c.ok(r.get("ok") is True and killed == [os.getpid()],
         "取消：cmdline 匹配 → 仅终止该 pid（注入未真杀）", str(r))
    st = _read_json(job_dir / "state.json")
    c.ok(st.get("state") == "cancelled" and st.get("ended_at"),
         "取消后 state.json = cancelled + ended_at", str(st))
    c.ok("已取消" in (job_dir / "build.log").read_text(encoding="utf-8"),
         "取消后 build.log 追加取消记录")
    r = F.cancel(cd, job_id)
    c.ok(r.get("ok") is False and "已结束" in str(r.get("msg")),
         "取消已结束任务明确提示", str(r.get("msg")))
    r = F.cancel(cd, "fj-nope")
    c.ok(r.get("ok") is False and "不存在" in str(r.get("msg")),
         "取消不存在任务明确提示", str(r.get("msg")))

    fr_src = (APP_DIR / "fusion_report.py").read_text(encoding="utf-8")
    fb_src = (APP_DIR / "fusion_report_build.py").read_text(encoding="utf-8")
    pg_src = (APP_DIR / "ui" / "pages" / "fusion_report_page.py").read_text(
        encoding="utf-8")
    c.ok("pkill" not in fr_src.lower() and "pkill" not in fb_src.lower(),
         "fusion_report.py / fusion_report_build.py 不含 pkill")
    c.ok("shell=True" not in fr_src and "shell=True" not in fb_src,
         "fusion_report*.py 不使用 shell=True")
    c.ok(not STYLE_ATTR.search(pg_src),
         "fusion_report_page.py 无内联 style=")

    console_src = (APP_DIR / "console.py").read_text(encoding="utf-8")
    start_idx = console_src.index("    def do_POST(self):")
    end_idx = console_src.index("    def do_DELETE(self):", start_idx)
    post_src = console_src[start_idx:end_idx]
    auth_idx = post_src.index("self._write_allowed(u0.path)")
    for route in ("/report/fusion/start", "/report/fusion/cancel",
                  "/report-sets/draft", "/report-sets/save"):
        c.ok(('u0.path == "%s"' % route) in post_src,
             "console.do_POST 含 POST %s" % route)
        idx = post_src.index('u0.path == "%s"' % route)
        c.ok(idx > auth_idx,
             "POST %s 位于 _write_allowed 统一写认证之后" % route)
    wa_start = console_src.index("def _write_allowed(self, path: str)")
    wa_end = console_src.index("def _write_page(self)", wa_start)
    wa_src = console_src[wa_start:wa_end]
    for route in ("/report/fusion/start", "/report/fusion/cancel",
                  "/report-sets/draft", "/report-sets/save"):
        c.ok(route not in wa_src,
             "_write_allowed 未对 %s 设豁免" % route)

    tpl_path = ROOT / "scaffold" / "报告渲染模板_融合.html"
    tpl = tpl_path.read_text(encoding="utf-8")
    placeholders = re.findall(r"<!--BLOCK:([^>]+?)-->", tpl)
    c.ok(len(placeholders) == 33 and set(placeholders) == set(ALL_BLOCKS),
         "模板 `报告渲染模板_融合.html` 含 33 个块占位且 ID 与 §2.10 一致",
         str(len(placeholders)))
    c.ok(not re.search(r"https?://|//cdn|@import", tpl),
         "模板无外网/CDN/@import 引用")

    prompt_dir = ROOT / "scaffold" / "提示词_fusion"
    prompt_files = sorted(p.name for p in prompt_dir.iterdir() if p.is_file())
    c.ok(len(prompt_files) == 30,
         "`scaffold/提示词_fusion/` 共 30 个文件", str(len(prompt_files)))
    sys_prompt = (prompt_dir / "_system_prompt.txt").read_text(encoding="utf-8")
    c.ok("白名单" in sys_prompt and ("不写数字" in sys_prompt or "只引用" in sys_prompt
                                    or "禁止" in sys_prompt),
         "系统提示词声明数字白名单 / 只引用不写数")
    ai_block_ids = set(
        ["SUM1", "SUM2", "SUM3", "3.1", "3.2", "3.3", "3.4",
         "4.1_1", "4.1_2", "4.1_3", "4.2_1", "4.2_2", "4.2_3", "4.2_4",
         "4.3_1", "4.3_2", "4.4_1", "4.4_2", "4.4_3", "4.4_4", "4.4_5",
         "5.1_1", "5.1_2", "5.2", "TBL_MAIN", "TBL_2_3", "TBL_3_5"])
    prompt_ids = {n[:-4] for n in prompt_files
                  if n.endswith(".txt") and not n.startswith(("README", "_"))}
    c.ok(ai_block_ids <= prompt_ids,
         "提示词文件覆盖全部 27 个 AI 块 ID", str(sorted(ai_block_ids - prompt_ids)))

    try:
        git_res = subprocess.run(
            ["git", "diff", "--quiet", "HEAD", "--",
             "app/ui/pages/datasets_neware.py", "app/ui_analysis.py"],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30)
        c.ok(git_res.returncode == 0,
             "新威 datasets_neware.py / ui_analysis.py 与 HEAD 一致（git diff 为空）",
             str(git_res.returncode))
    except (OSError, subprocess.SubprocessError) as exc:
        c.ok(False, "无法执行 git diff 核对新威文件", str(exc))

    for rel in ("app/fusion_report.py", "app/fusion_report_build.py",
                "app/ui/pages/fusion_report_page.py",
                "scaffold/报告渲染模板_融合.html"):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        c.ok("BEGIN RSA PRIVATE KEY" not in txt
             and "BEGIN OPENSSH PRIVATE KEY" not in txt,
             "%s 不含私钥块" % rel)


# ---------------------------------------------------------------------------
# ③ 临时 console：页面 / 写认证 / 新版路由
# ---------------------------------------------------------------------------

def _start_console(data_dir: Path, temp_root: Path):
    share = temp_root / "share"
    share.mkdir(parents=True, exist_ok=True)
    token_path = temp_root / "write_token"
    token_path.write_text(SAMPLE_TOKEN + "\n", encoding="utf-8")
    port = _free_port()
    env = dict(os.environ)
    env.update({
        "WRITE_TOKEN_FILE": str(token_path),
        "BATTERYLAB_LOGS_DIR": str(temp_root / "console_logs"),
        "BATTERYLAB_STATE_DIR": str(temp_root / "console_state"),
        "BATTERYLAB_DATA_DIR": str(data_dir),
        "BATTERYLAB_FUSION_MOCK_AI": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    })
    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"),
         "--data-dir", str(data_dir), "--share-dir", str(share),
         "--port", str(port)],
        cwd=str(APP_DIR), stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env)
    base = "http://127.0.0.1:%d" % port
    ready = False
    for _ in range(100):
        if proc.poll() is not None:
            break
        code, _h, _b = _http_get(base + "/health", timeout=2)
        if code == 200:
            ready = True
            break
        time.sleep(0.15)
    if not ready:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass
        raise RuntimeError("临时 console 未能启动")
    return proc, base


def test_console_pages_and_auth(c: Checker, base: str, token: str,
                                data_dir: Path) -> None:
    c.section("③ 页面与接口：构建器/分流/报告库空态/新威回归/写认证")

    code, _h, body = _http_get(base + "/neware/reports/new")
    c.ok(code == 200 and "槽 1（必选）" in body and "添加第二台设备" in body
         and "生成报告" in body and "frStart" in body and "frBoot" in body,
         "GET /neware/reports/new 无参 → 新 1–2 槽位构建器", str(code))
    markers = ["新威 BTS 8 通道", "东华 DH7006B", "新威 214", "本期无支持组合",
               "生成草稿并预览", "保存为新威组", "报告参数", "长循环 · 实验样",
               "长循环 · 对比样", "倍率 · 实验样", "倍率 · 对比样"]
    missing = [m for m in markers if m not in body]
    c.ok(not missing, "构建器含设备卡片/角色/报告组/草稿按钮/参数表单",
         str(missing))
    missing_fields = [
        f for f in F.PARAM_DEFAULTS_KEYS
        if not re.search(r"id=['\"]frp_%s['\"]" % re.escape(f), body)]
    c.ok(not missing_fields, "构建器参数表单含全部 19 个冻结字段",
         str(missing_fields))
    c.ok("暂未接入统一报告生成" not in body,
         "构建器不再出现「暂未接入统一报告生成」")
    c.ok("为四个角色选择具体数据集" not in body,
         "无参页面不是旧四角色页")
    c.ok(not STYLE_ATTR.search(body), "构建器无内联 style=")

    code, _h, body = _http_get(base + "/neware/reports/new?instrument=donghua")
    c.ok(code == 200 and "添加第二台设备" in body
         and re.search(r"class=['\"]fr-device on['\"]", body) is not None
         and "data-device='donghua_dh7006b'" in body,
         "GET ?instrument=donghua → 新构建器且预选东华", str(code))
    c.ok(re.search(
        r"id=['\"]frpsrc_area_cm2['\"][^>]*data-source=['\"]from_set['\"]",
        body) is not None
        and re.search(r"id=['\"]frp_area_cm2['\"][^>]*value=['\"]1\.0['\"]",
                      body) is not None,
        "预选东华时参数区将实例来源标为 from_set（area_cm2=1.0）")
    c.ok(not STYLE_ATTR.search(body), "预选东华构建器无内联 style=")

    code, _h, body = _http_get(
        base + "/neware/reports/new?instrument=neware_bts_188&mode=soh")
    c.ok(code == 200 and "为四个角色选择具体数据集" in body
         and "id='ds_a'" in body and "添加第二台设备" not in body,
         "GET ?instrument=neware_bts_188&mode=soh 仍进旧四角色页（SOH 回归）",
         str(code))
    code, _h, body = _http_get(
        base + "/neware/reports/new?instrument=neware_bts_188")
    c.ok(code == 200 and "为四个角色选择具体数据集" in body
         and "添加第二台设备" not in body,
         "GET ?instrument=neware_bts_188（无 mode）兼容旧四角色页", str(code))
    code, _h, body = _http_get(
        base + "/neware/reports/new?instrument=neware_bts_214")
    c.ok(code == 200 and "生成报告 · 不可用" in body
         and "这台设备暂时不能生成报告" in body
         and "添加第二台设备" not in body,
         "GET ?instrument=neware_bts_214 仍走旧不可用页（给出原因）",
         str(code))
    code, _h, body = _http_get(
        base + "/neware/reports/new?instrument=weird_device_xyz")
    c.ok(code == 200 and "添加第二台设备" in body
         and "未识别的设备参数" in body,
         "未知 instrument → 构建器内友好提示（不 500）", str(code))

    code, _h, body = _http_get(base + "/neware/reports/fusion")
    c.ok(code == 200 and "报告 · 融合" in body and "还没有报告任务" in body
         and "/neware/reports/new" in body,
         "GET /neware/reports/fusion 空态提示去生成报告", str(code))
    c.ok(not STYLE_ATTR.search(body), "报告库空态无内联 style=")

    code, _h, body = _http_get(
        base + "/neware/reports/fusion/job?id=fj-nope")
    c.ok(code == 200 and "任务不存在" in body and "返回报告库" in body,
         "进度页任务不存在友好提示（不 500）", str(code))

    code, _h, body = _http_get(base + "/neware/reports")
    c.ok(code == 200 and "全部报告" in body, "旧 /neware/reports 保留", str(code))
    code, _h, body = _http_get(base + "/neware/reports/donghua")
    c.ok(code == 200 and "报告 · 东华" in body,
         "旧 /neware/reports/donghua 保留", str(code))

    code, _h, body = _http_get(base + "/neware/datasets/neware")
    c.ok(code == 200 and "全部数据集" in body and "新威 8 通道" in body,
         "新威 8 通道页渲染正常", str(code))
    code, _h, body = _http_get(base + "/neware/datasets/neware214")
    c.ok(code == 200 and "新威 214" in body and "本期没有数据集" in body,
         "新威 214 页渲染正常（无数据集空态）", str(code))
    code, _h, body = _http_get(
        base + "/neware/analysis?ds=" + urllib.parse.quote("27-188-10-1|447"))
    c.ok(code == 200 and "数据分析工作台" in body and "Traceback" not in body,
         "新威分析页渲染正常", str(code))
    code, _h, body = _http_get(base + "/neware")
    c.ok(code == 200 and 'href="/neware/reports/fusion"' in body
         and ">融合</a>" in body and 'href="/neware/devices/dh"' not in body,
         "侧栏含报告→融合且无设备→东华", str(code))

    # 写认证：4 个新增 POST 未解锁 401 且无副作用
    sets_before = sorted(p.name for p in (data_dir / "report_sets").glob("*.json"))
    fusion_root = data_dir / "reports" / "fusion"
    jobs_before = (sorted(p.name for p in fusion_root.glob("fj-*"))
                   if fusion_root.is_dir() else [])
    unauth_cases = (
        ("/report/fusion/start",
         {"device_1": {"device_id": NEW, "set_id": "neware_qa"}}),
        ("/report/fusion/cancel", {"id": "fj-nope"}),
        ("/report-sets/draft", {"device_id": DH}),
        ("/report-sets/save", {"schema_version": "bad"}),
    )
    for route, obj in unauth_cases:
        code, _h, text = _http_post(
            base, route, json.dumps(obj, ensure_ascii=False).encode("utf-8"))
        res = _json_or_none(text)
        c.ok(code == 401 and isinstance(res, dict) and res.get("ok") is False,
             "未解锁 POST %s → 401 {ok:false}" % route, str(code))
    c.ok(sorted(p.name for p in (data_dir / "report_sets").glob("*.json"))
         == sets_before, "未认证 POST 不写报告集文件")
    c.ok(not (data_dir / "reports").exists(),
         "未认证 POST 不创建任务目录/锁")
    c.ok((not fusion_root.is_dir())
         or sorted(p.name for p in fusion_root.glob("fj-*")) == jobs_before,
         "未认证 POST 不新增任务目录")

    # 已解锁：draft 默认不落盘；save 正常；非法结构 200 {ok:false}
    code, _h, text = _http_post(
        base, "/report-sets/draft",
        json.dumps({"device_id": DH}).encode("utf-8"), token=token)
    res = _json_or_none(text) or {}
    draft = res.get("draft") if isinstance(res.get("draft"), dict) else {}
    total_members = sum(
        len((draft.get("roles") or {}).get(role, {}).get(grp, []) or [])
        for role in ("cv", "eis", "lsv")
        for grp in ("experimental", "control"))
    c.ok(code == 200 and res.get("ok") is True and total_members == 30,
         "POST /report-sets/draft（已认证）→ {ok, draft} 30 实验",
         str(res)[:120])
    c.ok(sorted(p.name for p in (data_dir / "report_sets").glob("*.json"))
         == sets_before, "POST /report-sets/draft 默认不落盘")

    save_payload = _clean_set(draft)
    save_payload["id"] = "dh_qa_saved"
    save_payload["status"] = "confirmed"
    save_payload["missing"] = []
    save_payload["warnings"] = []
    code, _h, text = _http_post(
        base, "/report-sets/save",
        json.dumps(save_payload, ensure_ascii=False).encode("utf-8"), token=token)
    res = _json_or_none(text) or {}
    c.ok(code == 200 and res.get("ok") is True
         and res.get("set_id") == "dh_qa_saved",
         "POST /report-sets/save（已认证）→ {ok, set_id}", str(res)[:140])
    saved = R.get_set(data_dir, "dh_qa_saved")
    c.ok(isinstance(saved, dict) and saved.get("status") == "confirmed"
         and "missing" not in saved and "warnings" not in saved,
         "保存落盘 confirmed 且剔除 missing/warnings")

    code, _h, text = _http_post(
        base, "/report-sets/save",
        json.dumps({"schema_version": "bad"}).encode("utf-8"), token=token)
    res = _json_or_none(text) or {}
    c.ok(code == 200 and res.get("ok") is False and res.get("msg"),
         "POST /report-sets/save 非法结构 → 200 {ok:false,msg}")

    # 非法 JSON / 非对象 → 400 {ok:false,msg}（4 个 POST 全测）
    for route in ("/report/fusion/start", "/report/fusion/cancel",
                  "/report-sets/draft", "/report-sets/save"):
        for raw in (b"{bad json", b"[]"):
            code, _h, text = _http_post(base, route, raw, token=token)
            res = _json_or_none(text)
            c.ok(code == 400 and isinstance(res, dict)
                 and res.get("ok") is False and res.get("msg"),
                 "POST %s 非法请求体 → 400 {ok:false,msg}" % route,
                 "%s %s" % (code, str(res)[:100]))

    # 非法槽位（214 / 同设备 / draft）→ 200 {ok:false} 且不建目录
    for body_obj, marker in (
            ({"device_1": {"device_id": "neware_bts_214", "set_id": "x"}}, "214"),
            ({"device_1": {"device_id": NEW, "set_id": "neware_qa"},
              "device_2": {"device_id": NEW, "set_id": "neware_qa"}},
             "同一台设备"),
            ({"device_1": {"device_id": DH, "set_id": "dh_draft_test"}},
             "draft")):
        code, _h, text = _http_post(
            base, "/report/fusion/start",
            json.dumps(body_obj, ensure_ascii=False).encode("utf-8"),
            token=token)
        res = _json_or_none(text) or {}
        c.ok(code == 200 and res.get("ok") is False
             and marker in str(res.get("msg")),
             "POST /report/fusion/start 校验失败（%s）→ {ok:false,msg}" % marker,
             str(res)[:140])
    c.ok(not (data_dir / "reports").exists(),
         "HTTP 校验失败/非法请求均不创建任务目录")


def _wait_http_job(c: Checker, base: str, job_id: str, timeout: float = 180):
    since = 0
    collected = []
    last = {}
    start = time.time()
    enc = urllib.parse.quote(job_id, safe="")
    while time.time() - start < timeout:
        code, _h, text = _http_get(
            base + "/report/fusion/status?id=%s&since=%d" % (enc, since))
        if code != 200:
            c.ok(False, "HTTP 轮询 status 返回 200", str(code))
            return last, collected, time.time() - start
        doc = _json_or_none(text)
        if not isinstance(doc, dict) or doc.get("ok") is not True:
            c.ok(False, "HTTP 轮询 status ok=true", str(text)[:160])
            return last, collected, time.time() - start
        lines = doc.get("lines")
        if not isinstance(lines, list):
            c.ok(False, "HTTP 轮询 status.lines 为列表", str(doc)[:160])
            return last, collected, time.time() - start
        collected.extend(lines)
        nxt = doc.get("next")
        if isinstance(nxt, int) and nxt >= since:
            since = nxt
        last = doc
        if doc.get("done") is True:
            break
        time.sleep(0.5)
    return last, collected, time.time() - start


def _check_report_http(c: Checker, base: str, data_dir: Path, job_id: str,
                       tag: str) -> None:
    job_dir = data_dir / "reports" / "fusion" / job_id
    html_on_disk = (job_dir / "report.html").read_text(encoding="utf-8")
    enc = urllib.parse.quote(job_id, safe="")
    code, headers, body = _http_get(base + "/report/fusion/report?id=" + enc)
    ctype = _header(headers, "content-type")
    c.ok(code == 200 and body == html_on_disk and "text/html" in ctype,
         "[%s] GET /report/fusion/report 打开 HTML 与磁盘一致" % tag,
         "%s %s" % (code, ctype))
    code, headers, body = _http_get(
        base + "/report/fusion/report?id=%s&dl=1" % enc)
    disp = _header(headers, "content-disposition")
    c.ok(code == 200 and body == html_on_disk
         and "attachment" in disp and "UTF-8" in disp
         and (urllib.parse.quote("融合报告_%s.html" % job_id) in disp
              or ("融合报告" in disp and job_id in disp)),
         "[%s] GET /report/fusion/report&dl=1 下载头与文件名正确" % tag, disp)
    code, _h, body = _http_get(base + "/report/fusion/report?id=fj-nope")
    c.ok(code == 404 and "报告尚未生成或已删除" in body,
         "[%s] 缺失报告 → 404 文案「报告尚未生成或已删除」" % tag, str(code))
    code, _h, body = _http_get(base + "/report/fusion/report?id=../x")
    c.ok(code == 404 and "报告尚未生成或已删除" in body,
         "[%s] 非法 id → 404 同上文案（不 500）" % tag, str(code))


def test_http_start_single_neware(c: Checker, base: str, token: str,
                                  data_dir: Path, fx: dict):
    c.section("④ 端到端（经 HTTP）：POST /report/fusion/start 单设备新威")
    payload = {
        "device_1": {"device_id": NEW, "set_id": "neware_qa"},
        "params": {"temperature": "30 ℃"},
    }
    code, _h, text = _http_post(
        base, "/report/fusion/start",
        json.dumps(payload, ensure_ascii=False).encode("utf-8"), token=token)
    res = _json_or_none(text) or {}
    job_id = str(res.get("job_id") or "")
    c.ok(code == 200 and res.get("ok") is True and JOB_ID_RE.match(job_id),
         "POST /report/fusion/start（已认证）→ {ok, job_id}",
         str(res)[:140])
    if not job_id:
        return None
    last, collected, elapsed = _wait_http_job(c, base, job_id)
    c.ok(last.get("done") is True and last.get("state") == "done"
         and last.get("stage") == "render" and last.get("error") is None,
         "HTTP 轮询至 state=done / stage=render / error=null（%.1fs）" % elapsed,
         str(last)[:200])
    c.ok(bool(collected), "HTTP 增量日志非空（next/lines 推进）",
         str(len(collected)))
    code, _h, text = _http_get(
        base + "/report/fusion/status?id=%s&since=0" % urllib.parse.quote(job_id))
    full = _json_or_none(text) or {}
    full_lines = full.get("lines") if isinstance(full.get("lines"), list) else []
    c.ok(code == 200 and full.get("ok") is True
         and full.get("next") == len(full_lines)
         and "构建完成" in "\n".join(full_lines),
         "完成态 status(since=0) 返回完整日志且 next=len(lines)",
         str(full)[:180])
    code, _h, text = _http_get(
        base + "/report/fusion/status?id=%s&since=%d"
        % (urllib.parse.quote(job_id), int(full.get("next") or 0)))
    inc = _json_or_none(text) or {}
    c.ok(code == 200 and inc.get("lines") == []
         and inc.get("next") == full.get("next"),
         "status(since=next) 增量返回空 lines 且 next 不变", str(inc)[:140])
    _check_report_http(c, base, data_dir, job_id, "single_neware")
    info = _verify_job(c, "single_neware", data_dir, job_id,
                       "single_neware", fx)
    return info


def _start_direct_job(c: Checker, data_dir: Path, payload: dict,
                      expected_type: str) -> str:
    """用真实 F.start_job（含真实子进程）+ 轮询文件状态。"""
    res = F.start_job(data_dir, payload)
    c.ok(res.get("ok") is True and JOB_ID_RE.match(str(res.get("job_id") or "")),
         "start_job 成功（%s）→ fj-<日期>-<时间>-<4hex>" % expected_type,
         str(res)[:160])
    job_id = str(res.get("job_id") or "")
    if not job_id:
        return ""
    start = time.time()
    since = 0
    last = {}
    all_lines = []
    while time.time() - start < 240:
        st = F.status(data_dir, job_id, since)
        if not st.get("ok"):
            last = st
            break
        if isinstance(st.get("lines"), list):
            all_lines.extend(st["lines"])
        if isinstance(st.get("next"), int) and st["next"] >= since:
            since = st["next"]
        last = st
        if st.get("done") is True:
            break
        time.sleep(0.75)
    elapsed = time.time() - start
    c.ok(last.get("done") is True and last.get("state") == "done"
         and last.get("stage") == "render" and last.get("error") is None,
         "真实子进程构建完成（%s，%.1fs）" % (expected_type, elapsed),
         str(last)[:200])
    return job_id


# ---------------------------------------------------------------------------
# ④ 产物 / 块位 / 数字 / 参数来源 独立核对
# ---------------------------------------------------------------------------

def _table_dims(html: str, bid: str):
    match = re.search(
        r'<table class="report-table" data-table="%s">(.*?)</table>'
        % re.escape(bid), html, re.S)
    if not match:
        return None
    seg = match.group(1)
    head = re.search(r"<thead>(.*?)</thead>", seg, re.S)
    body = re.search(r"<tbody>(.*?)</tbody>", seg, re.S)
    headers = re.findall(r"<th>.*?</th>", head.group(1) if head else "")
    rows = re.findall(r"<tr>(.*?)</tr>", body.group(1) if body else "", re.S)
    cells = [len(re.findall(r"<td[^>]*>.*?</td>", row, re.S)) for row in rows]
    return len(headers), len(rows), cells


def _iter_ai_texts(sections: dict):
    out = []
    for bid, sec in sections.items():
        if not isinstance(sec, dict):
            continue
        kind = sec.get("kind")
        if kind == "ai":
            out.append((bid + ".text", str(sec.get("text") or "")))
        elif kind in ("section", "program_section"):
            out.append((bid + ".ai_text", str(sec.get("ai_text") or "")))
        elif kind == "table":
            for row in sec.get("rows") or []:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("key") or "row")
                for col in ("judgment", "match", "method", "consistency",
                            "conclusion"):
                    if col in row:
                        out.append(("%s.%s.%s" % (bid, key, col),
                                    str(row.get(col) or "")))
    return out


def _verify_job(c: Checker, tag: str, data_dir: Path, job_id: str,
                report_type: str, fx: dict) -> dict:
    job_dir = data_dir / "reports" / "fusion" / job_id
    prefix = "[%s] " % tag
    c.ok(job_dir.is_dir(), prefix + "任务目录存在", str(job_dir))
    for name in ("inputs.json", "state.json", "metrics.json",
                 "chart_data.json", "build.log", "report.html"):
        c.ok((job_dir / name).is_file(), prefix + "产物 %s 存在" % name)
    c.ok((job_dir / "figures").is_dir() and (job_dir / "sections").is_dir(),
         prefix + "figures/ 与 sections/ 目录存在")
    if not (job_dir / "report.html").is_file():
        return {"job_dir": job_dir, "job_id": job_id}

    # ---- inputs.json ----
    inputs = _read_json(job_dir / "inputs.json")
    c.ok(inputs.get("schema_version") == "fusion-inputs/1.0"
         and inputs.get("job_id") == job_id
         and inputs.get("report_type") == report_type,
         prefix + "inputs.json schema/job_id/report_type 正确",
         str(inputs)[:160])
    c.ok("+08:00" in str(inputs.get("created_at") or ""),
         prefix + "inputs.created_at 带 +08:00 时区",
         str(inputs.get("created_at")))
    c.ok(set(inputs.keys()) >= {"schema_version", "job_id", "created_at",
                                "report_type", "device_1", "device_2",
                                "params", "selection"},
         prefix + "inputs.json 顶层键齐全", str(sorted(inputs.keys())))
    dev1 = inputs.get("device_1") or {}
    dev2 = inputs.get("device_2")
    if report_type == "single_neware":
        c.ok(dev1.get("device_id") == NEW and dev2 is None,
             prefix + "device_1=新威 / device_2=null", str((dev1, dev2)))
    elif report_type == "single_donghua":
        c.ok(dev1.get("device_id") == DH and dev2 is None,
             prefix + "device_1=东华 / device_2=null", str((dev1, dev2)))
    else:
        c.ok(dev1.get("device_id") == DH and isinstance(dev2, dict)
             and dev2.get("device_id") == NEW,
             prefix + "device_1=东华 / device_2=新威", str((dev1, dev2)))

    selection = inputs.get("selection") or {}
    expected_devs = ([NEW] if report_type == "single_neware"
                     else [DH] if report_type == "single_donghua"
                     else [DH, NEW])
    c.ok(set(selection.keys()) == set(expected_devs),
         prefix + "selection 设备键与报告类型一致", str(sorted(selection.keys())))
    for entry, did in ((dev1, dev1.get("device_id")),
                       (dev2, (dev2 or {}).get("device_id"))):
        if not isinstance(entry, dict):
            continue
        set_id = entry.get("report_set_id")
        payload = R.get_set(data_dir, set_id) if set_id else None
        c.ok(isinstance(payload, dict)
             and entry.get("report_set_sha256") == R.set_sha256(payload),
             prefix + "%s report_set_sha256 == set_sha256(%s)" % (did, set_id),
             str(entry.get("report_set_sha256")))
        c.ok((selection.get(did) or {}).get("sha256")
             == entry.get("report_set_sha256"),
             prefix + "%s selection.sha256 与 inputs 一致" % did)

    params = inputs.get("params") or {}
    c.ok(set(params.keys()) == set(F.PARAM_DEFAULTS_KEYS),
         prefix + "params 含全部 19 个冻结字段", str(sorted(params.keys())))
    c.ok(all(isinstance(v, dict) and set(v.keys()) == {"value", "source"}
             and v.get("source") in ("from_set", "default", "user")
             for v in params.values()),
         prefix + "params 每项为 {value, source} 且来源合法",
         str(params)[:180])
    sources = {v.get("source") for v in params.values()}
    c.ok(sources == {"from_set", "default", "user"},
         prefix + "params 同时出现 from_set/default/user 三种来源",
         str(sources))
    c.ok(params.get("active_mass_mg") == {"value": 2.0, "source": "default"},
         prefix + "active_mass_mg 默认 2.0（default）",
         str(params.get("active_mass_mg")))
    c.ok(params.get("area_cm2") == {"value": 1.0, "source": "from_set"},
         prefix + "area_cm2 来自组参数（from_set）",
         str(params.get("area_cm2")))
    c.ok(params.get("temperature") == {"value": "30 ℃", "source": "user"},
         prefix + "temperature 用户覆盖（user）",
         str(params.get("temperature")))

    if DH in selection:
        roles = (selection.get(DH) or {}).get("roles") or {}
        counts = {(r, g): len((roles.get(r) or {}).get(g) or [])
                  for r in ("cv", "eis", "lsv")
                  for g in ("experimental", "control")}
        c.ok(counts == {("cv", "experimental"): 1, ("cv", "control"): 1,
                        ("eis", "experimental"): 8, ("eis", "control"): 8,
                        ("lsv", "experimental"): 6, ("lsv", "control"): 6},
             prefix + "东华 selection 成员快照 30 项", str(counts))
        member = (((roles.get("cv") or {}).get("experimental") or [{}])[0])
        c.ok(all(k in member for k in ("experiment_id", "revision_id", "label",
                                       "status", "types")),
             prefix + "东华成员快照字段齐全", str(member)[:160])
    if NEW in selection:
        roles = (selection.get(NEW) or {}).get("roles") or {}
        nw_ids = fx["ids"]
        c.ok(set(roles.keys()) == {"a", "b", "c", "d"}
             and all((roles.get(r) or {}).get("dataset_id") == nw_ids[r]
                     and int((roles.get(r) or {}).get("cycles") or 0) > 0
                     for r in ("a", "b", "c", "d")),
             prefix + "新威 selection 四角色展开（dataset_id/cycles>0）",
             str(roles)[:180])

    # ---- state.json ----
    state = _read_json(job_dir / "state.json")
    c.ok(state.get("state") == "done" and state.get("stage") == "render"
         and state.get("error") is None,
         prefix + "state.json = done / stage=render / error=null", str(state)[:200])
    c.ok(state.get("job_id") == job_id
         and state.get("report_type") == report_type
         and state.get("stages") == STAGES_ORDER
         and isinstance(state.get("pid"), int) and state.get("pid") > 0,
         prefix + "state.json 保留 job_id/report_type/stages/pid",
         str(state)[:200])
    c.ok(state.get("started_at") and state.get("ended_at")
         and "+08:00" in str(state.get("ended_at")),
         prefix + "state.json started_at/ended_at 带 +08:00",
         str((state.get("started_at"), state.get("ended_at"))))

    # ---- metrics.json ----
    metrics_text = (job_dir / "metrics.json").read_text(encoding="utf-8")
    metrics = json.loads(metrics_text)
    c.ok("NaN" not in metrics_text and "Infinity" not in metrics_text,
         prefix + "metrics.json 无 NaN/Infinity")
    c.ok(set(("neware", "donghua", "meta")).issubset(metrics),
         prefix + "metrics.json 顶层键 neware/donghua/meta 齐全",
         str(sorted(metrics.keys())))
    c.ok(all(k in metrics["neware"] for k in
             ("first_cycle", "long_cycle", "rate", "voltage", "dqdv"))
         and all(k in metrics["donghua"] for k in ("cv", "eis", "lsv")),
         prefix + "metrics.json 子键齐全")
    meta = metrics.get("meta") or {}
    c.ok(meta.get("report_type") == report_type
         and meta.get("job_id") == job_id
         and meta.get("generated_at") and meta.get("decoder_versions"),
         prefix + "metrics.meta 记录 report_type/job_id/generated_at/decoder_versions")
    c.ok((meta.get("params_sources") or {}).get("temperature", {}).get("source")
         == "user"
         and (meta.get("params_sources") or {}).get("area_cm2", {}).get("source")
         == "from_set"
         and (meta.get("params_sources") or {}).get("active_mass_mg", {}).get(
             "source") == "default",
         prefix + "metrics.meta.params_sources 三来源与 inputs 一致")

    chart = _read_json(job_dir / "chart_data.json")
    c.ok(isinstance(chart, dict) and isinstance(chart.get("figures"), list)
         and len(chart.get("figures") or []) == len(EXPECTED_FIG_FILES[report_type]),
         prefix + "chart_data.json figures 元信息数量正确",
         str(len((chart or {}).get("figures") or [])))

    # ---- figures ----
    fig_names = sorted(p.name for p in (job_dir / "figures").glob("*.png"))
    c.ok(fig_names == EXPECTED_FIG_FILES[report_type],
         prefix + "figures/*.png 命名与数量符合条件矩阵", str(fig_names))
    for name in fig_names:
        fpath = job_dir / "figures" / name
        try:
            data = fpath.read_bytes()
        except OSError:
            data = b""
        c.ok(len(data) > 1000 and data[:8] == b"\x89PNG\r\n\x1a\n",
             prefix + "图 %s 非空且为 PNG" % name,
             str(len(data)))

    # ---- sections ----
    sec_stems = sorted(p.stem for p in (job_dir / "sections").glob("*.json"))
    c.ok(sec_stems == sorted(EXPECTED_BLOCKS[report_type]),
         prefix + "sections/*.json 覆盖 %d 个必需块且无跨设备块"
         % len(EXPECTED_BLOCKS[report_type]),
         str(len(sec_stems)))
    sections = {}
    for stem in sec_stems:
        sections[stem] = _read_json(job_dir / "sections" / (stem + ".json"))
    c.ok(B.validate_job(job_dir, inputs) == [],
         prefix + "产品校验器 validate_job 对合法产物返回 []")

    # AI mock 段非空且不含白名单外数字
    ai_texts = _iter_ai_texts(sections)
    expected_ai = [b for b in EXPECTED_BLOCKS[report_type]
                   if b in ("SUM1", "SUM2", "SUM3", "3.1", "3.2", "3.3", "3.4",
                            "4.1_1", "4.1_2", "4.1_3", "4.2_1", "4.2_2",
                            "4.2_3", "4.2_4", "4.3_1", "4.3_2", "4.4_1",
                            "4.4_2", "4.4_3", "4.4_4", "4.4_5", "5.1_1",
                            "5.1_2", "5.2")]
    empty_ai = [(name, txt) for name, txt in ai_texts
                if name.split(".")[0] in expected_ai and not txt.strip()]
    c.ok(not empty_ai, prefix + "AI 必需文本块均非空（mock 已填充）",
         str(empty_ai[:3]))
    bad_nums = []
    for name, txt in ai_texts:
        clean = txt
        for pat in (r"图\s*\d+(?:\s*[、/,及和]\s*\d+)*", r"表\s*\d+",
                    r"第\s*\d+(?:\.\d+)?\s*圈", r"\d+\.\d+(?:\.\d+)?\s*节",
                    r"n\s*=\s*\d+"):
            clean = re.sub(pat, " ", clean)
        nums = re.findall(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?", clean)
        if nums:
            bad_nums.append((name, nums))
    c.ok(not bad_nums, prefix + "AI mock 段无白名单外数字（无非结构数字）",
         str(bad_nums[:4]))

    # build.log 阶段顺序 + 无绝对路径
    log = (job_dir / "build.log").read_text(encoding="utf-8")
    pos = 0
    ordered = True
    for stage in STAGES_ORDER:
        idx = log.find("[%s]" % stage, pos)
        if idx < 0:
            ordered = False
            break
        pos = idx + 1
    c.ok(ordered, prefix + "build.log 按 validate→…→render 阶段顺序记录")
    low_log = log.lower()
    c.ok(str(data_dir).lower() not in low_log
         and str(job_dir).lower() not in low_log
         and re.search(r"[A-Za-z]:[\\/]", log) is None,
         prefix + "build.log 不含本机绝对路径")

    # ---- report.html 块位 / 表 / 图 / 版式 ----
    html = (job_dir / "report.html").read_text(encoding="utf-8")
    blocks = re.findall(r'data-block="([^"]+)"', html)
    c.ok(set(blocks) == set(EXPECTED_BLOCKS[report_type])
         and len(blocks) == len(EXPECTED_BLOCKS[report_type]),
         prefix + "HTML 含全部 %d 个必需块 ID 且无多余块"
         % len(EXPECTED_BLOCKS[report_type]),
         "%d/%s" % (len(blocks), sorted(set(blocks) ^ set(EXPECTED_BLOCKS[report_type]))))
    for missing_bid in set(EXPECTED_BLOCKS[report_type]) - set(blocks):
        c.ok(False, prefix + "HTML 缺少块 %s" % missing_bid)

    if report_type == "fusion":
        dims = {bid: _table_dims(html, bid)
                for bid in ("TBL_MAIN", "TBL_2_3", "TBL_3_5", "TBL_APPX")}
        c.ok(dims["TBL_MAIN"] == (4, 4, [4, 4, 4, 4]),
             prefix + "TBL_MAIN 4 列 × 4 行", str(dims["TBL_MAIN"]))
        c.ok(dims["TBL_2_3"] == (3, 4, [3, 3, 3, 3]),
             prefix + "TBL_2_3 3 列 × 4 行", str(dims["TBL_2_3"]))
        c.ok(dims["TBL_3_5"] == (5, 4, [5, 5, 5, 5]),
             prefix + "TBL_3_5 5 列 × 4 行", str(dims["TBL_3_5"]))
        c.ok(dims["TBL_APPX"] == (3, 6, [3, 3, 3, 3, 3, 3]),
             prefix + "TBL_APPX 3 列 × 6 行", str(dims["TBL_APPX"]))
        c.ok(html.count('data-table="TBL_MAIN"') == 1
             and html.count('data-table="TBL_2_3"') == 1
             and html.count('data-table="TBL_3_5"') == 1
             and html.count('data-table="TBL_APPX"') == 1,
             prefix + "融合 4 张表各出现一次")
    else:
        dims = {bid: _table_dims(html, bid)
                for bid in ("TBL_MAIN", "TBL_APPX")}
        c.ok(dims["TBL_MAIN"] == (3, 4, [3, 3, 3, 3]),
             prefix + "单设备 TBL_MAIN 3 列 × 4 行", str(dims["TBL_MAIN"]))
        c.ok(dims["TBL_APPX"] == (3, 3, [3, 3, 3]),
             prefix + "单设备 TBL_APPX 3 列 × 3 行", str(dims["TBL_APPX"]))
        c.ok('data-table="TBL_2_3"' not in html
             and 'data-table="TBL_3_5"' not in html,
             prefix + "单设备无 TBL_2_3 / TBL_3_5 表")

    img_srcs = re.findall(r'<img[^>]+src="([^"]+)"', html)
    c.ok(all(src.startswith("figures/") for src in img_srcs),
         prefix + "HTML 图片均为相对 figures/ 路径", str(img_srcs))
    c.ok({src.split("/", 1)[1] for src in img_srcs}
         == set(EXPECTED_FIG_FILES[report_type]),
         prefix + "HTML 图位与实际 figures/*.png 一一对应", str(img_srcs))
    expected_img_count = {"fusion": 8, "single_neware": 5,
                          "single_donghua": 4}[report_type]
    c.ok(len(img_srcs) == expected_img_count,
         prefix + "HTML 图位数 = %d" % expected_img_count, str(len(img_srcs)))
    if report_type == "single_donghua":
        c.ok(img_srcs.count("figures/02_lsv_reduction_oxidation.png") == 2,
             prefix + "东华单设备 3.4 复用图 02（不新增图位）", str(img_srcs))

    if report_type == "single_neware":
        for bid in ("2.2",) + CROSS_BLOCKS:
            c.ok(('data-block="%s"' % bid) not in html,
                 prefix + "单设备新威不出现块 %s" % bid)
        c.ok("新威电池测试体系" in html and "东华电化学测试体系" not in html,
             prefix + "2.1 新威体系渲染 / 2.2 东华体系不渲染")
        c.ok("联合机制判断" not in html,
             prefix + "单设备新威无 4.3 联合机制判断")
        c.ok("新威长循环" in html and "东华 CV/Randles–Sevcik" not in html,
             prefix + "附录表仅含新威 3 行")
    elif report_type == "single_donghua":
        for bid in ("2.1",) + CROSS_BLOCKS:
            c.ok(('data-block="%s"' % bid) not in html,
                 prefix + "单设备东华不出现块 %s" % bid)
        c.ok("东华电化学测试体系" in html and "新威电池测试体系" not in html,
             prefix + "2.2 东华体系渲染 / 2.1 新威体系不渲染")
        c.ok("联合机制判断" not in html,
             prefix + "单设备东华无 4.3 联合机制判断")
        c.ok("东华 CV/Randles–Sevcik" in html and "新威长循环" not in html,
             prefix + "附录表仅含东华 3 行")
    else:
        for bid in ("2.1", "2.2") + CROSS_BLOCKS:
            c.ok(('data-block="%s"' % bid) in html,
                 prefix + "融合含块 %s" % bid)
        c.ok("联合机制判断" in html, prefix + "融合含 4.3 联合机制判断")
        c.ok("新威长循环" in html and "东华 CV/Randles–Sevcik" in html,
             prefix + "附录表含新威/东华共 6 行")

    c.ok("@page" in html and "size:A4" in html
         and "margin:2.54cm 3.17cm" in html,
         prefix + "式样 2.0 页面设置（A4 / 2.54cm 3.17cm）")
    c.ok("font-size:12pt" in html and "font-size:14pt" in html
         and "font-size:16pt" in html,
         prefix + "式样 2.0 字号（正文 12pt / 标题 14pt / 主标题 16pt）")
    c.ok("Times New Roman" in html and ("SimSun" in html or "宋体" in html),
         prefix + "式样 2.0 字体（Times New Roman / 宋体）")
    c.ok("break-inside:avoid" in html and "table-header-group" in html,
         prefix + "打印/分页 CSS（表格跨页表头、图块不断裂）")

    c.ok("<!--BLOCK:" not in html and "{{" not in html and "}}" not in html
         and "TBD" not in html and "TODO" not in html and "待填" not in html
         and "占位" not in html and "<!--" not in html and "-->" not in html,
         prefix + "HTML 无未替换占位/占位符/残留注释")
    low_html = html.lower()
    c.ok(str(data_dir).lower() not in low_html
         and str(job_dir).lower() not in low_html
         and re.search(r"[a-z]:[\\/]", html) is None
         and "/home/" not in low_html and "/users/" not in low_html
         and "file://" not in low_html,
         prefix + "HTML 不含本机绝对路径")
    c.ok("http://" not in low_html and "https://" not in low_html
         and "//cdn" not in low_html and "@import" not in low_html,
         prefix + "HTML 不依赖外网/CDN/在线字体")

    # ---- 参数来源脚注（TITLE.param_sources 与 inputs.params 逐项一致）----
    title_sec = sections.get("TITLE") or {}
    sources_sec = title_sec.get("param_sources") or []
    c.ok(len(sources_sec) == len(F.PARAM_DEFAULTS_KEYS),
         prefix + "TITLE.param_sources 列出全部 19 个字段",
         str(len(sources_sec)))
    mismatch = []
    for item in sources_sec:
        field = item.get("field")
        expect = params.get(field) or {}
        if item.get("source") != expect.get("source"):
            mismatch.append(("%s source" % field, item.get("source"),
                             expect.get("source")))
            continue
        expected_text = "%s：%s（%s）" % (
            html_lib.escape(str(item.get("label") or ""), quote=True),
            html_lib.escape(str(item.get("value_text") or ""), quote=True),
            html_lib.escape(str(item.get("source_label") or ""), quote=True))
        if expected_text not in html:
            mismatch.append(("%s footnote" % field, expected_text))
    c.ok(not mismatch,
         prefix + "TITLE 参数来源脚注与 inputs.params 逐项一致（含值/来源文案）",
         str(mismatch[:3]))
    c.ok("默认假设" in html and "数据集配置" in html and "用户提供" in html,
         prefix + "HTML 脚注呈现 默认假设/数据集配置/用户提供 三种来源")
    c.ok("活性物质质量 (mg)：2 mg（默认假设）" in html
         and "温度：30 ℃（用户提供）" in html,
         prefix + "活性物质质量=2mg 默认假设 / 温度=30 ℃ 用户提供 出现在脚注")

    # ---- 数字一致性（与 metrics.json 独立对账）----
    if report_type in ("fusion", "single_donghua"):
        dh = metrics.get("donghua") or {}
        cv = dh.get("cv") or {}
        c.ok(cv.get("ok") is True and (dh.get("eis") or {}).get("ok") is True
             and (dh.get("lsv") or {}).get("ok") is True,
             prefix + "东华 metrics cv/eis/lsv ok=True")
        comp = cv.get("comparison") or {}
        dapp_a = comp.get("Dapp_a") or {}
        da_e, da_c = dapp_a.get("experimental"), dapp_a.get("control")
        c.ok(da_e is not None and da_c is not None
             and abs(da_e - 6.484e-13) / 6.484e-13 < 0.005
             and abs(da_c - 6.051e-13) / 6.051e-13 < 0.005,
             prefix + "东华 CV Dapp_a 与样本口径一致（约 6.484e-13 / 6.051e-13）",
             str(dapp_a))
        exp_sci, ctl_sci = _fmt_sci_qa(da_e), _fmt_sci_qa(da_c)
        c.ok(("Dapp,a：%s vs %s cm²·s⁻¹" % (exp_sci, ctl_sci)) in html,
             prefix + "HTML TBL_MAIN 呈现 Dapp,a %s vs %s" % (exp_sci, ctl_sci))
        rmse = (dh.get("eis") or {}).get("max_rmse_rel")
        c.ok(rmse is not None and abs(rmse - 0.0383797) < 0.001,
             prefix + "东华 EIS max_rmse_rel ≈ 0.0383797", str(rmse))
        rmse_txt = "max_rmse_rel %s" % _fmt_qa(rmse, 4)
        c.ok(rmse_txt in html or "max_rmse_rel=%s" % _fmt_qa(rmse, 4) in html,
             prefix + "HTML 呈现 EIS max_rmse_rel=%s" % _fmt_qa(rmse, 4))
        ox_exp = (((dh.get("lsv") or {}).get("oxidation") or {}).get("groups")
                  or {}).get("experimental", {}).get("display", {}).get(
                      "I_4_5_ma_cm2")
        ox_ctl = (((dh.get("lsv") or {}).get("oxidation") or {}).get("groups")
                  or {}).get("control", {}).get("display", {}).get(
                      "I_4_5_ma_cm2")
        c.ok(ox_exp is not None and ox_ctl is not None
             and abs(ox_exp - 8.8298) < 0.05
             and abs(ox_ctl - 4.7296) < 0.05,
             prefix + "东华 LSV 氧化 4.5V 与样本口径一致（约 8.8298 / 4.7296）",
             str((ox_exp, ox_ctl)))
        ox_txt = "4.5 V 氧化电流：%s vs %s mA·cm⁻²" % (
            _fmt_qa(ox_exp, 2), _fmt_qa(ox_ctl, 2))
        c.ok(ox_txt in html,
             prefix + "HTML TBL_MAIN 呈现 LSV 氧化 4.5V %s vs %s"
             % (_fmt_qa(ox_exp, 2), _fmt_qa(ox_ctl, 2)))
    if report_type in ("fusion", "single_neware"):
        nw = metrics.get("neware") or {}
        fc = ((nw.get("first_cycle") or {}).get("experimental") or {})
        ce = fc.get("ce")
        dis = fc.get("discharge_sp")
        chg = fc.get("charge_sp")
        c.ok(isinstance(ce, (int, float)) and 80 < float(ce) < 115
             and isinstance(dis, (int, float)) and float(dis) > 0
             and isinstance(chg, (int, float)) and float(chg) > 0,
             prefix + "新威首圈指标由程序计算（CE≈%s / 放电≈%s / 充电≈%s）"
             % (ce, dis, chg), str(fc))
        c.ok(("首圈放电比容量、充电比容量分别为 %s 和 %s mAh·g⁻¹"
              % (_fmt_qa(dis, 2), _fmt_qa(chg, 2))) in html
             and ("首圈库仑效率为 %s" % _fmt_qa(ce, 2, "%")) in html,
             prefix + "HTML 首圈充放电比容量/CE 与 metrics 一致（%s / %s / %s）"
             % (_fmt_qa(dis, 2), _fmt_qa(chg, 2), _fmt_qa(ce, 2, "%")))
        lc = ((nw.get("long_cycle") or {}).get("experimental") or {})
        eff = lc.get("effective_cycles")
        ret = lc.get("retention_last_pct")
        c.ok(isinstance(eff, (int, float)) and float(eff) > 0
             and ret is not None,
             prefix + "新威长循环指标有效圈数/保持率非空", str(lc)[:160])
        c.ok(("有效循环：%s vs %s 圈" % (_fmt_qa(eff, 0), _fmt_qa(eff, 0))) in html
             and ("%s%%" % _fmt_qa(ret, 2)) in html,
             prefix + "HTML 长循环有效圈数/保持率与 metrics 一致（%s / %s%%）"
             % (_fmt_qa(eff, 0), _fmt_qa(ret, 2)))
        rate = (nw.get("rate") or {})
        steps = rate.get("steps") or []
        keep = ((rate.get("retention") or {}).get("keep_pct") or [])
        c.ok(bool(steps) and steps[0].get("a") is not None
             and bool(keep),
             prefix + "新威倍率分档与保持率非空", str(steps[:1]))
        step_a = steps[0].get("a") if steps else None
        keep0 = keep[0] if keep else None
        c.ok(step_a is not None and _fmt_qa(step_a, 2) in html
             and keep0 is not None and ("%s%%" % _fmt_qa(keep0, 1)) in html,
             prefix + "HTML 倍率档容量/保持率与 metrics 一致（%s / %s%%）"
             % (_fmt_qa(step_a, 2), _fmt_qa(keep0, 1)))

    return {"job_dir": job_dir, "job_id": job_id, "metrics": metrics,
            "sections": sections, "html": html, "inputs": inputs}


def test_direct_jobs(c: Checker, data_dir: Path, fx: dict):
    c.section("⑤ 端到端（真实子进程）：单设备东华 / 融合（东华 × 新威）")
    # 单设备东华
    res = F.validate_selection(data_dir, {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"}})
    c.ok(res.get("ok") is True and res.get("report_type") == "single_donghua",
         "前置：单设备东华校验通过", str(res)[:120])
    t0 = time.time()
    job_b = _start_direct_job(c, data_dir, {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        "params": {"temperature": "30 ℃",
                   "report_title": "东华单设备 QA 验收报告"},
        "mock_ai": True,
    }, "single_donghua")
    c.ok(job_b and (time.time() - t0) > 0, "单设备东华任务完成", job_b)
    info_b = (_verify_job(c, "single_donghua", data_dir, job_b,
                          "single_donghua", fx) if job_b else {})

    # 融合（东华 × 新威）；同时核对反序 prepare（无副作用）
    rev = F.prepare(data_dir, {
        "device_1": {"device_id": NEW, "set_id": "neware_qa"},
        "device_2": {"device_id": DH, "set_id": "dh_pbsf_compare"},
    })
    c.ok(rev.get("ok") is True and rev.get("report_type") == "fusion"
         and [d.get("device_id") for d in rev.get("devices") or []]
         == [NEW, DH],
         "反序（新威 × 东华）prepare 通过且设备顺序保留")
    t0 = time.time()
    job_c = _start_direct_job(c, data_dir, {
        "device_1": {"device_id": DH, "set_id": "dh_pbsf_compare"},
        "device_2": {"device_id": NEW, "set_id": "neware_qa"},
        "params": {"temperature": "30 ℃",
                   "report_title": "PBSF 融合 QA 验证报告"},
        "mock_ai": True,
    }, "fusion")
    c.ok(job_c and (time.time() - t0) > 0, "融合任务完成", job_c)
    info_c = (_verify_job(c, "fusion", data_dir, job_c, "fusion", fx)
              if job_c else {})

    return {"single_donghua": job_b, "fusion": job_c,
            "info_b": info_b, "info_c": info_c}


# ---------------------------------------------------------------------------
# ⑥ 所有任务完成后的 HTTP 报告库/进度/状态/取消
# ---------------------------------------------------------------------------

def test_http_after_jobs(c: Checker, base: str, token: str, data_dir: Path,
                         jobs: dict) -> None:
    c.section("⑥ 报告库 / 进度页 / 状态接口 / 取消（三类任务后）")
    job_ids = [jobs.get("single_neware"), jobs.get("single_donghua"),
               jobs.get("fusion")]
    job_ids = [j for j in job_ids if j]
    code, _h, body = _http_get(base + "/neware/reports/fusion")
    c.ok(code == 200 and "报告 · 融合" in body
         and all(j in body for j in job_ids),
         "报告库列出三类任务", str(code))
    c.ok("/report/fusion/report?id=" in body and "dl=1" in body
         and "打开" in body and "下载" in body and "查看进度" in body,
         "报告库 done 任务含打开/下载/进度链接")
    c.ok(not STYLE_ATTR.search(body), "报告库列表无内联 style=")

    fusion_id = jobs.get("fusion") or job_ids[-1]
    enc = urllib.parse.quote(fusion_id, safe="")
    code, _h, body = _http_get(
        base + "/neware/reports/fusion/job?id=" + enc)
    boot_match = re.search(
        r"<script type='application/json' id='frJobBoot'>(.*?)</script>",
        body, re.S)
    boot = None
    if boot_match:
        try:
            boot = json.loads(boot_match.group(1))
        except ValueError:
            boot = None
    c.ok(code == 200 and fusion_id in body and "打开报告" in body
         and "取消任务" in body and "frJobLog" in body,
         "进度页渲染任务/打开报告/取消/日志区", str(code))
    c.ok("/report/fusion/status" in body and "d.lines" in body
         and "d.next" in body and "d.done" in body,
         "进度页 JS 轮询 /report/fusion/status 并消费 lines/next/done")
    c.ok(isinstance(boot, dict) and boot.get("jobId") == fusion_id
         and boot.get("state") == "done" and boot.get("done") is True
         and isinstance(boot.get("since"), int)
         and boot.get("stages") == STAGES_ORDER,
         "进度页 boot JSON 含 jobId/state/done/since/stages（轮询字段）",
         str(boot)[:180])
    c.ok(not STYLE_ATTR.search(body), "进度页无内联 style=")

    code, _h, body = _http_get(
        base + "/report/fusion/status?id=%s&since=0" % enc)
    doc = _json_or_none(body) or {}
    lines = doc.get("lines") if isinstance(doc.get("lines"), list) else []
    c.ok(code == 200 and doc.get("ok") is True
         and doc.get("state") == "done" and doc.get("stage") == "render"
         and doc.get("done") is True and doc.get("error") is None
         and isinstance(doc.get("next"), int) and doc.get("next") == len(lines)
         and bool(lines),
         "GET /report/fusion/status 返回 lines/next/done 且完整",
         str(doc)[:200])
    code, _h, body = _http_get(
        base + "/report/fusion/status?id=%s&since=abc" % enc)
    doc = _json_or_none(body) or {}
    c.ok(code == 200 and doc.get("ok") is True,
         "status since 非整数按 0 处理（不 500）", str(doc)[:120])
    code, _h, body = _http_get(
        base + "/report/fusion/status?id=fj-nope&since=0")
    doc = _json_or_none(body) or {}
    c.ok(code == 200 and doc.get("ok") is False,
         "status 不存在任务返回 ok=false JSON", str(doc)[:120])
    code, _h, body = _http_get(
        base + "/report/fusion/status?id=../x&since=0")
    doc = _json_or_none(body) or {}
    c.ok(code == 200 and doc.get("ok") is False,
         "status 非法 id 返回 ok=false JSON（不 500）", str(doc)[:120])

    _check_report_http(c, base, data_dir, fusion_id, "fusion")

    # 已结束任务取消 / 不存在任务取消（已认证）
    code, _h, text = _http_post(
        base, "/report/fusion/cancel",
        json.dumps({"id": fusion_id}).encode("utf-8"), token=token)
    res = _json_or_none(text) or {}
    c.ok(code == 200 and res.get("ok") is False and "已结束" in str(res.get("msg")),
         "POST /report/fusion/cancel 已完成任务 → {ok:false} 已结束",
         str(res)[:140])
    code, _h, text = _http_post(
        base, "/report/fusion/cancel",
        json.dumps({"id": "fj-nope"}).encode("utf-8"), token=token)
    res = _json_or_none(text) or {}
    c.ok(code == 200 and res.get("ok") is False
         and "不存在" in str(res.get("msg")),
         "POST /report/fusion/cancel 不存在任务 → {ok:false} 不存在",
         str(res)[:140])

    # 无 500：抽查页面与接口响应体不含 Traceback
    for path in ("/neware/reports/new", "/neware/reports/fusion",
                 "/neware/reports/fusion/job?id=fj-nope",
                 "/neware/datasets/neware", "/neware/datasets/neware214",
                 "/neware/analysis/donghua?exp=DH-47a99787",
                 "/neware/analysis/donghua/data?exp=DH-6f1a4f63"):
        code, _h, body = _http_get(base + path)
        c.ok(code in (200, 404) and "Traceback" not in body
             and "Internal Server Error" not in body,
             "GET %s 无 HTML 500/Traceback" % path, str(code))


# ---------------------------------------------------------------------------
# ⑦ 失败路径与校验器负例
# ---------------------------------------------------------------------------

def _run_build_cli(job_dir: Path, data_dir: Path):
    env = dict(os.environ)
    env["BATTERYLAB_LOGS_DIR"] = str(_QA_TMP / "logs")
    env["BATTERYLAB_STATE_DIR"] = str(_QA_TMP / "state")
    proc = subprocess.run(
        [sys.executable, str(APP_DIR / "fusion_report_build.py"),
         "--job-dir", str(job_dir), "--data-dir", str(data_dir), "--mock-ai"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, timeout=120)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def test_validator_negative_and_failures(c: Checker, temp_root: Path,
                                         data_dir: Path, jobs: dict) -> None:
    c.section("⑦ 失败路径与校验器正/负例（AI 占位/白名单/缺块/跨设备）")
    fusion_info = jobs.get("info_c") or {}
    dh_info = jobs.get("info_b") or {}
    nw_info = jobs.get("info_a") or {}
    fusion_dir = fusion_info.get("job_dir")
    dh_dir = dh_info.get("job_dir")
    nw_dir = nw_info.get("job_dir")
    neg_root = temp_root / "neg_jobs"
    neg_root.mkdir(parents=True, exist_ok=True)

    # 1) 缺 inputs.json 的真实子进程 → 非 0 + failed
    missing_dir = temp_root / "fail_missing_inputs"
    missing_dir.mkdir(parents=True, exist_ok=True)
    rc, out = _run_build_cli(missing_dir, data_dir)
    st = _read_json(missing_dir / "state.json") if (
        missing_dir / "state.json").is_file() else {}
    c.ok(rc != 0 and st.get("state") == "failed"
         and "inputs.json" in str(st.get("error"))
         and not (missing_dir / "report.html").exists(),
         "缺 inputs.json 子进程 → 非 0 / state=failed / 无 report.html",
         "%s %s" % (rc, str(st)[:160]))

    # 2) 损坏 JSON inputs
    bad_json_dir = temp_root / "fail_bad_json"
    bad_json_dir.mkdir(parents=True, exist_ok=True)
    (bad_json_dir / "inputs.json").write_text("{bad json", encoding="utf-8")
    rc, out = _run_build_cli(bad_json_dir, data_dir)
    st = _read_json(bad_json_dir / "state.json") if (
        bad_json_dir / "state.json").is_file() else {}
    c.ok(rc != 0 and st.get("state") == "failed" and st.get("error"),
         "损坏 inputs.json 子进程 → 非 0 / state=failed + error",
         "%s %s" % (rc, str(st)[:160]))
    c.ok(not (bad_json_dir / "report.html").exists(),
         "损坏 inputs.json 不产出 report.html")

    # 3) job-dir 是文件 → 非 0 不抛未捕获异常
    bad_path = temp_root / "fail_bad_job_path"
    bad_path.write_text("not a directory", encoding="utf-8")
    rc, out = _run_build_cli(bad_path, data_dir)
    c.ok(rc != 0 and "Traceback" not in out,
         "坏 job-dir（文件路径）→ 非 0 且无未捕获 Traceback",
         "%s %s" % (rc, out[-160:]))

    if not fusion_dir:
        c.ok(False, "缺少融合任务产物，无法继续校验器负例")
        return

    # 4) 校验器正/负例（在融合任务副本上，不改原产物）
    fcopy = neg_root / "fusion_copy"
    shutil.copytree(fusion_dir, fcopy)
    inputs = _read_json(fcopy / "inputs.json")
    c.ok(B.validate_job(fcopy, inputs) == [], "正例：融合产物副本校验通过")
    sum1 = fcopy / "sections" / "SUM1.json"
    original_sum1 = sum1.read_text(encoding="utf-8")

    def set_sum1_text(text):
        doc = json.loads(original_sum1)
        doc["text"] = text
        _write_json(sum1, doc)

    set_sum1_text("本段包含 TBD 占位内容。")
    errs = B.validate_job(fcopy, inputs)
    c.ok(any("占位" in e or "TBD" in e for e in errs),
         "负例：AI 段含 TBD → 校验失败", str(errs[:3]))
    set_sum1_text("本段包含 {{X}} 未替换占位。")
    errs = B.validate_job(fcopy, inputs)
    c.ok(any("占位" in e for e in errs),
         "负例：AI 段含 {{ }} → 校验失败", str(errs[:3]))
    set_sum1_text("该检测数值为 123.456%，不在白名单内。")
    errs = B.validate_job(fcopy, inputs)
    c.ok(any("白名单外数字" in e and "123.456" in e for e in errs),
         "负例：AI 段含白名单外数字 123.456 → 校验失败", str(errs[:3]))
    sum1.write_text(original_sum1, encoding="utf-8", newline="\n")
    c.ok(B.validate_job(fcopy, inputs) == [], "恢复 SUM1 后校验重新通过")

    target = fcopy / "sections" / "4.4_5.json"
    saved = target.read_text(encoding="utf-8")
    target.unlink()
    errs = B.validate_job(fcopy, inputs)
    c.ok(any("必需块缺失 4.4_5" in e for e in errs),
         "负例：缺少必需块 4.4_5 → 校验失败", str(errs[:3]))
    target.write_text(saved, encoding="utf-8", newline="\n")

    # 5) 单设备报告注入跨设备块 → 失败
    if dh_dir:
        dcopy = neg_root / "dh_copy"
        shutil.copytree(dh_dir, dcopy)
        dinp = _read_json(dcopy / "inputs.json")
        _write_json(dcopy / "sections" / "TBL_2_3.json", {
            "id": "TBL_2_3", "kind": "table", "headers": ["a", "b", "c"],
            "columns": ["x", "y", "z"],
            "rows": [{"key": "k", "x": "1", "y": "2", "z": "3"}],
        })
        errs = B.validate_job(dcopy, dinp)
        c.ok(any("单设备报告不应包含跨设备块 TBL_2_3" in e for e in errs),
             "负例：单设备东华注入 TBL_2_3 → 校验失败", str(errs[:3]))

    # 6) 构建流程级失败：注入 AI stub（TBD + 越界数字）→ build_job 失败
    if nw_dir:
        stub_dir = neg_root / "stub_failure_job"
        shutil.copytree(nw_dir, stub_dir)
        orig_mock = B._mock_aim_texts

        def bad_mock(report_type):
            payload = orig_mock(report_type)
            payload["SUM1"] = "本段包含 TBD 占位与越界数字 123.456%。"
            return payload

        B._mock_aim_texts = bad_mock
        try:
            rc = B.build_job(stub_dir, data_dir, mock_ai=True)
        finally:
            B._mock_aim_texts = orig_mock
        st = _read_json(stub_dir / "state.json")
        c.ok(rc != 0 and st.get("state") == "failed"
             and ("校验失败" in str(st.get("error"))
                  or "占位" in str(st.get("error"))
                  or "白名单" in str(st.get("error")))
             and not (stub_dir / "report.html").exists(),
             "构建流程负例：AI stub 含 TBD/越界数字 → state=failed 且无 report.html",
             "%s %s" % (rc, str(st.get("error"))[:180]))


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def _run_all(c: Checker, holder: dict) -> None:
    temp_root = _QA_TMP
    t0 = time.time()
    fixture = _build_fixture(temp_root)
    data_dir = fixture["data_dir"]

    c.section("① 夹具核对（东华解析 + 新威四角色 + 报告集）")
    exps = DH_STORE.list_experiments(data_dir)
    ready = [e for e in exps if str(e.get("status")) == "ready"]
    incomplete = [e for e in exps if str(e.get("status")) == "incomplete"]
    c.ok(len(exps) == 31 and len(ready) == 30 and len(incomplete) == 1,
         "东华本地样本解析：31 实验 = 30 ready + 1 incomplete",
         str((len(exps), len(ready), len(incomplete))))
    dh_roles = fixture["dh_set"]["roles"]
    total_dh = sum(len(dh_roles[r][g]) for r in ("cv", "eis", "lsv")
                   for g in ("experimental", "control"))
    c.ok(total_dh == 30, "东华 confirmed 组 CV2/EIS16/LSV12 = 30 成员",
         str(total_dh))
    c.ok(fixture["dh_set"].get("status") == "confirmed"
         and "missing" not in fixture["dh_set"]
         and "warnings" not in fixture["dh_set"],
         "dh_pbsf_compare 已保存 confirmed 且无 missing/warnings")
    print("  （夹具准备 %.1fs）" % (time.time() - t0))

    test_validation_matrix(c, fixture)
    test_concurrency_and_old_soh(c, temp_root)
    test_cancel_and_static(c, temp_root)

    proc, base = _start_console(data_dir, temp_root)
    holder["proc"] = proc
    test_console_pages_and_auth(c, base, SAMPLE_TOKEN, data_dir)
    info_a = test_http_start_single_neware(c, base, SAMPLE_TOKEN, data_dir,
                                           fixture)
    jobs = {"info_a": info_a, "single_neware": info_a.get("job_id") if info_a else ""}
    direct = test_direct_jobs(c, data_dir, fixture)
    jobs.update(direct)
    test_http_after_jobs(c, base, SAMPLE_TOKEN, data_dir, jobs)
    test_validator_negative_and_failures(c, temp_root, data_dir, jobs)
    print("  （端到端与验收总耗时 %.1fs）" % (time.time() - t0))


def _skip_reason() -> str:
    """端到端验收依赖本地东华样本 + 新威夹具 + 绘图依赖；缺失时显式 SKIP。"""
    if not SAMPLE_DH.is_dir():
        return "本地样本目录不存在：%s" % SAMPLE_DH
    dev_data = ROOT / "tests" / "fixtures" / "dev_data"
    if not dev_data.is_dir():
        return "缺少新威四角色夹具：%s" % dev_data
    for mod in ("numpy", "scipy", "matplotlib"):
        try:
            __import__(mod)
        except Exception as exc:  # noqa: BLE001
            return "缺少依赖 %s（%s）" % (mod, type(exc).__name__)
    return ""


def main() -> int:
    reason = _skip_reason()
    if reason:
        _cleanup_qa_tmp()
        print("SKIP 端到端验收跳过：%s" % reason)
        return 0
    c = Checker()
    runtime_before = _runtime_snapshot()
    holder: dict = {}
    try:
        _run_all(c, holder)
    except Exception as exc:  # noqa: BLE001 - 测试异常也要记录为失败
        import traceback
        traceback.print_exc()
        c.ok(False, "测试执行异常", "%s: %s" % (type(exc).__name__, exc))
    finally:
        proc = holder.get("proc")
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:
                    pass
        _remove_tree(_QA_TMP)

    c.section("⑧ 运行时卫生（测试后）")
    runtime_after = _runtime_snapshot()
    c.ok(runtime_after[0] == runtime_before[0],
         "runtime/data 未被测试创建/写入",
         "%s -> %s" % (runtime_before[0], runtime_after[0]))
    c.ok(runtime_after[1] == runtime_before[1],
         "runtime/logs 无 QA 产物（未新增/改动文件）",
         "%s -> %s" % (runtime_before[1], runtime_after[1]))
    c.ok(not _QA_TMP.exists(), "临时测试目录已清理", str(_QA_TMP))
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
