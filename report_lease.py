# -*- coding: utf-8 -*-
"""35B 报告租约：两个报告族（neware / donghua）同一时刻只允许一份写 AI。

租约文件默认 `~/batterylab/state/report_lease.json`（`REPORT_LEASE` 可覆盖）：
    {owner, pid, host, job_id, acquired_at, expires_at}

规矩：
- 原子创建（O_CREAT|O_EXCL），不靠"先看再建"。
- 已存在时：同 host 且 pid 活着 → 忙；已过期/pid 已死 → 清理后重试。
- 不同 host（共享盘）不判 pid，只信 TTL。
- renew/release **只动自己的**租约（比对 owner + pid），绝不删别人的。
- 等待有上限；等不到抛 LeaseBusy（调用方把任务标成"排队中/失败"，不许静默绕过）。
"""
import json
import os
import socket
import time
from pathlib import Path

DEFAULT_TTL_S = 30 * 60.0


class LeaseBusy(RuntimeError):
    """租约被另一份报告持有。"""


class LeaseLost(RuntimeError):
    """自己的租约被别人清掉了（或过期回收）。"""


def lease_path() -> Path:
    env = os.environ.get("REPORT_LEASE")
    if env:
        return Path(env).expanduser()
    return Path.home() / "batterylab" / "state" / "report_lease.json"


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        # ★ 0x1000 = PROCESS_QUERY_LIMITED_INFORMATION；用 SYNCHRONIZE 拿到的句柄
        #   调 GetExitCodeProcess 会失败（实测 ERROR_ACCESS_DENIED），会把活进程判死。
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259          # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _holder_alive(rec: dict, now: float) -> bool:
    try:
        if float(rec.get("expires_at") or 0) <= now:
            return False
    except (TypeError, ValueError):
        return False
    if str(rec.get("host") or "") != socket.gethostname():
        return True                       # 跨主机共享盘：只信 TTL
    try:
        return _pid_alive(int(rec.get("pid") or 0))
    except (TypeError, ValueError):
        return False


def acquire(owner: str, job_id: str = "", ttl_s: float = DEFAULT_TTL_S,
            wait_s: float = 0.0, poll_s: float = 1.0, path=None) -> dict:
    p = Path(path) if path else lease_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + max(0.0, wait_s)
    while True:
        now = time.time()
        lease = {"owner": str(owner), "pid": os.getpid(),
                 "host": socket.gethostname(), "job_id": str(job_id),
                 "acquired_at": round(now, 3),
                 "expires_at": round(now + float(ttl_s), 3)}
        try:
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            other = _read(p)
            if other is None:
                # 空/坏文件：只有它确实是坏的才清理；再读一次防止误删刚写好的
                cur = _read(p)
                if cur is None:
                    try:
                        p.unlink()
                    except OSError:
                        pass
                continue
            if _holder_alive(other, now):
                left = max(0.0, deadline - now)
                if left <= 0:
                    raise LeaseBusy(
                        f"另一份报告正在写 AI（owner={other.get('owner')} "
                        f"pid={other.get('pid')} job={other.get('job_id')}，"
                        f"约 {int(max(0, float(other.get('expires_at') or now) - now))} 秒后过期）")
                time.sleep(min(max(0.05, poll_s), left))
                continue
            # 过期/持有者已死：再确认一次，避免把别人刚抢到的锁删掉
            cur = _read(p)
            if cur and cur.get("pid") == other.get("pid") \
                    and cur.get("acquired_at") == other.get("acquired_at"):
                try:
                    p.unlink()
                except OSError:
                    pass
            continue
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(lease, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            try:
                p.unlink()
            except OSError:
                pass
            raise
        return lease


def renew(lease: dict, ttl_s: float = DEFAULT_TTL_S, path=None) -> dict:
    p = Path(path) if path else lease_path()
    cur = _read(p)
    if not cur or cur.get("pid") != lease.get("pid") or cur.get("owner") != lease.get("owner"):
        raise LeaseLost(f"租约已不属于自己（owner={lease.get('owner')}）")
    cur["expires_at"] = round(time.time() + float(ttl_s), 3)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    lease["expires_at"] = cur["expires_at"]
    return cur


def release(lease: dict, path=None) -> bool:
    p = Path(path) if path else lease_path()
    cur = _read(p)
    if cur and cur.get("pid") == lease.get("pid") and cur.get("owner") == lease.get("owner"):
        try:
            p.unlink()
            return True
        except OSError:
            return False
    return False
