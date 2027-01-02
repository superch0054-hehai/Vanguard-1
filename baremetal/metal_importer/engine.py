from __future__ import annotations

import hashlib
import logging
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .tdengine import (
    InsertRow,
    TDengineClient,
    TDengineError,
    tdengine_timestamp_ms,
)
from .workbook import (
    DetailRow,
    WorkbookError,
    iter_detail_rows,
    parse_detail_row,
)

LOG = logging.getLogger(__name__)
UTC8 = timezone(timedelta(hours=8))


class PreflightError(ValueError):
    pass


class VerificationError(RuntimeError):
    pass


@dataclass(slots=True)
class FileStats:
    part_no: int
    filename: str
    data_rows: int = 0
    unique_source_seq_count: int = 0
    duplicate_row_count: int = 0
    seq_start: int | None = None
    seq_end: int | None = None
    absolute_time_min: str | None = None
    absolute_time_max: str | None = None
    qc_1_count: int = 0
    qc_2_count: int = 0
    qc_4_count: int = 0
    qc_counts: Counter[int] | None = None

    def as_db_dict(self) -> dict[str, Any]:
        return {
            "part_no": self.part_no,
            "data_rows": self.data_rows,
            "unique_source_seq_count": self.unique_source_seq_count,
            "duplicate_row_count": self.duplicate_row_count,
            "seq_start": self.seq_start,
            "seq_end": self.seq_end,
            "absolute_time_min": self.absolute_time_min,
            "absolute_time_max": self.absolute_time_max,
            "qc_1_count": self.qc_1_count,
            "qc_2_count": self.qc_2_count,
            "qc_4_count": self.qc_4_count,
        }


@dataclass(slots=True)
class DatasetStats:
    total_rows: int
    unique_source_seq_count: int
    duplicate_row_count: int
    seq_min: int
    seq_max: int
    absolute_sec_min: int
    absolute_sec_max: int
    qc_counts: dict[int, int]
    files: list[FileStats]

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_rows": self.total_rows,
            "unique_source_seq_count": self.unique_source_seq_count,
            "duplicate_row_count": self.duplicate_row_count,
            "seq_min": self.seq_min,
            "seq_max": self.seq_max,
            "absolute_time_min": format_utc8(self.absolute_sec_min),
            "absolute_time_max": format_utc8(self.absolute_sec_max),
            "qc_counts": {str(k): v for k, v in sorted(self.qc_counts.items())},
            "files": [file.as_db_dict() for file in self.files],
        }


@dataclass(slots=True)
class ImportFileResult:
    part_no: int
    ts_min: int
    ts_max: int
    data_rows: int
    qc_counts: dict[int, int]
    duplicate_row_count: int


def format_utc8(epoch_seconds: int) -> str:
    return datetime.fromtimestamp(epoch_seconds, UTC8).strftime("%Y-%m-%d %H:%M:%S")


class SecondOrdinalCounter:
    """Compact per-original-second counter supporting 1,000 physical rows per second."""

    def __init__(self, max_span_seconds: int):
        self.max_span_seconds = max_span_seconds
        self.min_sec: int | None = None
        self.max_sec: int | None = None
        self._base = bytearray()
        self._overflow: dict[int, int] = {}

    @property
    def span(self) -> int:
        if self.min_sec is None or self.max_sec is None:
            return 0
        return self.max_sec - self.min_sec + 1

    def _check_span(self, new_min: int, new_max: int) -> None:
        if new_max - new_min + 1 > self.max_span_seconds:
            raise PreflightError(
                f"time span exceeds configured limit of {self.max_span_seconds} seconds"
            )

    def observe(self, second: int) -> None:
        if self.min_sec is None:
            self.min_sec = second
            self.max_sec = second
            self._base = bytearray(1)
        elif second < self.min_sec:
            self._check_span(second, self.max_sec)
            amount = self.min_sec - second
            self._base = bytearray(amount) + self._base
            self.min_sec = second
        elif second > self.max_sec:
            self._check_span(self.min_sec, second)
            self._base.extend(bytearray(second - self.max_sec))
            self.max_sec = second
        if self.min_sec is None or self.max_sec is None:
            raise AssertionError("counter range was not initialized")
        index = second - self.min_sec
        current = self._base[index]
        if current < 255:
            current += 1
            self._base[index] = current
            count = current
        else:
            count = self._overflow.get(second, 255) + 1
            self._overflow[second] = count
        if count > 1000:
            raise PreflightError(
                f"original second {format_utc8(second)} has more than 1,000 rows"
            )

    def reset_for_import(self, min_sec: int, max_sec: int) -> None:
        span = max_sec - min_sec + 1
        if span > self.max_span_seconds:
            raise PreflightError("time span exceeds configured limit")
        self.min_sec = min_sec
        self.max_sec = max_sec
        self._base = bytearray(span)
        self._overflow.clear()

    def next_ordinal(self, second: int) -> int:
        if (
            self.min_sec is None
            or self.max_sec is None
            or second < self.min_sec
            or second > self.max_sec
        ):
            raise PreflightError(f"second is outside preflight range: {second}")
        index = second - self.min_sec
        current = self._base[index]
        if current < 255:
            self._base[index] = current + 1
            return current
        ordinal = self._overflow.get(second, 255)
        if ordinal > 999:
            raise PreflightError(
                f"original second {format_utc8(second)} exceeds 1,000 physical rows"
            )
        self._overflow[second] = ordinal + 1
        return ordinal


class QcState:
    def __init__(self) -> None:
        self.previous_row: DetailRow | None = None
        self.previous_seq: int | None = None
        self.expected_seq = 1
        self.total_rows = 0
        self.unique_source_seq_count = 0

    def process(self, row: DetailRow) -> tuple[int, bool]:
        exact_duplicate = (
            self.previous_row is not None
            and row.source_seq == self.previous_seq
            and row.canonical() == self.previous_row.canonical()
        )
        if row.source_seq == self.expected_seq:
            self.expected_seq += 1
            self.unique_source_seq_count += 1
        elif exact_duplicate:
            pass
        elif self.previous_seq is None:
            raise PreflightError(f"source_seq must start at 1, found {row.source_seq}")
        else:
            raise PreflightError(
                f"non-contiguous source_seq: expected {self.expected_seq}, found {row.source_seq}"
            )

        qc_flags = 0
        if self.previous_row is not None:
            same_step = (
                row.cycle_no == self.previous_row.cycle_no
                and row.step_no == self.previous_row.step_no
            )
            if same_step:
                delta_ms = (row.absolute_sec - self.previous_row.absolute_sec) * 1000
                if delta_ms > 1000:
                    qc_flags |= 1
                elif delta_ms < 0:
                    qc_flags |= 2
        if exact_duplicate:
            qc_flags |= 4

        self.previous_row = row
        self.previous_seq = row.source_seq
        self.total_rows += 1
        return qc_flags, exact_duplicate


def _verify_archived_file(path: Path, expected_size: int, expected_sha256: str) -> None:
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise PreflightError(f"cannot read archived file {path.name}: {exc}") from exc
    if size != expected_size:
        raise PreflightError(
            f"archived file size mismatch for {path.name}: {size} != {expected_size}"
        )
    if digest.hexdigest() != expected_sha256:
        raise PreflightError(f"archived file SHA-256 mismatch for {path.name}")


def preflight_dataset(
    files: list[dict[str, Any]],
    *,
    max_time_span_days: int,
) -> tuple[DatasetStats, SecondOrdinalCounter]:
    counter = SecondOrdinalCounter(max_time_span_days * 86400)
    qc_state = QcState()
    file_stats: list[FileStats] = []
    global_qc: Counter[int] = Counter()
    seq_min: int | None = None
    seq_max: int | None = None

    for spec in sorted(files, key=lambda item: int(item["part_no"])):
        path = Path(spec["stored_path"])
        _verify_archived_file(path, int(spec["file_size"]), str(spec["sha256"]))
        stats = FileStats(
            part_no=int(spec["part_no"]),
            filename=str(spec["filename"]),
            qc_counts=Counter(),
        )
        file_abs_min: int | None = None
        file_abs_max: int | None = None
        try:
            iterator = iter_detail_rows(path)
            for excel_row, raw in iterator:
                try:
                    row = parse_detail_row(raw, excel_row)
                    counter.observe(row.absolute_sec)
                    # QcState may raise after the counter observed a bad row. Since the
                    # whole preflight aborts on error, no subsequent import can use it.
                    qc_flags, exact_duplicate = qc_state.process(row)
                except (WorkbookError, PreflightError) as exc:
                    raise PreflightError(f"{spec['filename']} row {excel_row}: {exc}") from exc

                stats.data_rows += 1
                file_abs_min = (
                    row.absolute_sec
                    if file_abs_min is None
                    else min(file_abs_min, row.absolute_sec)
                )
                file_abs_max = (
                    row.absolute_sec
                    if file_abs_max is None
                    else max(file_abs_max, row.absolute_sec)
                )
                if stats.seq_start is None:
                    stats.seq_start = row.source_seq
                stats.seq_end = row.source_seq
                if seq_min is None or row.source_seq < seq_min:
                    seq_min = row.source_seq
                if seq_max is None or row.source_seq > seq_max:
                    seq_max = row.source_seq
                if exact_duplicate:
                    stats.duplicate_row_count += 1
                if qc_flags & 1:
                    stats.qc_1_count += 1
                if qc_flags & 2:
                    stats.qc_2_count += 1
                if qc_flags & 4:
                    stats.qc_4_count += 1
                assert stats.qc_counts is not None
                stats.qc_counts[qc_flags] += 1
                global_qc[qc_flags] += 1
        except WorkbookError as exc:
            raise PreflightError(f"{spec['filename']}: {exc}") from exc

        stats.unique_source_seq_count = (
            stats.data_rows - stats.duplicate_row_count
        )
        if file_abs_min is not None:
            stats.absolute_time_min = format_utc8(file_abs_min)
        if file_abs_max is not None:
            stats.absolute_time_max = format_utc8(file_abs_max)
        file_stats.append(stats)
        LOG.info(
            "preflight complete part=%s rows=%s duplicates=%s",
            stats.part_no,
            stats.data_rows,
            stats.duplicate_row_count,
            extra={"part_no": stats.part_no},
        )

    if qc_state.total_rows == 0 or seq_min is None or seq_max is None:
        raise PreflightError("dataset contains no Detail rows")
    return (
        DatasetStats(
            total_rows=qc_state.total_rows,
            unique_source_seq_count=qc_state.unique_source_seq_count,
            duplicate_row_count=sum(item.duplicate_row_count for item in file_stats),
            seq_min=seq_min,
            seq_max=seq_max,
            absolute_sec_min=counter.min_sec if counter.min_sec is not None else 0,
            absolute_sec_max=counter.max_sec if counter.max_sec is not None else 0,
            qc_counts=dict(global_qc),
            files=file_stats,
        ),
        counter,
    )


def import_dataset(
    files: list[dict[str, Any]],
    stats: DatasetStats,
    counter: SecondOrdinalCounter,
    client: TDengineClient,
    table: str,
    *,
    batch_size: int,
    progress_callback: Any | None = None,
) -> list[ImportFileResult]:
    counter.reset_for_import(stats.absolute_sec_min, stats.absolute_sec_max)
    qc_state = QcState()
    expected_by_part = {item.part_no: item for item in stats.files}
    results: list[ImportFileResult] = []

    for spec in sorted(files, key=lambda item: int(item["part_no"])):
        part_no = int(spec["part_no"])
        path = Path(spec["stored_path"])
        expected = expected_by_part[part_no]
        part_qc: Counter[int] = Counter()
        imported_rows = 0
        ts_min: int | None = None
        ts_max: int | None = None
        pending: list[InsertRow] = []

        def flush() -> None:
            nonlocal pending
            client.insert_rows(table, pending)
            pending = []

        try:
            for excel_row, raw in iter_detail_rows(path):
                try:
                    row = parse_detail_row(raw, excel_row)
                    qc_flags, exact_duplicate = qc_state.process(row)
                    ordinal = counter.next_ordinal(row.absolute_sec)
                except (WorkbookError, PreflightError) as exc:
                    raise PreflightError(
                        f"{spec['filename']} row {excel_row}: {exc}"
                    ) from exc
                ts_ms = row.absolute_sec * 1000 + ordinal
                pending.append(
                    InsertRow(
                        ts_ms=ts_ms,
                        source_seq=row.source_seq,
                        cycle_no=row.cycle_no,
                        step_no=row.step_no,
                        jump_no=row.jump_no,
                        work_state=row.work_state,
                        step_elapsed_ms=row.step_elapsed_ms,
                        current_ma=row.current_ma,
                        voltage_v=row.voltage_v,
                        step_capacity_ah=row.step_capacity_ah,
                        step_energy_wh=row.step_energy_wh,
                        qc_flags=qc_flags,
                    )
                )
                imported_rows += 1
                ts_min = ts_ms if ts_min is None else min(ts_min, ts_ms)
                ts_max = ts_ms if ts_max is None else max(ts_max, ts_ms)
                part_qc[qc_flags] += 1
                if len(pending) >= batch_size:
                    flush()
        except WorkbookError as exc:
            raise PreflightError(f"{spec['filename']}: {exc}") from exc
        flush()

        if imported_rows != expected.data_rows:
            raise PreflightError(
                f"row count changed during import for {spec['filename']}: "
                f"{imported_rows} != {expected.data_rows}"
            )
        if dict(part_qc) != dict(expected.qc_counts or {}):
            raise PreflightError(f"qc result changed during import for {spec['filename']}")
        if ts_min is None or ts_max is None:
            raise PreflightError(f"no rows imported for {spec['filename']}")
        result = ImportFileResult(
            part_no=part_no,
            ts_min=ts_min,
            ts_max=ts_max,
            data_rows=imported_rows,
            qc_counts=dict(part_qc),
            duplicate_row_count=sum(v for k, v in part_qc.items() if k & 4),
        )
        results.append(result)
        if progress_callback is not None:
            progress_callback(result)
        LOG.info(
            "import complete part=%s rows=%s ts_min=%s ts_max=%s",
            part_no,
            imported_rows,
            ts_min,
            ts_max,
            extra={"part_no": part_no},
        )
    return results


def verify_dataset(
    client: TDengineClient,
    table: str,
    stats: DatasetStats,
    imported: list[ImportFileResult],
) -> dict[str, Any]:
    basic = client.query(
        f"SELECT COUNT(*), MIN(source_seq), MAX(source_seq), MIN(ts), MAX(ts) FROM {table}"
    )
    if not basic or len(basic[0]) < 5:
        raise VerificationError("unexpected TDengine aggregate response")
    actual_rows = int(basic[0][0])
    actual_seq_min = int(basic[0][1])
    actual_seq_max = int(basic[0][2])
    actual_ts_min = tdengine_timestamp_ms(basic[0][3])
    actual_ts_max = tdengine_timestamp_ms(basic[0][4])

    distinct = client.query(f"SELECT COUNT(DISTINCT source_seq) FROM {table}")
    actual_unique = int(distinct[0][0]) if distinct and distinct[0] else -1
    expected_qc = {int(k): int(v) for k, v in stats.qc_counts.items()}
    expected_ts_min = min(item.ts_min for item in imported)
    expected_ts_max = max(item.ts_max for item in imported)

    checks = {
        "total_rows": (actual_rows, stats.total_rows),
        "unique_source_seq_count": (
            actual_unique,
            stats.unique_source_seq_count,
        ),
        "seq_min": (actual_seq_min, stats.seq_min),
        "seq_max": (actual_seq_max, stats.seq_max),
        "ts_min": (actual_ts_min, expected_ts_min),
        "ts_max": (actual_ts_max, expected_ts_max),
    }
    failures = [name for name, (actual, expected) in checks.items() if actual != expected]
    if failures:
        raise VerificationError(
            "database verification failed: "
            + ", ".join(f"{name}={checks[name][0]} expected {checks[name][1]}" for name in failures)
        )

    qc_rows = client.query(
        f"SELECT qc_flags, COUNT(*) FROM {table} GROUP BY qc_flags"
    )
    actual_qc = {int(row[0]): int(row[1]) for row in qc_rows}
    if actual_qc != expected_qc:
        raise VerificationError(
            f"qc distribution mismatch: actual={actual_qc} expected={expected_qc}"
        )
    return {
        **{name: actual for name, (actual, _) in checks.items()},
        "qc_counts": actual_qc,
    }

