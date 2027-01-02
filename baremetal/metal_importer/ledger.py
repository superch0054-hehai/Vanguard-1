from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .manifest import DatasetManifest


class LedgerError(RuntimeError):
    pass


class LedgerConflict(LedgerError):
    pass


class LedgerNotFound(LedgerError):
    pass


class LedgerStateError(LedgerError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Ledger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS datasets (
                    upload_id TEXT PRIMARY KEY,
                    dataset_id TEXT NOT NULL UNIQUE,
                    source_group TEXT NOT NULL,
                    dataset_directory TEXT NOT NULL,
                    source_file_prefix TEXT NOT NULL,
                    expected_part_count INTEGER NOT NULL,
                    received_part_count INTEGER NOT NULL DEFAULT 0,
                    manifest_json TEXT NOT NULL,
                    manifest_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS parts (
                    upload_id TEXT NOT NULL REFERENCES datasets(upload_id) ON DELETE CASCADE,
                    part_no INTEGER NOT NULL,
                    filename TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    mtime_utc8 TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    stored_path TEXT,
                    receive_status TEXT NOT NULL DEFAULT 'waiting',
                    import_status TEXT NOT NULL DEFAULT 'pending',
                    received_at TEXT,
                    imported_at TEXT,
                    data_rows INTEGER,
                    unique_source_seq_count INTEGER,
                    duplicate_row_count INTEGER,
                    seq_start INTEGER,
                    seq_end INTEGER,
                    absolute_time_min TEXT,
                    absolute_time_max TEXT,
                    ts_min TEXT,
                    ts_max TEXT,
                    qc_1_count INTEGER NOT NULL DEFAULT 0,
                    qc_2_count INTEGER NOT NULL DEFAULT 0,
                    qc_4_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    PRIMARY KEY (upload_id, part_no)
                );
                """
            )
        finally:
            connection.close()

    def create_or_get_dataset(self, manifest: DatasetManifest) -> tuple[dict[str, Any], bool]:
        now = utc_now()
        with self._transaction() as connection:
            row = connection.execute(
                "SELECT * FROM datasets WHERE dataset_id = ?", (manifest.dataset_id,)
            ).fetchone()
            if row is not None:
                if row["manifest_sha256"] != manifest.manifest_sha256:
                    raise LedgerConflict("dataset_id already exists with a different manifest")
                return self._dataset_dict(connection, row["upload_id"]), False

            upload_id = uuid.uuid4().hex
            connection.execute(
                """
                INSERT INTO datasets(
                    upload_id, dataset_id, source_group, dataset_directory,
                    source_file_prefix, expected_part_count, manifest_json,
                    manifest_sha256, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting_for_parts', ?, ?)
                """,
                (
                    upload_id,
                    manifest.dataset_id,
                    manifest.source_group,
                    manifest.dataset_directory,
                    manifest.source_file_prefix,
                    manifest.expected_part_count,
                    manifest.canonical_json(),
                    manifest.manifest_sha256,
                    now,
                    now,
                ),
            )
            for spec in manifest.files:
                connection.execute(
                    """
                    INSERT INTO parts(
                        upload_id, part_no, filename, file_size, mtime_utc8, sha256
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        upload_id,
                        spec.part_no,
                        spec.filename,
                        spec.file_size,
                        spec.mtime_utc8,
                        spec.sha256,
                    ),
                )
            return self._dataset_dict(connection, upload_id), True

    def _dataset_dict(self, connection: sqlite3.Connection, upload_id: str) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM datasets WHERE upload_id = ?", (upload_id,)
        ).fetchone()
        if row is None:
            raise LedgerNotFound(upload_id)
        parts = connection.execute(
            "SELECT * FROM parts WHERE upload_id = ? ORDER BY part_no", (upload_id,)
        ).fetchall()
        return {
            "dataset": dict(row),
            "parts": [dict(part) for part in parts],
        }

    def get_dataset(self, upload_id: str) -> dict[str, Any]:
        connection = self._connect()
        try:
            return self._dataset_dict(connection, upload_id)
        finally:
            connection.close()

    def record_received(
        self,
        upload_id: str,
        part_no: int,
        stored_path: str,
        file_size: int,
        sha256: str,
    ) -> tuple[dict[str, Any], bool]:
        now = utc_now()
        with self._transaction() as connection:
            dataset = connection.execute(
                "SELECT * FROM datasets WHERE upload_id = ?", (upload_id,)
            ).fetchone()
            if dataset is None:
                raise LedgerNotFound(upload_id)
            part = connection.execute(
                "SELECT * FROM parts WHERE upload_id = ? AND part_no = ?",
                (upload_id, part_no),
            ).fetchone()
            if part is None:
                raise LedgerNotFound(f"{upload_id}/parts/{part_no}")

            if part["sha256"] != sha256 or part["file_size"] != file_size:
                raise LedgerConflict("uploaded file does not match manifest")
            if part["receive_status"] == "received":
                if part["stored_path"] != stored_path:
                    raise LedgerConflict("part was already received at a different path")
                return self._dataset_dict(connection, upload_id), False

            connection.execute(
                """
                UPDATE parts
                SET stored_path = ?, receive_status = 'received', received_at = ?
                WHERE upload_id = ? AND part_no = ?
                """,
                (stored_path, now, upload_id, part_no),
            )
            received = connection.execute(
                "SELECT COUNT(*) FROM parts WHERE upload_id = ? AND receive_status = 'received'",
                (upload_id,),
            ).fetchone()[0]
            if dataset["status"] not in ("preflighting", "importing", "verified", "completed"):
                new_status = (
                    "ready_for_import"
                    if received == dataset["expected_part_count"]
                    else "waiting_for_parts"
                )
                connection.execute(
                    """
                    UPDATE datasets
                    SET received_part_count = ?, status = ?, updated_at = ?
                    WHERE upload_id = ?
                    """,
                    (received, new_status, now, upload_id),
                )
            else:
                connection.execute(
                    "UPDATE datasets SET received_part_count = ?, updated_at = ? WHERE upload_id = ?",
                    (received, now, upload_id),
                )
            return self._dataset_dict(connection, upload_id), True

    def claim_next_dataset(self) -> dict[str, Any] | None:
        with self._transaction() as connection:
            row = connection.execute(
                """
                SELECT upload_id FROM datasets
                WHERE status = 'ready_for_import'
                ORDER BY created_at, upload_id LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            now = utc_now()
            connection.execute(
                """
                UPDATE datasets
                SET status = 'preflighting', last_error = NULL, updated_at = ?
                WHERE upload_id = ?
                """,
                (now, row["upload_id"]),
            )
            return self._dataset_dict(connection, row["upload_id"])

    def recover_in_progress(self) -> int:
        now = utc_now()
        with self._transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE datasets
                SET status = 'ready_for_import', updated_at = ?
                WHERE status IN ('preflighting', 'importing')
                """,
                (now,),
            )
            return cursor.rowcount

    def update_status(self, upload_id: str, status: str, error: str | None = None) -> None:
        with self._transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE datasets SET status = ?, last_error = ?, updated_at = ?
                WHERE upload_id = ?
                """,
                (status, error, utc_now(), upload_id),
            )
            if cursor.rowcount != 1:
                raise LedgerNotFound(upload_id)

    def save_preflight(self, upload_id: str, part_stats: list[dict[str, Any]]) -> None:
        now = utc_now()
        with self._transaction() as connection:
            for stats in part_stats:
                connection.execute(
                    """
                    UPDATE parts SET
                        import_status = 'preflight_passed',
                        data_rows = ?,
                        unique_source_seq_count = ?,
                        duplicate_row_count = ?,
                        seq_start = ?,
                        seq_end = ?,
                        absolute_time_min = ?,
                        absolute_time_max = ?,
                        qc_1_count = ?,
                        qc_2_count = ?,
                        qc_4_count = ?,
                        last_error = NULL
                    WHERE upload_id = ? AND part_no = ?
                    """,
                    (
                        stats["data_rows"],
                        stats["unique_source_seq_count"],
                        stats["duplicate_row_count"],
                        stats["seq_start"],
                        stats["seq_end"],
                        stats["absolute_time_min"],
                        stats["absolute_time_max"],
                        stats["qc_1_count"],
                        stats["qc_2_count"],
                        stats["qc_4_count"],
                        upload_id,
                        stats["part_no"],
                    ),
                )
            connection.execute(
                """
                UPDATE datasets SET status = 'preflight_passed', updated_at = ?
                WHERE upload_id = ?
                """,
                (now, upload_id),
            )

    def mark_part_imported(
        self,
        upload_id: str,
        part_no: int,
        *,
        ts_min: int,
        ts_max: int,
        qc_counts: dict[int, int],
        duplicate_row_count: int,
    ) -> None:
        qc_1 = sum(v for k, v in qc_counts.items() if k & 1)
        qc_2 = sum(v for k, v in qc_counts.items() if k & 2)
        qc_4 = sum(v for k, v in qc_counts.items() if k & 4)
        with self._transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE parts SET
                    import_status = 'imported',
                    imported_at = ?,
                    ts_min = ?,
                    ts_max = ?,
                    qc_1_count = ?,
                    qc_2_count = ?,
                    qc_4_count = ?,
                    duplicate_row_count = ?,
                    last_error = NULL
                WHERE upload_id = ? AND part_no = ?
                """,
                (
                    utc_now(),
                    str(ts_min),
                    str(ts_max),
                    int(qc_1),
                    int(qc_2),
                    int(qc_4),
                    duplicate_row_count,
                    upload_id,
                    part_no,
                ),
            )
            if cursor.rowcount != 1:
                raise LedgerNotFound(f"{upload_id}/parts/{part_no}")

    def mark_verified(self, upload_id: str) -> None:
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE parts SET import_status = 'verified', last_error = NULL
                WHERE upload_id = ? AND receive_status = 'received'
                """,
                (upload_id,),
            )
            cursor = connection.execute(
                """
                UPDATE datasets
                SET status = 'verified', last_error = NULL, updated_at = ?
                WHERE upload_id = ?
                """,
                (utc_now(), upload_id),
            )
            if cursor.rowcount != 1:
                raise LedgerNotFound(upload_id)

    def retry_dataset(self, upload_id: str) -> None:
        with self._transaction() as connection:
            dataset = connection.execute(
                "SELECT * FROM datasets WHERE upload_id = ?", (upload_id,)
            ).fetchone()
            if dataset is None:
                raise LedgerNotFound(upload_id)
            received = connection.execute(
                "SELECT COUNT(*) FROM parts WHERE upload_id = ? AND receive_status = 'received'",
                (upload_id,),
            ).fetchone()[0]
            if received != dataset["expected_part_count"]:
                raise LedgerStateError("cannot retry before every part is received")
            connection.execute(
                """
                UPDATE parts SET import_status = 'pending', last_error = NULL
                WHERE upload_id = ?
                """,
                (upload_id,),
            )
            connection.execute(
                """
                UPDATE datasets
                SET status = 'ready_for_import', last_error = NULL, updated_at = ?
                WHERE upload_id = ?
                """,
                (utc_now(), upload_id),
            )

    def manifest_for_import(self, dataset: dict[str, Any]) -> DatasetManifest:
        return validate_stored_manifest(dataset)


def validate_stored_manifest(dataset: dict[str, Any]) -> DatasetManifest:
    from .manifest import validate_manifest

    data = json.loads(dataset["dataset"]["manifest_json"])
    groups = (dataset["dataset"]["source_group"],)
    max_size = max(part["file_size"] for part in dataset["parts"])
    return validate_manifest(data, groups, max_size)
