#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华并入相关自检：35B 报告租约（后续再加就绪门/金标准/报告计数）。

    python selftest_donghua.py
"""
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


def main() -> int:
    return test_report_lease()


if __name__ == "__main__":
    raise SystemExit(main())
