from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .scanner import DatasetCandidate


class ManifestError(ValueError):
    pass


UTC8 = timezone(timedelta(hours=8))


@dataclass(frozen=True, slots=True)
class ManifestFile:
    part_no: int
    filename: str
    file_size: int
    mtime_utc8: str
    sha256: str
    local_path: Path


@dataclass(frozen=True, slots=True)
class Manifest:
    dataset_id: str
    source_group: str
    dataset_directory: str
    source_file_prefix: str
    importer_schema_version: str
    expected_part_count: int
    files: tuple[ManifestFile, ...]
    manifest_sha256: str

    def api_payload(self) -> dict[str, object]:
        return {
            "dataset_id": self.dataset_id,
            "source_group": self.source_group,
            "dataset_directory": self.dataset_directory,
            "source_file_prefix": self.source_file_prefix,
            "importer_schema_version": self.importer_schema_version,
            "files": [
                {
                    "part_no": item.part_no,
                    "filename": item.filename,
                    "file_size": item.file_size,
                    "mtime_utc8": item.mtime_utc8,
                    "sha256": item.sha256,
                }
                for item in self.files
            ],
            "expected_part_count": self.expected_part_count,
        }


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def build_manifest(candidate: DatasetCandidate) -> Manifest:
    if not candidate.files:
        raise ManifestError("dataset has no Detail files")
    prefixes = {item.prefix for item in candidate.files}
    if len(prefixes) != 1:
        raise ManifestError("dataset has multiple Detail file prefixes")
    prefix = next(iter(prefixes))
    files: list[ManifestFile] = []
    for item in candidate.files:
        stat = item.path.stat()
        digest, size = sha256_file(item.path)
        if size != stat.st_size:
            raise ManifestError(f"file changed while hashing: {item.path.name}")
        mtime = datetime.fromtimestamp(stat.st_mtime, UTC8).isoformat()
        files.append(
            ManifestFile(
                part_no=item.part_no,
                filename=item.path.name,
                file_size=size,
                mtime_utc8=mtime,
                sha256=digest,
                local_path=item.path.resolve(),
            )
        )
    payload = {
        "dataset_id": candidate.dataset_id,
        "source_group": candidate.source_group,
        "dataset_directory": candidate.dataset_directory,
        "source_file_prefix": prefix,
        "importer_schema_version": "1.0",
        "files": [
            {
                "part_no": item.part_no,
                "filename": item.filename,
                "file_size": item.file_size,
                "mtime_utc8": item.mtime_utc8,
                "sha256": item.sha256,
            }
            for item in files
        ],
        "expected_part_count": len(files),
    }
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return Manifest(
        dataset_id=candidate.dataset_id,
        source_group=candidate.source_group,
        dataset_directory=candidate.dataset_directory,
        source_file_prefix=prefix,
        importer_schema_version="1.0",
        expected_part_count=len(files),
        files=tuple(files),
        manifest_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )

