#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""展示层 SOH 只读视图：有桶按只读快照现算，无桶/不可读回退 manifest 缓存。

设计要点（批次 7 R5）：
  · 展示层统一走 `display_soh(root, rec) -> dict`，不直接读 steps 文件；
  · 能解析桶且 `dataset_access.open_snapshot` + `snapshot_metrics` 成功时，
    返回 `snapshot_metrics(snapshot)["soh"]`（dict 否则 `{}`；即使
    `available=false` 也不回退缓存）；
  · 无目录 / 无 steps / `no_steps` / `snapshot_busy` / `data_unavailable` /
    `data_corrupt` / 任何异常 → 返回 `rec.get("soh")`（非 dict → `{}`），
    绝不抛错；
  · 历史摘要回退带 data_status=cached、说明与失败原因，不能充当本次分析；
  · 成功结果按来源文件、水位、绑定、身份和实现版本做有界内存缓存
    （上限 2048，`threading.Lock`；命中不取锁、不读文件内容；失败不缓存）；
  · 本模块不 import collector / console，避免循环依赖。
"""
from __future__ import annotations

import threading
import copy
from pathlib import Path

import dataset_access

_CACHE_MAX = 2048
_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple, dict] = {}


def _fallback_soh(rec, reason: str = "data_unavailable") -> dict:
    soh = rec.get("soh") if isinstance(rec, dict) else None
    if not isinstance(soh, dict) or not soh:
        return {}
    result = copy.deepcopy(soh)
    result["data_status"] = "cached"
    result["data_status_note"] = "历史缓存，非本次计算；当前来源暂不可用"
    result["fallback_reason"] = reason
    return result


def display_note(soh) -> str:
    return str(soh.get("data_status_note") or "") if isinstance(soh, dict) else ""


def _stat_sig(path: Path) -> tuple[int, int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (
        int(getattr(st, "st_dev", 0) or 0),
        int(getattr(st, "st_ino", 0) or 0),
        int(getattr(st, "st_mtime_ns", 0) or 0),
        int(getattr(st, "st_size", 0) or 0),
    )


def _cache_put(key: tuple, result: dict) -> None:
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE[key] = copy.deepcopy(result)
            return
        while len(_CACHE) >= _CACHE_MAX:
            try:
                _CACHE.pop(next(iter(_CACHE)))
            except (StopIteration, KeyError):
                break
        _CACHE[key] = copy.deepcopy(result)


def display_soh(root: Path, rec: dict) -> dict:
    """返回该记录用于展示的 SOH 指标 dict；任何失败都回退 manifest 缓存。"""
    fallback = _fallback_soh(rec)
    try:
        if not isinstance(rec, dict):
            return fallback
        run = dataset_access.resolve_run_for_record(Path(root), rec)
        if run is None:
            return fallback
        bucket = getattr(run, "_bucket_dir", None)
        if bucket is None:
            return fallback
        bucket = Path(bucket)
        from source_binding import table_path
        steps = table_path(bucket, "steps")
        if (bucket / "collector.lock").exists():
            return _fallback_soh(rec, "snapshot_busy")
        key = (
            str(bucket),
            _stat_sig(steps) if steps else None,
            _stat_sig(bucket / "progress.json"),
            _stat_sig(bucket / "source.json"),
            run.dataset_id, run.dataset_version,
            _stat_sig(Path(dataset_access.__file__)),
        )
        with _CACHE_LOCK:
            cached = copy.deepcopy(_CACHE.get(key))
        if isinstance(cached, dict):
            return cached
        try:
            snapshot = dataset_access.open_snapshot(run)
        except dataset_access.DatasetAccessError as exc:
            return _fallback_soh(rec, exc.status)
        metrics = dataset_access.snapshot_metrics(snapshot)
        soh = metrics.get("soh") if isinstance(metrics, dict) else None
        if not isinstance(soh, dict):
            return {}
        _cache_put(key, soh)
        return copy.deepcopy(soh)
    except dataset_access.DatasetAccessError as exc:
        return _fallback_soh(rec, exc.status)
    except Exception:  # noqa: BLE001 —— 展示层绝不因单个数据集抛错
        return fallback


__all__ = ["display_soh"]
