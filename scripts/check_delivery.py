#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付包检查器：把《模块交付规范》里可机械判定的 MUST 变成一次命令。

用法：
    python scripts/check_delivery.py <交付包目录>

退出码 0 = 通过；1 = 有失败项。只读，不改交付包。

覆盖的规则（对应规范 §3.1 / §3.4 / §3.6 / §3.7）：
  - 顶层必需文件：README/DELIVERY/CHANGELOG/LICENSE/tests/fixtures/checksums
  - 文本 UTF-8；.sh 必须 LF
  - 禁止密钥、真实数据线索、绝对路径、缓存/虚拟环境/IDE 目录
  - checksums.txt 覆盖包内全部文件且哈希一致
  - README/DELIVERY 的关键段落可检索（用途/运行/测试/数据/限制；作者/日期/版本/许可）
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

TEXT_EXT = {".md", ".txt", ".py", ".sh", ".json", ".yaml", ".yml", ".toml",
            ".cfg", ".ini", ".csv", ".html", ".css", ".js"}
FORBIDDEN_DIRS = {"__pycache__", ".venv", "venv", "node_modules", ".git", ".idea", ".vscode"}
FORBIDDEN_FILES = {".mcp_token", "id_rsa", "id_ed25519", ".env"}
FORBIDDEN_SUFFIX = {".pyc", ".pem", ".key", ".p12", ".pfx"}
ABS_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|/home/admin/|/Users/|/root/)")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
SECRET_ASSIGN = re.compile(
    r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|mcp[_-]?token)\b"
    r"\s*[:=]\s*['\"]?[A-Za-z0-9_./+\-]{12,}")
HASH_LINE = re.compile(r"^(?:([0-9a-fA-F]{64})\s+(.+)|(.+?)\s+([0-9a-fA-F]{64}))\s*$")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _text_files(root: Path):
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in TEXT_EXT:
            yield p


def check(package: Path) -> list[str]:
    errors: list[str] = []
    if not package.is_dir():
        return [f"不是目录：{package}"]

    # 1. 顶层必需项
    for name in ("README.md", "DELIVERY.md", "CHANGELOG.md", "tests", "fixtures",
                 "checksums.txt"):
        if not (package / name).exists():
            errors.append(f"缺少必需项：{name}")
    if not any(p.name == "LICENSE" or p.name.startswith("LICENSE") for p in package.iterdir()):
        errors.append("缺少 LICENSE（或 LICENSE-* 第三方许可证清单）")

    # 2. 禁止的目录/文件/后缀
    for p in package.rglob("*"):
        if p.is_dir() and p.name in FORBIDDEN_DIRS:
            errors.append(f"禁止目录：{p.relative_to(package)}")
        if p.is_file():
            rel = p.relative_to(package)
            if p.name in FORBIDDEN_FILES:
                errors.append(f"禁止文件：{rel}")
            if p.suffix.lower() in FORBIDDEN_SUFFIX:
                errors.append(f"禁止后缀：{rel}")

    # 3. 文本编码 / CRLF / 绝对路径 / 密钥
    for p in _text_files(package):
        rel = p.relative_to(package)
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            errors.append(f"不是 UTF-8：{rel}")
            continue
        if p.suffix.lower() == ".sh" and b"\r\n" in raw:
            errors.append(f".sh 不是 LF：{rel}")
        if ABS_PATH.search(text):
            errors.append(f"含绝对路径：{rel}")
        if PRIVATE_KEY.search(text):
            errors.append(f"含私钥：{rel}")
        if SECRET_ASSIGN.search(text):
            errors.append(f"疑似密钥赋值：{rel}")

    # 4. checksums.txt 覆盖与一致性
    sums = package / "checksums.txt"
    if sums.exists():
        listed: dict[str, str] = {}
        for n, line in enumerate(sums.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = HASH_LINE.match(line)
            if not m:
                errors.append(f"checksums.txt 第 {n} 行无法解析")
                continue
            digest = (m.group(1) or m.group(4)).lower()
            rel = (m.group(2) or m.group(3)).strip().lstrip("*")
            listed[rel.replace("\\", "/")] = digest
        files = {p.relative_to(package).as_posix(): p for p in package.rglob("*")
                 if p.is_file() and p.name != "checksums.txt"}
        for rel, p in files.items():
            if rel not in listed:
                errors.append(f"checksums.txt 未列出：{rel}")
            elif _sha256(p) != listed[rel]:
                errors.append(f"哈希不一致：{rel}")
        for rel in listed:
            if rel not in files:
                errors.append(f"checksums.txt 列了不存在文件：{rel}")

    # 5. README / DELIVERY 的最低信息量（关键词，不评判文笔）
    readme = (package / "README.md")
    if readme.exists():
        t = readme.read_text(encoding="utf-8", errors="ignore")
        need = ["用途", "运行", "测试", "数据", "限制"]
        if sum(k in t for k in need) < 3:
            errors.append("README.md 至少写清 用途/运行/测试/数据/限制 中的 3 项")
    delivery = (package / "DELIVERY.md")
    if delivery.exists():
        t = delivery.read_text(encoding="utf-8", errors="ignore")
        need = ["作者", "日期", "版本", "许可", "commit", "基线"]
        if sum(k in t for k in need) < 3:
            errors.append("DELIVERY.md 至少写清 作者/日期/版本/许可/基线 commit 中的 3 项")

    # 6. tests / fixtures 不能是空目录
    for name in ("tests", "fixtures"):
        d = package / name
        if d.exists() and d.is_dir() and not any(p.is_file() for p in d.rglob("*")):
            errors.append(f"{name}/ 是空目录")
    return errors


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("用法：python scripts/check_delivery.py <交付包目录>")
        return 2
    package = Path(argv[1]).expanduser().resolve()
    errors = check(package)
    if errors:
        print(f"❌ 交付包不合格：{package}")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"✅ 交付包通过：{package}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
