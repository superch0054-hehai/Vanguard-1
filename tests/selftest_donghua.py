#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华并入相关自检：35B 报告租约（后续再加就绪门/金标准/报告计数）。

    python selftest_donghua.py
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

from selftest_console import Checker

BAR = "=" * 66
import report_lease as L  # noqa: E402


def test_report_lease() -> int:
    c = Checker()
    print(BAR); print("① 35B 报告租约：互斥 / 死亡回收 / TTL / 只释放自己的"); print(BAR)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "lease.json"

        lease = L.acquire("neware", "job-1", path=str(p))
        c.ok(p.is_file() and lease["owner"] == "neware" and lease["pid"] == os.getpid(),
             "★ 抢到租约并落盘（owner/pid 正确）")
        c.ok(L.release(lease, path=str(p)) and not p.exists(), "★ 释放后文件消失")

        # 同进程持有一把，另一把抢不到（pid 活着）
        mine = L.acquire("neware", "job-1", path=str(p))
        try:
            L.acquire("donghua", "job-2", wait_s=0, path=str(p))
            c.ok(False, "★★ 另一份报告应被拒", "没抛 LeaseBusy")
        except L.LeaseBusy as exc:
            c.ok("另一份报告" in str(exc), "★★ 被拒时消息说清持有者", str(exc)[:90])
        c.ok(L.release(mine, path=str(p)), "★ 自己的租约能释放")

        # 别的 owner/pid 的租约：release 不许动
        other = {"owner": "donghua", "pid": 999999, "host": "x",
                 "job_id": "z", "acquired_at": 1, "expires_at": time.time() + 600}
        p.write_text(__import__("json").dumps(other), encoding="utf-8")
        c.ok(L.release(mine, path=str(p)) is False and p.is_file(),
             "★★ 释放只认自己的 owner+pid（不删别人的）")
        p.unlink()

        # TTL 过期（pid 还活着也必须能回收）
        expired = {"owner": "donghua", "pid": os.getpid(), "host": L.socket.gethostname(),
                   "job_id": "old", "acquired_at": 1, "expires_at": time.time() - 1}
        p.write_text(__import__("json").dumps(expired), encoding="utf-8")
        got = L.acquire("neware", "job-3", path=str(p))
        c.ok(got["owner"] == "neware", "★★ 过期租约可回收（即使 pid 还活着）")
        before = got["expires_at"]
        time.sleep(0.05)
        L.renew(got, ttl_s=3600, path=str(p))
        c.ok(got["expires_at"] > before, "★ renew 延长 expires_at")
        L.release(got, path=str(p))

        # 子进程持有 → 忙；杀掉子进程 → 能回收
        code = ("import sys, time\n"
                f"sys.path.insert(0, {str(APP_DIR)!r})\n"
                "import report_lease as L\n"
                "L.acquire('child', 'job-c', ttl_s=120, path=sys.argv[1])\n"
                "time.sleep(30)\n")
        child = subprocess.Popen([sys.executable, "-c", code, str(p)])
        try:
            for _ in range(50):
                if p.is_file():
                    break
                time.sleep(0.1)
            try:
                L.acquire("neware", "job-4", wait_s=0, path=str(p))
                c.ok(False, "★★ 子进程持有时应被拒", "没抛")
            except L.LeaseBusy:
                c.ok(True, "★★ 子进程持有时另一份报告被拒")
        finally:
            child.kill()
            child.wait(timeout=10)
        got = L.acquire("neware", "job-5", wait_s=2, path=str(p))
        c.ok(got["owner"] == "neware", "★★ 持有者进程死后，租约可回收")
        L.release(got, path=str(p))

        # 环境变量覆盖默认路径
        old = os.environ.get("REPORT_LEASE")
        os.environ["REPORT_LEASE"] = str(p)
        try:
            l2 = L.acquire("neware", "env", path=None)
            c.ok(p.is_file(), "★ REPORT_LEASE 环境变量决定租约路径")
            L.release(l2)
        finally:
            if old is None:
                os.environ.pop("REPORT_LEASE", None)
            else:
                os.environ["REPORT_LEASE"] = old
    return c.report()


def test_builder_id_path_safety() -> int:
    c = Checker()
    print(BAR); print("② 东华 builder：数据集 id 路径安全（非法 id 不落盘）"); print(BAR)
    path = DONGHUA_DIR / "app" / "builder.py"
    spec = importlib.util.spec_from_file_location("donghua_builder_under_test", path)
    assert spec is not None and spec.loader is not None
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)

    roots = {
        "cv_root": "/fake/inbox/cv",
        "eis_root": "/fake/inbox/eis",
        "lsv_root": "/fake/inbox/lsv",
    }
    by_root: dict[str, list[dict]] = {root: [] for root in roots.values()}
    overrides: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for i, (key, _label) in enumerate(builder.EXPECTED):
        typ = key.split(":")[0]
        rel = f"fake/inbox/file_{i:02d}.dat"
        size = 1000 + i
        by_root[roots[f"{typ}_root"]].append(
            {"rel": rel, "size": size, "mtime": 0.0})
        overrides[key] = rel
        sizes[rel] = size
    c.ok(len(builder.EXPECTED) == 30, "EXPECTED 生成 30 个角色",
         f"得到 {len(builder.EXPECTED)}")
    c.ok(len(overrides) == 30, "生成 30 个唯一 dat 与完整 overrides",
         f"得到 {len(overrides)}")

    class FakeCatalog:
        def files_under(self, root):
            return [dict(f) for f in by_root.get(root, [])]

    catalog = FakeCatalog()
    cfg = {"box_inbox": "/fake/inbox"}
    remote_calls: list[list[str]] = []

    def fake_remote_hashes(rels, _cfg):
        remote_calls.append(list(rels))
        return {
            rel: {"sha1": hashlib.sha1(rel.encode("utf-8")).hexdigest(),
                  "size": sizes[rel]}
            for rel in rels
        }

    builder.remote_hashes = fake_remote_hashes

    class NoSSH:
        def run(self, *args, **kwargs):
            raise AssertionError("不应调用 SSH / subprocess")

    builder.subprocess = NoSSH()

    def make_spec(did, **extra):
        s = {
            "cv_root": roots["cv_root"],
            "eis_root": roots["eis_root"],
            "lsv_root": roots["lsv_root"],
            "overrides": dict(overrides),
            "id": did,
            "name": "测试数据集",
            "date": "2026-12",
        }
        s.update(extra)
        return s

    # 合法正例：旧新都应成功且 30 文件
    with tempfile.TemporaryDirectory() as td:
        datasets = Path(td) / "datasets"
        datasets.mkdir()
        prof = builder.build(make_spec("pbsf-custom_01"), catalog, cfg,
                             datasets, dry_run=False)
        out = datasets / "pbsf-custom_01.json"
        c.ok(prof.get("id") == "pbsf-custom_01"
             and len(prof.get("files") or []) == 30,
             "合法 id pbsf-custom_01 成功且 30 文件")
        c.ok(out.is_file(), "合法 id 写入 pbsf-custom_01.json")
        if out.is_file():
            loaded = json.loads(out.read_text(encoding="utf-8"))
            c.ok(loaded == prof, "合法 id JSON 与返回 profile 语义一致")
        else:
            c.ok(False, "合法 id JSON 与返回 profile 语义一致", "文件不存在")
        c.ok(bool(remote_calls), "mock remote_hashes 被调用（无 SSH）")

    # 合法中文 / 空格 / 单点 id 与同名覆盖
    with tempfile.TemporaryDirectory() as td:
        datasets = Path(td) / "datasets"
        datasets.mkdir()
        did = "东华 测试 1.0"
        prof1 = builder.build(make_spec(did, name="第一版"), catalog, cfg,
                              datasets, dry_run=False)
        out = datasets / (did + ".json")
        c.ok(out.is_file() and prof1.get("id") == did
             and len(prof1.get("files") or []) == 30,
             "合法中文/空格/单点 id 成功且 30 文件")
        prof2 = builder.build(make_spec(did, name="第二版"), catalog, cfg,
                              datasets, dry_run=False)
        loaded = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}
        c.ok(loaded == prof2 and loaded.get("name") == "第二版",
             "合法同名 id 覆盖且保持 JSON 语义")

    # 反例：各类路径逃逸在非 dry-run 必须 ValueError 且不落盘
    bad_ids = ["../escape", "nested/escape", "nested\\escape", "..\\escape"]
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for i, bad_id in enumerate(bad_ids):
            case = root / f"bad_{i}"
            datasets = case / "datasets"
            datasets.mkdir(parents=True)
            remote_calls.clear()
            before = sorted(p.relative_to(case).as_posix()
                            for p in case.rglob("*") if p.is_file())
            try:
                builder.build(make_spec(bad_id), catalog, cfg, datasets,
                              dry_run=False)
                raised = False
            except ValueError:
                raised = True
            after = sorted(p.relative_to(case).as_posix()
                           for p in case.rglob("*") if p.is_file())
            c.ok(raised, f"非法 id {bad_id!r} 抛 ValueError")
            c.ok(after == before, f"非法 id {bad_id!r} 不落盘", str(after))
            c.ok(not remote_calls, f"非法 id {bad_id!r} 在哈希/SSH 前被拒")

        case = root / "bad_abs"
        datasets = case / "datasets"
        datasets.mkdir(parents=True)
        tmp_target = case / "abs_escape.json"
        abs_id = str(case / "abs_escape")
        remote_calls.clear()
        before = sorted(p.relative_to(case).as_posix()
                        for p in case.rglob("*") if p.is_file())
        try:
            builder.build(make_spec(abs_id), catalog, cfg, datasets,
                          dry_run=False)
            raised = False
        except ValueError:
            raised = True
        after = sorted(p.relative_to(case).as_posix()
                       for p in case.rglob("*") if p.is_file())
        c.ok(raised, "临时根内绝对路径 id 抛 ValueError")
        c.ok(not tmp_target.exists() and after == before,
             "临时根内绝对路径 id 不落盘", str(after))
        c.ok(not remote_calls, "绝对路径 id 在哈希/SSH 前被拒")

        # dry-run 非法 id 仍不写，且不新增校验
        case = root / "dry"
        datasets = case / "datasets"
        datasets.mkdir(parents=True)
        remote_calls.clear()
        prof = builder.build(make_spec("../escape"), catalog, cfg, datasets,
                             dry_run=True)
        written = [p for p in case.rglob("*") if p.is_file()]
        c.ok(prof.get("ok") is True and not written
             and len(prof.get("roles") or []) == 30,
             "dry-run 非法 id 不新增校验也不写文件", str(written))
        c.ok(not remote_calls, "dry-run 不调用远程哈希")

        # missing 检查仍先于 id 校验，且不触发哈希/写文件
        case = root / "missing"
        datasets = case / "datasets"
        datasets.mkdir(parents=True)
        remote_calls.clear()
        incomplete = make_spec("../escape")
        incomplete["overrides"] = {}
        try:
            builder.build(incomplete, catalog, cfg, datasets, dry_run=False)
            msg = ""
        except ValueError as exc:
            msg = str(exc)
        written = [p for p in case.rglob("*") if p.is_file()]
        c.ok("角色不完整" in msg and not written and not remote_calls,
             "missing 检查先于 id 校验且不触发哈希/写文件", msg)
    return c.report()


def main() -> int:
    results = [test_report_lease(), test_builder_id_path_safety()]
    return 1 if any(results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
