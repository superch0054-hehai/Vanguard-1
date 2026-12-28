#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华数据源同步拉取自检（A1 / T1-02，纯标准库，临时 data-dir 不污染 runtime/data）。

    python tests/selftest_dh_sync.py
    bash scripts/check.sh --only selftest_dh_sync.py
"""
from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _bootstrap import ROOT  # noqa: E402

import dh_sync  # noqa: E402
import donghua_store as S  # noqa: E402

BAR = "=" * 66
TZ8 = timezone(timedelta(hours=8))
SAMPLE_ROOT = ROOT / "东华测试软件原数据"
SAMPLE_A_REL = "EIS-PBSF/PBSF/2026.9.29/EIS-HC-醚类（STD）-1C-50圈-1"
BASH = shutil.which("bash") or "bash"

REQUIRED_STATE_KEYS = {
    "last_scan_at", "last_ok_at", "remote_root", "files", "errors",
}
REQUIRED_FILE_KEYS = {"size", "mtime", "sha1", "fetched_at"}
REQUIRED_CONFIG_KEYS = {
    "enabled", "source", "ssh_host", "ssh_port", "ssh_user", "ssh_key",
    "remote_root", "include_suffixes", "exclude_dirs", "stability_s",
    "poll_timeout_s", "log_level",
}
FORBIDDEN_REMOTE_RE = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9_-])"
    r"(rm|mv|cp|del|erase|rmdir|mkdir|md|ren|rename|copy|move|"
    r"remove-item|set-content|out-file|new-item|add-content|copy-item|"
    r"move-item|clear-content|invoke-expression|start-bitstransfer)"
    r"(?:[^A-Za-z0-9_-]|$)"
)


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.failures = []

    def section(self, title: str) -> None:
        print(BAR)
        print(title)
        print(BAR)

    def ok(self, cond, label: str, extra: str = "") -> bool:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
            return True
        self.failed += 1
        self.failures.append(label)
        print("  FAIL  " + label + ("   <- " + str(extra) if extra else ""))
        return False

    def report(self) -> int:
        print("-" * 66)
        print("通过 %d 项，失败 %d 项" % (self.passed, self.failed))
        if self.failures:
            print("失败列表：")
            for name in self.failures:
                print("  - " + name)
        return 0 if self.failed == 0 else 1


def _env(tmp: Path) -> dict:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["BATTERYLAB_ROOT"] = str(ROOT)
    env["BATTERYLAB_CONFIG_DIR"] = str(tmp / "config")
    env["BATTERYLAB_LOGS_DIR"] = str(tmp / "logs")
    return env


def _run_cli(args, tmp: Path, timeout: int = 240):
    return subprocess.run(
        [sys.executable, str(ROOT / "app" / "dh_sync.py"), *args],
        cwd=str(ROOT),
        env=_env(tmp),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _copy_sample_exp(dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SAMPLE_ROOT / SAMPLE_A_REL, dest)
    return dest


def _manifest_rows(data_dir: Path) -> list:
    path = data_dir / "donghua" / "manifest.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _state(data_dir: Path) -> dict:
    path = data_dir / "donghua" / "state" / "sync.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _rewind_candidate(state: dict, rel_path: str, seconds: int = 60) -> None:
    old = (datetime.now(TZ8) - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    cand = state["candidates"][rel_path]
    cand["first_seen_at"] = old
    cand["last_change_at"] = old


def _raw_mtimes(data_dir: Path) -> dict:
    raw = data_dir / "donghua" / "raw"
    out = {}
    for path in raw.rglob("*"):
        if path.is_file():
            out[path.relative_to(raw).as_posix()] = path.stat().st_mtime_ns
    return out


def _no_part_leftovers(data_dir: Path) -> list:
    bad = []
    for path in (data_dir / "donghua").rglob("*"):
        if path.is_file() and (path.name.endswith(".part") or ".tmp-" in path.name):
            bad.append(path.relative_to(data_dir).as_posix())
    return bad


def _runtime_data_snapshot():
    root = ROOT / "runtime" / "data"
    if not root.exists():
        return None
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


# ------------------------------ ① 白名单 / 静态 ------------------------------

def test_static(c: Checker) -> None:
    c.section("① 命令白名单静态检查 / SSH 参数 / 无 8095 依赖")
    src_path = ROOT / "app" / "dh_sync.py"
    src = src_path.read_text(encoding="utf-8")
    tree = ast.parse(src)

    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            imports.add(node.module or "")
    forbidden_imports = [
        name for name in imports
        if any(tok in name for tok in ("donghua_proxy", "console", "report_sets",
                                       "donghua_metrics", "ui_analysis", "ui."))
    ]
    c.ok(not forbidden_imports, "不 import 8095 / donghua_proxy / 页面 / 报告集模块",
         str(forbidden_imports))
    c.ok("8095" not in src, "源码不引用 8095")
    shell_true = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "shell":
                    shell_true.append(ast.dump(kw.value))
    c.ok(not shell_true, "subprocess 不使用 shell=True", str(shell_true))
    sys_calls = re.findall(r"os\.(system|popen)\s*\(", src)
    c.ok(not sys_calls, "不使用 os.system / os.popen", str(sys_calls))
    c.ok("shlex.quote" in src, "SSH 目标参数使用 shlex.quote 引用")

    c.ok(
        isinstance(dh_sync.SSH_REMOTE_WHITELIST, (tuple, list))
        and set(dh_sync.SSH_REMOTE_WHITELIST) == {"Get-ChildItem", "ConvertTo-Json", "sftp get"},
        "固化远端只读白名单（列目录 / JSON / sftp get）",
        str(dh_sync.SSH_REMOTE_WHITELIST),
    )
    list_cmd = dh_sync._build_remote_list_command(
        "D:\\测试数据\\HK", [".dhsln", ".dat", ".txt"])
    sftp_cmd = dh_sync._build_sftp_batch_get(
        "D:/测试数据/HK/EIS/a/b.dat", "/tmp/b.dat.part").decode("utf-8")
    combined = list_cmd + "\n" + sftp_cmd
    c.ok("Get-ChildItem" in list_cmd and "ConvertTo-Json" in list_cmd,
         "列目录命令只用只读 cmdlet", list_cmd[:120])
    c.ok("[Console]::OutputEncoding=[Text.Encoding]::UTF8" in list_cmd,
         "PowerShell 输出强制 UTF-8")
    c.ok(sftp_cmd.strip() == 'get "D:/测试数据/HK/EIS/a/b.dat" "/tmp/b.dat.part"',
         "sftp 批量读取仅用 get 命令", sftp_cmd)
    c.ok(not FORBIDDEN_REMOTE_RE.search(combined),
         "远端命令不含 rm/mv/del/mkdir/Remove-Item/> 等写操作", combined)
    c.ok(">" not in combined, "远端命令不含重定向符 >")
    c.ok('\'a\'\'b\'' == dh_sync._ps_quote("a'b"), "PowerShell 单引号转义（''）")

    example = json.loads((ROOT / "config" / "donghua_sync.example.json").read_text(encoding="utf-8"))
    cfg = dh_sync._normalize_config(example)
    ssh_args = dh_sync._ssh_base_args(cfg)
    sftp_args = dh_sync._sftp_base_args(cfg)
    c.ok(
        "BatchMode=yes" in ssh_args and "IdentitiesOnly=yes" in ssh_args
        and "StrictHostKeyChecking=accept-new" in ssh_args
        and any(str(a).startswith("ConnectTimeout=") for a in ssh_args),
        "ssh 参数含 BatchMode / IdentitiesOnly / StrictHostKeyChecking / ConnectTimeout",
        str(ssh_args),
    )
    c.ok(
        "BatchMode=yes" in sftp_args and "IdentitiesOnly=yes" in sftp_args
        and "StrictHostKeyChecking=accept-new" in sftp_args
        and any(str(a).startswith("ConnectTimeout=") for a in sftp_args)
        and "-b" in sftp_args and "-P" in sftp_args,
        "sftp 参数同样带只读安全选项与 -b -",
        str(sftp_args),
    )
    c.ok(
        ssh_args[0] == "ssh" and sftp_args[0] == "sftp"
        and ssh_args[-1] == "dhbox@192.0.2.10" and sftp_args[-1] == "dhbox@192.0.2.10",
        "ssh/sftp 目标来自配置（示例占位地址）", str(ssh_args[-1]),
    )


def test_sftp_remote_paths(c: Checker, tmp: Path) -> None:
    c.section("①b sftp 远端路径：Windows 盘符补前导 /，POSIX/相对路径不变")
    rel = "CA/PBSF/2026.10.24/CA-Na-Na-1%PBSF-1/6.dat"
    c.ok(
        dh_sync._sftp_remote_path("D:\\测试数据\\HK", rel)
        == "/D:/测试数据/HK/" + rel,
        "_sftp_remote_path 反斜杠盘符 → /D:/...",
        dh_sync._sftp_remote_path("D:\\测试数据\\HK", rel),
    )
    c.ok(
        dh_sync._sftp_remote_path("D:/测试数据/HK", rel)
        == "/D:/测试数据/HK/" + rel,
        "_sftp_remote_path 正斜杠盘符 → /D:/...",
    )
    c.ok(dh_sync._sftp_remote_path("d:\\x", "a/b.dat") == "/d:/x/a/b.dat",
         "小写盘符同样补前导 /")
    c.ok(dh_sync._sftp_remote_path("/data/hk", rel) == "/data/hk/" + rel,
         "POSIX 绝对路径保持不变")
    c.ok(dh_sync._sftp_remote_path("/", "a/b.dat") == "/a/b.dat",
         "POSIX 根路径不产生双斜杠")
    c.ok(dh_sync._sftp_remote_path("data/hk", rel) == "data/hk/" + rel,
         "相对路径保持原逻辑")
    c.ok(dh_sync._remote_posix_root("D:\\测试数据\\HK") == "D:/测试数据/HK",
         "清单匹配用的 _remote_posix_root 保持 D:/ 形式（不补斜杠）")

    def capture(root_value, tag):
        cfg = {
            "root": root_value, "remote_root": root_value,
            "ssh_host": "192.0.2.10", "ssh_port": 22,
            "ssh_user": "dhbox", "ssh_key": "~/.ssh/id_rsa_pc",
            "poll_timeout_s": 30,
        }
        dest = tmp / ("sftp_capture_" + tag) / "6.dat.part"
        payload = b"abc" * 12
        captured = {}
        orig_run = dh_sync.subprocess.run

        def fake_run(args, **kwargs):
            captured["args"] = list(args)
            captured["input"] = kwargs.get("input")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
            return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

        dh_sync.subprocess.run = fake_run
        try:
            size, sha1 = dh_sync._fetch_ssh_file(cfg, rel, dest, len(payload))
        finally:
            dh_sync.subprocess.run = orig_run
        batch = (captured.get("input") or b"").decode("utf-8")
        return captured, batch, size, sha1, hashlib.sha1(payload).hexdigest(), dest

    captured, batch, size, sha1, expect_sha, dest = capture("D:\\测试数据\\HK", "win")
    expected_remote = "/D:/测试数据/HK/" + rel
    c.ok(
        captured.get("args")
        and captured["args"][0] == "sftp"
        and "-b" in captured["args"] and "-P" in captured["args"]
        and captured["args"][-1] == "dhbox@192.0.2.10",
        "sftp 调用参数（-b - / -P / 目标）正确",
        str(captured.get("args")),
    )
    c.ok(
        batch == 'get "%s" "%s"\n' % (expected_remote, dest.as_posix()),
        "Windows 盘符 remote_root → sftp get 远端路径 /D:/...",
        batch,
    )
    c.ok(size == 36 and sha1 == expect_sha, "返回值 size/sha1 正确")

    _captured2, batch2, _, _, _, dest2 = capture("D:/测试数据/HK", "win_fwd")
    c.ok(batch2 == 'get "%s" "%s"\n' % (expected_remote, dest2.as_posix()),
         "正斜杠 D:/ 路径同样补前导 /", batch2)

    _captured3, batch3, _, _, _, dest3 = capture("/data/hk", "posix")
    c.ok(batch3 == 'get "/data/hk/%s" "%s"\n' % (rel, dest3.as_posix()),
         "POSIX 绝对路径 sftp get 保持不变", batch3)

    _captured4, batch4, _, _, _, dest4 = capture("data/hk", "rel")
    c.ok(batch4 == 'get "data/hk/%s" "%s"\n' % (rel, dest4.as_posix()),
         "相对路径 sftp get 保持原逻辑", batch4)
    c.ok(
        not FORBIDDEN_REMOTE_RE.search(batch)
        and not FORBIDDEN_REMOTE_RE.search(batch3)
        and ">" not in batch,
        "新路径转换后仍无远端写操作/重定向",
    )


# ------------------------------ ② 配置与示例 ------------------------------

def test_config(c: Checker, tmp: Path) -> None:
    c.section("② 配置缺失/非法 → 退出码 2；示例配置字段")
    data_dir = tmp / "d_cfg"
    # 显式 --config 缺失
    r = _run_cli(["--config", str(tmp / "nope.json"), "--data-dir", str(data_dir)], tmp)
    c.ok(r.returncode == 2 and "配置错误" in r.stderr, "显式 --config 不存在 → rc 2",
         "rc=%d %s" % (r.returncode, r.stderr))
    # JSON 非法
    bad_json = tmp / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    r = _run_cli(["--config", str(bad_json), "--data-dir", str(data_dir)], tmp)
    c.ok(r.returncode == 2, "非法 JSON 配置 → rc 2", "rc=%d" % r.returncode)
    # 字段类型非法
    bad_schema = tmp / "bad_schema.json"
    bad_schema.write_text(json.dumps({
        "enabled": True, "source": "ssh", "ssh_host": "192.0.2.10",
        "ssh_port": 22, "ssh_user": "dhbox", "ssh_key": "~/.ssh/key",
        "remote_root": "D:\\x", "include_suffixes": "not-a-list",
        "exclude_dirs": ["Projects"], "stability_s": 45,
        "poll_timeout_s": 30, "log_level": "INFO",
    }), encoding="utf-8")
    r = _run_cli(["--config", str(bad_schema), "--data-dir", str(data_dir)], tmp)
    c.ok(r.returncode == 2, "include_suffixes 类型非法 → rc 2", "rc=%d" % r.returncode)
    bad_source = tmp / "bad_source.json"
    bad_source.write_text(json.dumps({
        "enabled": True, "source": "ftp", "remote_root": "x",
    }), encoding="utf-8")
    r = _run_cli(["--config", str(bad_source), "--data-dir", str(data_dir)], tmp)
    c.ok(r.returncode == 2, "source 非法 → rc 2", "rc=%d" % r.returncode)
    # 默认配置缺失且无本地 CLI 覆盖
    r = _run_cli(["--once", "--data-dir", str(data_dir)], tmp)
    c.ok(r.returncode == 2 and "找不到同步配置" in r.stderr,
         "默认 config/donghua_sync.json 缺失（无 CLI 完整本地参数）→ rc 2",
         "rc=%d %s" % (r.returncode, r.stderr))
    c.ok(not data_dir.exists(), "配置错误不创建数据目录")

    # 本地配置可用（含占位 ssh_key，日志不得泄露）
    empty_src = tmp / "empty_src"
    empty_src.mkdir()
    secret_key = "~/.ssh/secret_key_should_not_be_logged"
    cfg_path = tmp / "local_cfg.json"
    cfg_path.write_text(json.dumps({
        "enabled": True, "source": "local", "ssh_host": "", "ssh_port": 22,
        "ssh_user": "", "ssh_key": secret_key, "remote_root": str(empty_src),
        "include_suffixes": [".dhsln", ".dat", ".txt"], "exclude_dirs": ["Projects"],
        "stability_s": 45, "poll_timeout_s": 30, "log_level": "INFO",
    }, ensure_ascii=False), encoding="utf-8")
    r = _run_cli(["--config", str(cfg_path), "--data-dir", str(tmp / "d_cfg_ok"),
                  "--skip-stability"], tmp)
    log_text = (tmp / "logs" / "dh_sync.log").read_text(encoding="utf-8") \
        if (tmp / "logs" / "dh_sync.log").is_file() else ""
    c.ok(r.returncode == 0 and "source=local" in r.stdout,
         "合法本地配置可运行", "rc=%d %s" % (r.returncode, r.stdout))
    c.ok(secret_key not in log_text and "secret_key_should_not_be_logged" not in r.stdout
         and "secret_key_should_not_be_logged" not in r.stderr,
         "ssh_key 内容不写入日志/输出")

    # enabled=false 跳过
    cfg_off = tmp / "off_cfg.json"
    raw_off = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw_off["enabled"] = False
    cfg_off.write_text(json.dumps(raw_off, ensure_ascii=False), encoding="utf-8")
    r = _run_cli(["--config", str(cfg_off), "--data-dir", str(tmp / "d_off")], tmp)
    c.ok(r.returncode == 0 and "enabled=false" in r.stdout
         and not (tmp / "d_off").exists(),
         "enabled=false → rc 0 且不写数据", "rc=%d %s" % (r.returncode, r.stdout))

    example_path = ROOT / "config" / "donghua_sync.example.json"
    example_raw = example_path.read_text(encoding="utf-8")
    example = json.loads(example_raw)
    c.ok(REQUIRED_CONFIG_KEYS.issubset(example), "示例配置字段齐全", str(sorted(example)))
    c.ok(example.get("stability_s") == 45 and example.get("source") in ("ssh", "local"),
         "示例 stability_s=45 / source 合法")
    c.ok("Projects" in (example.get("exclude_dirs") or []), "示例默认排除 Projects")
    c.ok("10.201.25.154" not in example_raw and "BEGIN " not in example_raw,
         "示例不含真实 IP / 私钥块")
    c.ok(dh_sync._normalize_config(example)["source"] == "ssh", "示例配置通过 schema 校验")

    gi = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    c.ok("config/donghua_sync.json" in [line.strip() for line in gi],
         ".gitignore 含 config/donghua_sync.json")
    deploy = (ROOT / "部署.sh").read_text(encoding="utf-8")
    c.ok(re.search(r'CONFIG_FILES="[^"]*config/donghua_sync\.example\.json', deploy) is not None,
         "部署.sh CONFIG_FILES 白名单含 config/donghua_sync.example.json")


# ------------------------------ ③ 锁 / dry-run / 包装脚本 ------------------------------

def test_lock_and_dry_run(c: Checker, tmp: Path) -> None:
    c.section("③ 锁防重入 / 陈旧锁清理 / --dry-run 不落盘 / 包装脚本")
    src = tmp / "lock_src"
    src.mkdir()
    data_dir = tmp / "d_lock"
    lock_path = data_dir / "donghua" / "state" / "sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps({
        "pid": os.getpid(), "started_at": "2026-12-28T00:00:00+08:00",
    }) + "\n", encoding="utf-8")
    r = _run_cli(["--source", "local", "--root", str(src),
                  "--data-dir", str(data_dir), "--skip-stability"], tmp)
    c.ok(r.returncode == 3 and "锁" in r.stderr, "持锁时再次运行 → rc 3",
         "rc=%d %s" % (r.returncode, r.stderr))
    c.ok(lock_path.is_file(), "退出码 3 时不删除他人的锁")
    c.ok(not (data_dir / "donghua" / "state" / "sync.json").exists(),
         "未拿到锁时不写 state")

    lock_path.write_text(json.dumps({
        "pid": 99999999, "started_at": "2026-12-20T00:00:00+08:00",
    }) + "\n", encoding="utf-8")
    r = _run_cli(["--source", "local", "--root", str(src),
                  "--data-dir", str(data_dir), "--skip-stability"], tmp)
    c.ok(r.returncode == 0, "陈旧假 pid 锁被清理后正常执行", "rc=%d %s" % (r.returncode, r.stderr))
    c.ok(not lock_path.exists(), "正常退出后清理锁文件")
    c.ok((data_dir / "donghua" / "state" / "sync.json").is_file(), "正常运行写入 sync.json")

    # 损坏锁文件（不可解析）也按陈旧清理
    lock_payload = lock_path.read_text(encoding="utf-8") if lock_path.exists() else ""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text("not-json", encoding="utf-8")
    r = _run_cli(["--source", "local", "--root", str(src),
                  "--data-dir", str(data_dir), "--skip-stability"], tmp)
    c.ok(r.returncode == 0 and not lock_path.exists(),
         "损坏锁文件按陈旧清理", "rc=%d lock=%r" % (r.returncode, lock_payload))

    if not SAMPLE_ROOT.is_dir():
        print("  SKIP  本地样本目录不存在：%s（跳过 dry-run）" % SAMPLE_ROOT)
    else:
        # --dry-run 不落盘（不建 data-dir / 不写 log）
        dry_src = tmp / "dry_src"
        _copy_sample_exp(dry_src / "DRY/EXP-1")
        dry_data = tmp / "dry_data"
        dry_logs = tmp / "dry_logs"
        dry_tmp = tmp / "dry_env"
        dry_tmp.mkdir()
        env = os.environ.copy()
        env.update({
            "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "BATTERYLAB_ROOT": str(ROOT),
            "BATTERYLAB_CONFIG_DIR": str(dry_tmp / "config"),
            "BATTERYLAB_LOGS_DIR": str(dry_logs),
        })
        r = subprocess.run(
            [sys.executable, str(ROOT / "app" / "dh_sync.py"),
             "--dry-run", "--source", "local", "--root", str(dry_src),
             "--data-dir", str(dry_data), "--skip-stability"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        c.ok(r.returncode == 0 and "would fetch NEW" in r.stdout and "no files written" in r.stdout,
             "--dry-run 打印拉取计划", "rc=%d %s" % (r.returncode, r.stdout[:200]))
        c.ok(not dry_data.exists(), "--dry-run 不创建 data-dir（无 state/raw/manifest）")
        c.ok(not dry_logs.exists() or not any(dry_logs.iterdir()),
             "--dry-run 不写日志文件")

    # 包装脚本
    script = ROOT / "scripts" / "dh_sync.sh"
    script_text = script.read_text(encoding="utf-8")
    c.ok("dh_sync.py" in script_text and 'cd "$ROOT"' in script_text,
         "包装脚本自动 cd 到仓库根并调用 app/dh_sync.py")
    c.ok("--once" in script_text and "runtime/logs" in script_text
         and "dh_sync.log" in script_text and "exit $rc" in script_text,
         "包装脚本：--once / 日志 runtime/logs/dh_sync.log / 退出码透传")
    c.ok("sudo" not in script_text and "systemctl" not in script_text,
         "包装脚本不含 sudo/systemctl")
    wrap_tmp = tmp / "wrap"
    wrap_tmp.mkdir()
    w_src = wrap_tmp / "empty_src"
    w_src.mkdir()
    w_data = wrap_tmp / "data"
    w_env = _env(wrap_tmp)
    w_env["BATTERYLAB_LOGS_DIR"] = str(wrap_tmp / "logs")
    rw = subprocess.run(
        [BASH, str(script), "--source", "local", "--root", str(w_src),
         "--data-dir", str(w_data), "--skip-stability"],
        cwd=str(ROOT), env=w_env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    wrap_log = wrap_tmp / "logs" / "dh_sync.log"
    c.ok(rw.returncode == 0 and wrap_log.is_file()
         and "source=local" in wrap_log.read_text(encoding="utf-8"),
         "包装脚本可执行并追加日志", "rc=%d %s" % (rw.returncode, rw.stderr))
    re_bad = subprocess.run(
        [BASH, str(script), "--config", str(wrap_tmp / "missing.json"),
         "--data-dir", str(w_data)],
        cwd=str(ROOT), env=w_env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    c.ok(re_bad.returncode == 2, "包装脚本透传退出码 2", "rc=%d" % re_bad.returncode)


# ------------------------------ ④ 全量本地样本 + 幂等 ------------------------------

def test_full_sample(c: Checker, tmp: Path) -> None:
    c.section("④ 本地样本全量同步：31 实验 / 幂等重跑 / status")
    if not SAMPLE_ROOT.is_dir():
        print("  SKIP  本地样本目录不存在：%s" % SAMPLE_ROOT)
        return
    data_dir = tmp / "sample_data"
    args = ["--once", "--source", "local", "--root", "东华测试软件原数据",
            "--data-dir", str(data_dir), "--skip-stability"]
    r1 = _run_cli(args, tmp, timeout=300)
    c.ok(r1.returncode == 0, "首次同步 rc 0", "rc=%d %s %s" % (r1.returncode, r1.stdout, r1.stderr))
    c.ok(
        re.search(r"scanned=67 new=67 updated=0 failed=0 parsed=31 provisional=0 errors=0 rc=0",
                  r1.stdout) is not None,
        "摘要：scanned=67 new=67 updated=0 parsed=31",
        r1.stdout.strip(),
    )

    raw_root = data_dir / "donghua" / "raw"
    raw_files = [p for p in raw_root.rglob("*") if p.is_file()] if raw_root.is_dir() else []
    rels = [p.relative_to(raw_root).as_posix() for p in raw_files]
    c.ok(len(raw_files) == 67, "raw 文件数 67（31×dhsln + 31×dat + 5 实验 txt）", str(len(raw_files)))
    c.ok(
        sum(1 for x in rels if x.endswith(".dhsln")) == 31
        and sum(1 for x in rels if x.endswith(".dat")) == 31
        and sum(1 for x in rels if x.endswith(".txt")) == 5,
        "raw 后缀分布 31/31/5",
    )
    c.ok(all("\\" not in x and not x.startswith("/") and ".." not in x.split("/") for x in rels),
         "raw 相对路径统一 / 且安全")
    c.ok(not any("Projects" in x or "/config/" in x or "DHElecChem" in x for x in rels),
         "排除 Projects 与软件配置目录（config/Logs 的 txt 未混入）")
    c.ok(not any("DHElecChem" in x for x in rels), "软件安装目录文件不进入 raw")

    rows = _manifest_rows(data_dir)
    c.ok(len(rows) == 31, "manifest 31 行", str(len(rows)))
    c.ok(
        len(S.list_experiments(data_dir, "ready")) == 30
        and len(S.list_experiments(data_dir, "incomplete")) == 1
        and len(S.list_experiments(data_dir, "provisional")) == 0,
        "状态 30 ready + 1 incomplete",
    )
    by_type = {}
    for row in rows:
        by_type.setdefault(tuple(row.get("types") or []), 0)
        by_type[tuple(row.get("types") or [])] += 1
    c.ok(by_type.get(("EIS",)) == 16 and by_type.get(("CV",)) == 2
         and by_type.get(("LSV",)) == 12, "类型 EIS16 / CV2 / LSV12", str(by_type))
    c.ok(sum(int(row.get("points") or 0) for row in rows) == 259944,
         "总点数 259,944")
    ids = {row["experiment_id"] for row in rows}
    c.ok("DH-47a99787" in ids and "DH-6f1a4f63" in ids,
         "样例 A DH-47a99787 / 空跑 DH-6f1a4f63 存在")
    manifest_text = (data_dir / "donghua" / "manifest.jsonl").read_text(encoding="utf-8")
    c.ok(str(SAMPLE_ROOT) not in manifest_text and "F:\\" not in manifest_text
         and "F:/" not in manifest_text and "\\\\" not in manifest_text,
         "manifest 不含本机绝对路径/主机名")
    exp_a = S.get_experiment(data_dir, "DH-47a99787")
    c.ok(isinstance(exp_a, dict) and exp_a["status"] == "ready"
         and exp_a["types"] == ["EIS"] and len(exp_a["data_streams"]) == 1,
         "样例 A 解析 ready / EIS / 1 stream")

    state = _state(data_dir)
    c.ok(REQUIRED_STATE_KEYS.issubset(state), "sync.json 含契约键", str(sorted(state)))
    c.ok(state.get("errors") == [] and isinstance(state.get("last_ok_at"), str)
         and isinstance(state.get("last_scan_at"), str)
         and state.get("remote_root") == "东华测试软件原数据",
         "state：errors=[] / last_ok_at / last_scan_at / remote_root")
    files_map = state.get("files") or {}
    c.ok(len(files_map) == 67 and all(
        isinstance(v, dict) and REQUIRED_FILE_KEYS.issubset(v) for v in files_map.values()),
        "state.files 67 条且含 size/mtime/sha1/fetched_at")
    sample_dat_rel = next(
        x for x in files_map if x.endswith("EIS-HC-醚类（STD）-1C-50圈-1/6.dat"))
    c.ok(files_map[sample_dat_rel]["sha1"] == "76dd6a72f006c65ad89d6a9019a078552c53bceb",
         "样例 A 6.dat sha1 与源一致",
         files_map[sample_dat_rel].get("sha1"))
    candidates = state.get("candidates") or {}
    c.ok(len(candidates) == 31 and all(
        isinstance(v, dict) and {"snapshot", "files", "first_seen_at",
                                 "last_change_at", "parsed_snapshot"}.issubset(v)
        for v in candidates.values()),
        "state.candidates 31 条（快照/首次见/解析标记）")
    log_file = tmp / "logs" / "dh_sync.log"
    c.ok(log_file.is_file() and "parsed=31" in log_file.read_text(encoding="utf-8"),
         "日志追加写入 runtime/logs/dh_sync.log（临时 LOGS_DIR）")

    # status
    rs = _run_cli(["--status", "--data-dir", str(data_dir)], tmp)
    c.ok(rs.returncode == 0 and "files=67" in rs.stdout and "errors=0" in rs.stdout,
         "--status 打印上次结果", rs.stdout.strip())
    rs_empty = _run_cli(["--status", "--data-dir", str(tmp / "no_data")], tmp)
    c.ok(rs_empty.returncode == 0 and "尚无同步记录" in rs_empty.stdout,
         "--status 无记录时友好输出", rs_empty.stdout.strip())

    # 幂等重跑
    manifest_path = data_dir / "donghua" / "manifest.jsonl"
    manifest_before = manifest_path.read_bytes()
    mtimes_before = _raw_mtimes(data_dir)
    files_before = json.loads(json.dumps(files_map))
    parsed_before = sorted(
        p.relative_to(data_dir).as_posix()
        for p in (data_dir / "donghua" / "parsed").rglob("experiment.json")
    )
    r2 = _run_cli(args, tmp, timeout=300)
    c.ok(r2.returncode == 0, "第二次同步 rc 0", "rc=%d %s" % (r2.returncode, r2.stderr))
    c.ok(
        re.search(r"scanned=67 new=0 updated=0 failed=0 parsed=0 provisional=0 errors=0 rc=0",
                  r2.stdout) is not None,
        "增量重跑：new=0 updated=0 parsed=0", r2.stdout.strip(),
    )
    state2 = _state(data_dir)
    c.ok(state2.get("files") == files_before, "state.files 与 fetched_at 不变（不重拉）")
    c.ok(_raw_mtimes(data_dir) == mtimes_before, "内容未变的 raw 文件 mtime 不被重写")
    c.ok(manifest_path.read_bytes() == manifest_before, "manifest 字节级不变（无新 revision）")
    parsed_after = sorted(
        p.relative_to(data_dir).as_posix()
        for p in (data_dir / "donghua" / "parsed").rglob("experiment.json")
    )
    c.ok(parsed_after == parsed_before and len(parsed_after) == 31,
         "解析 revision 目录数不变（31）", str(len(parsed_after)))
    c.ok(not _no_part_leftovers(data_dir), "无 .part/.tmp 残留")


# ------------------------------ ⑤ 内容变化 → 新 revision ------------------------------

def test_change_revision(c: Checker, tmp: Path) -> None:
    c.section("⑤ 文件内容变更 → 新 revision 且旧文件/旧 revision 保留")
    if not SAMPLE_ROOT.is_dir():
        print("  SKIP  本地样本目录不存在：%s" % SAMPLE_ROOT)
        return
    src = tmp / "chg_src"
    exp_dir = _copy_sample_exp(src / "CHANGE" / "EXP-A")
    data_dir = tmp / "chg_data"
    args = ["--source", "local", "--root", str(src),
            "--data-dir", str(data_dir), "--skip-stability"]
    r1 = _run_cli(args, tmp)
    c.ok(r1.returncode == 0, "首次同步 rc 0", "rc=%d %s" % (r1.returncode, r1.stderr))
    rows1 = _manifest_rows(data_dir)
    c.ok(len(rows1) == 1 and rows1[0]["status"] == "ready",
         "1 实验 ready", str(rows1))
    exp_id = rows1[0]["experiment_id"]
    rev1 = rows1[0]["revision_id"]
    raw_dir = data_dir / "donghua" / "raw" / "CHANGE" / "EXP-A"
    mtimes1 = _raw_mtimes(data_dir)
    dat_src = exp_dir / "6.dat"
    original = dat_src.read_bytes()
    with open(dat_src, "ab") as fh:
        fh.write(b"\x00" * 16)
    now = time.time()
    os.utime(dat_src, (now + 5, now + 5))

    r2 = _run_cli(args, tmp)
    c.ok(r2.returncode == 0, "变更后同步 rc 0", "rc=%d %s" % (r2.returncode, r2.stderr))
    c.ok(
        re.search(r"scanned=3 new=0 updated=1 failed=0 parsed=1", r2.stdout) is not None,
        "增量检测 updated=1 parsed=1", r2.stdout.strip(),
    )
    rows2 = _manifest_rows(data_dir)
    c.ok(len(rows2) == 1 and rows2[0]["revision_id"] != rev1,
         "触发新 revision", "%s -> %s" % (rev1, rows2[0]["revision_id"]))
    rev2 = rows2[0]["revision_id"]
    parsed_dirs = sorted(
        p.name for p in (data_dir / "donghua" / "parsed" / exp_id).iterdir() if p.is_dir())
    c.ok(len(parsed_dirs) == 2 and rev1 in parsed_dirs and rev2 in parsed_dirs,
         "新旧 revision 共存（2 个目录）", str(parsed_dirs))
    c.ok(raw_dir.joinpath("6.dat").read_bytes() == dat_src.read_bytes(),
         "raw 中变更文件已更新为新内容")
    mtimes2 = _raw_mtimes(data_dir)
    c.ok(mtimes2["CHANGE/EXP-A/6.dat"] != mtimes1["CHANGE/EXP-A/6.dat"],
         "变更文件 raw mtime 更新")
    unchanged_rel = next(
        k for k in mtimes1 if k.endswith(".dhsln"))
    c.ok(mtimes2[unchanged_rel] == mtimes1[unchanged_rel],
         "未变化的 .dhsln 不被重写（mtime 保持）")
    exp_now = S.get_experiment(data_dir, exp_id)
    c.ok(isinstance(exp_now, dict) and exp_now["revision_id"] == rev2
         and (exp_now.get("provenance") or {}).get("supersedes_revision") == rev1,
         "current 指向新 revision 且 supersedes 指向旧 revision")
    c.ok(original != dat_src.read_bytes(), "测试夹具源文件确实变化")


# ------------------------------ ⑥ 稳定门 ------------------------------

def test_stability(c: Checker, tmp: Path) -> None:
    c.section("⑥ 稳定门：首次见记候选 / 变化中 provisional / 间隔≥45s 才解析")
    if not SAMPLE_ROOT.is_dir():
        print("  SKIP  本地样本目录不存在：%s" % SAMPLE_ROOT)
        return
    src = tmp / "stab_src"
    exp_dir = _copy_sample_exp(src / "STAB" / "EXP-1")
    data_dir = tmp / "stab_data"
    rel = "STAB/EXP-1"
    base_args = ["--source", "local", "--root", str(src),
                 "--data-dir", str(data_dir), "--stability-s", "45"]

    r1 = _run_cli(base_args, tmp)
    c.ok(r1.returncode == 0 and "parsed=0 provisional=0" in r1.stdout,
         "首次见：只记候选，不解析", r1.stdout.strip())
    s1 = _state(data_dir)
    c.ok(rel in (s1.get("candidates") or {}), "candidates 记录实验目录")
    c.ok(not (data_dir / "donghua" / "manifest.jsonl").exists()
         and not (data_dir / "donghua" / "parsed").exists(),
         "首次见不写 manifest/parsed")

    r2 = _run_cli(base_args, tmp)
    c.ok(r2.returncode == 0 and "parsed=0 provisional=1" in r2.stdout,
         "间隔 <45s 未变 → provisional（未达稳定门）", r2.stdout.strip())
    rows2 = _manifest_rows(data_dir)
    c.ok(len(rows2) == 1 and rows2[0]["status"] == "provisional",
         "manifest 状态 provisional", str(rows2))
    rev_p = rows2[0]["revision_id"]

    state_path = data_dir / "donghua" / "state" / "sync.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    _rewind_candidate(state, rel, 60)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r3 = _run_cli(base_args, tmp)
    c.ok(r3.returncode == 0 and "parsed=1 provisional=0" in r3.stdout,
         "间隔 ≥45s 且未变 → 稳定解析", r3.stdout.strip())
    rows3 = _manifest_rows(data_dir)
    c.ok(len(rows3) == 1 and rows3[0]["status"] == "ready"
         and rows3[0]["revision_id"] != rev_p,
         "稳定后 ready 新 revision", str(rows3))
    exp_id = rows3[0]["experiment_id"]
    rev_ready = rows3[0]["revision_id"]
    exp_meta = S.get_experiment(data_dir, exp_id)
    c.ok((exp_meta.get("provenance") or {}).get("supersedes_revision") == rev_p,
         "稳定 revision supersedes provisional")

    # 持续变化 → provisional
    dat_src = exp_dir / "6.dat"
    with open(dat_src, "ab") as fh:
        fh.write(b"\x00" * 24)
    now = time.time()
    os.utime(dat_src, (now + 10, now + 10))
    r4 = _run_cli(base_args, tmp)
    c.ok(r4.returncode == 0 and "parsed=0 provisional=1" in r4.stdout,
         "文件变化 → provisional", r4.stdout.strip())
    rows4 = _manifest_rows(data_dir)
    c.ok(rows4[0]["status"] == "provisional" and rows4[0]["revision_id"] != rev_ready,
         "变化中状态 provisional 且 revision 变化", str(rows4))
    rev_p2 = rows4[0]["revision_id"]
    revisions = sorted(p.name for p in (data_dir / "donghua" / "parsed" / exp_id).iterdir()
                       if p.is_dir())
    c.ok(len(revisions) == 3, "解析 revision 目录 3 个（provisional/ready/provisional）",
         str(revisions))

    r5 = _run_cli(base_args, tmp)
    c.ok(r5.returncode == 0 and "parsed=0 provisional=0" in r5.stdout,
         "未变但未满 45s：不重复解析", r5.stdout.strip())
    rows5 = _manifest_rows(data_dir)
    c.ok(rows5[0]["status"] == "provisional" and rows5[0]["revision_id"] == rev_p2,
         "保持 provisional 不产生新 revision")

    state = json.loads(state_path.read_text(encoding="utf-8"))
    _rewind_candidate(state, rel, 60)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r6 = _run_cli(base_args, tmp)
    rows6 = _manifest_rows(data_dir)
    c.ok(r6.returncode == 0 and "parsed=1 provisional=0" in r6.stdout
         and rows6[0]["status"] == "ready",
         "再次满足稳定门后转 ready", "%s %s" % (r6.stdout.strip(), rows6[0]["status"]))
    revisions6 = sorted(p.name for p in (data_dir / "donghua" / "parsed" / exp_id).iterdir()
                        if p.is_dir())
    c.ok(len(revisions6) == 4, "最终 4 个 revision 目录", str(len(revisions6)))


# ------------------------------ ⑦ 失败保留旧数据 ------------------------------

def test_failure_preserves(c: Checker, tmp: Path) -> None:
    c.section("⑦ 单文件失败/校验失败/解析失败/列源失败：退出码 4 且保留旧数据")
    if not SAMPLE_ROOT.is_dir():
        print("  SKIP  本地样本目录不存在：%s" % SAMPLE_ROOT)
        return
    src = tmp / "fail_src"
    exp_dir = _copy_sample_exp(src / "FAIL" / "EXP-A")
    data_dir = tmp / "fail_data"
    args = ["--source", "local", "--root", str(src),
            "--data-dir", str(data_dir), "--skip-stability"]
    r0 = _run_cli(args, tmp)
    c.ok(r0.returncode == 0, "基线同步 rc 0", "rc=%d %s" % (r0.returncode, r0.stderr))
    manifest_path = data_dir / "donghua" / "manifest.jsonl"
    manifest_before = manifest_path.read_bytes()
    state_before = _state(data_dir)
    raw_dat = data_dir / "donghua" / "raw" / "FAIL" / "EXP-A" / "6.dat"
    raw_before = raw_dat.read_bytes()
    raw_mtime_before = raw_dat.stat().st_mtime_ns
    old_files = state_before["files"]

    # 改源文件，使下一轮需要重新拉取
    dat_src = exp_dir / "6.dat"
    with open(dat_src, "ab") as fh:
        fh.write(b"\x00" * 8)
    now = time.time()
    os.utime(dat_src, (now + 5, now + 5))

    # 注入读取失败（in-process main，隔离 logs/config）
    orig_logs = dh_sync.paths.LOGS_DIR
    orig_config = dh_sync.paths.CONFIG_DIR
    orig_copy = dh_sync._copy_local_file
    dh_sync.paths.LOGS_DIR = tmp / "fail_logs"
    dh_sync.paths.CONFIG_DIR = tmp / "fail_config"
    try:
        def failing_copy(src_path, dest_part, expected_size):
            if Path(src_path).name == "6.dat":
                raise OSError("模拟读失败")
            return orig_copy(src_path, dest_part, expected_size)

        dh_sync._copy_local_file = failing_copy
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dh_sync.main(args)
        c.ok(rc == 4, "单文件读取失败 → 退出码 4", "rc=%s %s" % (rc, err.getvalue()))
        s1 = _state(data_dir)
        c.ok(
            isinstance(s1.get("errors"), list) and s1["errors"]
            and any("6.dat" in str(e) and "模拟读失败" in str(e) for e in s1["errors"]),
            "errors 记录失败文件与原因", str(s1.get("errors")),
        )
        c.ok(s1.get("last_ok_at") == state_before.get("last_ok_at"),
             "失败时 last_ok_at 保持上次成功时间")
        c.ok(s1.get("files", {}).get("FAIL/EXP-A/6.dat") == old_files.get("FAIL/EXP-A/6.dat"),
             "失败文件的 state 记录保持旧值")
        c.ok(raw_dat.read_bytes() == raw_before
             and raw_dat.stat().st_mtime_ns == raw_mtime_before,
             "旧 raw 文件未被破坏/重写")
        c.ok(manifest_path.read_bytes() == manifest_before, "旧 manifest 保持不变")
        c.ok(not _no_part_leftovers(data_dir), "失败不残留 .part 临时文件")
        c.ok(not (data_dir / "donghua" / "state" / "sync.lock").exists(),
             "失败后锁已清理")

        # 校验失败（写出的临时文件大小不符）
        def short_copy(src_path, dest_part, expected_size):
            dest_part.parent.mkdir(parents=True, exist_ok=True)
            dest_part.write_bytes(b"0123456789")
            return 10, hashlib.sha1(b"0123456789").hexdigest()

        dh_sync._copy_local_file = short_copy
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc2 = dh_sync.main(args)
        c.ok(rc2 == 4, "大小校验失败 → 退出码 4", "rc=%s %s" % (rc2, err.getvalue()))
        s2 = _state(data_dir)
        c.ok(
            any("大小校验失败" in str(e) for e in s2.get("errors") or []),
            "errors 记录大小校验失败", str(s2.get("errors")),
        )
        c.ok(raw_dat.read_bytes() == raw_before
             and manifest_path.read_bytes() == manifest_before,
             "校验失败保留旧 raw / 旧 manifest")
        c.ok(not _no_part_leftovers(data_dir), "校验失败清理 .part")
        dh_sync._copy_local_file = orig_copy

        # 解析失败（--force 触发，模拟 build_experiment 抛错）
        orig_build = dh_sync.donghua_parse.build_experiment

        def failing_build(*args_, **kwargs):
            raise RuntimeError("模拟解析失败")

        dh_sync.donghua_parse.build_experiment = failing_build
        try:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc3 = dh_sync.main(args + ["--force"])
            c.ok(rc3 == 4, "解析失败 → 退出码 4", "rc=%s %s" % (rc3, err.getvalue()))
            s3 = _state(data_dir)
            c.ok(
                any("parse FAIL/EXP-A" in str(e) and "模拟解析失败" in str(e)
                    for e in s3.get("errors") or []),
                "errors 记录解析失败", str(s3.get("errors")),
            )
            c.ok(manifest_path.read_bytes() == manifest_before,
                 "解析失败保留旧 manifest")
        finally:
            dh_sync.donghua_parse.build_experiment = orig_build
    finally:
        dh_sync._copy_local_file = orig_copy
        dh_sync.paths.LOGS_DIR = orig_logs
        dh_sync.paths.CONFIG_DIR = orig_config

    # 列源失败（模拟 ssh 不可达）保留旧 state
    ssh_data = tmp / "ssh_fail_data"
    ssh_state_path = ssh_data / "donghua" / "state" / "sync.json"
    ssh_state_path.parent.mkdir(parents=True, exist_ok=True)
    old_ssh_state = {
        "last_scan_at": "2026-12-27T00:00:00+08:00",
        "last_ok_at": "2026-12-27T00:00:00+08:00",
        "remote_root": "D:\\测试数据\\HK",
        "files": {"a/b.dat": {"size": 1, "mtime": 1, "sha1": "x", "fetched_at": "t"}},
        "errors": [],
    }
    ssh_state_path.write_text(json.dumps(old_ssh_state, ensure_ascii=False), encoding="utf-8")
    ssh_cfg = {
        "enabled": True, "source": "ssh", "root": "D:\\测试数据\\HK",
        "remote_root": "D:\\测试数据\\HK", "ssh_host": "192.0.2.10",
        "ssh_port": 22, "ssh_user": "dhbox", "ssh_key": "~/.ssh/id_rsa_pc",
        "include_suffixes": [".dhsln", ".dat", ".txt"],
        "exclude_dirs": ["Projects"], "stability_s": 45,
        "poll_timeout_s": 30, "log_level": "INFO",
    }
    orig_list_ssh = dh_sync._list_ssh
    try:
        def failing_list(cfg):
            raise RuntimeError("ssh 模拟不可达")

        dh_sync._list_ssh = failing_list
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc4, summary4 = dh_sync.run_sync(
                ssh_cfg, data_dir=ssh_data,
                log_path=tmp / "ssh_fail_logs" / "dh_sync.log")
        c.ok(rc4 == 4 and summary4.get("errors")
             and str(summary4["errors"][0]).startswith("list:"),
             "ssh 列源失败 → rc 4 + list 错误", str(summary4.get("errors")))
        s4 = _state(ssh_data)
        c.ok(s4.get("last_ok_at") == old_ssh_state["last_ok_at"]
             and s4.get("files") == old_ssh_state["files"]
             and s4.get("errors"),
             "列源失败保留旧 last_ok_at / files 并记录 errors", str(s4))
    finally:
        dh_sync._list_ssh = orig_list_ssh


# ------------------------------ main ------------------------------

def main() -> int:
    c = Checker()
    snapshot_before = _runtime_data_snapshot()
    with tempfile.TemporaryDirectory(prefix="dh_sync_selftest_") as td:
        tmp = Path(td)
        test_static(c)
        test_sftp_remote_paths(c, tmp)
        test_config(c, tmp)
        test_lock_and_dry_run(c, tmp)
        test_full_sample(c, tmp)
        test_change_revision(c, tmp)
        test_stability(c, tmp)
        test_failure_preserves(c, tmp)
    c.section("⑧ 临时目录隔离 / 无 runtime/data 污染")
    snapshot_after = _runtime_data_snapshot()
    c.ok(snapshot_after == snapshot_before,
         "全部测试未在仓库 runtime/data 产生/修改文件",
         "%r -> %r" % (snapshot_before, snapshot_after))
    c.ok(not (ROOT / "config" / "donghua_sync.json").exists(),
         "未写入真实 config/donghua_sync.json（测试仅用临时配置）")
    return c.report()


if __name__ == "__main__":
    sys.exit(main())
