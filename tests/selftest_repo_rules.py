#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仓库规则：把红线与文档/注释约束固化成可失败的确定性检查。

覆盖：
  1. 全仓 Python 3.11 语法（app/tests/scripts/scaffold/model_ops/donghua）
  2. 所有 .sh 必须是 LF
  3. 页面构建器无内联 style=
  4. 生产代码注释/文本无过时引用（AGENTS.md、旧路径、旧模型名、错误图数等）
  5. BTS 502 连接入口白名单；HTTP/队列模块不得构造设备 transport
  6. 部署共享清单不得包含设备控制/连接模块
  7. 密钥文件不入库、不被 git 忽略遗漏；生产代码无私钥块/真实密钥赋值
  8. 脚本不执行 sudo/systemctl/apt 变更；model_ops 不操作 qwenpaw 容器
  9. 当前文档无过时口径/断链；历史归档带横幅；模型配置单源一致
"""
from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY_DIRS = ("app", "tests", "scripts", "scaffold", "model_ops", "donghua")
PROD_DIRS = ("app", "scaffold", "scripts", "model_ops", "donghua")
EXCLUDE_PARTS = ("runtime", ".git", "vendor", "_asr_bundle", "_dh_bundle",
                 "__pycache__", "raw_dumps")
STYLE_ATTR = re.compile(r"""style\s*=\s*["']""")

COMMENT_BANNED = [
    (re.compile(r"AGENTS\.md|数据契约-边端输出|docs/superpowers"), "引用已失效的 AGENTS/旧文档"),
    (re.compile(r"模型运维/"), "引用旧目录 模型运维/"),
    (re.compile(r"Qwen3\.8-27B|Qwen3\.8-27B-AWQ-INT4"), "引用旧模型名"),
    (re.compile(r"4\.4\.0"), "引用旧镜像/参数版本"),
    (re.compile(r"关思考"), "与当前 enable_thinking=true 矛盾"),
    (re.compile(r"图\s*6\s*已取消|共\s*5\s*张图|五张图"), "与当前六张图矛盾"),
]
TEXT_BANNED = [
    (re.compile(r"AGENTS\.md|数据契约-边端输出"), "引用已失效的 AGENTS/旧文档"),
    (re.compile(r"模型运维/"), "引用旧目录 模型运维/"),
]

TRANSPORT_CALLS = {
    "app/neware_client.py": {"PipeTransport", "TcpTransport", "create_connection"},
    "app/collector.py": {"PipeTransport", "TcpTransport"},
    "app/control.py": {"TcpTransport"},
    "app/dump_raw.py": {"create_connection"},
    "app/instruments.py": {"TcpTransport"},
    "app/adapters/neware_stream.py": {"TcpTransport"},
    "scripts/probe_214_live.py": {"TcpTransport"},
}
SERVER_MODULES = {
    "app/console.py", "app/chat_routes.py", "app/control_routes.py",
    "app/mcp_actions.py", "app/mcp_sync.py", "app/reports_service.py",
    "app/report_build.py", "app/report_pack.py", "app/dataset_access.py",
    "app/normalized.py", "app/views_home.py", "app/answer_receipt.py",
    "app/ui_ai.py", "app/ui_analysis.py", "app/ui_start.py", "app/step_routes.py",
    "app/grid_live.py", "app/soh_view.py", "app/dataset_info.py",
    "app/control_queue.py", "app/startstop_queue.py",
}
DANGEROUS_SHARE_FILES = {
    "neware_client.py", "control.py", "collector.py", "instruments.py",
    "control_queue.py", "startstop_queue.py", "readonly.py", "neware_stream.py",
}
REQUIRED_IGNORES = {
    ".mcp_token", ".console_write_token", "config/.mcp_token",
    "config/.console_write_token", "config/console.crt", "config/console.key",
    "config/td.env", "config/.control_enabled", "config/.startstop_enabled",
}
SECRET_NAMES = {".mcp_token", ".console_write_token", "td.env",
                "console.key", "console.crt", ".control_enabled", ".startstop_enabled"}
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
SECRET_ASSIGN = re.compile(
    r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|mcp[_-]?token)\b"
    r"\s*[:=]\s*['\"]?[A-Za-z0-9_./+\-]{12,}")


def _iter_files(roots, suffixes):
    import os
    prune = set(EXCLUDE_PARTS) | {".superpowers", ".zcode", "docs"}
    for root in roots:
        p = ROOT / root
        if p.is_file():
            if p.suffix in suffixes:
                yield p
            continue
        if not p.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [d for d in dirnames if d not in prune]
            for name in sorted(filenames):
                f = Path(dirpath) / name
                if f.suffix in suffixes and f.is_file():
                    yield f


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def py311_errors() -> list[str]:
    bad: list[str] = []
    for p in _iter_files(PY_DIRS, {".py"}):
        src = p.read_text(encoding="utf-8", errors="replace")
        try:
            ast.parse(src, filename=str(p), feature_version=(3, 11))
        except SyntaxError as e:
            bad.append(f"{_rel(p)}:{e.lineno}: {e.msg}（不是 Python 3.11 语法）")
    return bad


def crlf_errors() -> list[str]:
    bad: list[str] = []
    for p in _iter_files(["."], {".sh"}):
        if b"\r\n" in p.read_bytes():
            bad.append(f"{_rel(p)}: .sh 是 CRLF")
    return bad


def inline_style_errors() -> list[str]:
    bad: list[str] = []
    files = list((ROOT / "app" / "ui").rglob("*.py")) + [ROOT / "app" / "ui_ai.py"]
    for p in files:
        if not p.exists():
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if STYLE_ATTR.search(line):
                bad.append(f"{_rel(p)}:{n}: 内联 style= 属性")
    return bad


def _comment_noise_in(text: str, suffix: str) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    if suffix == ".py":
        try:
            toks = tokenize.generate_tokens(io.StringIO(text).readline)
            comments = [(t.start[0], t.string) for t in toks if t.type == tokenize.COMMENT]
        except tokenize.TokenError:
            comments = []
    else:
        comments = [(i, l) for i, l in enumerate(text.splitlines(), 1)
                    if l.lstrip().startswith("#")]
    for n, c in comments:
        for pat, why in COMMENT_BANNED:
            if pat.search(c):
                hits.append((n, why))
    return hits


def comment_noise_errors() -> list[str]:
    bad: list[str] = []
    for p in _iter_files(PROD_DIRS, {".py", ".sh"}):
        if p.name == "部署.sh":
            continue
        src = p.read_text(encoding="utf-8", errors="replace")
        for n, why in _comment_noise_in(src, p.suffix):
            bad.append(f"{_rel(p)}:{n}: {why}")
        for pat, why in TEXT_BANNED:
            if pat.search(src):
                bad.append(f"{_rel(p)}: 代码/文案含{why}")
    deploy = ROOT / "部署.sh"
    if deploy.exists():
        src = deploy.read_text(encoding="utf-8", errors="replace")
        for n, why in _comment_noise_in(src, ".sh"):
            bad.append(f"部署.sh:{n}: {why}")
        for pat, why in TEXT_BANNED:
            if pat.search(src):
                bad.append(f"部署.sh: 文案含{why}")
    return sorted(set(bad))


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def transport_errors() -> list[str]:
    bad: list[str] = []
    for p in _iter_files(("app", "scripts"), {".py"}):
        rel = _rel(p)
        if rel in ("tests",) or "/tests/" in f"/{rel}":
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        calls: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _call_name(node.func)
                if name in ("TcpTransport", "PipeTransport", "create_connection"):
                    calls.add(name)
        allowed = TRANSPORT_CALLS.get(rel, set())
        for name in sorted(calls - allowed):
            bad.append(f"{rel}: 非白名单设备连接构造 {name}()")
        if rel in SERVER_MODULES or rel.startswith("app/ui/") or rel.startswith("app/agent_"):
            src = p.read_text(encoding="utf-8", errors="replace")
            for pat in (r"TcpTransport\s*\(", r"PipeTransport\s*\(",
                        r"create_connection\s*\(", r"NewareClient\s*\("):
                if re.search(pat, src):
                    bad.append(f"{rel}: HTTP/Agent/队列模块不得构造设备客户端")
                    break
    for rel in ("app/control_queue.py", "app/startstop_queue.py"):
        p = ROOT / rel
        if not p.exists():
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name == "neware_client":
                        bad.append(f"{rel}: 队列模块不得导入 neware_client")
            elif isinstance(node, ast.ImportFrom) and node.module == "neware_client":
                bad.append(f"{rel}: 队列模块不得导入 neware_client")
    return sorted(set(bad))


def share_redline_errors() -> list[str]:
    bad: list[str] = []
    deploy = ROOT / "部署.sh"
    if not deploy.exists():
        return bad
    src = deploy.read_text(encoding="utf-8", errors="replace")
    for var in ("SHARE_TOOLS_PY", "SHARE_ADAPTERS"):
        m = re.search(rf'{var}="([^"]*)"', src, re.S)
        if not m:
            bad.append(f"部署.sh: 找不到 {var} 清单")
            continue
        for token in m.group(1).split():
            if Path(token).name in DANGEROUS_SHARE_FILES:
                bad.append(f"部署.sh: {var} 含设备/控制模块 {token}")
            if token.startswith("model_ops/"):
                bad.append(f"部署.sh: {var} 含模型运维模块 {token}")
    return bad


def secrets_errors() -> list[str]:
    bad: list[str] = []
    gi = ROOT / ".gitignore"
    lines = set()
    if gi.exists():
        lines = {l.strip() for l in gi.read_text(encoding="utf-8", errors="replace").splitlines()
                 if l.strip() and not l.lstrip().startswith("#")}
    else:
        print("  SKIP  .gitignore 不在（盒子部署不包含仓库根文件）")
    for pat in sorted(REQUIRED_IGNORES):
        if gi.exists() and pat not in lines:
            bad.append(f".gitignore: 未忽略密钥文件 {pat}")
    if (ROOT / ".git").exists():
        import subprocess
        try:
            tracked = subprocess.check_output(
                ["git", "ls-files"], cwd=str(ROOT), text=True, encoding="utf-8").splitlines()
        except Exception:
            tracked = []
        for name in tracked:
            if Path(name).name in SECRET_NAMES or name.startswith("config/") and Path(name).name in SECRET_NAMES:
                bad.append(f"git: 密钥文件被跟踪 {name}")
    for p in _iter_files(PROD_DIRS + ("部署.sh", "README.md"), {".py", ".sh", ".md"}):
        rel = _rel(p)
        txt = p.read_text(encoding="utf-8", errors="replace")
        if PRIVATE_KEY.search(txt):
            bad.append(f"{rel}: 含私钥块")
        if SECRET_ASSIGN.search(txt):
            bad.append(f"{rel}: 疑似明文密钥赋值")
    return sorted(set(bad))


def script_safety_errors() -> list[str]:
    bad: list[str] = []
    for p in _iter_files(("scripts", "scaffold", "model_ops", "部署.sh"), {".sh"}):
        if not (p.name == "部署.sh" or "scripts" in p.parts or "scaffold" in p.parts
                or "model_ops" in p.parts):
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or "echo " in line:
                continue
            if re.search(r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:apt-get|apt)\s+(?:install|remove|purge|upgrade)\b", line):
                bad.append(f"{_rel(p)}:{n}: 禁止安装/变更系统包")
            if re.search(r"\bsystemctl\s+(?:start|stop|restart|enable|disable|reload|mask|unmask)\b", line):
                bad.append(f"{_rel(p)}:{n}: 禁止 systemctl 变更服务")
            if re.search(r"\bsudo\s+(?:apt|systemctl|rm|mv|cp|chmod|chown)\b", line):
                bad.append(f"{_rel(p)}:{n}: 禁止 sudo 变更")
            if "docker" in line and "qwenpaw" in line.lower():
                bad.append(f"{_rel(p)}:{n}: 禁止操作 qwenpaw 容器")
    return sorted(set(bad))


CURRENT_DOCS = (
    "README.md", "config/README.md", "model_ops/README.md",
    "docs/数据契约.md", "docs/多源数据统一契约.md", "docs/模块交付规范.md",
)
DOC_STALE = (
    "29 个", "AGENTS.md", "数据契约-边端输出", "模型运维/", "4.4.0",
    "Qwen3.8-27B", "关思考", "图 6 已取消", "5 张图", "五张图",
)


def gradient_errors() -> list[str]:
    bad: list[str] = []
    files = (
        "app/ui/tokens.py", "app/ui/css.py", "app/ui_ai.py",
        "app/dataset_info.py", "assets/ui/app.css", "donghua/app/static/app.css",
    )
    pat = re.compile(r"(?:linear|radial|conic)-gradient\(|repeating-(?:linear|radial)-gradient\(")
    for rel in files:
        p = ROOT / rel
        if not p.exists():
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if pat.search(line):
                bad.append(f"{rel}:{n}: 平台 UI 使用渐变背景，应改为纯色")
    return bad


def docs_errors() -> list[str]:
    bad: list[str] = []
    if not (ROOT / "README.md").exists():
        print("  SKIP  当前文档不在（盒子部署不传 docs/ 与 README）")
        return bad
    for rel in CURRENT_DOCS:
        p = ROOT / rel
        if not p.exists():
            bad.append(f"缺少当前文档 {rel}")
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for phrase in DOC_STALE:
            if phrase in txt:
                bad.append(f"{rel}: 含过时描述 {phrase!r}")
        for m in re.finditer(r"\]\(([^)\s]+)\)", txt):
            target = m.group(1).strip("<>")
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if not path_part:
                continue
            dest = (p.parent / path_part).resolve()
            if not dest.exists():
                bad.append(f"{rel}: 断链 {target}")
        if rel in ("README.md", "docs/数据契约.md") and re.search(r"第\s*4\s*圈", txt):
            bad.append(f"{rel}: 重复抄写已被测试覆盖的基准圈数值")
    for pattern in ("docs/归档-*.md", "docs/_archive/*.md"):
        for p in ROOT.glob(pattern):
            if not p.is_file():
                continue
            head = "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[:6])
            if "历史归档" not in head:
                bad.append(f"{_rel(p)}: 历史归档缺少顶部横幅")
    return sorted(set(bad))


def model_consistency_errors() -> list[str]:
    bad: list[str] = []
    checks = [
        ("model_ops/启动_qwen36.sh", ["--served-model-name Qwen3.6-35B-A3B-W4A8",
                                       "--max-model-len 131072", '"enable_thinking": true']),
        ("scaffold/write_ai_sections.py", ['"Qwen3.6-35B-A3B-W4A8"']),
        ("model_ops/模型自检.py", ['MODEL = "Qwen3.6-35B-A3B-W4A8"']),
        ("model_ops/模型参数同步.py", ["MAX_TOKENS = 4096", "MAX_INPUT_LENGTH = 131072",
                                        "THINKING = True"]),
    ]
    for rel, needles in checks:
        p = ROOT / rel
        if not p.exists():
            bad.append(f"缺少 {rel}")
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for needle in needles:
            if needle not in txt:
                bad.append(f"{rel}: 缺少当前配置 {needle!r}（模型配置必须单源一致）")
    return bad


def selfcheck_errors() -> list[str]:
    bad: list[str] = []
    if not _comment_noise_in("# 旧版见 AGENTS.md\n", ".py"):
        bad.append("注释噪音检测器无法命中坏样例")
    if _comment_noise_in('# 正常约束：外部文档 https://example.com\n', ".py"):
        bad.append("注释噪音检测器误报正常样例")
    return bad


def main() -> int:
    groups = [
        ("Python 3.11 语法", py311_errors()),
        (".sh 行尾 LF", crlf_errors()),
        ("页面无内联 style=", inline_style_errors()),
        ("平台 UI 无渐变背景", gradient_errors()),
        ("注释/文案无过时引用", comment_noise_errors()),
        ("设备连接入口红线", transport_errors()),
        ("共享目录不含设备控制代码", share_redline_errors()),
        ("密钥不入库且忽略齐全", secrets_errors()),
        ("脚本与容器操作红线", script_safety_errors()),
        ("当前文档/归档/链接检查", docs_errors()),
        ("模型配置单源一致", model_consistency_errors()),
        ("规则检测器自检", selfcheck_errors()),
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
