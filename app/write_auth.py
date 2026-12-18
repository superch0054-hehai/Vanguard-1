#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""写操作认证（批次 7）：独立写 token + HMAC cookie + 同源证明。

## 为什么

除 `/mcp` 外，控制台所有写接口（控制/启停、报告、刷新、ASR、会话、东华代理
POST/DELETE）以及有副作用的 `GET /ai/ask`、`GET /ai/agent/health?deep=1`
都需要先解锁。写 token **独立于** `.mcp_token`，默认
`config/.console_write_token`（环境变量 `WRITE_TOKEN_FILE` 覆盖，导入时定型）。

## 红线

1. **fail-closed**：token 缺失 / 为空 / 不可读 / 非法 UTF-8 → `TokenUnavailable`；
   `read_token()` 返回空串、`check()` 一律 False；读/校验**绝不创建/修改文件**。
2. **token 不打印、不进日志、不进 HTML**：`describe()` 只报状态。
3. **常量时间比较**（`hmac.compare_digest`）。
4. 请求头 `X-Lab-Write-Token`；浏览器会话 cookie 名 `lab_write`，值 =
   `HMAC-SHA256(token, "console-write-session-v1")` 的 hex（**不存原始 token**），
   属性 `HttpOnly; SameSite=Strict; Path=/`。
5. cookie 必须带**同源证明**才通过：`Origin`/`Referer` 的 host == 请求 `Host`，
   或 `Sec-Fetch-Site: same-origin`；无同源证明的 cookie 请求拒绝。

用法：

    python3 write_auth.py            # 只看状态（不创建）
    python3 write_auth.py --ensure   # 没有就建一个（service.sh start 会自动做）
    python3 write_auth.py --status
"""
from __future__ import annotations

import hmac
import hashlib
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

import paths

# ★ 路径在导入时定型（与 mcp_auth 同一口径）：不同调用不能看到不同答案。
DEFAULT_TOKEN_FILE = paths.CONFIG_DIR / ".console_write_token"
_ENV_TOKEN_FILE = os.environ.get("WRITE_TOKEN_FILE", "").strip()
TOKEN_FILE = Path(_ENV_TOKEN_FILE).expanduser() if _ENV_TOKEN_FILE else DEFAULT_TOKEN_FILE

HEADER = "X-Lab-Write-Token"
COOKIE_NAME = "lab_write"
COOKIE_SALT = b"console-write-session-v1"
TOKEN_BYTES = 32


class TokenUnavailable(RuntimeError):
    """写 token 不可用（缺失 / 空 / 不可读 / 非法 UTF-8）→ fail-closed。"""


def _load_token() -> tuple[str, str]:
    """只读加载 token；返回 `(token, 失败原因)`。**绝不创建/修改文件**。"""
    try:
        raw = TOKEN_FILE.read_bytes()
    except FileNotFoundError:
        return "", "token 文件不存在"
    except OSError as exc:
        return "", f"token 文件不可读（{type(exc).__name__}）"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "", "token 文件不是合法 UTF-8"
    tok = text.strip()
    if not tok:
        return "", "token 文件为空"
    return tok, ""


def read_token() -> str:
    """读 token 文件；不可用时返回 `""`。**绝不创建/修改文件**。"""
    return _load_token()[0]


def require_token() -> str:
    """要求存在合法 token；否则抛 `TokenUnavailable`（fail-closed，无写副作用）。"""
    token, reason = _load_token()
    if not token:
        raise TokenUnavailable(f"写操作 token 不可用（fail-closed）：{reason}")
    return token


def _header(headers, name: str) -> str:
    """大小写不敏感地取一个头（取不到回空串；不认识的 headers 形状也不抛）。"""
    want = name.lower()
    try:
        items = list(headers.items())
    except (AttributeError, TypeError):
        return ""
    for k, v in items:
        if str(k).lower() == want:
            return str(v)
    return ""


def _cookie(headers, name: str) -> str:
    """从 Cookie 头里取一个 cookie 值（支持多个 cookie；取不到回空串）。"""
    raw = _header(headers, "Cookie")
    if not raw:
        return ""
    for part in raw.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == name:
            return v.strip().strip('"')
    return ""


def _url_host(value: str) -> str:
    try:
        return urlsplit(value).netloc.lower()
    except (ValueError, TypeError):
        return ""


def _same_origin(headers) -> bool:
    """cookie 的同源证明：Origin/Referer host == Host，或 Sec-Fetch-Site same-origin。"""
    host = _header(headers, "Host").strip().lower()
    if not host:
        return False
    origin = _header(headers, "Origin").strip()
    if origin:
        return _url_host(origin) == host
    referer = _header(headers, "Referer").strip()
    if referer:
        return _url_host(referer) == host
    return _header(headers, "Sec-Fetch-Site").strip().lower() == "same-origin"


def _eq(candidate: str, token: str) -> bool:
    """常量时间比较（bytes 比较，非 ASCII 头值不抛 TypeError）。"""
    try:
        return hmac.compare_digest(candidate.strip().encode("utf-8", "surrogateescape"),
                                   token.encode("utf-8"))
    except (UnicodeError, TypeError):
        return False


def session_value(token: str) -> str:
    """cookie 值：HMAC-SHA256(token, SALT) 的 hex（不暴露原始 token）。"""
    return hmac.new(token.encode("utf-8"), COOKIE_SALT, hashlib.sha256).hexdigest()


def cookie_header(token: str) -> str:
    """解锁成功时的 Set-Cookie 值（含强制属性）。"""
    return f"{COOKIE_NAME}={session_value(token)}; HttpOnly; SameSite=Strict; Path=/"


def clear_cookie_header() -> str:
    """锁定/清 cookie 的 Set-Cookie 值。"""
    return f"{COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"


def check_value(candidate: str) -> bool:
    """校验用户提交的原始口令（常量时间；token 不可用 ⇒ False）。"""
    try:
        token = require_token()
    except TokenUnavailable:
        return False
    if not isinstance(candidate, str) or not candidate:
        return False
    return _eq(candidate, token)


def check(headers) -> bool:
    """请求是否已通过写认证。token 不可用 ⇒ 一律 False（fail-closed）。

    接受：合法 `X-Lab-Write-Token` header，**或**合法 `lab_write` cookie +
    同源证明（Origin/Referer host == Host，或 Sec-Fetch-Site: same-origin）。
    """
    if headers is None:
        return False
    try:
        token = require_token()
    except TokenUnavailable:
        return False
    got = _header(headers, HEADER)
    if got and _eq(got, token):
        return True
    cv = _cookie(headers, COOKIE_NAME)
    if not cv:
        return False
    if not _same_origin(headers):
        return False
    exp = session_value(token)
    try:
        return hmac.compare_digest(cv.encode("ascii"), exp.encode("ascii"))
    except (UnicodeError, TypeError):
        return False


def ensure_token() -> str:
    """确保 token 文件存在并返回它。**只该由 service.sh / 运维显式调用**。

    已有非空 → 不重写；没有 → `O_EXCL` 0600 创建；空/坏文件 → 原子替换。
    """
    tok = read_token()
    if tok:
        return tok
    new = secrets.token_urlsafe(TOKEN_BYTES)
    try:
        fd = os.open(str(TOKEN_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        _atomic_write(TOKEN_FILE, new)
        return new
    try:
        os.write(fd, (new + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.chmod(str(TOKEN_FILE), 0o600)
    except OSError:
        pass
    return new


def _atomic_write(path: Path, text: str) -> None:
    """写临时文件 + `os.replace`：读者永远看不到半截内容。"""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text + "\n")
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(str(tmp), 0o600)
    except OSError:
        pass
    os.replace(str(tmp), str(path))


def describe() -> str:
    """一句话状态（**绝不带 token 本身**）—— 给 service.sh / 人看。"""
    token, reason = _load_token()
    if token:
        return (f"写操作 token：已启用（fail-closed：写操作需要 {HEADER} 或 /write 解锁；"
                f"{TOKEN_FILE}）")
    return (f"写操作 token：不可用（fail-closed：所有写操作拒绝；"
            f"{reason}；{TOKEN_FILE}）")


def main(argv: list[str] | None = None) -> int:
    ap_argv = list(sys.argv[1:] if argv is None else argv)
    if "--ensure" in ap_argv:
        try:
            ensure_token()
        except OSError as exc:
            print(f"建写 token 文件失败：{type(exc).__name__}: {exc}")
            return 2
    elif ap_argv and ap_argv[0] not in ("--status", "-s"):
        print("用法：python3 write_auth.py [--ensure|--status]")
        return 2
    print(describe())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
