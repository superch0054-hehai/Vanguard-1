#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工步库页面与只读接口冒烟。"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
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


def post(base: str, path: str, payload, raw: bytes | None = None):
    data = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def main() -> int:
    root = TMP / "step_routes_data"
    share = TMP / "step_routes_share"
    for p in (root, share):
        if p.exists():
            shutil.rmtree(p)
        p.mkdir(parents=True)
    port = free_port()
    proc = subprocess.Popen([sys.executable, str(APP_DIR / "console.py"),
                             "--data-dir", str(root), "--share-dir", str(share),
                             "--port", str(port)],
                            cwd=str(APP_DIR), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        ready = False
        for _ in range(50):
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
        before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))

        code, _h, page = get_full(base + "/neware/steps")
        check(code == 200 and "工步库" in page and "生成工步预览" in page, "工步库页面可访问")
        check('href="/neware/steps"' in page and '>工步设计</span>' in page, "侧栏有工步设计入口")
        check('class="ui-nav on" href="/neware/steps" aria-current="page"' in page, "工步库导航高亮")
        check('style="' not in page, "页面无内联 style 属性")
        check("/neware/steps/api/catalog" in page and "导出候选 XML" in page, "页面脚本包含接口与导出入口")

        code, _h, body = get_full(base + "/neware/steps/api/catalog")
        cat = json.loads(body)
        check(code == 200 and len(cat["families"]) == 29 and len(cat["profiles"]) == 74,
              "目录接口返回 29 类 74 配置")
        check(all("xml" not in p for p in cat["profiles"]), "目录接口不返回 XML 原文")

        code, _h, body = post(base, "/neware/steps/api/analyze",
                              {"query": "钴酸锂 3–4.7V，0.2C活化两圈，1C循环2000圈",
                               "samples": "LCO-001,3.069\nLCO-002,3.15,1-02"})
        data = json.loads(body)
        check(code == 200 and data.get("kind") == "ready" and data["plan"]["source"]["id"] == "P042",
              "无需写解锁即可匹配工步", str(code))
        check(data["batch"]["samples"][0]["one_C_mA"] == 0.6138, "接口计算 1C 电流")
        check(data["batch"]["status"] == "DRY_RUN_ONLY" and data["batch"]["dispatch_allowed"] is False,
              "接口保持离线边界")

        code, _h, body = post(base, "/neware/steps/api/analyze", {"query": "GITT 测试", "samples": "X,1"})
        check(code == 200 and json.loads(body).get("kind") == "read", "文献/参考流程识别")
        code, _h, body = post(base, "/neware/steps/api/analyze", {"query": "LCO", "samples": "X,1"})
        check(code == 200 and json.loads(body).get("kind") == "ask", "缺信息返回追问")
        code, _h, body = post(base, "/neware/steps/api/analyze",
                              {"query": "NCM811 2.8–4.5V，恒流恒压，0.2C活化6圈，0.2C充1C放循环1000圈",
                               "samples": "NCM-001,2.979"})
        check(code == 200 and json.loads(body).get("kind") == "choose", "多来源返回选择")
        code, _h, body = post(base, "/neware/steps/api/analyze", {"query": "LCO 3.0–4.7V，0.2C活化2圈，1C循环0圈",
                                                                   "samples": "X,1"})
        check(code == 400 and json.loads(body).get("ok") is False, "非法指令返回 400")
        code, _h, body = post(base, "/neware/steps/api/analyze", None, raw=b"{bad")
        check(code == 400 and json.loads(body).get("ok") is False, "非法 JSON 返回 400")

        legs = data["plan"]["legs"]
        code, _h, body = post(base, "/neware/steps/api/compute",
                              {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069"})
        check(code == 200 and json.loads(body)["batch"]["samples"][0]["one_C_mA"] == 0.6138, "重算接口")
        code, _h, body = post(base, "/neware/steps/api/revise",
                              {"source_id": "P042", "legs": legs, "text": "循环改成300圈",
                               "samples": "LCO-001,3.069"})
        rev = json.loads(body)
        check(code == 200 and rev["plan"]["legs"][1]["count"] == 300, "修改接口")
        code, _h, body = post(base, "/neware/steps/api/xml",
                              {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069", "sample_index": 0})
        xml = json.loads(body).get("xml", "")
        check(code == 200 and "OFFLINE REVIEW ONLY" in xml and '<SCQ Value="3069"' in xml, "XML 预览接口")

        code, headers, body = post(base, "/neware/steps/api/export",
                                   {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069", "format": "csv"})
        check(code == 200 and body.startswith(b"\xef\xbb\xbf") and "样品编号".encode("utf-8") in body,
              "CSV 导出")
        code, headers, body = post(base, "/neware/steps/api/export",
                                   {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069", "format": "json"})
        check(code == 200 and json.loads(body)["status"] == "DRY_RUN_ONLY", "JSON 导出")
        code, headers, body = post(base, "/neware/steps/api/export",
                                   {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069",
                                    "format": "xml", "sample_index": 0})
        check(code == 200 and "LCO-001-DRY-RUN.xml" in headers.get("Content-Disposition", ""), "XML 导出")
        code, headers, body = post(base, "/neware/steps/api/export",
                                   {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069\nLCO-002,3.15",
                                    "format": "zip"})
        names = []
        if code == 200:
            with zipfile.ZipFile(io.BytesIO(body)) as zf:
                names = zf.namelist()
        check(code == 200 and "001-LCO-001-DRY-RUN.xml" in names and "002-LCO-002-DRY-RUN.xml" in names
              and "currents.csv" in names and "review.json" in names and "README.txt" in names,
              "ZIP 导出内容", str(names))
        code, _h, body = post(base, "/neware/steps/api/export",
                              {"source_id": "P042", "legs": legs, "samples": "LCO-001,3.069", "format": "exe"})
        check(code == 400, "未知导出格式返回 400")

        after = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
        check(before == after, "只读接口不写数据目录", f"{before} -> {after}")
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
