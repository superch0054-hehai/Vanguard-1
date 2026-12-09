#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""会话存储（智能问答 P1）：一个会话一个 `runtime/chat_sessions/<sid>.jsonl`。

为什么平台自己存：QwenPaw 底座**不提供列会话接口**（三条路径都 404），
而"历史会话 / 改名 / 删除"必须我们自己有地方放。

文件形状（契约，前端与测试都按它读）::

    第 1 行  {"type":"meta","sid","title","device","created_at","updated_at"}
    之后每行 {"type":"msg","role":"user|assistant","text","ts"}

另有**工具旁路** `<sid>.tools.jsonl`（一行一条 `type=tool` 的脱敏记录）：
它只是留痕，不进 `messages()`，删除会话时跟着主文件一起 unlink。

设计要点：
· sid **一律由服务端发**（`chat-<uuid4 hex>`；`web-` 前缀是 agent 侧自己的会话号，别混用）。
  只接受调用方回传的旧 sid；文件名只用校验过的 sid，拒绝路径穿越。
· 改 meta（建会话 / 改名）＝写 tmp 再 `os.replace`（原子）；追加消息＝`O_APPEND` 写一行。
· 进程内 `threading.Lock` 保护"读 meta → 改 → 写"；追加**不重写整个文件**
  （只在 meta 行长度不变时原地改 `updated_at`，否则才退回整文件原子重写）。
· 坏行（JSON 解不开 / 不是 dict）跳过，绝不因为一行脏数据把整个会话打不开。
· 列表只读每个文件第一行 —— 不另建索引，避免"索引和文件两处不一致"。
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path

# 平台会话号：必须是小写十六进制，长度至少 8 —— 只允许这些字符出现在文件名里。
SID_RE = re.compile(r"^chat-[0-9a-f]{8,}$")
SID_PREFIX = "chat-"

# 旧前端的会话号（`web-…`，P2 之前 localStorage 里那个）。P1 部署后旧页面还要能问，
# 所以 `/ai/ask` 对这类"安全的非平台号"按旧行为透传、**不落盘**；含 `/`、`..` 的一律拒绝。
LEGACY_SID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")

TITLE_LIMIT = 60          # 标题最多 60 字（超出加 …）
TEXT_LIMIT = 20000        # 单条消息正文最多 20000 字
LIST_LIMIT = 500          # 列表最多 500 条
DEFAULT_TITLE = "新会话"
ROLES = ("user", "assistant")


def _clean_title(question: str) -> str:
    """首问 → 标题：去掉首尾空白、把换行/连续空白压成一个空格，再截 60 字。"""
    text = " ".join(str(question or "").split())
    if not text:
        return DEFAULT_TITLE
    if len(text) > TITLE_LIMIT:
        return text[:TITLE_LIMIT] + "…"
    return text


def _clip_text(text) -> str:
    """单条消息正文截断 20000 字（不抛：None 当空串）。"""
    return ("" if text is None else str(text))[:TEXT_LIMIT]


def _meta_from_line(line: str) -> dict | None:
    """解析第一行；坏行 / 不是 meta 一律返回 None（**不抛**）。"""
    try:
        rec = json.loads(line)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("type") != "meta":
        return None
    sid = rec.get("sid")
    if not isinstance(sid, str) or not SID_RE.match(sid):
        return None
    return rec


def _json_line(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def classify_sid(sid) -> str:
    """给 `/ai/ask` 分路：'empty' / 'platform' / 'legacy' / 'invalid'。

    · platform：本平台会话号，落盘 + 归还历史；
    · legacy：旧前端 `web-…`（P2 前 localStorage 里的号），**透传不落盘**，旧页面不受影响；
    · invalid：像平台号却形态不对，或含 `/`、`..` 等 —— 明确拒绝，绝不拼进文件名。
    """
    value = str(sid or "").strip()
    if not value:
        return "empty"
    if SID_RE.match(value):
        return "platform"
    if value.startswith(SID_PREFIX):
        return "invalid"
    if ".." in value or "\\" in value:
        return "invalid"       # 旧号也不许带穿越片段（合法旧号是 web-<base36> / 测试的 t1）
    if LEGACY_SID_RE.match(value):
        return "legacy"
    return "invalid"


class ChatStore:
    """会话文件的读写。`root` 是目录（测试传临时目录），调用方不碰路径拼接。"""

    def __init__(self, root: Path, clock=None) -> None:
        self.root = Path(root)
        self._clock = clock or datetime.now
        # ★ 保护"读 meta → 改 → 写"（create / rename / delete / 追加时更新 meta）。
        #   追加消息本身用 O_APPEND，不需要整文件锁；这里只在极短的临界区里持有。
        self._lock = threading.Lock()

    # -- 基础 ---------------------------------------------------------------

    def _now(self) -> str:
        """时间戳：注入的 clock 可以返回 datetime 或已格式化字符串。

        默认用微秒精度：同一秒内连续追加也要能区分先后（列表按它倒序）。
        """
        value = self._clock()
        if isinstance(value, str):
            return value
        return value.isoformat(timespec="microseconds")

    def _ensure_root(self) -> None:
        """目录不存在时按需建（第一次写会话时）。"""
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _check_sid(sid: str) -> str:
        """校验 sid 形态；**路径穿越在这里挡掉**（只允许 chat-<hex>）。"""
        sid = str(sid or "").strip()
        if not SID_RE.match(sid):
            raise ValueError("会话号不合法")
        return sid

    def _path(self, sid: str) -> Path:
        return self.root / (self._check_sid(sid) + ".jsonl")

    def _tool_path(self, sid: str) -> Path:
        """工具旁路：`<sid>.tools.jsonl` 与主会话**分开**，主 JSONL 一条工具记录都不放。

        ★ 文件名同样只由校验过的 sid 拼出来 —— 旁路也绝不允许路径穿越。
        """
        return self.root / (self._check_sid(sid) + ".tools.jsonl")

    @staticmethod
    def _first_line_bytes(path: Path) -> bytes:
        try:
            with open(path, "rb") as f:
                return f.readline()
        except OSError:
            return b""

    def _read_meta_path(self, path: Path) -> dict | None:
        """只读第一行；文件名与 meta.sid 必须一致（防止改坏/挪过来的文件混进列表）。"""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                line = f.readline()
        except OSError:
            return None
        meta = _meta_from_line(line)
        if meta is None or meta.get("sid") != path.stem:
            return None
        return meta

    def _read_meta(self, sid: str) -> dict | None:
        return self._read_meta_path(self._path(sid))

    def _atomic_write(self, path: Path, data: bytes) -> None:
        """同一目录写 tmp 再 os.replace（create / 改名都走它）。"""
        tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def _write_meta_locked(self, path: Path, meta: dict) -> None:
        """原子重写第一行；**其余字节原样保留**（不解析、不改动消息行）。"""
        raw = path.read_bytes()
        cut = raw.find(b"\n")
        rest = raw[cut + 1:] if cut >= 0 else b""
        self._atomic_write(path, _json_line(meta) + rest)

    def _touch_meta_locked(self, path: Path, meta: dict) -> None:
        """追加后更新 updated_at。

        正常情况下只改第一行、长度不变 → 原地写（不读/不重写消息行）；
        clock 格式或老数据导致长度变化时，才退回整文件原子重写。

        ★ 原地写之后**必须回读校验**：写到一半被打断会让第一行解析失败，
          而列表是按第一行建索引的 —— 会话会"凭空消失"（消息还在，但看不见）。
          校验不过就走原子重写兜底。
        """
        line = _json_line(meta)
        old = self._first_line_bytes(path)
        if old and len(old) == len(line):
            try:
                with open(path, "r+b") as f:
                    f.write(line)
                    f.flush()
                if self._read_meta_path(path) is not None:
                    return
            except OSError:
                pass
        self._write_meta_locked(path, meta)

    # -- 对外的七件事 -------------------------------------------------------

    def create(self, question: str, device: str = "") -> dict:
        """建一个新会话（sid 由服务端发）；不写消息，首问由 ensure/append 落盘。"""
        self._ensure_root()
        sid = SID_PREFIX + uuid.uuid4().hex
        now = self._now()
        meta = {
            "type": "meta",
            "sid": sid,
            "title": _clean_title(question),
            "device": str(device or "").strip(),
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._atomic_write(self.root / (sid + ".jsonl"), _json_line(meta))
        return meta

    def ensure(self, sid: str, question: str, device: str = "") -> dict:
        """`/ai/ask` 的自愈入口：sid 空/不存在就按首问建一个，否则沿用旧的。

        ★ 无论新建还是沿用，**首问都会作为 user 消息追加**（调用方不必再 append 一次，
          否则同一问会有两条 user 记录）。返回最新的 meta。
        ★ 非空的非法 sid（如 `../../etc/passwd`）直接 ValueError —— 不静默换成新会话。
        """
        wanted = str(sid or "").strip()
        if wanted:
            self._check_sid(wanted)          # 非法 → 抛，绝不落到"新建"分支
            meta = self._read_meta(wanted)
            if meta is not None:
                updated = self.append(wanted, "user", question) if str(question or "").strip() else None
                return updated or meta
        # sid 为空 / 文件不存在：按首问新建（新 sid 由服务端发）
        meta = self.create(question, device)
        updated = (self.append(meta["sid"], "user", question)
                   if str(question or "").strip() else None)
        return updated or meta

    def append(self, sid: str, role: str, text: str) -> dict | None:
        """追加一条消息并更新 updated_at；会话不存在返回 None。

        消息行一次 `os.write` 写到 O_APPEND 打开的文件描述符 —— 两个线程同时追加
        只会得到两行完整记录，不会交错。
        """
        path = self._path(sid)
        role = str(role or "").strip().lower()
        if role not in ROLES:
            raise ValueError("角色只能是 user 或 assistant")
        body = _clip_text(text)
        with self._lock:
            meta = self._read_meta_path(path)
            if meta is None:
                return None
            now = self._now()
            msg = {"type": "msg", "role": role, "text": body, "ts": now}
            fd = os.open(path, os.O_WRONLY | os.O_APPEND)
            try:
                os.write(fd, _json_line(msg))
            finally:
                os.close(fd)
            meta["updated_at"] = now
            self._touch_meta_locked(path, meta)
            return meta

    def append_tool(self, sid: str, record: dict) -> bool:
        """追加一条**工具留痕**到旁路（一行一条，UTF-8）；主会话 JSONL 一字不动。

        旁路是给用户回看的脱敏行（字段由 `agent_trace.build_tool_record` 生成）；
        调用方保证 sid 来自已有会话。坏 record（不是 JSON 对象）直接 ValueError，
        不做猜测式修补 —— 猜出来的“留痕”比没有更糟。
        """
        if not isinstance(record, dict):
            raise ValueError("工具记录必须是 JSON 对象")
        path = self._tool_path(sid)
        line = _json_line(record)
        self._ensure_root()
        # 与 append 相同的写法：O_APPEND 一次写一行，两个线程不会交错。
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return True

    def tools(self, sid: str) -> list[dict]:
        """该会话的**全部工具留痕**（顺序 = 文件顺序）；坏行跳过，不抛。

        只读旁路，不碰主 JSONL；`tools()` 不参与历史的 `messages()` 契约。
        """
        path = self._tool_path(sid)
        out: list[dict] = []
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if isinstance(rec, dict):
                        out.append(rec)
        except FileNotFoundError:
            return []
        except OSError:
            return []
        return out

    def list(self, q: str | None = None, limit: int = 500) -> list[dict]:
        """列出会话（updated_at 倒序，最多 500 条）；**每个文件只读第一行**。

        `q` 非空白时按 `title` / `sid` 做**大小写不敏感的子串**过滤；
        空白 q 视为 None。先过滤再排序、截断，`limit` 仍按 `LIST_LIMIT` 收紧。
        """
        try:
            cap = max(0, min(int(limit), LIST_LIMIT))
        except (TypeError, ValueError):
            cap = LIST_LIMIT
        if cap == 0 or not self.root.is_dir():
            return []
        needle = str(q or "").strip().casefold()
        rows: list[dict] = []
        for path in self.root.glob("*.jsonl"):
            if not SID_RE.match(path.stem):
                continue
            meta = self._read_meta_path(path)
            if meta is not None:
                if needle:
                    haystacks = (str(meta.get("title") or ""),
                                 str(meta.get("sid") or ""))
                    if not any(needle in h.casefold() for h in haystacks):
                        continue
                rows.append(meta)
        rows.sort(key=lambda m: (str(m.get("updated_at") or ""),
                                 str(m.get("created_at") or ""),
                                 str(m.get("sid") or "")), reverse=True)
        return rows[:cap]

    def rename(self, sid: str, title: str) -> dict | None:
        """改标题：**原子重写第一行**，其余行原样保留；会话不存在返回 None。"""
        path = self._path(sid)
        with self._lock:
            meta = self._read_meta_path(path)
            if meta is None:
                return None
            meta["title"] = _clean_title(title)
            meta["updated_at"] = self._now()
            self._write_meta_locked(path, meta)
            return meta

    def delete(self, sid: str) -> bool:
        """删会话（unlink）并**同时删掉工具旁路**；主文件不存在返回 False。

        旁路可能比主文件先/后落盘；删会话时不论主文件在不在都尝试清掉它，
        免得留下一份没有会话归属的孤儿记录（不存在不报错）。
        """
        path = self._path(sid)
        tool_path = self._tool_path(sid)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                ok = False
            else:
                ok = True
            try:
                tool_path.unlink()
            except FileNotFoundError:
                pass
            return ok

    def messages(self, sid: str) -> list[dict]:
        """该会话的全部 msg 行（顺序 = 文件顺序）；坏行跳过，不抛。"""
        path = self._path(sid)
        out: list[dict] = []
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if isinstance(rec, dict) and rec.get("type") == "msg":
                        out.append(rec)
        except FileNotFoundError:
            return []
        except OSError:
            return []
        return out
