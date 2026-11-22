#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新前端路由冒烟：真正启动 console，逐个取页面。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from _bootstrap import APP_DIR, TMP  # noqa: E402
from selftest_console import free_port, get_full  # noqa: E402

FAILS: list[str] = []
COUNT = 0


def check(cond, label: str, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print("  PASS", label)
    else:
        print("  FAIL", label, detail)
        FAILS.append(label)


def _fixture(root: Path, share: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    if share.exists():
        shutil.rmtree(share)
    root.mkdir(parents=True)
    share.mkdir(parents=True)
    rec = {"key": "27-188-10-1|1", "channel": "27-188-10-1", "devtype": 27,
           "devid": 188, "subdevid": 10, "chlid": 1, "testid": "1",
           "barcode": "route-fixture", "collected_at": "2026-11-19T10:00:00",
           "upload_complete": True,
           "soh": {"available": True, "cycle_count": 12,
                   "capacity_retention_pct": 98.2}}
    (root / "manifest.jsonl").write_text(json.dumps(rec, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    (root / "status.json").write_text(json.dumps({
        "updated_at": now, "service": "collector", "watched_channels": 8,
    }), encoding="utf-8")
    (root / "grid_live.json").write_text(json.dumps({
        "updated_at": now,
        "channels": [{"channel": "27-188-10-1", "status": "running",
                      "deviceStatus": "working", "testId": "1"}],
    }), encoding="utf-8")
    (share / "报告任务").mkdir()
    (share / "报告任务" / "SOH分析报告_10-1_vs_10-2.html").write_text(
        "<html>report</html>", encoding="utf-8")


def main() -> int:
    root = TMP / "ui_routes_data"
    share = TMP / "ui_routes_share"
    _fixture(root, share)
    port = free_port()
    cmd = [sys.executable, str(APP_DIR / "console.py"),
           "--data-dir", str(root), "--share-dir", str(share),
           "--port", str(port), "--ui-preview"]
    proc = subprocess.Popen(cmd, cwd=str(APP_DIR),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        ready = False
        for _ in range(40):
            try:
                code, _h, _b = get_full(base + "/health")
                if code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        check(ready, "控制台启动")
        if not ready:
            return 1

        cases = [
            ("/", "新威 · 循环与 SOH"),
            ("/today", "需要你处理"),
            ("/today", "最近数据集"),
            ("/neware", "智能问答"),
            ("/neware", "快捷操作"),
            ("/neware/experiments", "全部实验"),
            ("/neware/reports", "全部报告"),
            ("/neware/reports/donghua", "报告 · 东华"),
            ("/neware/devices/bts", "新威电池测试"),
            ("/neware/devices/dh", "东华 · 运行台"),
            ("/neware/datasets/neware", "全部数据集"),
            ("/neware/datasets/donghua", "数据集 · 东华"),
            ("/ui-preview", "UI 预览"),
        ]
        bodies = {}
        for path, marker in cases:
            code, _h, body = get_full(base + path)
            bodies.setdefault(path, body)
            check(code == 200 and marker in body, f"{path} 含 {marker}", str(code))

        shell = bodies.get("/neware", "")
        check(all(f'data-nav-group="{k}"' in shell for k in ("devices", "datasets", "reports")),
              "侧栏有设备/数据集/报告折叠组")
        check("famtab" not in shell, "侧栏不再随家族切换")
        check("NCM811 11-05" not in bodies.get("/today", ""),
              "今天页没有原型假实验名")

        ds_body = bodies.get("/neware/datasets/neware", "")
        check("分析 →" in ds_body and "/neware/analysis?ds=" in ds_body,
              "数据集页每行有“分析 →”入口")

        code, _h, css = get_full(base + "/assets/ui/app.css")
        check(code == 200 and ".ui-topbar" in css, "共享 CSS 可取")
        code, _h, js = get_full(base + "/assets/ui/app.js")
        check(code == 200 and "searchOpen" in js, "共享 JS 可取")
        code, _h, _b = get_full(base + "/assets/ui/nope.css")
        check(code == 404, "静态资源白名单拒绝未知文件")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    print("-" * 50)
    print(f"通过 {COUNT - len(FAILS)} 项，失败 {len(FAILS)} 项")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
