#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓库规则：把 AGENTS.md 里可机械判定的几条变成测试。

覆盖：
  1. app/、tests/、scripts/ 的 .py 必须是 Python 3.11 语法（盒子是 3.11）
  2. 所有 .sh 必须是 LF（部署脚本会拒 CRLF，这里提前抓）
  3. 页面构建器不许写内联 style= 属性（样式只进 *_CSS / app.css）

只读；任何一条不满足就退出 1，并打印 file:line。
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_DIRS = ("app", "tests", "scripts")
STYLE_ATTR = re.compile(r"""style\s*=\s*["']""")


def py311_errors() -> list[str]:
    bad: list[str] = []
    for d in PY_DIRS:
        for p in (ROOT / d).rglob("*.py"):
            if any(x in p.parts for x in ("runtime", ".git", "vendor")):
                continue
            src = p.read_text(encoding="utf-8", errors="replace")
            try:
                ast.parse(src, filename=str(p), feature_version=(3, 11))
            except SyntaxError as e:
                bad.append(f"{p.relative_to(ROOT)}:{e.lineno}: {e.msg}（不是 Python 3.11 语法）")
    return bad


def crlf_errors() -> list[str]:
    bad: list[str] = []
    for p in ROOT.rglob("*.sh"):
        if any(x in p.parts for x in ("runtime", ".git", "vendor", "_asr_bundle", "_dh_bundle")):
            continue
        if b"\r\n" in p.read_bytes():
            bad.append(f"{p.relative_to(ROOT)}: .sh 是 CRLF")
    return bad


def inline_style_errors() -> list[str]:
    bad: list[str] = []
    files = list((ROOT / "app" / "ui").rglob("*.py")) + [ROOT / "app" / "ui_ai.py"]
    for p in files:
        if not p.exists():
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if STYLE_ATTR.search(line):
                bad.append(f"{p.relative_to(ROOT)}:{n}: 内联 style= 属性")
    return bad


def main() -> int:
    groups = [
        ("Python 3.11 语法", py311_errors()),
        (".sh 行尾 LF", crlf_errors()),
        ("页面无内联 style=", inline_style_errors()),
    ]
    failed = 0
    for name, errs in groups:
        if errs:
            failed += 1
            print(f"FAIL {name}（{len(errs)}）")
            for e in errs[:20]:
                print(f"  - {e}")
            if len(errs) > 20:
                print(f"  ... 还有 {len(errs) - 20} 条")
        else:
            print(f"PASS {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
