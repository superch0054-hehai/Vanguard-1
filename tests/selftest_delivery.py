#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付包检查器自身的测试：好包必须过，典型坏包必须红。

用临时目录造最小交付包，不依赖仓库里的真实数据。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_delivery.py"


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    h.update(p.read_bytes())
    return h.hexdigest()


def _write(pkg: Path, rel: str, text: str, newline: str = "\n") -> None:
    p = pkg / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline=newline)


def _refresh_checksums(pkg: Path) -> None:
    lines = []
    for p in sorted(pkg.rglob("*")):
        if p.is_file() and p.name != "checksums.txt":
            lines.append(f"{_sha(p)}  {p.relative_to(pkg).as_posix()}")
    (pkg / "checksums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_good(pkg: Path) -> None:
    _write(pkg, "README.md", "# demo\n\n用途：演示。\n运行：python app.py\n测试：bash tests/run.sh\n数据：fixtures/sample.txt\n限制：无。\n")
    _write(pkg, "DELIVERY.md", "# 交付\n\n作者：audit\n日期：2026-12-11\n版本：1.0.0\n许可：MIT\n基线 commit：abc1234\n")
    _write(pkg, "CHANGELOG.md", "# 1.0.0\n\n- 初始版本\n")
    _write(pkg, "LICENSE", "MIT\n")
    _write(pkg, "tests/test_ok.py", "print('ok')\n")
    _write(pkg, "tests/run.sh", "#!/usr/bin/env bash\npython tests/test_ok.py\n")
    _write(pkg, "fixtures/sample.txt", "ok\n")
    _refresh_checksums(pkg)


def run(pkg: Path) -> tuple[int, str]:
    r = subprocess.run([sys.executable, str(CHECKER), str(pkg)],
                       capture_output=True, text=True)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def main() -> int:
    c = 0
    failed = 0
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        good = base / "good"
        make_good(good)
        rc, out = run(good)
        c += 1
        ok = rc == 0 and "交付包通过" in out
        failed += 0 if ok else 1
        print(("PASS" if ok else "FAIL") + " 好包通过", "" if ok else out[-500:])

        # 坏 1：缺 README
        b1 = base / "b1"
        shutil.copytree(good, b1)
        (b1 / "README.md").unlink()
        _refresh_checksums(b1)
        rc, out = run(b1)
        c += 1
        ok = rc == 1 and "缺少必需项：README.md" in out
        failed += 0 if ok else 1
        print(("PASS" if ok else "FAIL") + " 缺 README 必须红", "" if ok else out[-500:])

        # 坏 2：CRLF .sh + 绝对路径 + 私钥
        b2 = base / "b2"
        shutil.copytree(good, b2)
        _write(b2, "tests/win.sh", "#!/usr/bin/env bash\necho x\n", newline="\r\n")
        _write(b2, "notes.md", "路径 /home/admin/batterylab\n-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n")
        _refresh_checksums(b2)
        rc, out = run(b2)
        c += 1
        ok = rc == 1 and ".sh 不是 LF" in out and "含绝对路径" in out and "含私钥" in out
        failed += 0 if ok else 1
        print(("PASS" if ok else "FAIL") + " CRLF/绝对路径/私钥必须红", "" if ok else out[-500:])

        # 坏 3：checksums 哈希不一致
        b3 = base / "b3"
        shutil.copytree(good, b3)
        (b3 / "fixtures/sample.txt").write_text("changed\n", encoding="utf-8")
        rc, out = run(b3)
        c += 1
        ok = rc == 1 and "哈希不一致" in out
        failed += 0 if ok else 1
        print(("PASS" if ok else "FAIL") + " 哈希不一致必须红", "" if ok else out[-500:])

    print(f"\n通过 {c - failed} 项，失败 {failed} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
