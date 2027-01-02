from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .manifest import Manifest


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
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
                CREATE TABLE IF NOT EXISTS sender_tasks (
                    dataset_id TEXT PRIMARY KEY,
                    upload_id TEXT,
                    manifest_sha256 TEXT,
                    source_group TEXT NOT NULL,
                    dataset_directory TEXT NOT NULL,
                    expected_part_count INTEGER NOT NULL,
                    remote_status TEXT NOT NULL,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sender_parts (
                    dataset_id TEXT NOT NULL REFERENCES sender_tasks(dataset_id) ON DELETE CASCADE,
                    part_no INTEGER NOT NULL,
                    local_path TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    last_http_status INTEGER,
                    remote_receipt_id TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (dataset_id, part_no)
                );
                """
            )
        finally:
            connection.close()

    def save_task(
        self,
        manifest: Manifest,
        upload_id: str,
        remote_status: str,
    ) -> None:
        now = utc_now()
        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT manifest_sha256 FROM sender_tasks WHERE dataset_id = ?",
                (manifest.dataset_id,),
            ).fetchone()
            changed = existing is None or existing["manifest_sha256"] != manifest.manifest_sha256
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO sender_tasks(
                        dataset_id, upload_id, manifest_sha256, source_group,
                        dataset_directory, expected_part_count, remote_status,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        manifest.dataset_id,
                        upload_id,
                        manifest.manifest_sha256,
                        manifest.source_group,
                        manifest.dataset_directory,
                        manifest.expected_part_count,
                        remote_status,
                        now,
                        now,
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE sender_tasks SET
                        upload_id = ?, manifest_sha256 = ?, expected_part_count = ?,
                        remote_status = ?, last_error = NULL, updated_at = ?
                    WHERE dataset_id = ?
                    """,
                    (
                        upload_id,
                        manifest.manifest_sha256,
                        manifest.expected_part_count,
                        remote_status,
                        now,
                        manifest.dataset_id,
                    ),
                )
                if changed:
                    connection.execute(
                        "DELETE FROM sender_parts WHERE dataset_id = ?",
                        (manifest.dataset_id,),
                    )

            for item in manifest.files:
                old = connection.execute(
                    "SELECT * FROM sender_parts WHERE dataset_id = ? AND part_no = ?",
                    (manifest.dataset_id, item.part_no),
                ).fetchone()
                if old is None:
                    connection.execute(
                        """
                        INSERT INTO sender_parts(
                            dataset_id, part_no, local_path, filename, file_size,
                            sha256, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'validated', ?, ?)
                        """,
                        (
                            manifest.dataset_id,
                            item.part_no,
                            str(item.local_path),
                            item.filename,
                            item.file_size,
                            item.sha256,
                            now,
                            now,
                        ),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE sender_parts SET
                            local_path = ?, filename = ?, file_size = ?, sha256 = ?,
                            updated_at = ?
                        WHERE dataset_id = ? AND part_no = ?
                        """,
                        (
                            str(item.local_path),
                            item.filename,
                            item.file_size,
                            item.sha256,
                            now,
                            manifest.dataset_id,
                            item.part_no,
                        ),
                    )

    def get_task(self, dataset_id: str) -> dict[str, Any] | None:
        connection = self._connect()
        try:
            task = connection.execute(
                "SELECT * FROM sender_tasks WHERE dataset_id = ?", (dataset_id,)
            ).fetchone()
            if task is None:
                return None
            parts = connection.execute(
                "SELECT * FROM sender_parts WHERE dataset_id = ? ORDER BY part_no",
                (dataset_id,),
            ).fetchall()
            return {"task": dict(task), "parts": [dict(item) for item in parts]}
        finally:
            connection.close()

    def list_tasks(self) -> list[dict[str, Any]]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM sender_tasks ORDER BY updated_at DESC, dataset_id"
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def mark_uploading(self, dataset_id: str, part_no: int) -> None:
        now = utc_now()
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE sender_parts SET
                    status = 'uploading',
                    attempt_count = attempt_count + 1,
                    last_error = NULL,
                    updated_at = ?
                WHERE dataset_id = ? AND part_no = ?
                """,
                (now, dataset_id, part_no),
            )

    def mark_received(
        self,
        dataset_id: str,
        part_no: int,
        http_status: int,
    ) -> None:
        now = utc_now()
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE sender_parts SET
                    status = 'received',
                    last_http_status = ?,
                    remote_receipt_id = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE dataset_id = ? AND part_no = ?
                """,
                (
                    http_status,
                    f"{dataset_id}:{part_no}",
                    now,
                    dataset_id,
                    part_no,
                ),
            )

    def mark_failed(
        self,
        dataset_id: str,
        part_no: int | None,
        http_status: int | None,
        error: str,
    ) -> None:
        now = utc_now()
        with self._transaction() as connection:
            if part_no is not None:
                connection.execute(
                    """
                    UPDATE sender_parts SET
                        status = 'failed',
                        last_http_status = ?,
                        last_error = ?,
                        updated_at = ?
                    WHERE dataset_id = ? AND part_no = ?
                    """,
                    (http_status, error[:1000], now, dataset_id, part_no),
                )
            connection.execute(
                """
                UPDATE sender_tasks SET
                    remote_status = 'failed',
                    last_error = ?,
                    updated_at = ?
                WHERE dataset_id = ?
                """,
                (error[:1000], now, dataset_id),
            )

    def apply_remote_status(self, response: dict[str, Any]) -> None:
        now = utc_now()
        with self._transaction() as connection:
            connection.execute(
                """
                UPDATE sender_tasks SET
                    upload_id = ?, remote_status = ?, last_error = ?, updated_at = ?
                WHERE dataset_id = ?
                """,
                (
                    response.get("upload_id"),
                    response.get("status", "unknown"),
                    response.get("last_error"),
                    now,
                    response.get("dataset_id"),
                ),
            )
            for part in response.get("parts", []):
                local_status = (
                    "received"
                    if part.get("receive_status") == "received"
                    else "validated"
                )
                if part.get("import_status") == "verified":
                    local_status = "verified"
                connection.execute(
                    """
                    UPDATE sender_parts SET
                        status = ?,
                        remote_receipt_id = COALESCE(remote_receipt_id, ?),
                        last_error = ?,
                        updated_at = ?
                    WHERE dataset_id = ? AND part_no = ?
                    """,
                    (
                        local_status,
                        (
                            f"{response.get('dataset_id')}:{part.get('part_no')}"
                            if part.get("receive_status") == "received"
                            else None
                        ),
                        part.get("last_error"),
                        now,
                        response.get("dataset_id"),
                        part.get("part_no"),
                    ),
                )

    def store_manifest_response(self, response: dict[str, Any]) -> None:
        self.apply_remote_status(response)

