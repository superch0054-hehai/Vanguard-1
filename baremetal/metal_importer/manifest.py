from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ManifestError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FileSpec:
    part_no: int
    filename: str
    file_size: int
    mtime_utc8: str
    sha256: str


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    dataset_id: str
    source_group: str
    dataset_directory: str
    source_file_prefix: str
    importer_schema_version: str
    files: tuple[FileSpec, ...]
    expected_part_count: int
    manifest_sha256: str

    def canonical_json(self) -> str:
        return json.dumps(
            {
                "dataset_id": self.dataset_id,
                "source_group": self.source_group,
                "dataset_directory": self.dataset_directory,
                "source_file_prefix": self.source_file_prefix,
                "importer_schema_version": self.importer_schema_version,
                "files": [
                    {
                        "part_no": f.part_no,
                        "filename": f.filename,
                        "file_size": f.file_size,
                        "mtime_utc8": f.mtime_utc8,
                        "sha256": f.sha256,
                    }
                    for f in self.files
                ],
                "expected_part_count": self.expected_part_count,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )


def subtable_name(dataset_id: str) -> str:
    return "detail_" + hashlib.sha256(dataset_id.encode("utf-8")).hexdigest()[:24]


def expected_detail_filename(prefix: str, part_no: int) -> str:
    if part_no == 1:
        return f"{prefix}_Detail.xlsx"
    return f"{prefix}_Detail_{part_no:03d}.xlsx"


def parse_detail_filename(filename: str, prefix: str | None = None) -> tuple[str, int] | None:
    if filename.startswith("~$") or not filename.endswith(".xlsx"):
        return None
    if prefix is None:
        match = re.fullmatch(r"(.+)_Detail(?:_(\d{3}))?\.xlsx", filename)
    else:
        match = re.fullmatch(re.escape(prefix) + r"_Detail(?:_(\d{3}))?\.xlsx", filename)
    if not match:
        return None
    if prefix is None:
        parsed_prefix = match.group(1)
        suffix = match.group(2)
    else:
        parsed_prefix = prefix
        suffix = match.group(1)
    part_no = 1 if suffix is None else int(suffix)
    if suffix is not None and part_no < 2:
        return None
    if part_no > 999:
        return None
    if expected_detail_filename(parsed_prefix, part_no) != filename:
        return None
    return parsed_prefix, part_no


def discover_detail_files(dataset_dir: str | Path) -> list[tuple[int, Path]]:
    directory = Path(dataset_dir)
    found: list[tuple[int, str, Path]] = []
    prefixes: set[str] = set()
    for path in directory.iterdir():
        if not path.is_file():
            continue
        parsed = parse_detail_filename(path.name)
        if parsed is None:
            continue
        prefix, part_no = parsed
        prefixes.add(prefix)
        found.append((part_no, prefix, path))
    if len(prefixes) != 1:
        raise ManifestError(f"expected exactly one Detail file prefix, found {sorted(prefixes)}")
    found.sort(key=lambda item: item[0])
    parts = [item[0] for item in found]
    if parts != list(range(1, len(parts) + 1)):
        raise ManifestError(f"Detail part numbers must be contiguous from 1, found {parts}")
    return [(part_no, path) for part_no, _, path in found]


def _safe_component(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _SAFE_NAME.fullmatch(value):
        raise ManifestError(f"invalid {field}")
    return value


def validate_manifest(
    payload: dict[str, Any],
    allowed_source_groups: tuple[str, ...] | list[str],
    max_file_size: int,
) -> DatasetManifest:
    if not isinstance(payload, dict):
        raise ManifestError("manifest must be a JSON object")

    source_group = _safe_component(payload.get("source_group"), "source_group")
    if source_group not in allowed_source_groups:
        raise ManifestError(f"source_group is not allowed: {source_group}")
    dataset_directory = _safe_component(payload.get("dataset_directory"), "dataset_directory")
    prefix = _safe_component(payload.get("source_file_prefix"), "source_file_prefix")
    dataset_id = f"{source_group}/{dataset_directory}"
    if payload.get("dataset_id") != dataset_id:
        raise ManifestError(f"dataset_id must equal {dataset_id}")
    if len(dataset_id) > 64:
        raise ManifestError("dataset_id exceeds the NCHAR(64) tag capacity")

    version = payload.get("importer_schema_version")
    if version != "1.0":
        raise ManifestError("importer_schema_version must be '1.0'")

    expected = payload.get("expected_part_count")
    if isinstance(expected, bool) or not isinstance(expected, int) or not 1 <= expected <= 999:
        raise ManifestError("expected_part_count must be an integer from 1 to 999")

    raw_files = payload.get("files")
    if not isinstance(raw_files, list) or len(raw_files) != expected:
        raise ManifestError("files length must equal expected_part_count")

    files: list[FileSpec] = []
    seen_parts: set[int] = set()
    for item in raw_files:
        if not isinstance(item, dict):
            raise ManifestError("each files entry must be an object")
        part_no = item.get("part_no")
        if isinstance(part_no, bool) or not isinstance(part_no, int) or not 1 <= part_no <= expected:
            raise ManifestError("invalid part_no")
        if part_no in seen_parts:
            raise ManifestError(f"duplicate part_no {part_no}")
        seen_parts.add(part_no)

        filename = item.get("filename")
        if not isinstance(filename, str) or Path(filename).name != filename or "/" in filename or "\\" in filename:
            raise ManifestError("filename must be a basename")
        if filename != expected_detail_filename(prefix, part_no):
            raise ManifestError(f"filename does not match prefix and part_no: {filename}")

        file_size = item.get("file_size")
        if isinstance(file_size, bool) or not isinstance(file_size, int) or not 0 < file_size <= max_file_size:
            raise ManifestError(f"invalid file_size for part {part_no}")
        sha256 = item.get("sha256")
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
            raise ManifestError(f"invalid sha256 for part {part_no}")
        mtime_utc8 = item.get("mtime_utc8")
        if not isinstance(mtime_utc8, str) or not mtime_utc8.strip():
            raise ManifestError(f"invalid mtime_utc8 for part {part_no}")
        files.append(
            FileSpec(
                part_no=part_no,
                filename=filename,
                file_size=file_size,
                mtime_utc8=mtime_utc8,
                sha256=sha256,
            )
        )

    if sorted(seen_parts) != list(range(1, expected + 1)):
        raise ManifestError("part_no values must be contiguous from 1")
    files.sort(key=lambda item: item.part_no)

    partial = DatasetManifest(
        dataset_id=dataset_id,
        source_group=source_group,
        dataset_directory=dataset_directory,
        source_file_prefix=prefix,
        importer_schema_version=version,
        files=tuple(files),
        expected_part_count=expected,
        manifest_sha256="",
    )
    digest = hashlib.sha256(partial.canonical_json().encode("utf-8")).hexdigest()
    return DatasetManifest(
        dataset_id=dataset_id,
        source_group=source_group,
        dataset_directory=dataset_directory,
        source_file_prefix=prefix,
        importer_schema_version=version,
        files=tuple(files),
        expected_part_count=expected,
        manifest_sha256=digest,
    )


def build_manifest(
    source_group: str,
    dataset_directory: str,
    dataset_dir: str | Path,
    allowed_source_groups: tuple[str, ...] | list[str],
    max_file_size: int,
) -> DatasetManifest:
    files = discover_detail_files(dataset_dir)
    prefix = parse_detail_filename(files[0][1].name)
    if prefix is None:
        raise ManifestError("unable to determine file prefix")
    prefix_value = prefix[0]
    entries = []
    for part_no, path in files:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
        stat = path.stat()
        mtime = stat.st_mtime
        from datetime import datetime, timedelta, timezone

        mtime_utc8 = datetime.fromtimestamp(mtime, timezone(timedelta(hours=8))).isoformat()
        entries.append(
            {
                "part_no": part_no,
                "filename": path.name,
                "file_size": size,
                "mtime_utc8": mtime_utc8,
                "sha256": digest.hexdigest(),
            }
        )
    payload = {
        "dataset_id": f"{source_group}/{dataset_directory}",
        "source_group": source_group,
        "dataset_directory": dataset_directory,
        "source_file_prefix": prefix_value,
        "importer_schema_version": "1.0",
        "files": entries,
        "expected_part_count": len(entries),
    }
    return validate_manifest(payload, allowed_source_groups, max_file_size)

