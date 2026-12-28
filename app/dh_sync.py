#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华数据源同步拉取（W1，纯标准库；只读源，不解析数据、不写远端）。

职责（00 §2.4 / 修改方案 §5.1.1）：
  * 按配置从采集 PC（SSH 只读）或本地目录收集 ``.dhsln`` / ``.dat`` / ``.txt``；
  * 只收与 ``.dhsln`` 或非空 ``.dat`` 同目录的 ``.txt``（过滤软件配置目录）；
  * 增量比对（源 size/mtime + 本地 raw），变化时写 ``raw/<rel>.part`` → 校验
    size + sha1 → ``os.replace`` 原子落盘；内容未变的 raw 文件不重写；
  * 稳定门：连续两次扫描间隔 ≥ ``stability_s`` 且文件集合 + size/mtime 未变才
    调用 ``donghua_parse.build_experiment(..., stability_ok=True)``；仍在变化
    时产出/保持 ``provisional``；首次见只记候选不解析（除非 --skip-stability/
    --force）；
  * 状态落 ``<data_dir>/donghua/state/sync.json``；锁 ``sync.lock``；
  * SSH 远端命令白名单固化在代码里：仅列目录 / 输出 JSON / sftp get 读取文件。

CLI 退出码：0 成功；2 配置错误；3 锁被占用；4 部分文件/解析/列出失败（保留旧数据）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import paths
    import donghua_parse as donghua_parse
except ImportError:  # 直接按脚本路径加载时的兜底
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import paths  # type: ignore
    import donghua_parse as donghua_parse  # type: ignore

TZ_OFFSET = timezone(timedelta(hours=8))
SCHEMA_VERSION = "donghua-sync-state/1.0"
DEFAULT_CONFIG_NAME = "donghua_sync.json"
DEFAULT_INCLUDE_SUFFIXES = (".dhsln", ".dat", ".txt")
DEFAULT_EXCLUDE_DIRS = ("Projects",)
DEFAULT_STABILITY_S = 45
DEFAULT_POLL_TIMEOUT_S = 30
DEFAULT_LOG_LEVEL = "INFO"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_LOCK = 3
EXIT_PARTIAL = 4

# 远端只读命令白名单（仅列目录 / 输出 JSON / 读取文件）。
SSH_REMOTE_WHITELIST = ("Get-ChildItem", "ConvertTo-Json", "sftp get")

_SUFFIX_RE = re.compile(r"^\.[a-z0-9]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:_-]*$")
_USER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_CHUNK = 1024 * 1024


class ConfigError(Exception):
    """配置缺失 / 非法（退出码 2）。"""


class LockBusy(Exception):
    """同步锁被存活进程占用（退出码 3）。"""


# ------------------------------ 基础工具 ------------------------------

def _iso_now() -> str:
    return datetime.now(TZ_OFFSET).isoformat(timespec="seconds")


def _iso_to_epoch(text) -> float:
    try:
        value = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return 0.0
    if value.tzinfo is None:
        value = value.replace(tzinfo=TZ_OFFSET)
    return value.timestamp()


def _canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_rel(rel_path) -> str:
    """把相对路径规范为 ``/`` 分隔；拒绝绝对路径 / 盘符 / ``..``。"""
    if rel_path is None:
        raise ValueError("相对路径为空")
    text = str(rel_path).replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ValueError("相对路径非法（必须为相对路径）")
    parts = [part for part in text.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        raise ValueError("相对路径非法（含 . / ..）")
    return "/".join(parts)


def _read_json_file(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, TypeError):
        return None


def _write_json_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    tmp = path.with_name(".%s.tmp-%d-%s" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _one_line(value) -> str:
    return " ".join(str(value).split())


# ------------------------------ 配置 ------------------------------

def _read_config_file(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError("配置文件不存在：%s" % path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except OSError as exc:
        raise ConfigError("配置文件无法读取：%s（%s）" % (path, exc))
    except ValueError as exc:
        raise ConfigError("配置文件不是合法 JSON：%s（%s）" % (path, exc))
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是 JSON 对象：%s" % path)
    return raw


def _validate_suffixes(value) -> list:
    if not isinstance(value, list) or not value:
        raise ConfigError("include_suffixes 必须是非空字符串列表")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError("include_suffixes 元素必须是字符串")
        suffix = item.strip().lower()
        if not _SUFFIX_RE.match(suffix):
            raise ConfigError("include_suffixes 含非法后缀：%r" % (item,))
        if suffix not in out:
            out.append(suffix)
    return out


def _validate_exclude_dirs(value) -> list:
    if not isinstance(value, list):
        raise ConfigError("exclude_dirs 必须是字符串列表")
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError("exclude_dirs 元素必须是非空字符串")
        if "/" in item or "\\" in item:
            raise ConfigError("exclude_dirs 只能是目录名，不能含路径分隔符：%r" % (item,))
        name = item.strip()
        if name.casefold() not in [x.casefold() for x in out]:
            out.append(name)
    return out


def _normalize_config(raw: dict, *, cli_source=None, cli_root=None, cli_stability_s=None) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("配置必须是 JSON 对象")

    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("enabled 必须是 true/false")

    source = cli_source if cli_source is not None else raw.get("source")
    if source not in ("ssh", "local"):
        raise ConfigError("source 必须是 ssh 或 local（当前：%r）" % (source,))

    root_value = cli_root if cli_root is not None else raw.get("remote_root")
    if not isinstance(root_value, str) or not root_value.strip():
        raise ConfigError("remote_root / --root 不能为空")
    if "\x00" in root_value or "\n" in root_value or "\r" in root_value:
        raise ConfigError("remote_root / --root 含非法字符")
    root_value = root_value.strip()

    port = raw.get("ssh_port", 22)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ConfigError("ssh_port 必须是 1..65535 的整数")

    ssh_host = raw.get("ssh_host", "")
    ssh_user = raw.get("ssh_user", "")
    ssh_key = raw.get("ssh_key", "")
    if source == "ssh":
        if not isinstance(ssh_host, str) or not _HOST_RE.match(ssh_host.strip()):
            raise ConfigError("ssh_host 非法或缺省")
        if not isinstance(ssh_user, str) or not _USER_RE.match(ssh_user.strip()):
            raise ConfigError("ssh_user 非法或缺省")
        if not isinstance(ssh_key, str) or not ssh_key.strip():
            raise ConfigError("ssh_key 不能为空")
        if "\x00" in ssh_key or "\n" in ssh_key or "\r" in ssh_key:
            raise ConfigError("ssh_key 含非法字符")
        ssh_host = ssh_host.strip()
        ssh_user = ssh_user.strip()
        ssh_key = ssh_key.strip()
    else:
        if not isinstance(ssh_host, str):
            raise ConfigError("ssh_host 必须是字符串")
        if not isinstance(ssh_user, str):
            raise ConfigError("ssh_user 必须是字符串")
        if not isinstance(ssh_key, str):
            raise ConfigError("ssh_key 必须是字符串")
        ssh_host = ssh_host.strip()
        ssh_user = ssh_user.strip()
        ssh_key = ssh_key.strip()

    if "include_suffixes" in raw:
        suffixes = _validate_suffixes(raw.get("include_suffixes"))
    else:
        suffixes = list(DEFAULT_INCLUDE_SUFFIXES)

    if "exclude_dirs" in raw:
        exclude_dirs = _validate_exclude_dirs(raw.get("exclude_dirs"))
    else:
        exclude_dirs = list(DEFAULT_EXCLUDE_DIRS)

    stability_s = cli_stability_s if cli_stability_s is not None else raw.get("stability_s", DEFAULT_STABILITY_S)
    if isinstance(stability_s, bool) or not isinstance(stability_s, int) or stability_s < 0:
        raise ConfigError("stability_s 必须是非负整数")

    poll_timeout_s = raw.get("poll_timeout_s", DEFAULT_POLL_TIMEOUT_S)
    if isinstance(poll_timeout_s, bool) or not isinstance(poll_timeout_s, int) or poll_timeout_s <= 0:
        raise ConfigError("poll_timeout_s 必须是正整数")

    log_level = raw.get("log_level", DEFAULT_LOG_LEVEL)
    if not isinstance(log_level, str) or log_level.strip().upper() not in LOG_LEVELS:
        raise ConfigError("log_level 非法：%r" % (log_level,))

    return {
        "enabled": enabled,
        "source": source,
        "ssh_host": ssh_host,
        "ssh_port": port,
        "ssh_user": ssh_user,
        "ssh_key": ssh_key,
        "remote_root": root_value,
        "root": root_value,
        "include_suffixes": suffixes,
        "exclude_dirs": exclude_dirs,
        "stability_s": int(stability_s),
        "poll_timeout_s": int(poll_timeout_s),
        "log_level": log_level.strip().upper(),
    }


def _resolve_config(args) -> dict:
    if args.config is not None:
        config_path = Path(args.config).expanduser()
        raw = _read_config_file(config_path)
    else:
        config_path = Path(paths.CONFIG_DIR) / DEFAULT_CONFIG_NAME
        if config_path.is_file():
            raw = _read_config_file(config_path)
        elif args.source == "local" and args.root:
            # 本地离线验证：无 config/donghua_sync.json 时，完整 CLI 参数即可运行。
            raw = {
                "enabled": True,
                "source": "local",
                "remote_root": args.root,
                "include_suffixes": list(DEFAULT_INCLUDE_SUFFIXES),
                "exclude_dirs": list(DEFAULT_EXCLUDE_DIRS),
                "stability_s": DEFAULT_STABILITY_S,
                "poll_timeout_s": DEFAULT_POLL_TIMEOUT_S,
                "log_level": DEFAULT_LOG_LEVEL,
            }
        else:
            raise ConfigError(
                "找不到同步配置：%s（用 --config 指定；本地验证可用 --source local --root <目录>）"
                % config_path
            )
    return _normalize_config(
        raw,
        cli_source=args.source,
        cli_root=args.root,
        cli_stability_s=args.stability_s,
    )


# ------------------------------ 锁 ------------------------------

def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_lock_pid(lock_path: Path):
    data = _read_json_file(lock_path)
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if isinstance(pid, bool):
        return None
    if isinstance(pid, int):
        return pid
    try:
        return int(pid)
    except (TypeError, ValueError):
        return None


def _clear_stale_lock(lock_path: Path) -> bool:
    pid = _read_lock_pid(lock_path)
    if pid is not None and _pid_alive(pid):
        return False
    try:
        lock_path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _acquire_lock(lock_path: Path) -> None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"pid": os.getpid(), "started_at": _iso_now()}, ensure_ascii=False
    ) + "\n"
    for _ in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            if _clear_stale_lock(lock_path):
                continue
            raise LockBusy(str(lock_path))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        return
    raise LockBusy(str(lock_path))


def _release_lock(lock_path: Path) -> None:
    if _read_lock_pid(lock_path) == os.getpid():
        try:
            lock_path.unlink()
        except OSError:
            pass


# ------------------------------ 源清单 ------------------------------

def _effective_excludes(cfg: dict) -> set:
    names = {str(item).casefold() for item in cfg.get("exclude_dirs") or []}
    # Projects 为固定排除项（与 A2 discover_experiments 口径一致）
    names.add("projects")
    names.add("__pycache__")
    return names


def _walk_local(root_path: Path, include_suffixes: list) -> dict:
    root = Path(root_path)
    if not root.is_dir():
        raise RuntimeError("本地源目录不存在或不是目录：%s" % root)
    suffixes = {suffix.lower() for suffix in include_suffixes}
    entries = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d != "__pycache__"
        )
        current = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            if Path(name).suffix.lower() not in suffixes:
                continue
            full = current / name
            try:
                if not full.is_file():
                    continue
                stat = full.stat()
            except OSError:
                continue
            rel = _normalize_rel(full.relative_to(root).as_posix())
            entries[rel] = {"size": int(stat.st_size), "mtime": int(round(stat.st_mtime))}
    return entries


def _filter_entries(entries: dict, cfg: dict) -> dict:
    """统一筛选：排除目录、隐藏目录/文件；``.txt`` 只收与实验文件同目录的。"""
    suffixes = {suffix.lower() for suffix in cfg["include_suffixes"]}
    excludes = _effective_excludes(cfg)
    parsed = []
    for rel_raw, meta in entries.items():
        try:
            rel = _normalize_rel(rel_raw)
        except ValueError:
            continue
        parts = rel.split("/")
        if any(part.startswith(".") or part.casefold() in excludes for part in parts):
            continue
        suffix = Path(parts[-1]).suffix.lower()
        if suffix not in suffixes:
            continue
        try:
            size = int(meta.get("size") or 0)
            mtime = int(meta.get("mtime") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        parsed.append((rel, parts, suffix, size, mtime))

    exp_dirs = set()
    for rel, parts, suffix, size, _mtime in parsed:
        parent = "/".join(parts[:-1])
        if suffix == ".dhsln" or (suffix == ".dat" and size > 0):
            exp_dirs.add(parent)

    selected = {}
    for rel, parts, suffix, size, mtime in parsed:
        parent = "/".join(parts[:-1])
        if parent not in exp_dirs:
            continue
        selected[rel] = {"size": size, "mtime": mtime}
    return selected


# ------------------------------ SSH 只读 ------------------------------

def _ssh_target(cfg: dict) -> str:
    # host/user 已通过字符集校验（无 shell 元字符）；shlex.quote 再作防御性引用。
    return shlex.quote("%s@%s" % (cfg["ssh_user"], cfg["ssh_host"]))


def _ssh_key_path(cfg: dict) -> str:
    return str(Path(cfg["ssh_key"]).expanduser())


def _ssh_base_args(cfg: dict) -> list:
    return [
        "ssh",
        "-i", _ssh_key_path(cfg),
        "-p", str(cfg["ssh_port"]),
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=%d" % int(cfg["poll_timeout_s"]),
        _ssh_target(cfg),
    ]


def _sftp_base_args(cfg: dict) -> list:
    return [
        "sftp",
        "-i", _ssh_key_path(cfg),
        "-P", str(cfg["ssh_port"]),
        "-o", "BatchMode=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=%d" % int(cfg["poll_timeout_s"]),
        "-b", "-",
        _ssh_target(cfg),
    ]


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _build_remote_list_command(remote_root: str, include_suffixes: list) -> str:
    exts = ",".join("'" + suffix.lower() + "'" for suffix in include_suffixes)
    ps = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Get-ChildItem -LiteralPath %s -Recurse -File -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Extension -in %s } | "
        "ForEach-Object { [pscustomobject]@{ p = $_.FullName; s = $_.Length; "
        "t = [int64]($_.LastWriteTimeUtc - [datetime]'1970-01-01').TotalSeconds } } | "
        "ConvertTo-Json -Compress"
    ) % (_ps_quote(remote_root), exts)
    return 'powershell -NoProfile -NonInteractive -Command "' + ps.replace('"', '\\"') + '"'


def _quote_sftp_path(value: str) -> str:
    return '"' + str(value).replace('"', '\\"') + '"'


def _build_sftp_batch_get(remote_path: str, local_path: str) -> bytes:
    line = "get %s %s\n" % (_quote_sftp_path(remote_path), _quote_sftp_path(local_path))
    return line.encode("utf-8")


def _remote_posix_root(remote_root: str) -> str:
    """清单匹配用的 posix 根路径（Windows 盘符保持 ``D:/...`` 形式）。"""
    return remote_root.replace("\\", "/").rstrip("/")


def _sftp_remote_path(remote_root: str, rel: str = "") -> str:
    """sftp 远端路径：Windows 盘符路径补前导 ``/``（OpenSSH sftp 视盘符为相对家目录）。

    ``D:\\测试数据\\HK`` → ``/D:/测试数据/HK/<rel>``；POSIX 绝对路径与相对路径保持原样。
    """
    root = _remote_posix_root(remote_root)
    if re.match(r"^[A-Za-z]:", root):
        root = "/" + root
    if not rel:
        return root
    return root.rstrip("/") + "/" + str(rel).lstrip("/")


def _list_ssh(cfg: dict) -> dict:
    remote_root = cfg["root"]
    command = _build_remote_list_command(remote_root, cfg["include_suffixes"])
    args = _ssh_base_args(cfg) + [command]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            timeout=max(60, int(cfg["poll_timeout_s"]) * 4),
        )
    except Exception as exc:
        raise RuntimeError("ssh 列目录异常：%s" % exc)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError("ssh 列目录失败（rc=%d）：%s" % (proc.returncode, stderr[:300]))
    text = proc.stdout.decode("utf-8", "replace").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RuntimeError("ssh 列目录输出无法解析：%s" % exc)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise RuntimeError("ssh 列目录输出结构异常")

    root_norm = _remote_posix_root(remote_root)
    root_prefix = root_norm.lower() + "/"
    entries = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        full = str(item.get("p") or "").replace("\\", "/")
        if not full.lower().startswith(root_prefix):
            continue
        rel_raw = full[len(root_prefix):]
        try:
            rel = _normalize_rel(rel_raw)
        except ValueError:
            continue
        try:
            size = int(item.get("s") or 0)
            mtime = int(item.get("t") or 0)
        except (TypeError, ValueError):
            continue
        entries[rel] = {"size": size, "mtime": mtime}
    return entries


# ------------------------------ 拉取与校验 ------------------------------

def _copy_local_file(src: Path, dest_part: Path, expected_size: int) -> tuple:
    try:
        st_before = src.stat()
    except OSError as exc:
        raise OSError("读取源文件失败：%s" % exc)
    if st_before.st_size != expected_size:
        raise OSError(
            "源文件大小与扫描不一致（期望 %d，实际 %d）" % (expected_size, st_before.st_size)
        )
    dest_part.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1()
    written = 0
    try:
        with open(src, "rb") as fin, open(dest_part, "wb") as fout:
            while True:
                chunk = fin.read(_CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                digest.update(chunk)
                written += len(chunk)
            fout.flush()
            try:
                os.fsync(fout.fileno())
            except OSError:
                pass
    except OSError as exc:
        raise OSError("复制源文件失败：%s" % exc)
    try:
        st_after = src.stat()
    except OSError as exc:
        raise OSError("复制后读取源文件状态失败：%s" % exc)
    if st_after.st_size != st_before.st_size or int(st_after.st_mtime) != int(st_before.st_mtime):
        raise OSError("源文件在复制过程中发生变化")
    return written, digest.hexdigest()


def _fetch_ssh_file(cfg: dict, rel: str, dest_part: Path, expected_size: int) -> tuple:
    remote_path = _sftp_remote_path(cfg["root"], rel)
    dest_part.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dest_part.exists():
            dest_part.unlink()
    except OSError:
        pass
    batch = _build_sftp_batch_get(remote_path, dest_part.as_posix())
    args = _sftp_base_args(cfg)
    try:
        proc = subprocess.run(
            args,
            input=batch,
            capture_output=True,
            timeout=max(120, int(cfg["poll_timeout_s"]) * 10),
        )
    except Exception as exc:
        raise RuntimeError("sftp 读取异常：%s" % exc)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError("sftp 读取失败（rc=%d）：%s" % (proc.returncode, stderr[:300]))
    if not dest_part.is_file():
        raise RuntimeError("sftp 未产出临时文件")
    return dest_part.stat().st_size, _sha1_file(dest_part)


def _verify_part(part_path: Path, expected_size: int, copy_size=None, copy_sha1=None):
    try:
        actual_size = part_path.stat().st_size
    except OSError:
        return None, "临时文件缺失"
    if actual_size != expected_size or (copy_size is not None and int(copy_size) != expected_size):
        return None, "大小校验失败（期望 %d，实际 %d）" % (expected_size, actual_size)
    try:
        sha1 = _sha1_file(part_path)
    except OSError as exc:
        return None, "sha1 计算失败：%s" % exc
    if copy_sha1 is not None and sha1 != copy_sha1:
        return None, "sha1 复核不一致"
    return {"size": actual_size, "sha1": sha1}, None


def _fetch_one(cfg: dict, rel: str, src_entry: dict, raw_root: Path) -> dict:
    dest = raw_root / rel
    part = dest.with_name(dest.name + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    try:
        if part.exists():
            part.unlink()
    except OSError:
        pass
    try:
        if cfg["source"] == "local":
            src = Path(cfg["root"]).expanduser() / rel
            copy_size, copy_sha1 = _copy_local_file(src, part, int(src_entry["size"]))
        else:
            copy_size, copy_sha1 = _fetch_ssh_file(cfg, rel, part, int(src_entry["size"]))
        verified, reason = _verify_part(part, int(src_entry["size"]), copy_size, copy_sha1)
        if verified is None:
            raise RuntimeError(reason)
        os.replace(str(part), str(dest))
        return verified
    except Exception:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        raise


# ------------------------------ 状态 / 日志 ------------------------------

def _state_path(data_dir: Path) -> Path:
    return Path(data_dir) / "donghua" / "state" / "sync.json"


def _load_sync_state(path: Path) -> dict:
    data = _read_json_file(path)
    return data if isinstance(data, dict) else {}


def _append_log(path: Path, line: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line.rstrip("\n") + "\n")


def _summary_text(summary: dict) -> str:
    return (
        "source=%s scanned=%d new=%d updated=%d failed=%d parsed=%d provisional=%d errors=%d rc=%d"
        % (
            summary.get("source"),
            int(summary.get("scanned") or 0),
            int(summary.get("new") or 0),
            int(summary.get("updated") or 0),
            int(summary.get("failed") or 0),
            int(summary.get("parsed") or 0),
            int(summary.get("provisional") or 0),
            len(summary.get("errors") or []),
            int(summary.get("rc") or 0),
        )
    )


def _log_summary(log_path, summary: dict) -> None:
    if not log_path:
        return
    line = "[%s] %s" % (summary.get("at") or _iso_now(), _summary_text(summary))
    try:
        _append_log(Path(log_path), line)
    except OSError:
        pass


# ------------------------------ 稳定门辅助 ------------------------------

def _snapshot_for_experiment(rel_path: str, selected: dict):
    prefix = rel_path + "/"
    files = []
    for rel in sorted(selected):
        if not rel.startswith(prefix):
            continue
        remainder = rel[len(prefix):]
        if "/" in remainder:
            continue
        info = selected[rel]
        files.append({
            "name": remainder,
            "size": int(info["size"]),
            "mtime": int(info["mtime"]),
        })
    if not files:
        return None
    files.sort(key=lambda item: item["name"])
    snapshot = hashlib.sha1(_canonical_json(files).encode("utf-8")).hexdigest()
    return files, snapshot


def _failed_under(rel_path: str, failed_rels: set) -> bool:
    prefix = rel_path + "/"
    for rel in failed_rels:
        if rel == rel_path or rel.startswith(prefix):
            return True
    return False


# ------------------------------ 单轮同步 ------------------------------

def _plan_fetches(selected: dict, prev_files: dict, raw_root: Path) -> list:
    plan = []
    for rel in sorted(selected):
        entry = selected[rel]
        old = prev_files.get(rel) if isinstance(prev_files, dict) else None
        kind = None
        if not isinstance(old, dict):
            kind = "new"
        else:
            try:
                old_size = int(old.get("size"))
                old_mtime = int(old.get("mtime"))
            except (TypeError, ValueError):
                old_size = old_mtime = None
            if old_size != int(entry["size"]) or old_mtime != int(entry["mtime"]):
                kind = "updated"
            else:
                local_raw = raw_root / rel
                try:
                    if not local_raw.is_file() or local_raw.stat().st_size != int(entry["size"]):
                        kind = "updated"
                except OSError:
                    kind = "updated"
        if kind:
            plan.append((rel, kind))
    return plan


def run_sync(cfg: dict, *, data_dir, dry_run: bool = False,
             skip_stability: bool = False, force: bool = False, log_path=None):
    """执行一轮同步；返回 ``(exit_code, summary)``（不抛常规错误）。"""
    data_dir = Path(data_dir)
    donghua_dir = data_dir / "donghua"
    raw_root = donghua_dir / "raw"
    state_path = _state_path(data_dir)
    prev_state = _load_sync_state(state_path)
    prev_files = prev_state.get("files") if isinstance(prev_state.get("files"), dict) else {}
    prev_candidates = (
        prev_state.get("candidates") if isinstance(prev_state.get("candidates"), dict) else {}
    )
    now_iso = _iso_now()
    summary = {
        "at": now_iso,
        "source": cfg["source"],
        "root": cfg["root"],
        "scanned": 0,
        "new": 0,
        "updated": 0,
        "failed": 0,
        "parsed": 0,
        "provisional": 0,
        "errors": [],
        "rc": EXIT_OK,
        "dry_run": bool(dry_run),
    }

    # 1) 列源清单
    try:
        if cfg["source"] == "local":
            raw_entries = _walk_local(Path(cfg["root"]).expanduser(), cfg["include_suffixes"])
        else:
            raw_entries = _list_ssh(cfg)
    except Exception as exc:
        errors = ["list: %s" % _one_line(exc)]
        summary["errors"] = errors
        summary["failed"] = 1
        summary["rc"] = EXIT_PARTIAL
        if dry_run:
            return EXIT_PARTIAL, summary
        state = {
            "schema_version": SCHEMA_VERSION,
            "last_scan_at": now_iso,
            "last_ok_at": prev_state.get("last_ok_at"),
            "remote_root": cfg["root"],
            "source": cfg["source"],
            "files": prev_files,
            "errors": errors,
            "candidates": prev_candidates,
        }
        _write_json_atomic(state_path, state)
        _log_summary(log_path, summary)
        return EXIT_PARTIAL, summary

    selected = _filter_entries(raw_entries, cfg)
    summary["scanned"] = len(selected)
    plan = _plan_fetches(selected, prev_files, raw_root)
    summary["new"] = sum(1 for _, kind in plan if kind == "new")
    summary["updated"] = sum(1 for _, kind in plan if kind == "updated")

    if dry_run:
        print(
            "[dry-run] source=%s root=%s scanned=%d planned_new=%d planned_updated=%d"
            % (cfg["source"], cfg["root"], len(selected), summary["new"], summary["updated"])
        )
        for rel, kind in plan:
            print("[dry-run] would fetch %s %s (%d bytes)" % (
                kind.upper(), rel, int(selected[rel]["size"])))
        print("[dry-run] no files written")
        return EXIT_OK, summary

    # 2) 拉取（单文件失败记录并继续）
    errors = []
    failed_rels = set()
    new_files = dict(prev_files)
    for rel, _kind in plan:
        entry = selected[rel]
        try:
            verified = _fetch_one(cfg, rel, entry, raw_root)
        except Exception as exc:
            failed_rels.add(rel)
            errors.append("%s: %s" % (rel, _one_line(exc)))
            summary["failed"] += 1
            continue
        new_files[rel] = {
            "size": int(entry["size"]),
            "mtime": int(entry["mtime"]),
            "sha1": verified["sha1"],
            "fetched_at": _iso_now(),
        }

    # 3) 稳定门 + 触发解析
    experiments = donghua_parse.discover_experiments(raw_root) if raw_root.is_dir() else []
    candidates = dict(prev_candidates)
    parsed_count = 0
    provisional_count = 0
    now_epoch = time.time()
    stability_s = max(0, int(cfg["stability_s"]))
    for item in experiments:
        rel_path = item["rel_path"]
        experiment_dir = item["experiment_dir"]
        if _failed_under(rel_path, failed_rels):
            # 该实验有文件拉取失败：保留旧 raw / 旧索引，不推进候选
            continue
        snap = _snapshot_for_experiment(rel_path, selected)
        if snap is None:
            continue
        snap_files, snap_hash = snap
        prev_cand = candidates.get(rel_path)
        first_seen = not isinstance(prev_cand, dict)
        changed = False
        if first_seen:
            cand = {
                "snapshot": snap_hash,
                "files": snap_files,
                "first_seen_at": now_iso,
                "last_seen_at": now_iso,
                "last_change_at": now_iso,
                "stable_at": None,
                "parsed_snapshot": None,
                "provisional_snapshot": None,
            }
        else:
            cand = dict(prev_cand)
            cand["last_seen_at"] = now_iso
            if cand.get("snapshot") != snap_hash:
                changed = True
                cand["snapshot"] = snap_hash
                cand["files"] = snap_files
                cand["last_change_at"] = now_iso
                cand["stable_at"] = None
                cand["parsed_snapshot"] = None
                cand["provisional_snapshot"] = None
        candidates[rel_path] = cand

        elapsed = now_epoch - _iso_to_epoch(cand.get("last_change_at") or now_iso)
        should_parse = False
        stability_ok = True
        mode = None
        if skip_stability or force:
            stability_ok = True
            if force or first_seen or changed or cand.get("parsed_snapshot") != snap_hash:
                should_parse = True
                mode = "stable"
        elif first_seen:
            # 首次见：只记候选，不解析
            should_parse = False
        elif changed:
            if cand.get("provisional_snapshot") != snap_hash:
                should_parse = True
                stability_ok = False
                mode = "provisional"
        elif elapsed >= stability_s:
            if cand.get("parsed_snapshot") != snap_hash:
                should_parse = True
                stability_ok = True
                mode = "stable"
        else:
            if (
                cand.get("parsed_snapshot") != snap_hash
                and cand.get("provisional_snapshot") != snap_hash
            ):
                should_parse = True
                stability_ok = False
                mode = "provisional"

        if not should_parse:
            continue
        try:
            donghua_parse.build_experiment(
                experiment_dir,
                rel_path=rel_path,
                data_dir=data_dir,
                synced_at=now_iso,
                stability_ok=stability_ok,
            )
        except Exception as exc:
            errors.append("parse %s: %s" % (rel_path, _one_line(exc)))
            summary["failed"] += 1
            continue
        if mode == "stable":
            parsed_count += 1
            cand["parsed_snapshot"] = snap_hash
            cand["stable_at"] = now_iso
            cand["provisional_snapshot"] = None
        else:
            provisional_count += 1
            cand["provisional_snapshot"] = snap_hash
        candidates[rel_path] = cand

    summary["parsed"] = parsed_count
    summary["provisional"] = provisional_count
    summary["errors"] = list(errors)
    summary["rc"] = EXIT_PARTIAL if errors else EXIT_OK

    # 若已有解析产物但 manifest 丢失，按契约用 A2 重建（不改写已存在的 manifest）
    manifest_path = donghua_dir / "manifest.jsonl"
    if not manifest_path.is_file() and (donghua_dir / "parsed").is_dir():
        try:
            donghua_parse.rebuild_manifest(data_dir)
        except Exception as exc:
            summary["errors"].append("manifest: %s" % _one_line(exc))
            summary["failed"] += 1
            summary["rc"] = EXIT_PARTIAL

    # 4) 写状态（失败不影响旧 files/candidates）
    state = {
        "schema_version": SCHEMA_VERSION,
        "last_scan_at": now_iso,
        "last_ok_at": now_iso if summary["rc"] == EXIT_OK else prev_state.get("last_ok_at"),
        "remote_root": cfg["root"],
        "source": cfg["source"],
        "files": new_files,
        "errors": list(summary["errors"]),
        "candidates": candidates,
    }
    try:
        _write_json_atomic(state_path, state)
    except OSError as exc:
        summary["errors"].append("state: %s" % _one_line(exc))
        summary["failed"] += 1
        summary["rc"] = EXIT_PARTIAL

    # 5) 日志（每轮一行摘要）
    _log_summary(log_path, summary)
    return summary["rc"], summary


# ------------------------------ 状态查询 ------------------------------

def _print_status(data_dir: Path) -> int:
    data_dir = Path(data_dir)
    state_path = _state_path(data_dir)
    state = _load_sync_state(state_path)
    if not state:
        print("[dh_sync] 尚无同步记录：%s" % state_path)
        return EXIT_OK
    files = state.get("files") if isinstance(state.get("files"), dict) else {}
    errors = state.get("errors") if isinstance(state.get("errors"), list) else []
    print(
        "[dh_sync] last_ok_at=%s last_scan_at=%s source=%s remote_root=%s files=%d errors=%d"
        % (
            state.get("last_ok_at"),
            state.get("last_scan_at"),
            state.get("source"),
            state.get("remote_root"),
            len(files),
            len(errors),
        )
    )
    for err in errors[:20]:
        print("[dh_sync] error: %s" % _one_line(err))
    if len(errors) > 20:
        print("[dh_sync] error: ... 还有 %d 条" % (len(errors) - 20))
    return EXIT_OK


# ------------------------------ CLI ------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dh_sync.py",
        description="东华数据源只读同步拉取（采集 PC SSH 只读 / 本地目录）",
    )
    parser.add_argument("--once", action="store_true", help="执行一轮同步（默认行为）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不落盘")
    parser.add_argument("--status", action="store_true", help="打印上次同步结果与错误摘要")
    parser.add_argument("--source", choices=("ssh", "local"), help="覆盖配置中的源类型")
    parser.add_argument("--root", help="覆盖本地源目录/远端根目录")
    parser.add_argument("--config", help="配置文件路径（默认 config/donghua_sync.json）")
    parser.add_argument("--data-dir", help="数据目录（默认 paths.DATA_DIR）")
    parser.add_argument("--stability-s", type=int, dest="stability_s", help="覆盖稳定门秒数")
    parser.add_argument("--skip-stability", action="store_true", help="跳过稳定门（本地验证用）")
    parser.add_argument("--force", action="store_true", help="强制解析全部实验（忽略稳定门）")
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else Path(paths.DATA_DIR)

    if args.status:
        return _print_status(data_dir)

    try:
        cfg = _resolve_config(args)
        if not cfg["enabled"]:
            print("[dh_sync] enabled=false，跳过本轮同步")
            return EXIT_OK
        if cfg["source"] == "local":
            root_path = Path(cfg["root"]).expanduser()
            if not root_path.is_dir():
                raise ConfigError("本地源目录不存在或不是目录：%s" % cfg["root"])
    except ConfigError as exc:
        print("[dh_sync] 配置错误：%s" % exc, file=sys.stderr)
        return EXIT_CONFIG

    lock_path = data_dir / "donghua" / "state" / "sync.lock"
    acquired = False
    if not args.dry_run:
        try:
            _acquire_lock(lock_path)
            acquired = True
        except LockBusy:
            print(
                "[dh_sync] 同步锁被占用：%s（另一轮同步正在运行）" % lock_path,
                file=sys.stderr,
            )
            return EXIT_LOCK

    try:
        log_path = None
        if not args.dry_run:
            log_path = Path(paths.LOGS_DIR) / "dh_sync.log"
        try:
            rc, summary = run_sync(
                cfg,
                data_dir=data_dir,
                dry_run=bool(args.dry_run),
                skip_stability=bool(args.skip_stability),
                force=bool(args.force),
                log_path=log_path,
            )
        except Exception as exc:
            message = _one_line(exc)
            print("[dh_sync] 同步异常：%s" % message, file=sys.stderr)
            if log_path is not None:
                try:
                    _append_log(
                        log_path,
                        "[%s] source=%s failed=1 errors=1 rc=%d error=%s"
                        % (_iso_now(), cfg["source"], EXIT_PARTIAL, message),
                    )
                except OSError:
                    pass
            return EXIT_PARTIAL
        if summary and not args.dry_run:
            print("[dh_sync] " + _summary_text(summary))
            for err in summary.get("errors") or []:
                print("[dh_sync] 错误：%s" % err, file=sys.stderr)
        elif summary and args.dry_run:
            for err in summary.get("errors") or []:
                print("[dh_sync] 错误：%s" % err, file=sys.stderr)
        return rc
    finally:
        if acquired:
            _release_lock(lock_path)


if __name__ == "__main__":
    raise SystemExit(main())
