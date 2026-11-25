#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读闸：包一层 `NewareClient`，非白名单命令在触达 transport 之前拒绝。

为什么要这一层（spec §7.3）：214 在 S1 只做只读接入，但“只读”不能靠调用方自觉。
任何不是白名单的 `<cmd>` 都会：

1. 先写一行审计（`runtime/logs/readonly_audit.jsonl`，只记命令名/长度/哈希，
   **不记请求体原文**）；
2. 再抛 `NewareError`；
3. transport **一个字节也收不到**。

`__getattr__` 只透传白名单命令对应的客户端方法；`start`、`raw`、`transport`
等属性照常抛 `AttributeError`，避免绕过 `request()`。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from neware_client import NewareClient, NewareError, Response

# 只读白名单（spec §7.3 / §8）。建桶也只用 download / downloadStepLayer。
READONLY_COMMANDS = frozenset({
    "getdevinfo", "getchlstatus", "inquire", "inquiredf",
    "download", "downloadStepLayer",
})

# 白名单命令 → NewareClient 上对应的 Python 方法名。
_PROXY_TARGETS = {
    "getdevinfo": "getdevinfo",
    "getchlstatus": "getchlstatus",
    "inquire": "inquire",
    "inquiredf": "inquiredf",
    "download": "download",
    "download_steplayer": "download_steplayer",
    "downloadStepLayer": "download_steplayer",
}

_CMD_RE = re.compile(r"<cmd>\s*([^<\s]+)\s*</cmd>")
_AUDIT_NAME = "readonly_audit.jsonl"


class ReadOnlyClient:
    """只读客户端。构造后只能发 `READONLY_COMMANDS` 里的命令。"""

    def __init__(self, inner: NewareClient,
                 audit_path: str | Path | None = None) -> None:
        self._inner = inner
        self._audit_path = Path(audit_path) if audit_path is not None else None
        self._audit_lock = threading.Lock()

    # -- 请求 --------------------------------------------------------------

    def request(self, body: str, timeout: float | None = None) -> Response:
        match = _CMD_RE.search(body if isinstance(body, str) else str(body))
        cmd = match.group(1) if match else "?"
        if cmd not in READONLY_COMMANDS:
            # 顺序很重要：先落审计，再抛；绝不能先碰 transport。
            self._write_audit(cmd, body)
            raise NewareError(f"只读适配器拒绝发送 <{cmd}>")
        return self._inner.request(body, timeout)

    # -- 属性透传 ----------------------------------------------------------

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        target = _PROXY_TARGETS.get(name)
        if target is not None:
            return getattr(self._inner, target)
        raise AttributeError(
            f"{type(self).__name__} 不提供属性 {name!r}（只读闸只透传白名单方法）")

    # -- 审计 --------------------------------------------------------------

    def _resolve_audit_path(self) -> Path:
        if self._audit_path is not None:
            return self._audit_path
        from paths import LOGS_DIR  # 放在这里，模块被单独 import 时也能用
        return Path(LOGS_DIR) / _AUDIT_NAME

    def _write_audit(self, cmd: str, body: Any) -> None:
        text = body if isinstance(body, str) else str(body)
        row = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": "refused",
            "cmd": cmd,
            "reason": "not in READONLY_COMMANDS",
            "body_len": len(text),
            "body_sha256": hashlib.sha256(
                text.encode("utf-8", "replace")).hexdigest()[:16],
        }
        path = self._resolve_audit_path()
        with self._audit_lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            except OSError:
                # 审计写不进去也不能放行：调用方照样收到 NewareError。
                pass
