#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCP 服务（`console.py` 的 `/mcp`）的**可选共享 token 鉴权**（P0-5）。

## 为什么需要它

`/mcp` 是 QwenPaw（别人的容器）**从网络里**连过来的（注册地址
`http://10.201.9.180:8091/mcp`），而 8091 绑 `0.0.0.0`、对同网段开放。
这一版工具表里只有只读查询，但"能不能调"完全取决于网络可达性 ——
同网段的任何一台机器都能直接 POST 一个 `tools/call`，在我们这边看起来和
"agent 调的"一模一样（审计里只有 User-Agent）。加一把**共享 token** 至少让
这件事变成"得先知道口令"。

## 三条设计取舍（改之前先读）

1. **fail-closed（失败关闭）。** token 文件缺失 / 为空 / 不可读 / 非法 UTF-8 时，
   `check()` 一律拒绝（不再"没有文件就开放"）。`service.sh start` 会先 ensure token
   再起控制台；回滚必须显式运维，不能靠"读不到就放行"。
2. **token 不打印、不进日志、不进 git。** 只看文件（0600）。所有对外文字只用
   "已启用 / fail-closed（不可用）"，**永远不出现 token 本身**（`describe()` /
   `mcp_sync` 的漂移信息也一样）。
3. **常量时间比较**（`hmac.compare_digest`），不用 `==`：共享口令逐字节比较
   会泄时间信息。

## 用法

```bash
python3 mcp_auth.py            # 只看状态（已启用 / fail-closed 不可用），不创建
python3 mcp_auth.py --ensure   # 没有就建一个（service.sh start 会自动做）
```

token 文件默认 `本目录/.mcp_token`，可用环境变量 `MCP_TOKEN_FILE` 覆盖
（测试用临时路径 —— **别在仓库里放真 token**）。
"""
import hmac
import os
import secrets
import sys
from pathlib import Path
import paths

# ★ 路径在**导入时**定型（不是每次读 env）：console / mcp_sync / service.sh 的那句
#   `python -c 'import mcp_auth; …'` 都由同一个 shell 起，环境一致；定型能让
#   "到底用的哪个文件"只有一个答案，而不是不同调用看到不同答案。
DEFAULT_TOKEN_FILE = paths.CONFIG_DIR / ".mcp_token"
_ENV_TOKEN_FILE = os.environ.get("MCP_TOKEN_FILE", "").strip()
TOKEN_FILE = Path(_ENV_TOKEN_FILE).expanduser() if _ENV_TOKEN_FILE else DEFAULT_TOKEN_FILE

HEADER = "X-Lab-Token"        # 客户端要带的头（mcp_sync 注册时写进 headers）
TOKEN_BYTES = 32              # secrets.token_urlsafe(32) ≈ 43 字符


class TokenUnavailable(RuntimeError):
    """token 不可用（缺失 / 空 / 不可读 / 非法 UTF-8）→ fail-closed。"""


def _load_token() -> tuple[str, str]:
    """只读加载 token；返回 `(token, 失败原因)`。**绝不创建/修改文件**。

    失败原因只描述类别（缺失/空/不可读/非法 UTF-8），不包含文件内容，
    避免把 token 或写到一半的原始字节带进日志/报错。
    """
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
    """读 token 文件；不可用时返回 `""`。**绝不在读的时候创建/修改文件**。"""
    return _load_token()[0]


def require_token() -> str:
    """要求存在合法 token；否则抛 `TokenUnavailable`（fail-closed，无写副作用）。"""
    token, reason = _load_token()
    if not token:
        raise TokenUnavailable(f"MCP 共享 token 不可用（fail-closed）：{reason}")
    return token


def check(headers) -> bool:
    """请求头是否通过。**token 不可用 ⇒ 一律 False（fail-closed）**。

    `headers` 可以是 `HTTPMessage`（`BaseHTTPRequestHandler.headers`），也可以是
    普通 dict —— 头名按 HTTP 规则**大小写不敏感**地取（`HTTPMessage` 本来就如此，
    普通 dict 也照同样规则，别让测试/工具因为键名大小写不同而误判）。
    """
    try:
        token = require_token()
    except TokenUnavailable:
        return False
    got = _header(headers, HEADER)
    if not got:
        return False
    # ★ 用 bytes 比较：万一客户端塞了非 ASCII 字节，`compare_digest(str, str)`
    #   会抛 TypeError（明文头是 latin-1/UTF-8 混合的），那时**应当判不通过**
    #   而不是把 500 抛到 MCP 客户端脸上。
    try:
        return hmac.compare_digest(got.strip().encode("utf-8", "surrogateescape"),
                                   token.encode("utf-8"))
    except (UnicodeError, TypeError):
        return False


def _header(headers, name: str) -> str:
    """大小写不敏感地取一个头（取不到回空串；`headers` 形状不认识也不抛）。"""
    want = name.lower()
    try:
        items = list(headers.items())
    except (AttributeError, TypeError):
        return ""
    for k, v in items:
        if str(k).lower() == want:
            return str(v)
    return ""


def ensure_token() -> str:
    """确保 token 文件存在并返回它。**只该由 service.sh 调用**（见 `read_token` 的说明）。

    * 已有非空 token → 直接返回（**不重写**：重写会悄悄换掉一份正在用的口令）。
    * 没有 → 生成 `secrets.token_urlsafe(32)` 并**独占创建**（`O_EXCL`）：
      两个进程同时启动时只有一个人能建，另一个读到同一份 token。若先各自生成、
      后写覆盖，先建的那份会瞬间失效（QwenPaw 侧就成了"配了个旧口令"）。
    * 文件在但读不出内容（空文件 / 上次写到一半被打断）→ 原子替换掉它：
      空文件等于"不可用"（fail-closed），替换不会让任何**有效的** token 失效。
    """
    tok = read_token()
    if tok:
        return tok
    new = secrets.token_urlsafe(TOKEN_BYTES)
    try:
        # 0600：只有属主能读。Windows 上 os.open 的 mode 被忽略（chmod 也只影响
        # 只读位），但那里不是部署目标 —— 盒子是 Debian。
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
        # umask 可能削弱创建时的 0600（os.open 的 mode 会被 umask 抹），再补一刀。
        os.chmod(str(TOKEN_FILE), 0o600)
    except OSError:
        pass        # Windows 上基本无效；不该因为它起不来
    return new


def _atomic_write(path: Path, text: str) -> None:
    """写临时文件 + `os.replace`：读者永远看不到半截内容（半个 token 会被判不通过）。"""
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
        return (f"MCP 共享 token：已启用（fail-closed：/mcp 需要 {HEADER}；"
                f"{TOKEN_FILE}）")
    return (f"MCP 共享 token：不可用（fail-closed：/mcp 拒绝所有请求；"
            f"{reason}；{TOKEN_FILE}）")


def main(argv: list[str] | None = None) -> int:
    ap_argv = list(sys.argv[1:] if argv is None else argv)
    if "--ensure" in ap_argv:
        try:
            ensure_token()
        except OSError as exc:
            print(f"建 token 文件失败：{type(exc).__name__}: {exc}")
            return 2
    elif ap_argv and ap_argv[0] not in ("--status", "-s"):
        print("用法：python3 mcp_auth.py [--ensure|--status]")
        return 2
    print(describe())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
