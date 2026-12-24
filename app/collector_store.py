from __future__ import annotations

import contextlib
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from neware_client import Channel, DEVTYPE_NAMES, NewareClient, write_rows
from probe import soh_preview

from collector_base import BUCKET_REPAIR_HINT, VERSION, dataset_dir, log


class BucketBusy(Exception):
    """桶正被另一个进程写（`collector.lock` 新鲜）。本轮跳过，不是错误数据。"""


def dedupe_detail_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict]:
    """按 seqid 保**第一份**：恢复「文件顺序 = seqid 顺序」这个只追加前提。

    两道保险：① 同一 seqid 的两份必须逐字段相同，不同就整体拒绝（不猜该留哪份）；
    ② 保留下来的 seqid 必须严格递增。返回 (保留行, 说明)。
    ★ 解析与 `BucketStoreMixin._as_int` 同一套：不截断 2.5、不接受 Inf，整数 0 是合法 seqid。
    ★ 拒绝时返回的键集与成功时恒定（`dropped` 三项为零值），调用方不必分支取键。
    """
    def fail(reason: str) -> tuple[list[dict[str, Any]], dict]:
        return [], {"ok": False, "reason": reason, "dropped": 0,
                    "dropped_first": None, "dropped_last": None}

    def seqid_of(row: dict[str, Any]) -> int:
        raw = "" if row.get("seqid") is None else str(row.get("seqid")).strip()
        return BucketStoreMixin._as_int(raw)      # 坏值抛 ValueError，由调用处拒绝

    seen: dict[int, dict[str, Any]] = {}
    kept: list[dict[str, Any]] = []
    dropped: list[int] = []
    for i, row in enumerate(rows, start=2):
        try:
            sid = seqid_of(row)
        except (TypeError, ValueError, OverflowError):
            raw = "" if row.get("seqid") is None else str(row.get("seqid")).strip()
            return fail(f"第 {i} 行 seqid 不是整数：{raw!r}")
        first = seen.get(sid)
        if first is not None:
            if first != row:
                fields = sorted(k for k in set(first) | set(row) if first.get(k) != row.get(k))
                return fail(f"seqid {sid} 的两份不相同（字段 {fields[:5]}），拒绝去重")
            dropped.append(sid)
        else:
            seen[sid] = row
            kept.append(row)               # ★ 保留第一次出现的对象本身（不复制、不替换）
    try:
        ids = [seqid_of(r) for r in kept]
    except (TypeError, ValueError, OverflowError) as exc:
        return fail(f"保留行的 seqid 无法解析：{exc}")
    if ids != sorted(set(ids)):
        return fail("保留下来的 seqid 不是严格递增")
    return kept, {"ok": True, "reason": "", "dropped": len(dropped),
                  "dropped_first": dropped[0] if dropped else None,
                  "dropped_last": dropped[-1] if dropped else None}


class Manifest:
    """索引：每份数据集一行 JSON，方便后续检索和追溯。

    用 JSONL（每行一个 JSON）而不是一个大 JSON —— 追加安全，
    服务被强杀也不会把整个索引写坏。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def load_all(self, dedupe: bool = True) -> list[dict[str, Any]]:
        """读出索引。

        ★ 2026-10-06：默认**按 key 去重、后来的那一行算数**。
        为什么：水桶模型下同一轮测试会被记多次（第一次加水时记一笔、
        结束时再记一笔更新），JSONL 只能追加。不去重的话，
        "数据集清单"里同一份数据会重复出现好几次。
        """
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        if not dedupe:
            return out
        latest: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for r in out:
            k = r.get("key") or f"#{len(order)}"
            if k not in latest:
                order.append(k)
            latest[k] = r          # 后来的覆盖先前的
        return [latest[k] for k in order]

    def collected_keys(self) -> set[str]:
        """已经采过的 (通道|测试号)，用来做幂等。"""
        return {r.get("key", "") for r in self.load_all() if r.get("key")}



class BucketStoreMixin:
    def bucket_dir(self, ch: Channel, testid: str) -> Path:
        """这一轮测试的"桶"。数据天天往里加，结束时补齐，始终只有这一份。"""
        return dataset_dir(self.root, ch, testid)

    @staticmethod
    def _count_rows(path: Path) -> int:
        """CSV 的数据行数（不含表头）。文件不在就是 0。"""
        if not path.exists():
            return 0
        with open(path, encoding="utf-8-sig", newline="") as fh:
            return max(0, sum(1 for _ in fh) - 1)

    @staticmethod
    def _as_int(v: Any) -> int:
        """水位里的整数值 —— 坏值一律抛 ValueError（调用方据此拒绝追加）。

        为什么不直接 `int(v)`：`"abc"`/`NaN` 会抛（还算好），但 **2.7 会被静默截断成 2**
        —— 那正是"从结果上看不出来"的一类错。所以浮点必须自身是整数才收。
        """
        if isinstance(v, bool):          # bool 是 int 的子类，但它不是"行数"
            raise ValueError(f"布尔值 {v!r} 不是整数")
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            if not v.is_integer():       # NaN/Inf 也在这里被挡掉
                raise ValueError(f"浮点 {v!r} 不是整数（拒绝截断）")
            return int(v)
        if isinstance(v, str):
            try:
                return int(v.strip())
            except ValueError:
                raise ValueError(f"字符串 {v!r} 不是整数") from None
        raise ValueError(f"{type(v).__name__} 类型 {v!r} 不是整数")

    @staticmethod
    def _last_seqid(path: Path) -> int | None:
        """CSV 末行的 seqid（没有文件/没有数据行/末行 seqid 为空 → None）。

        整份顺序扫：10 万行约 0.4 秒，比"记住上次位置"多一个会错的状态便宜。
        ★ 空 seqid 会把结果**重置**为 None —— 不能沿用上一个非空值，
          否则"末行是空的"会被上一行冒充过去。
        ★ 坏值（`abc`、`2.7`）抛 ValueError —— 不当 0、不截断。
        """
        import csv as _csv
        if not path.exists():
            return None
        last: int | None = None
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for row in _csv.DictReader(fh):
                raw = row.get("seqid")
                if raw is None or not str(raw).strip():
                    last = None
                    continue
                last = BucketStoreMixin._as_int(raw)
        return last

    def bucket_invariant(self, ddir: Path) -> dict:
        """追加前核对：**文件与水位必须是同一件事**。

        2026-10-19 的事故：`_append_rows` 之后、`_write_progress` 之前被打断，
        下一轮从旧水位重拉 —— detail.csv 里多了 2,962 行重复，而且从结果上看不出来。
        三条检查都只读文件/水位，不猜：
          · 老桶缺 `last_seqid` / `steps_rows` → 跳过该项（兼容优先）；
          · **`rows_collected` 缺失且明细有行 → 拒绝**（那是"不知道"，不是"没数据"）；
          · 水位值坏掉（`"abc"`、`NaN`、`2.7`）→ 拒绝，不截断、不当 0；
          · 末行 seqid < 行数 → 疑似重复行（只追加的桶不可能出现），拒绝。
        """
        ppath = ddir / "progress.json"
        prog = self._read_progress(ppath)
        if prog is None:
            return {"ok": False, "reason": "水位文件损坏，拒绝追加（修好或删除后从头拉）"}
        rows_file = self._count_rows(ddir / "detail.csv")
        rows_wm = prog.get("rows_collected")
        if rows_wm is not None:
            try:
                rows_wm = self._as_int(rows_wm)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"ok": False,
                        "reason": f"水位字段 rows_collected 的值 {prog.get('rows_collected')!r} "
                                  f"不是整数（{exc}）—— 拒绝追加；{BUCKET_REPAIR_HINT}"}
        if rows_wm is None:
            # ★ 水位里连行数都没有、文件里却有数据 —— 这是"不知道"而不是"没数据"，
            #   不能猜 0（猜 0 就会从头发一遍，多出重复行）。空文件才放行。
            if rows_file > 0:
                return {"ok": False,
                        "reason": f"水位缺 rows_collected（明细 {rows_file} 行），拒绝追加；"
                                  f"{BUCKET_REPAIR_HINT}"}
        elif rows_wm != rows_file:
            return {"ok": False,
                    "reason": f"明细 {rows_file} 行 ≠ 水位 {rows_wm} 行；该桶可能被中断过，"
                              f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        last_wm = prog.get("last_seqid")
        if last_wm is not None:
            try:
                last_wm = self._as_int(last_wm)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"ok": False,
                        "reason": f"水位字段 last_seqid 的值 {prog.get('last_seqid')!r} "
                                  f"不是整数（{exc}）—— 拒绝追加；{BUCKET_REPAIR_HINT}"}
        try:
            last_file = self._last_seqid(ddir / "detail.csv")
        except (TypeError, ValueError, OverflowError) as exc:
            return {"ok": False,
                    "reason": f"明细末行 seqid 无法解析（{exc}）—— 拒绝追加；"
                              f"{BUCKET_REPAIR_HINT}"}
        # ★ 只追加的桶里**行数不可能超过末行 seqid**（seqid 单调递增）：
        #   last_file < rows_file ⇒ 里面必然有重复行。
        #   10-2/264 修复前正是 96,281 < 99,243（多出来的 2,962 行重复）。
        if last_file is not None and rows_file > 0 and last_file < rows_file:
            return {"ok": False,
                    "reason": f"末行 seqid {last_file} < 行数 {rows_file}，疑似重复行；"
                              f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        # ★ 水位记着 last_seqid 时就必须比出个结果：明细缺失/为空/末行 seqid 为空
        #   一律算不一致（`last_wm is None` 是写入端对"没有可用 seqid"的明确记号，才跳过）。
        if last_wm is not None:
            if last_file is None:
                return {"ok": False,
                        "reason": f"明细取不到末行 seqid（文件缺失/为空/末行为空），"
                                  f"水位记着 {last_wm} —— 拒绝追加；{BUCKET_REPAIR_HINT}"}
            if last_wm != last_file:
                return {"ok": False,
                        "reason": f"末行 seqid {last_file} ≠ 水位 {last_wm}（回跳）；"
                                  f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        steps_file = self._count_rows(ddir / "steps.csv")
        steps_wm = prog.get("steps_rows")
        if steps_wm is not None:
            try:
                steps_wm = self._as_int(steps_wm)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"ok": False,
                        "reason": f"水位字段 steps_rows 的值 {prog.get('steps_rows')!r} "
                                  f"不是整数（{exc}）—— 拒绝追加；{BUCKET_REPAIR_HINT}"}
            if steps_wm != steps_file:
                return {"ok": False,
                        "reason": f"工步层 {steps_file} 行 ≠ 水位 {steps_wm} 行；"
                                  f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        return {"ok": True, "reason": ""}

    @staticmethod
    def _try_create_lock(path: Path) -> bool:
        """用 O_CREAT|O_EXCL 原子创建锁文件并写入 pid。已存在 → False。"""
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        finally:
            # ★ 必须立刻关闭：Windows 上打开着的文件删不掉，finally 里的 unlink 会失败。
            os.close(fd)
        return True

    @staticmethod
    def _read_lock_pid(path: Path) -> int | None:
        """读锁文件里的 pid。读不到/不是整数 → None（视为"没有可解析的 pid"）。"""
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError, TypeError):
            return None

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """pid 还活着吗（只探测，无副作用）。

        ★ Windows 不能直接用 `os.kill(pid, 0)`：它问的是"还能不能开句柄"，
          父进程没回收的**已结束**进程照样报活着（2026-10-16 console.py 踩过）。
          那边走 OpenProcess + GetExitCodeProcess（STILL_ACTIVE=259），与 console.py 同一套。
        ★ Linux（盒子）`os.kill(pid, 0)` 语义正确：PermissionError 说明进程在（只是不是我的）。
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
    def _bucket_lock(self, ddir: Path):
        """桶级互斥：整段"读水位 → 不变量 → 下载 → 追加 → 水位 → manifest"只许一个进程写。

        锁 = 桶内 `collector.lock`（O_EXCL 创建，内容写 pid，正常结束 unlink）。
        ★ 已存在时**按持有者 pid 判活**（不看时间）：pid 活着 → `BucketBusy`；
          pid 已死 → 视为上次进程崩了，清理后重试一次。
        ★ 锁里**没有可解析的 pid**（空文件/坏内容）：可能只是另一个进程刚创建、
          正在写 pid 的路上 —— 只有 mtime 超过 60 秒（"创建后没写进 pid 就崩了"）
          才敢清理，否则按忙处理。
        ★ 为什么不用全局 mtime 阈值：活进程写大文件可能超过阈值而被判成"陈旧锁"抢走，
          抢锁者的 finally 还会把原持有者的锁删掉 —— 两个进程就同时写同一个桶了。
        """
        ddir.mkdir(parents=True, exist_ok=True)
        lpath = ddir / "collector.lock"
        if not BucketStoreMixin._try_create_lock(lpath):
            held = BucketStoreMixin._read_lock_pid(lpath)
            if held is None:
                try:
                    age = time.time() - lpath.stat().st_mtime
                except FileNotFoundError:
                    age = 61.0      # 对方刚释放 → 允许立刻重试一次
                if age <= 60.0:
                    raise BucketBusy(f"{lpath}（锁里没有可解析的 pid，且刚创建）")
                log(f"  [桶] 空锁 {lpath.name} 已 {age:.0f} 秒没动 —— 清理后重试", "WARN")
            elif BucketStoreMixin._pid_alive(held):
                raise BucketBusy(f"{lpath}（持有者 pid {held}）")
            else:
                log(f"  [桶] 锁的持有者 pid {held} 已不在 —— 清理陈旧锁 {lpath.name}", "WARN")
            try:
                os.unlink(lpath)
            except FileNotFoundError:
                pass
            if not BucketStoreMixin._try_create_lock(lpath):
                raise BucketBusy(f"{lpath}（清理陈旧锁后仍被占用）")
        try:
            yield
        finally:
            try:
                os.unlink(lpath)
            except FileNotFoundError:
                pass

    def _download_steps(self, ch: Channel, testid: str) -> list[dict[str, Any]]:
        """只把工步层**下载解析到内存**（网络 IO），不碰磁盘。"""
        assert self.client is not None
        return NewareClient.parse_data(
            self.client.download_steplayer(ch, int(testid) if testid.isdigit() else 0, dcir=1))

    @staticmethod
    def _write_steps(steps: list[dict[str, Any]], ddir: Path) -> None:
        """把工步层原子写进桶（tmp 名带 pid，防两个进程互相抢临时文件）。"""
        if not steps:
            return
        tmp = ddir / f"steps.csv.{os.getpid()}.tmp"
        write_rows(steps, str(tmp))
        os.replace(tmp, ddir / "steps.csv")

    def _refresh_steps(self, ch: Channel, testid: str,
                       ddir: Path) -> list[dict[str, Any]]:
        """下载 + 原子落盘工步层，**返回工步行**（调用方只关心结果时用这个）。

        为什么每次加水都刷：报告/自检在**任何时刻**都可能读这个桶，
        工步层缺了它们就只能等"结束"—— 那就又回到"必须等结束"的老路了。
        返回值用来算 soh（索引记录里要有它，否则下游 KeyError）。
        """
        steps = self._download_steps(ch, testid)
        self._write_steps(steps, ddir)
        return steps

    @staticmethod
    def _read_progress(path: Path) -> dict[str, Any] | None:
        """读水位。返回 None 表示水位文件坏了 —— 这时**拒绝拉取**。

        为什么不当作 0：当 0 会从头重拉并追加，live 文件里全是重复行。
        宁可缺一天，不可写乱数据。
        """
        if not path.exists():
            return {}
        try:
            d = json.loads(path.read_text(encoding="utf-8-sig"))
            return d if isinstance(d, dict) else None
        except (json.JSONDecodeError, OSError) as exc:
            log(f"  [live] 水位文件损坏（{path.name}：{exc}），本轮跳过该通道。"
                "修复或删除后下轮会重新从头拉。", "ERROR")
            return None

    @staticmethod
    def _append_rows(rows: list[dict[str, Any]], path: Path) -> int:
        """追加写 CSV。既有非空文件以**首行表头为权威**（列名/列序/BOM 不改写）。

        ★ 编码的坑：write_rows 用 utf-8-sig（文件头带 BOM，Excel 才不乱码）。
        但 utf-8-sig 在 **append 模式**下每次写入都会再吐一个 BOM 到文件中间，
        所以这里新文件/空文件才用 utf-8-sig，追加必须用 utf-8。

        ★ 表头守卫：校验（读表头/新列拒绝）必须在打开 append 文件之前完成，
        失败零写入（不改水位/工步/manifest）：
          · 既有非空文件：空表头/空列名/重复列名/读取解析失败 → ValueError；
          · 本批任一行有表头之外的键（新列）→ ValueError（含文件名与列名）；
          · 缺列按旧表头列序补空串；行键序与表头不同时按列名对齐；
          · 不存在或 0 字节文件：按新文件模式写一次 BOM+表头（批内键并集首见序）。
        """
        import csv as _csv
        if not rows:
            return 0
        flat = [{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                 for k, v in row.items()} for row in rows]
        if not path.exists() or path.stat().st_size == 0:
            fieldnames: list[str] = []
            for row in flat:
                for key in row:
                    if key not in fieldnames:
                        fieldnames.append(key)
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                writer = _csv.DictWriter(fh, fieldnames=fieldnames,
                                         restval="", extrasaction="raise")
                writer.writeheader()
                writer.writerows(flat)
            return len(flat)

        try:
            with open(path, encoding="utf-8-sig", newline="") as fh:
                reader = _csv.reader(fh, strict=True)
                header = next(reader, None)
        except (UnicodeError, _csv.Error) as exc:
            raise ValueError(f"{path.name}：既有表头读取/解析失败（{exc}）—— 拒绝追加") from None
        if not header or all(name == "" for name in header):
            raise ValueError(f"{path.name}：既有表头为空 —— 拒绝追加")
        if any(name == "" for name in header):
            raise ValueError(f"{path.name}：既有表头含空列名 —— 拒绝追加")
        if len(set(header)) != len(header):
            dups = [name for i, name in enumerate(header) if name in header[:i]]
            raise ValueError(f"{path.name}：既有表头有重复列名 {', '.join(dups)} —— 拒绝追加")
        known = set(header)
        extras: list[str] = []
        for row in flat:
            for key in row:
                if key not in known and key not in extras:
                    extras.append(key)
        if extras:
            raise ValueError(f"{path.name}：出现表头之外的新列 {', '.join(extras)}"
                             " —— 拒绝追加（既有表头不改写）")
        with open(path, "a", encoding="utf-8", newline="") as fh:
            writer = _csv.DictWriter(fh, fieldnames=header, restval="",
                                     extrasaction="raise")
            writer.writerows(flat)
        return len(flat)

    @staticmethod
    def _write_progress(pdir: Path, testid: str, rows_collected: int,
                        total_on_device: int, finished: bool) -> None:
        """落水位 + **"这轮跑完没有"**。

        ★ finished 是水桶模型的关键：它替代了原来靠"数据在哪个目录"
        （`live/` = 进行中、`channel=/` = 已结束）来判断状态的做法。
        报告要靠它决定"要不要剔除被截断的末圈"，判错了就会出现
        "最新比容量骤降"的假象（实测踩过）。
        """
        actual = BucketStoreMixin._count_rows(pdir / "detail.csv")
        if int(rows_collected) != actual:
            log(f"  [桶] 水位参数 {rows_collected} ≠ 明细实际 {actual} 行 —— 按实际写", "ERROR")
        seqid_err = ""
        try:
            last_seqid = BucketStoreMixin._last_seqid(pdir / "detail.csv")
        except (TypeError, ValueError, OverflowError) as exc:
            last_seqid = None
            seqid_err = f"（解析失败：{exc}）"
        if actual > 0 and last_seqid is None:
            # 记 None 是**明确记号**：下一轮 bucket_invariant 会跳过 seqid 检查，
            # 所以这里必须喊出来 —— 否则"检查失效"和"检查通过"从结果上看不出区别。
            log(f"  [桶] 明细 {actual} 行但取不到末行 seqid{seqid_err} —— "
                f"该桶的 seqid 检查暂时失效", "ERROR")
        prog = {
            "testid": testid,
            "rows_collected": actual,
            "total_on_device": total_on_device,
            "finished": bool(finished),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "last_seqid": last_seqid,
            "steps_rows": BucketStoreMixin._count_rows(pdir / "steps.csv"),
        }
        tmp = pdir / f"progress.json.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(prog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, pdir / "progress.json")

    def _manifest_upsert(self, ch: Channel, testid: str, ddir: Path,
                         steps: list[dict[str, Any]], barcode: str,
                         complete: bool,
                         detail_count: int | None = None,
                         annotation: dict[str, Any] | None = None) -> dict[str, Any]:
        """在索引（manifest.jsonl）里记一笔 —— **字段与 collect() 的记录完全一致**。

        为什么必须同格式：下游（make_share 的 summary、报告）会读 `soh`、`barcode`
        这些字段，缺一个就是 KeyError。2026-10-06 第一版就漏了 `soh`，测试当场抓到。

        JSONL 只能追加，所以同一 key 会出现多行；**读的一侧按 key 取最后一行**（= 更新）。
        """
        key = f"{ch.key}|{testid}"
        # ★ `complete` 就是"这轮测试跑完没有"：**没跑完就剔末圈**（数据还在写、容量偏小），
        #   与报告、页面同一口径。增量那条路（complete 可能为 False）也走这里。
        soh = soh_preview(steps, finished=complete) if steps else {"available": False,
                                                                  "reason": "无工步层数据"}
        record = {
            "key": key, "channel": ch.key, "testid": testid,
            "devtype": ch.devtype, "devid": ch.devid,
            "subdevid": ch.subdevid, "chlid": ch.chlid,
            "devtype_name": DEVTYPE_NAMES.get(ch.devtype, "?"),
            "barcode": barcode,
            "collected_at": datetime.now().isoformat(timespec="seconds"),
            "upload_complete": bool(complete),
            "step_count": len(steps),
            "detail_count": (detail_count if detail_count is not None
                             else self._count_rows(ddir / "detail.csv")),
            "dir": str(ddir),
            "parser_version": f"collector {VERSION}",
            "soh": soh,
        }
        if annotation:
            record.update(annotation)
        self.manifest.append(record)
        self.collected.add(key)
        return record
