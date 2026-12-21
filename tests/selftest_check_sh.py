#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check.sh 的汇总行为测试：覆盖 selftest.py、SKIP 明细与汇总。"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402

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


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="check_sh_") as td:
        root = Path(td)
        scripts = root / "scripts"
        tests = root / "tests"
        scripts.mkdir()
        tests.mkdir()
        shutil.copyfile(ROOT / "scripts" / "check.sh", scripts / "check.sh")

        _write(tests / "selftest.py", "print('PASS root selftest')\n")
        _write(tests / "selftest_ok.py",
               "print('  PASS 普通 SKIP 字样不误报')\nprint('OK')\n")
        _write(tests / "selftest_skipmulti.py",
               "print('SKIP test_a: 原因一')\nprint('SKIP test_b: 原因二')\n")
        _write(tests / "selftest_tiaoguo.py", "print('跳过：硬件不在线')\n")
        _write(tests / "selftest_unittest.py",
               "print(\"test_x (fake.Case.test_x) ... skipped '不适用'\")\n"
               "print('OK (skipped=1)')\n")

        bash = shutil.which("bash") or "bash"
        proc = subprocess.run(
            [bash, (scripts / "check.sh").as_posix()],
            cwd=str(root), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        out = proc.stdout + proc.stderr
        lines = [line.rstrip("\r") for line in out.splitlines()]

        check(proc.returncode == 0, "check.sh 退出码 0", out)
        check("PASS selftest.py" in lines, "包含根 tests/selftest.py", out)
        check("PASS selftest_ok.py" in lines, "普通通过保留 PASS", out)
        check("PASS selftest_skipmulti.py" in lines, "含 SKIP 的套件仍 PASS", out)
        check("套件 5，失败 0" in lines, "汇总套件 5 失败 0", out)
        check("SKIP selftest_skipmulti.py: SKIP test_a: 原因一" in lines
              and "SKIP selftest_skipmulti.py: SKIP test_b: 原因二" in lines,
              "同套件两条 SKIP 逐条打印", out)
        check("SKIP selftest_tiaoguo.py: 跳过：硬件不在线" in lines,
              "行首 跳过：被识别并打印", out)
        check("SKIP selftest_unittest.py: test_x (fake.Case.test_x) ... skipped '不适用'" in lines
              and "SKIP selftest_unittest.py: OK (skipped=1)" in lines,
              "unittest skipped 两行均被识别并打印", out)
        check("SKIP 输出记录 5 条，含SKIP套件 3 个" in lines,
              "SKIP 记录数与套件数分别统计", out)
        check("SKIP selftest_ok.py" not in out and "SKIP selftest.py" not in out,
              "普通 PASS 中的 SKIP 字样不误报", out)
        nonempty = [x for x in lines if x.strip()]
        check(bool(nonempty) and nonempty[-1].strip() == "套件 5，失败 0",
              "最后一行仍是套件汇总", out)

    with tempfile.TemporaryDirectory(prefix="check_sh_opts_") as td:
        root = Path(td)
        scripts = root / "scripts"
        tests = root / "tests"
        scripts.mkdir()
        tests.mkdir()
        shutil.copyfile(ROOT / "scripts" / "check.sh", scripts / "check.sh")
        _write(tests / "selftest_a.py", "print('PASS A')\n")
        _write(tests / "selftest_b.py", "print('PASS B')\n")
        _write(tests / "selftest_c.py", "print('PASS C')\n")

        bash = shutil.which("bash") or "bash"
        git = shutil.which("git")
        if git:
            env = dict(os.environ)
            env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
            subprocess.run([git, "init", "-q"], cwd=str(root), check=True, env=env)
            subprocess.run([git, "add", "-A"], cwd=str(root), check=True, env=env)
            subprocess.run([git, "commit", "-q", "-m", "init"], cwd=str(root), check=True, env=env)

        def run(*args: str):
            p = subprocess.run([bash, (scripts / "check.sh").as_posix(), *args],
                               cwd=str(root), capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
            return p.returncode, p.stdout + p.stderr

        def has(out: str, needle: str) -> bool:
            return any(needle in line for line in out.splitlines())

        rc, out = run("--only", "selftest_b.py")
        check(rc == 0 and "PASS selftest_b.py" in out and "PASS selftest_a.py" not in out
              and "套件 1，失败 0" in out,
              "--only 只跑指定套件并汇总 1 个", out)

        rc, out = run("--only", "selftest_b")
        check(rc == 0 and "PASS selftest_b.py" in out and "套件 1，失败 0" in out,
              "--only 支持省略 .py 后缀", out)

        rc, out = run("--only", "selftest_missing.py")
        check(rc != 0 and "没有匹配到套件" in out,
              "--only 匹配不到时非零退出、不静默通过", out)

        if git:
            _write(tests / "selftest_a.py", "print('PASS A2')\n")
            rc, out = run("--changed")
            check(rc == 0 and "PASS selftest_a.py" in out and "PASS selftest_b.py" not in out
                  and "套件 1，失败 0" in out,
                  "--changed 按改动文件映射相关套件", out)

            (root / "docs").mkdir()
            _write(root / "docs" / "notes.md", "unmapped change\n")
            rc, out = run("--changed")
            check(rc == 0 and "退化为全量检查" in out and "套件 3，失败 0" in out,
                  "--changed 遇到未映射改动退化为全量", out)
            check("PASS selftest_a.py" in out and "PASS selftest_b.py" in out
                  and "PASS selftest_c.py" in out,
                  "--changed 退化时确实跑完全部套件", out)
        else:
            print("  SKIP  本机没有 git —— 跳过 --changed 用例")

    print(f"通过 {COUNT - len(FAILS)} 项，失败 {len(FAILS)} 项")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
