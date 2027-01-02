from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .config import DataSettings
from .manifest import sha256_file
from .scanner import DatasetCandidate, ScanError, parse_detail_name


class DatasetNotReady(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ReadyMarker:
    filenames: frozenset[str]
    expected_sizes: dict[str, int]
    expected_hashes: dict[str, str]


def _read_ready_marker(directory: Path) -> ReadyMarker | None:
    marker = directory / "_READY.json"
    if not marker.is_file():
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetNotReady(f"invalid _READY.json: {exc}") from exc
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list) or not files:
        raise DatasetNotReady("_READY.json must contain a non-empty files array")
    names: set[str] = set()
    sizes: dict[str, int] = {}
    hashes: dict[str, str] = {}
    for item in files:
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict) and isinstance(item.get("filename"), str):
            name = item["filename"]
            if "file_size" in item:
                size = item["file_size"]
                if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                    raise DatasetNotReady("invalid file_size in _READY.json")
                sizes[name] = size
            if "sha256" in item:
                digest = item["sha256"]
                if not isinstance(digest, str) or len(digest) != 64:
                    raise DatasetNotReady("invalid sha256 in _READY.json")
                hashes[name] = digest.lower()
        else:
            raise DatasetNotReady("invalid file entry in _READY.json")
        if Path(name).name != name or parse_detail_name(name) is None:
            raise DatasetNotReady(f"invalid Detail filename in _READY.json: {name}")
        if name in names:
            raise DatasetNotReady(f"duplicate filename in _READY.json: {name}")
        names.add(name)
    expected = payload.get("expected_part_count")
    if expected is not None and expected != len(names):
        raise DatasetNotReady("_READY.json expected_part_count does not match files")
    return ReadyMarker(
        filenames=frozenset(names),
        expected_sizes=sizes,
        expected_hashes=hashes,
    )


def _verify_marker(candidate: DatasetCandidate, marker: ReadyMarker) -> None:
    actual = {item.path.name for item in candidate.files}
    if actual != set(marker.filenames):
        raise DatasetNotReady(
            "_READY.json file list does not match discovered Detail files"
        )
    for item in candidate.files:
        stat = item.path.stat()
        expected_size = marker.expected_sizes.get(item.path.name)
        if expected_size is not None and stat.st_size != expected_size:
            raise DatasetNotReady(f"size differs from _READY.json: {item.path.name}")
        expected_hash = marker.expected_hashes.get(item.path.name)
        if expected_hash is not None:
            digest, _size = sha256_file(item.path)
            if digest != expected_hash:
                raise DatasetNotReady(f"SHA-256 differs from _READY.json: {item.path.name}")


def _file_is_unlocked(path: Path) -> bool:
    try:
        handle = path.open("r+b")
    except OSError:
        return False
    try:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return False
            finally:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
    finally:
        handle.close()
    return True


def _verify_zip(path: Path) -> None:
    try:
        with ZipFile(path) as archive:
            bad = archive.testzip()
    except (BadZipFile, OSError) as exc:
        raise DatasetNotReady(f"invalid xlsx zip container: {path.name}") from exc
    if bad is not None:
        raise DatasetNotReady(f"corrupt xlsx member {bad} in {path.name}")


def wait_until_ready(candidate: DatasetCandidate, settings: DataSettings) -> None:
    directory = candidate.files[0].path.parent
    marker = _read_ready_marker(directory) if settings.use_ready_marker else None
    if marker is not None:
        _verify_marker(candidate, marker)
        for item in candidate.files:
            if not _file_is_unlocked(item.path):
                raise DatasetNotReady(f"file is locked: {item.path.name}")
            if settings.verify_zip:
                _verify_zip(item.path)
        return

    previous: dict[Path, tuple[int, int]] | None = None
    stable_count = 0
    stable_since: float | None = None
    deadline = time.monotonic() + max(
        settings.min_stable_seconds,
        settings.stability_interval_seconds * (settings.stability_checks - 1),
    ) + max(1.0, settings.stability_interval_seconds * 2)

    while True:
        now = time.time()
        monotonic = time.monotonic()
        signature: dict[Path, tuple[int, int]] = {}
        for item in candidate.files:
            stat = item.path.stat()
            signature[item.path] = (stat.st_size, stat.st_mtime_ns)
            if now - stat.st_mtime < settings.min_stable_seconds:
                previous = None
                stable_count = 0
                stable_since = None
                break
        else:
            if signature == previous:
                stable_count += 1
            else:
                previous = signature
                stable_count = 1
                stable_since = monotonic

        elapsed = 0.0 if stable_since is None else monotonic - stable_since
        if (
            stable_count >= settings.stability_checks
            and elapsed >= settings.min_stable_seconds
        ):
            for item in candidate.files:
                if not _file_is_unlocked(item.path):
                    raise DatasetNotReady(f"file is locked: {item.path.name}")
                if settings.verify_zip:
                    _verify_zip(item.path)
            return
        if monotonic >= deadline:
            raise DatasetNotReady(
                f"dataset was not stable within readiness window: {candidate.dataset_id}"
            )
        time.sleep(max(0.05, settings.stability_interval_seconds))

