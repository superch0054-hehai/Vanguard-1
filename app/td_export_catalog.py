import contextlib
import json
import os
from pathlib import Path

from td_ingest import TdError
from td_export_format import _write_bytes_atomic

def _try_create_lock(path: Path) -> bool:
    """用 `O_CREAT|O_EXCL` 原子创建锁文件并写入本进程 pid。已存在 → False（不抛）。"""
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError as exc:
        raise TdError(f"锁文件建不出来（{path}）：{type(exc).__name__}: {exc}") from exc
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
    finally:
        # ★ 必须立刻关闭：Windows 上打开着的文件删不掉，finally 里的 unlink 会失败。
        os.close(fd)
    return True


def _read_lock_pid(path: Path) -> int | None:
    """读锁文件里的 pid。读不到/不是整数 → None（视为"没有可解析的 pid"）。"""
    try:
        return int(Path(path).read_text(encoding="utf-8").strip())
    except (OSError, ValueError, TypeError):
        return None


def _pid_alive(pid) -> bool:
    """pid 还活着吗（只探测、无副作用）。

    ★ 判据与 `collector._pid_alive` 同一套（那边是更早的出处；本文件独立可跑，所以不 import）：
      · Linux（盒子）`os.kill(pid, 0)` 语义正确：`PermissionError` 说明进程在（只是不是我的）。
      · Windows 不能用 `os.kill(pid, 0)`：它问的是"还能不能开句柄"，父进程没回收的**已结束**
        进程照样报活着（2026-10-16 console.py 踩过）⇒ 走 OpenProcess + GetExitCodeProcess
        （STILL_ACTIVE=259）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        _SYNCHRONIZE = 0x00100000
        _STILL_ACTIVE = 259
        _ERROR_ACCESS_DENIED = 5
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        ctypes.set_last_error(0)
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if not h:
            # ★ 拒绝访问 = 进程在、只是跨用户不让我开 → 视为活着（别抢活锁）；
            #   无效参数（进程真的没了）才是 False。
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _catalog_lock(out_dir):
    """`catalog.jsonl` 的**读-改-写**互斥：同一时刻只许一个进程写这份索引。

    锁 = `<out_dir>/catalog.lock`（`O_EXCL` 创建、内容写 pid、正常结束 unlink）。
    ★ 已存在时**按持有者 pid 判活**（不看时间，与 `collector._bucket_lock` 同一思路）：
      活着 → `TdError`；已死 / 读不出（上次崩在写 pid 之前）→ 视为陈旧锁，清理后**重试一次**；
      仍抢不到 → `TdError`。**不许等、不许静默跳过** —— 少写一条账就是"丢别人的账"。
    ★ `finally` 只在锁里仍是**本进程的 pid** 时才删：万一锁被别人清掉后又拿走，
      这里 unlink 会把别人的锁删掉，两个进程就同时写账了。
    """
    out_dir = Path(out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TdError(f"输出目录建不出来（{out_dir}）：{type(exc).__name__}: {exc}") from exc
    lock = out_dir / "catalog.lock"
    if not _try_create_lock(lock):
        held = _read_lock_pid(lock)
        if held is not None and _pid_alive(held):
            raise TdError(f"catalog 正在被另一个进程写（pid {held}），稍后重试")
        # ★ pid 已死 / 读不出 ⇒ 陈旧锁。清理后只重试一次：再抢不到说明确实有人在写。
        try:
            os.unlink(lock)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise TdError(f"陈旧锁清不掉（{lock}）：{type(exc).__name__}: {exc}") from exc
        if not _try_create_lock(lock):
            again = _read_lock_pid(lock)
            raise TdError(f"catalog 正在被另一个进程写（pid {again if again is not None else '?'}），"
                          f"稍后重试")
    try:
        yield
    finally:
        if _read_lock_pid(lock) == os.getpid():
            try:
                os.unlink(lock)
            except FileNotFoundError:
                pass


def _catalog_upsert(path, record: dict) -> list:
    """把一条记录写进 `catalog.jsonl`：**同 key 覆盖那一行**，别的行原样保留。

    ★ 不是无条件追加：同一个桶导两次就多一行"同一个 key、不同时间"的记录，合并方要靠
      key 去重，等于把"哪个才是最新"这个坑留给别人。
    ★ 读不出来（坏行 / 不是对象 / 没有 key）→ `TdError`：当空索引处理会把别人导过的
      记录悄悄抹掉，而且从结果上看不出来。
    ★ 本函数**自己不拿锁**：读-改-写不是原子的，调用方必须持有 `_catalog_lock`
      （见 `export_bucket`）；只读的 `--check` 不用锁。
    """
    p = Path(path)
    rows: list = []
    if p.exists():
        try:
            raw = p.read_text(encoding="utf-8")
        except OSError as exc:
            raise TdError(f"catalog 读不出来（{p}）：{type(exc).__name__}: {exc}") from exc
        for n, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError as exc:
                raise TdError(f"catalog.jsonl 第 {n} 行不是合法 JSON（{p}）：{exc}") from exc
            if not isinstance(rec, dict) or not rec.get("key"):
                raise TdError(f"catalog.jsonl 第 {n} 行不是带 key 的对象（{p}）：{line[:80]!r}")
            rows.append(rec)
    for i, rec in enumerate(rows):
        if rec.get("key") == record["key"]:
            rows[i] = record           # ★ 覆盖那一行（位置不动：谁先导谁在前）
            break
    else:
        rows.append(record)
    data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")
    _write_bytes_atomic(p, data)
    return rows
