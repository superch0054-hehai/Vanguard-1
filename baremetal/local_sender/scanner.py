from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


_DETAIL_FILE = re.compile(r"^(.+)_Detail(?:_(\d{3}))?\.xlsx$")
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class ScanError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class DetailFile:
    part_no: int
    prefix: str
    path: Path


@dataclass(frozen=True, slots=True)
class DatasetCandidate:
    source_group: str
    dataset_directory: str
    dataset_id: str
    files: tuple[DetailFile, ...]

    @property
    def expected_part_count(self) -> int:
        return len(self.files)


def expected_filename(prefix: str, part_no: int) -> str:
    if part_no == 1:
        return f"{prefix}_Detail.xlsx"
    return f"{prefix}_Detail_{part_no:03d}.xlsx"


def parse_detail_name(name: str) -> tuple[str, int] | None:
    if name.startswith("~$") or not name.endswith(".xlsx"):
        return None
    match = _DETAIL_FILE.fullmatch(name)
    if not match:
        return None
    prefix = match.group(1)
    suffix = match.group(2)
    part_no = 1 if suffix is None else int(suffix)
    if suffix is not None and part_no < 2:
        return None
    if part_no > 999:
        return None
    if expected_filename(prefix, part_no) != name:
        return None
    return prefix, part_no


def scan_dataset_directory(
    source_group: str,
    dataset_directory: str,
    directory: Path,
) -> DatasetCandidate:
    if not _SAFE_COMPONENT.fullmatch(source_group):
        raise ScanError(f"unsafe source group: {source_group}")
    if not _SAFE_COMPONENT.fullmatch(dataset_directory):
        raise ScanError(f"unsafe dataset directory: {dataset_directory}")
    found: list[DetailFile] = []
    prefixes: set[str] = set()
    for path in directory.iterdir():
        if not path.is_file():
            continue
        parsed = parse_detail_name(path.name)
        if parsed is None:
            continue
        prefix, part_no = parsed
        prefixes.add(prefix)
        found.append(DetailFile(part_no=part_no, prefix=prefix, path=path))
    if not found:
        raise ScanError(f"no Detail files found in {directory}")
    if len(prefixes) != 1:
        raise ScanError(
            f"multiple Detail file prefixes in {dataset_directory}: {sorted(prefixes)}"
        )
    found.sort(key=lambda item: item.part_no)
    parts = [item.part_no for item in found]
    if parts != list(range(1, len(found) + 1)):
        raise ScanError(
            f"Detail part numbers in {dataset_directory} must be contiguous from 1: {parts}"
        )
    dataset_id = f"{source_group}/{dataset_directory}"
    if len(dataset_id) > 64:
        raise ScanError(f"dataset_id exceeds 64 characters: {dataset_id}")
    return DatasetCandidate(
        source_group=source_group,
        dataset_directory=dataset_directory,
        dataset_id=dataset_id,
        files=tuple(found),
    )


def scan_root(
    root: str | Path,
    source_groups: Iterable[str],
) -> tuple[list[DatasetCandidate], list[dict[str, str]]]:
    data_root = Path(root)
    candidates: list[DatasetCandidate] = []
    errors: list[dict[str, str]] = []
    for group in source_groups:
        group_dir = data_root / group
        if not group_dir.is_dir():
            errors.append(
                {"dataset_id": group, "error": f"source group directory not found: {group_dir}"}
            )
            continue
        for dataset_dir in sorted(group_dir.iterdir()):
            if not dataset_dir.is_dir() or dataset_dir.name.startswith("."):
                continue
            try:
                candidate = scan_dataset_directory(
                    group, dataset_dir.name, dataset_dir
                )
                candidates.append(candidate)
            except ScanError as exc:
                # Directories without Detail files are ignored; malformed Detail
                # sets are reported and never uploaded.
                if "no Detail files found" not in str(exc):
                    errors.append(
                        {
                            "dataset_id": f"{group}/{dataset_dir.name}",
                            "error": str(exc),
                        }
                    )
    return candidates, errors

