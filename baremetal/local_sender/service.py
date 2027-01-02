from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from .completion import DatasetNotReady, wait_until_ready
from .config import AppConfig
from .manifest import Manifest, build_manifest
from .scanner import DatasetCandidate, scan_dataset_directory, scan_root
from .state_store import StateStore
from .uploader import SenderApiError, SenderHttpClient


LOG = logging.getLogger(__name__)


class SenderService:
    def __init__(self, config: AppConfig):
        self.config = config
        self.client = SenderHttpClient(config.server)
        self.store = StateStore(config.state.db_path)

    def scan(self) -> tuple[list[DatasetCandidate], list[dict[str, str]]]:
        return scan_root(self.config.data.root, self.config.data.source_groups)

    def candidate_for(self, source_group: str, dataset_directory: str) -> DatasetCandidate:
        if source_group not in self.config.data.source_groups:
            raise ValueError(f"source group is not configured: {source_group}")
        directory = self.config.data.root / source_group / dataset_directory
        if not directory.is_dir():
            raise FileNotFoundError(f"dataset directory not found: {directory}")
        return scan_dataset_directory(source_group, dataset_directory, directory)

    def send_dataset(
        self,
        candidate: DatasetCandidate,
        *,
        wait_ready: bool = True,
        wait_import: bool = False,
        wait_timeout_seconds: float = 1800,
    ) -> dict[str, Any]:
        if wait_ready:
            wait_until_ready(candidate, self.config.data)
        manifest = build_manifest(candidate)
        created = self.client.create_manifest(manifest)
        upload_id = str(created.payload.get("upload_id") or "")
        if not upload_id:
            raise SenderApiError("server manifest response did not include upload_id")
        self.store.save_task(manifest, upload_id, str(created.payload.get("status")))
        self.store.apply_remote_status(created.payload)
        LOG.info(
            "task registered dataset=%s upload_id=%s parts=%d",
            manifest.dataset_id,
            upload_id,
            manifest.expected_part_count,
            extra={
                "dataset_id": manifest.dataset_id,
                "upload_id": upload_id,
            },
        )

        remote = created.payload
        remote_parts = {
            int(part["part_no"]): part
            for part in remote.get("parts", [])
            if isinstance(part, dict) and "part_no" in part
        }
        for item in manifest.files:
            remote_part = remote_parts.get(item.part_no, {})
            if (
                remote_part.get("receive_status") == "received"
                and remote_part.get("sha256") == item.sha256
            ):
                self.store.mark_received(
                    manifest.dataset_id, item.part_no, int(created.status)
                )
                continue
            self.store.mark_uploading(manifest.dataset_id, item.part_no)
            try:
                response, _attempts = self.client.upload_part(
                    upload_id,
                    manifest.dataset_id,
                    item.part_no,
                    item.local_path,
                    item.file_size,
                    item.sha256,
                )
            except SenderApiError as exc:
                self.store.mark_failed(
                    manifest.dataset_id, item.part_no, exc.status, str(exc)
                )
                raise
            self.store.mark_received(
                manifest.dataset_id, item.part_no, response.status
            )
            LOG.info(
                "part received dataset=%s part=%d http=%d",
                manifest.dataset_id,
                item.part_no,
                response.status,
                extra={
                    "dataset_id": manifest.dataset_id,
                    "upload_id": upload_id,
                    "part_no": item.part_no,
                },
            )

        status = self.sync_remote(upload_id)
        if wait_import:
            deadline = time.monotonic() + wait_timeout_seconds
            while status["status"] not in (
                "verified",
                "failed",
                "preflight_failed",
            ):
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"import did not finish within {wait_timeout_seconds} seconds"
                    )
                time.sleep(self.config.server.poll_interval_seconds)
                status = self.sync_remote(upload_id)
        return status

    def sync_remote(self, upload_id: str) -> dict[str, Any]:
        response = self.client.get_task(upload_id)
        self.store.apply_remote_status(response.payload)
        return response.payload

    def refresh_all_tasks(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for task in self.store.list_tasks():
            upload_id = task.get("upload_id")
            if not upload_id:
                results.append(task)
                continue
            try:
                payload = self.sync_remote(str(upload_id))
            except SenderApiError as exc:
                task = dict(task)
                task["last_error"] = str(exc)
                results.append(task)
            else:
                results.append(payload)
        return results

