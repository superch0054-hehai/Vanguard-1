#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据集只读访问层：定位 Run、持锁捕获原始字节、锁外解析/探针。

★ 设计要点：
  · 模块不依赖 collector / console；只复用 data_contract、dataset_info、
    probe 的既有口径，不复制一套业务规则。
  · 读取一个桶必须走 `open_snapshot(run)`：只以 O_CREAT|O_EXCL|O_WRONLY
    创建桶内 `collector.lock` 并写入自身 ASCII pid；只要锁已存在（空/坏/
    死活 pid 都一样）就立刻 `snapshot_busy`，不等待、不清理、不删除、不建目录。
  · 锁内只各读一次 steps.csv / progress.json 的原始 bytes，随即释放锁；
    哈希、JSON/CSV 解析与 probe 指标全部在锁外、基于同一份 bytes 完成。
  · `collector.lock` 是采集器与读取方共享的互斥协议；读取方绝不破坏他人锁。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import time
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from adapters.mapping import Mapping
from adapters.registry import AdapterRegistry
from measurement_contract import ContractError

from data_paths import source_file
import data_contract
import dataset_info

# snapshot_id 只是本次捕获字节内容的内容标识（非持久版本号，不落库、不跨重启）。
SNAPSHOT_ID_VERSION = "snap-v1"
SNAPSHOT_ID_PREFIX = SNAPSHOT_ID_VERSION


class DatasetAccessError(Exception):
    """带稳定 status 的访问错误；消息不得包含绝对路径。"""

    def __init__(self, status: str, message: str = "") -> None:
        self.status = status
        self.message = message
        super().__init__(message)


def _short_channel(full: str) -> str:
    parts = str(full or "").split("-")
    return "-".join(parts[2:]) if len(parts) == 4 else str(full or "")


@dataclass(frozen=True)
class Run:
    """一个已定位的数据集（桶路径只存私有属性，不在公开字段/repr 中）。"""

    run_id: str
    dataset_id: str
    instrument: str
    channel: str
    short_channel: str
    testid: str
    dataset_version: str = ""

    def public_dict(self) -> dict[str, str]:
        return {
            "run_id": self.run_id,
            "dataset_id": self.dataset_id,
            "instrument": self.instrument,
            "channel": self.channel,
            "short_channel": self.short_channel,
            "testid": self.testid,
            "dataset_version": self.dataset_version,
        }


def resolve_run(root: Path, dataset_id) -> Run | None:
    """dataset_id → Run；非法/不存在返回 None（沿用 resolve_dataset 定位语义）。"""
    parsed = data_contract.parse_dataset_id(dataset_id)
    if not parsed:
        return None
    try:
        rec, ddir = dataset_info.resolve_dataset(root, dataset_id)
    except OSError:
        return None
    if ddir is None or not Path(ddir).is_dir():
        return None
    channel = parsed["channel"]
    canonical_id = data_contract.make_dataset_id(
        parsed["instrument_id"], channel, parsed["testid"])
    if not canonical_id:
        return None
    run = Run(
        run_id=canonical_id,
        dataset_id=canonical_id,
        instrument=parsed["instrument_id"],
        channel=channel,
        short_channel=_short_channel(channel),
        testid=parsed["testid"],
        dataset_version=(data_contract.dataset_version(rec)
                         if isinstance(rec, dict) else ""),
    )
    object.__setattr__(run, "_bucket_dir", Path(ddir))
    if isinstance(rec, dict) and rec.get("source_binding"):
        from source_binding import read_binding
        binding = read_binding(Path(ddir))
        if (not binding or binding["dataset_id"] != run.dataset_id
                or binding["mapping_sha256"] != rec.get("mapping_sha256")):
            raise DatasetAccessError("data_corrupt", "source_binding_mismatch")
    if isinstance(rec, dict) and rec.get("source_binding"):
        object.__setattr__(run, "_source_mapping_sha256", rec["mapping_sha256"])
    return run


def resolve_run_for_record(root: Path, rec) -> Run | None:
    """manifest 记录 → Run（不重读 manifest）；非法/无目录返回 None。

    与 `resolve_run` 的区别：调用方已经拿着记录（列表页/看板/grid_live），
    直接由 `data_contract.dataset_id_for_record` + `dataset_info.find_dataset_dirs`
    定位桶，避免每条记录再全量扫描一遍 manifest.jsonl。
    """
    if not isinstance(rec, dict):
        return None
    try:
        dataset_id = data_contract.dataset_id_for_record(rec)
        parsed = data_contract.parse_dataset_id(dataset_id) if dataset_id else None
    except (OSError, TypeError, ValueError):
        return None
    if not parsed:
        return None
    try:
        ddir = dataset_info.find_dataset_dirs(Path(root), rec)
    except OSError:
        return None
    if ddir is None or not Path(ddir).is_dir():
        return None
    channel = parsed["channel"]
    canonical_id = data_contract.make_dataset_id(
        parsed["instrument_id"], channel, parsed["testid"])
    if not canonical_id:
        return None
    run = Run(
        run_id=canonical_id,
        dataset_id=canonical_id,
        instrument=parsed["instrument_id"],
        channel=channel,
        short_channel=_short_channel(channel),
        testid=parsed["testid"],
        dataset_version=data_contract.dataset_version(rec),
    )
    object.__setattr__(run, "_bucket_dir", Path(ddir))
    if isinstance(rec, dict) and rec.get("source_binding"):
        from source_binding import read_binding
        binding = read_binding(Path(ddir))
        if (not binding or binding["dataset_id"] != run.dataset_id
                or binding["mapping_sha256"] != rec.get("mapping_sha256")):
            raise DatasetAccessError("data_corrupt", "source_binding_mismatch")
    if isinstance(rec, dict) and rec.get("source_binding"):
        object.__setattr__(run, "_source_mapping_sha256", rec["mapping_sha256"])
    return run


@dataclass(frozen=True)
class DatasetSnapshot:
    """一次持锁捕获的快照；解析/指标由同一份 bytes 在锁外完成。"""

    run: Run
    steps_bytes: bytes
    steps_sha256: str
    steps: list[dict]
    row_count: int
    progress_bytes: bytes | None
    progress_sha256: str | None
    finished: bool | None
    snapshot_id: str
    lock_window_s: float = field(default=0.0)

    @cached_property
    def canonical_steps(self) -> list[dict]:
        """分析消费者使用标准字段；原始 steps 继续供来源预览使用。

        只转换本次捕获的行，不重新打开桶；映射在捕获时冻结。
        """
        from normalized import assign_step_cycles
        try:
            mapping = getattr(self, "_mapping", None)
            if mapping is None:
                mapping = AdapterRegistry().load_mapping("neware_bts")
            from analysis_profile import require_profile
            require_profile(mapping)
            source = AdapterRegistry().from_capture(mapping, {"steps": self.steps_bytes})
            rows = list(source.iter_table("steps"))
            assign_step_cycles(rows, mapping)
            return rows
        except (ValueError, TypeError, OSError) as exc:
            raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc


_MISSING = object()
_EXTRA = object()


def _sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse_steps_bytes(raw: bytes, mapping: Mapping | None = None) -> list[dict]:
    """按 figures.load_steps 等价口径解析 steps 原始 bytes（锁外调用）。"""
    try:
        text = raw.decode(mapping.definition.get("encoding", "utf-8-sig") if mapping else "utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc
    if "\x00" in text:
        raise DatasetAccessError("data_corrupt", "NUL")
    try:
        reader = csv.DictReader(
            io.StringIO(text, newline=""), strict=True,
            delimiter=mapping.definition.get("delimiter", ",") if mapping else ",",
            restkey=_EXTRA, restval=_MISSING)
        header = reader.fieldnames
        if header and (len(header) != len(set(header)) or any(not h for h in header)):
            raise DatasetAccessError("data_corrupt", "ContractError")
        out: list[dict] = []
        for row in reader:
            for key, value in row.items():
                if key is _EXTRA or value is _MISSING:
                    reason = "extra_fields" if key is _EXTRA else "short_row"
                    raise DatasetAccessError("data_corrupt", reason)
            out.append(row)
        return out
    except csv.Error as exc:
        raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc


def _parse_progress_bytes(raw: bytes | None, row_count: int
                          ) -> tuple[bool | None, str | None]:
    """解析 progress.json 原始 bytes；缺失返回 (None, None)。"""
    if raw is None:
        return None, None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc
    if "\x00" in text:
        raise DatasetAccessError("data_corrupt", "NUL")
    try:
        payload = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc
    if not isinstance(payload, dict):
        raise DatasetAccessError("data_corrupt", "progress_not_object")
    finished_raw = payload.get("finished")
    if finished_raw is None:
        finished = None
    elif isinstance(finished_raw, bool):
        finished = finished_raw
    else:
        raise DatasetAccessError("data_corrupt", "finished_not_bool")
    if "steps_rows" in payload:
        steps_rows = payload["steps_rows"]
        if isinstance(steps_rows, bool) or not isinstance(steps_rows, int):
            raise DatasetAccessError("data_corrupt", "steps_rows_not_int")
        if steps_rows != row_count:
            raise DatasetAccessError("data_corrupt", "steps_rows_mismatch")
    return finished, _sha256_hex(raw)


def _snapshot_id_for(steps_sha256: str, progress_sha256: str | None) -> str:
    progress_part = ("progress=missing" if progress_sha256 is None
                     else f"progress={progress_sha256}")
    return f"{SNAPSHOT_ID_VERSION}:steps={steps_sha256}:{progress_part}"


def _stat_key(st: os.stat_result) -> tuple[int, int]:
    return (int(getattr(st, "st_dev", 0) or 0),
            int(getattr(st, "st_ino", 0) or 0))


def _same_file_stat(st: os.stat_result, key: tuple[int, int]) -> bool:
    cur_dev, cur_ino = _stat_key(st)
    old_dev, old_ino = key
    if old_ino and cur_ino:
        return old_dev == cur_dev and old_ino == cur_ino
    return True


def _remove_created_lock(lock_path: Path, own: bytes,
                         stat_key: tuple[int, int] | None) -> None:
    """异常清理：仅删除仍是本次创建的文件身份（且内容为空/自己 pid 前缀）的锁。"""
    try:
        st = lock_path.stat()
    except OSError:
        return
    if stat_key is not None and not _same_file_stat(st, stat_key):
        return
    try:
        content = lock_path.read_bytes()
    except OSError:
        return
    if content != own and not own.startswith(content):
        return
    try:
        os.unlink(lock_path)
    except OSError:
        pass


def _acquire_lock(lock_path: Path) -> tuple[bytes, tuple[int, int] | None]:
    """只 O_CREAT|O_EXCL|O_WRONLY 创建锁并写自身 ASCII pid；已有锁立即 busy。"""
    own = str(os.getpid()).encode("ascii")
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise DatasetAccessError(
            "snapshot_busy", "数据集正在写入，请稍后重试") from exc
    except OSError as exc:
        raise DatasetAccessError(
            "data_unavailable", f"数据集暂时无法读取（{type(exc).__name__}）") from exc
    stat_key: tuple[int, int] | None = None
    failed: OSError | None = None
    try:
        try:
            # ★ 创建后立刻记录文件身份：后续短写/写失败时内容可能为空或半截，
            #   不能靠 read_bytes()==own 判断；异常清理按文件身份只删自己创建的锁。
            stat_key = _stat_key(os.fstat(fd))
        except OSError:
            stat_key = None
        try:
            written = os.write(fd, own)
            if written != len(own):
                raise OSError("short pid write")
        except OSError as exc:
            failed = exc
    finally:
        try:
            os.close(fd)
        except OSError as exc:
            if failed is None:
                failed = exc
    if failed is not None:
        _remove_created_lock(lock_path, own, stat_key)
        raise DatasetAccessError(
            "data_unavailable", f"数据集暂时无法读取（{type(failed).__name__}）") from failed
    return own, stat_key


def _release_lock(lock_path: Path, own: bytes,
                  stat_key: tuple[int, int] | None) -> None:
    """只删除仍由自己创建、内容仍为自身 pid 的锁文件。"""
    try:
        st = lock_path.stat()
    except OSError:
        return
    if stat_key is not None and not _same_file_stat(st, stat_key):
        return
    try:
        if lock_path.read_bytes() != own:
            return
    except OSError:
        return
    try:
        os.unlink(lock_path)
    except OSError:
        pass


def _read_raw_once(path: Path) -> bytes | None:
    """锁内只调用一次：缺失 → None；权限/IO 失败 → data_unavailable。"""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DatasetAccessError(
            "data_unavailable", f"数据集暂时无法读取（{type(exc).__name__}）") from exc


def open_snapshot(run: Run, *, mapping: Mapping | str | Path | None = None) -> DatasetSnapshot:
    """按 collector.lock 协议捕获 steps/progress 原始字节并解析成快照。"""
    bucket = getattr(run, "_bucket_dir", None)
    if bucket is None:
        raise DatasetAccessError("data_unavailable", "数据集暂时无法读取（no_bucket）")
    try:
        from source_binding import read_binding
        binding = read_binding(Path(bucket))
        if binding and binding["dataset_id"] != run.dataset_id:
            raise ContractError("source_binding_mismatch")
        default = Mapping.from_dict(binding["mapping"]) if binding else "neware_bts"
        selected = AdapterRegistry().load_mapping(mapping if mapping is not None else default)
        if binding and selected.sha256 != binding["mapping_sha256"]:
            raise ContractError("source_binding_mismatch")
        expected = getattr(run, "_source_mapping_sha256", None)
        if expected and (not binding or binding["mapping_sha256"] != expected):
            raise ContractError("source_binding_changed")
        if selected.definition["kind"] != "cycler" or "steps" not in selected.definition["tables"]:
            raise ContractError("工步快照需要 cycler.steps 映射")
    except (ValueError, TypeError, OSError) as exc:
        raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc
    bucket = Path(bucket)
    lock_path = bucket / "collector.lock"
    try:
        source_file(bucket, selected.definition["tables"]["steps"]["file"])
        source_file(bucket, "progress.json")
    except (ValueError, OSError, RuntimeError) as exc:
        raise DatasetAccessError("data_unavailable", "source_path_rejected") from exc
    own, stat_key = _acquire_lock(lock_path)
    window_start = time.perf_counter()
    try:
        steps_raw = _read_raw_once(bucket / selected.definition["tables"]["steps"]["file"])
        progress_raw = _read_raw_once(bucket / "progress.json")
    finally:
        _release_lock(lock_path, own, stat_key)
        window_end = time.perf_counter()
    lock_window_s = max(0.0, window_end - window_start)

    if steps_raw is None:
        raise DatasetAccessError("no_steps", "数据集还没有工步层数据")
    steps_sha256 = _sha256_hex(steps_raw)
    steps = (_parse_steps_bytes(steps_raw) if mapping is None and binding is None
             else _parse_steps_bytes(steps_raw, selected))
    if not steps:
        raise DatasetAccessError("no_steps", "数据集还没有工步层数据")
    row_count = len(steps)
    finished, progress_sha256 = _parse_progress_bytes(progress_raw, row_count)
    snapshot_id = _snapshot_id_for(steps_sha256, progress_sha256)
    snapshot = DatasetSnapshot(
        run=run,
        steps_bytes=steps_raw,
        steps_sha256=steps_sha256,
        steps=steps,
        row_count=row_count,
        progress_bytes=progress_raw,
        progress_sha256=progress_sha256,
        finished=finished,
        snapshot_id=snapshot_id,
        lock_window_s=lock_window_s,
    )

    object.__setattr__(snapshot, "_mapping", selected)
    return snapshot


def snapshot_metrics(snapshot: DatasetSnapshot) -> dict:
    """只吃快照，原样调用 probe.soh_preview / cycle_series（同一 rows/finished）。"""
    import probe
    from analysis_data import require_capacity, capabilities
    try:
        require_capacity(snapshot.canonical_steps)
        soh = probe.soh_preview(snapshot.canonical_steps, finished=snapshot.finished)
        series = probe.cycle_series(snapshot.canonical_steps, finished=snapshot.finished)
    except (OSError, ValueError, TypeError) as exc:
        raise DatasetAccessError("data_corrupt", type(exc).__name__) from exc
    return {
        "capabilities": capabilities(snapshot.canonical_steps),
        "soh": soh,
        "series": series,
        "finished": snapshot.finished,
        "fingerprint": snapshot.steps_sha256,
        "snapshot_id": snapshot.snapshot_id,
        "steps_sha256": snapshot.steps_sha256,
        "progress_sha256": snapshot.progress_sha256,
        "row_count": snapshot.row_count,
    }


__all__ = [
    "SNAPSHOT_ID_VERSION",
    "SNAPSHOT_ID_PREFIX",
    "DatasetAccessError",
    "Run",
    "DatasetSnapshot",
    "resolve_run",
    "resolve_run_for_record",
    "open_snapshot",
    "snapshot_metrics",
]
