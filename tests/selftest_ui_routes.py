#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新前端路由冒烟：真正启动 console，逐个取页面。"""

from __future__ import annotations

import json
import re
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
            ("/", "实验室总览"),      # 平台首页 → /today
            ("/today", "实验室总览"),
            ("/today", "today-question"),
            ("/today", "最近样品"),
            ("/today", "新威 214"),
            ("/neware", "智能问答"),
            ("/neware", "快捷操作"),
            ("/neware/ai", "智能问答"),
            ("/neware/ai?q=%3C%2Ftextarea%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E",
             "&lt;/textarea&gt;&lt;script&gt;alert(1)&lt;/script&gt;"),
            ("/neware/ai?q=what+datasets+are+available",
             ">what datasets are available</textarea>"),
            ("/neware/steps", "工步库"),
            ("/neware/steps", "生成工步预览"),
            ("/neware/experiments", "全部实验"),
            ("/neware/reports", "全部报告"),
            ("/neware/reports/new", "添加第二台设备"),
            ("/neware/reports/new?instrument=neware_bts_188",
             "value='neware_bts_188:27-188-10-1:1'"),
            ("/neware/reports/new?instrument=donghua", "生成草稿并预览"),
            ("/neware/reports/donghua", "报告 · 东华"),
            ("/neware/devices/bts", "新威电池测试"),
            ("/neware/devices/bts214", "45 ℃（单元 1–4）"),
            ("/neware/devices/bts214", "60 ℃（单元 5–8）"),
            ("/neware/devices/bts214", "低温（单元 9–10）"),
            ("/neware/devices/bts214", "\"instrument\": \"neware_bts_214\""),
            # 302 → /neware/datasets/donghua；跟随重定向后落到东华数据集页。
            ("/neware/devices/dh", "数据集 · 东华"),
            ("/neware/datasets/neware", "全部数据集"),
            ("/neware/datasets/neware", "新威 8 通道"),
            ("/neware/datasets/neware214", "新威 214"),
            ("/neware/datasets/neware214", "本期没有数据集"),
            ("/neware/datasets/donghua", "数据集 · 东华"),
            ("/neware/analysis/donghua?exp=DH-47a99787", "电化学分析"),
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
        check('id="aisessions"' not in shell and 'id="aictx"' in shell,
              "/neware 不再有页面内会话面板，保留上下文环")
        check('id="rail-list"' in shell and 'id="rail-new"' in shell,
              "智能问答有任务组壳（rail-list/rail-new）")
        check('data-nav-group="qa"' in shell, "智能问答的任务是可展开组")
        check('href="/neware/steps"' in shell and ">工步设计</span>" in shell, "侧栏有工步设计入口")
        check('localStorage.setItem("ui-nav-open", "qa")' in shell,
              "任务页在 app.js 之前预设展开任务组")
        dev = bodies.get("/neware/devices/bts", "")
        check('id="rail-list"' not in dev, "设备页没有任务组、不请求会话")
        check('id="qa-page"' in shell and 'class="qa-page new"' in shell,
              "任务页有两态容器（默认 new）")
        check('id="qa-head"' in shell and 'id="qa-empty"' in shell
              and 'id="aictx"' in shell,
              "任务页有标题/空态/上下文环壳")
        today_body = bodies.get("/today", "")
        check("NCM811 11-05" not in today_body,
              "工作台没有原型假实验名")
        check(today_body.count('class="device-card') == 3
              and all(label in today_body for label in ("最近样品", "待处理异常", "快捷操作",
                                                        "电芯循环", "东华 EIS / CV", "打开档案")),
              "真实 HTTP 总览含已登记设备状态/最近样品跨设备字段/档案入口")
        check('href="/neware/datasets/neware214"' in today_body
              and 'href="/neware/reports/donghua"' in today_body,
              "真实 HTTP 设备卡链接到已授权的数据与报告路由")
        prefill_body = bodies.get(
            "/neware/ai?q=%3C%2Ftextarea%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E", "")
        check('data-route-prefill="1"' in prefill_body
              and "&lt;/textarea&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in prefill_body,
              "真实 HTTP 路由把预填作为转义后的新会话草稿")

        from ui.pages import reports_donghua
        for label, online, jobs in (
                ("无 jobs", True, []),
                ("有 jobs", True, [{"id": "route-job", "status": "done",
                                   "dataset_name": "route fixture"}])):
            report_html = reports_donghua.render(root, online, jobs).decode("utf-8")
            run_href = re.search(
                r'<a\b[^>]*href="([^"]+)"[^>]*>.*?<span>去运行台</span>.*?</a>', report_html)
            check(run_href is not None and run_href.group(1) == "/donghua/workbench",
                  f"东华报告页（{label}）的去运行台 href 正确",
                  run_href.group(1) if run_href else "未找到链接")
            if run_href:
                code, _h, workbench = get_full(base + run_href.group(1))
                check(code == 200 and "东华 · 运行台" in workbench
                      and ("donghua/workbench/frame" in workbench or "8095" in workbench),
                      f"报告页（{label}）入口由实际 handler 返回运行台", str(code))
        offline_html = reports_donghua.render(root, False, None).decode("utf-8")
        check(offline_html.count('href="/donghua/workbench"') == 1,
              "东华报告页离线态入口也指向运行台")

        ds_body = bodies.get("/neware/datasets/neware", "")
        check("分析 →" in ds_body and "/neware/analysis?ds=" in ds_body,
              "数据集页每行有“分析 →”入口")

        code, _h, css = get_full(base + "/assets/ui/app.css")
        check(code == 200 and ".ui-topbar" in css, "共享 CSS 可取")
        code, _h, js = get_full(base + "/assets/ui/app.js")
        check(code == 200 and "searchOpen" in js, "共享 JS 可取")
        code, _h, _b = get_full(base + "/assets/ui/nope.css")
        check(code == 404, "静态资源白名单拒绝未知文件")

        # ---- grid_live v2 按设备过滤（S1-10） ---------------------------------
        # 老格式（无 schema_version）文件：不带参数仍是 8 行，与 v1.8 一致。
        code, _h, body = get_full(base + "/neware/grid/api/battery-list")
        check(code == 200 and len(json.loads(body)) == 8,
              "v1 文件：不带参数仍是 8 行", str(code))

        now2 = datetime.now().astimezone().isoformat(timespec="seconds")

        def _v2row(ch: str, inst: str, slot=None):
            return {"channel": ch, "status": "running", "deviceStatus": "working",
                    "testId": "1", "instrument_id": inst, "slot": slot,
                    "snapshotAt": now2, "statusAt": now2, "valuesAt": now2}

        rows_v2 = [_v2row(f"27-188-10-{i}", "neware_bts_188") for i in range(1, 9)]
        rows_v2 += [_v2row(f"27-214-{s}-{c}", "neware_bts_214", f"{s}-{c}")
                    for s in range(1, 11) for c in range(1, 9)]
        (root / "grid_live.json").write_text(json.dumps({
            "schema_version": 2, "source": "collector", "updated_at": now2,
            "stale_after_s": 30,
            "instruments": [
                {"instrument_id": "neware_bts_188", "label": "8 通道",
                 "host": "10.201.47.169", "rows": 8, "published_at": now2,
                 "connected": True},
                {"instrument_id": "neware_bts_214", "label": "80 通道",
                 "host": "10.201.38.28", "rows": 80, "published_at": now2,
                 "connected": True},
            ],
            "channels": rows_v2}, ensure_ascii=False), encoding="utf-8")

        code, _h, body = get_full(base + "/neware/grid/api/battery-list")
        got = json.loads(body)
        check(code == 200 and len(got) == 8
              and {r.get("instrument_id") for r in got} == {"neware_bts_188"},
              "v2 文件：不带参数仍是老 8 路", str(len(got)))

        code, _h, body = get_full(
            base + "/neware/grid/api/battery-list?instrument=neware_bts_214")
        got = json.loads(body)
        check(code == 200 and len(got) == 80,
              "v2 文件：?instrument=214 返回 80 行", str(len(got)))
        check(bool(got) and got[0].get("slot") == "1-1"
              and got[-1].get("channel") == "27-214-10-8",
              "v2 文件：80 行首尾正确")

        code, _h, body = get_full(
            base + "/neware/grid/api/battery-list?instrument=nope")
        check(code == 200 and json.loads(body) == [],
              "未知 instrument 返回空数组而不是 500", str(code))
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
