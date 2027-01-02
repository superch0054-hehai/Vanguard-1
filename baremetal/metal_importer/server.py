from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import re
import ssl
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import AppConfig, load_config, redacted_config_summary, require_auth_token
from .ledger import Ledger, LedgerConflict, LedgerNotFound
from .logging_utils import configure_logging
from .manifest import ManifestError, validate_manifest

LOG = logging.getLogger(__name__)
_UPLOAD_PATH = re.compile(r"^/api/v1/import-datasets/([0-9a-f]{32})$")
_PART_PATH = re.compile(
    r"^/api/v1/import-datasets/([0-9a-f]{32})/parts/([1-9][0-9]{0,2})$"
)


class BadRequest(ValueError):
    pass


class ImportHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], config: AppConfig, token: str):
        self.config = config
        self.expected_token = token
        self.ledger = Ledger(config.paths.ledger_db)
        self.staging_dir = config.paths.staging_dir.resolve()
        self.archive_dir = config.paths.archive_dir.resolve()
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server: ImportHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.info("http %s %s", self.address_string(), fmt % args)

    def _json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        close: bool = False,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _authorize(self) -> bool:
        header = self.headers.get("Authorization", "")
        expected = f"Bearer {self.server.expected_token}"
        if not hmac.compare_digest(header, expected):
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}, close=True)
            return False
        return True

    def _read_json(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            raise BadRequest("Content-Length is required")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise BadRequest("invalid Content-Length") from exc
        if not 0 < length <= 1024 * 1024:
            raise BadRequest("manifest body must be between 1 byte and 1 MiB")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise BadRequest("incomplete request body")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BadRequest("invalid JSON body") from exc
        if not isinstance(value, dict):
            raise BadRequest("JSON body must be an object")
        return value

    def _safe_response_record(self, record: dict[str, Any]) -> dict[str, Any]:
        result = {
            "upload_id": record["dataset"]["upload_id"],
            "dataset_id": record["dataset"]["dataset_id"],
            "source_group": record["dataset"]["source_group"],
            "dataset_directory": record["dataset"]["dataset_directory"],
            "source_file_prefix": record["dataset"]["source_file_prefix"],
            "importer_schema_version": "1.0",
            "expected_part_count": record["dataset"]["expected_part_count"],
            "received_part_count": record["dataset"]["received_part_count"],
            "status": record["dataset"]["status"],
            "last_error": record["dataset"]["last_error"],
            "created_at": record["dataset"]["created_at"],
            "updated_at": record["dataset"]["updated_at"],
            "parts": [],
        }
        for part in record["parts"]:
            result["parts"].append(
                {
                    "part_no": part["part_no"],
                    "filename": part["filename"],
                    "file_size": part["file_size"],
                    "sha256": part["sha256"],
                    "receive_status": part["receive_status"],
                    "import_status": part["import_status"],
                    "data_rows": part["data_rows"],
                    "unique_source_seq_count": part["unique_source_seq_count"],
                    "duplicate_row_count": part["duplicate_row_count"],
                    "seq_start": part["seq_start"],
                    "seq_end": part["seq_end"],
                    "absolute_time_min": part["absolute_time_min"],
                    "absolute_time_max": part["absolute_time_max"],
                    "ts_min": part["ts_min"],
                    "ts_max": part["ts_max"],
                    "qc_1_count": part["qc_1_count"],
                    "qc_2_count": part["qc_2_count"],
                    "qc_4_count": part["qc_4_count"],
                    "last_error": part["last_error"],
                }
            )
        return result

    def _require_part(self, upload_id: str, part_no: int) -> tuple[dict[str, Any], dict[str, Any]]:
        record = self.server.ledger.get_dataset(upload_id)
        dataset = record["dataset"]
        part = next((item for item in record["parts"] if item["part_no"] == part_no), None)
        if part is None:
            raise LedgerNotFound(f"{upload_id}/parts/{part_no}")
        return dataset, part

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/healthz":
            self._json(200, {"status": "ok"})
            return
        if not self._authorize():
            return
        match = _UPLOAD_PATH.fullmatch(path)
        if not match:
            self._json(404, {"error": "not_found"})
            return
        try:
            record = self.server.ledger.get_dataset(match.group(1))
        except LedgerNotFound:
            self._json(404, {"error": "upload_not_found"})
            return
        self._json(200, self._safe_response_record(record))

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/api/v1/import-datasets":
            self._json(404, {"error": "not_found"})
            return
        if not self._authorize():
            return
        try:
            payload = self._read_json()
            manifest = validate_manifest(
                payload,
                self.server.config.server.allowed_source_groups,
                self.server.config.server.max_upload_bytes,
            )
            record, created = self.server.ledger.create_or_get_dataset(manifest)
        except (BadRequest, ManifestError) as exc:
            self._json(400, {"error": str(exc)}, close=True)
            return
        except LedgerConflict as exc:
            self._json(409, {"error": str(exc)})
            return
        response = self._safe_response_record(record)
        response["created"] = created
        self._json(201 if created else 200, response)

    def do_PUT(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        match = _PART_PATH.fullmatch(path)
        if not match:
            self._json(404, {"error": "not_found"})
            return
        if not self._authorize():
            return
        upload_id = match.group(1)
        part_no = int(match.group(2))

        preflight_response: tuple[int, dict[str, Any]] | None = None
        try:
            dataset, part = self._require_part(upload_id, part_no)
            sha256 = self.headers.get("X-File-SHA256", "").lower()
            if not re.fullmatch(r"[0-9a-f]{64}", sha256) or sha256 != part["sha256"]:
                raise LedgerConflict("X-File-SHA256 does not match the registered part")
            size_header = self.headers.get("X-File-Size")
            try:
                claimed_size = int(size_header or "")
            except ValueError as exc:
                raise BadRequest("X-File-Size is required") from exc
            if claimed_size != part["file_size"]:
                raise LedgerConflict("X-File-Size does not match the registered part")
            if not self.headers.get("X-Idempotency-Key"):
                raise BadRequest("X-Idempotency-Key is required")
            content_length_header = self.headers.get("Content-Length")
            try:
                content_length = int(content_length_header or "")
            except ValueError as exc:
                raise BadRequest("valid Content-Length is required") from exc
            if content_length != claimed_size:
                raise BadRequest("Content-Length must equal X-File-Size")

            if part["receive_status"] == "received":
                existing = Path(part["stored_path"])
                if existing.is_file():
                    record, _created = self.server.ledger.record_received(
                        upload_id,
                        part_no,
                        str(existing),
                        content_length,
                        sha256,
                    )
                    self._json(200, self._safe_response_record(record), close=True)
                    return
                raise LedgerConflict("received part archive is missing")

            upload_stage = self.server.staging_dir / upload_id
            upload_stage.mkdir(parents=True, exist_ok=True)
            temp_path = upload_stage / f"{part_no:03d}.{uuid.uuid4().hex}.part"
            digest = hashlib.sha256()
            received = 0
            try:
                with temp_path.open("xb") as output:
                    remaining = content_length
                    while remaining:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise BadRequest("upload ended before Content-Length bytes")
                        output.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        remaining -= len(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if received != claimed_size or digest.hexdigest() != sha256:
                    raise BadRequest("uploaded bytes do not match size or SHA-256")

                archive_dir = self.server.archive_dir / upload_id
                archive_dir.mkdir(parents=True, exist_ok=True)
                archive_path = archive_dir / f"{part_no:03d}_{sha256}.xlsx"
                if archive_path.exists():
                    existing_hash = hashlib.sha256()
                    with archive_path.open("rb") as existing:
                        for chunk in iter(lambda: existing.read(1024 * 1024), b""):
                            existing_hash.update(chunk)
                    if archive_path.stat().st_size != claimed_size or existing_hash.hexdigest() != sha256:
                        raise LedgerConflict("archive path contains different content")
                    temp_path.unlink(missing_ok=True)
                else:
                    os.replace(temp_path, archive_path)
                record, created = self.server.ledger.record_received(
                    upload_id,
                    part_no,
                    str(archive_path),
                    claimed_size,
                    sha256,
                )
                preflight_response = (201 if created else 200, self._safe_response_record(record))
            finally:
                temp_path.unlink(missing_ok=True)
        except BadRequest as exc:
            self._json(400, {"error": str(exc)}, close=True)
            return
        except LedgerConflict as exc:
            self._json(409, {"error": str(exc)}, close=True)
            return
        except LedgerNotFound:
            self._json(404, {"error": "upload_or_part_not_found"}, close=True)
            return
        if preflight_response is not None:
            status, payload = preflight_response
            self._json(status, payload)

    def do_DELETE(self) -> None:  # noqa: N802
        self._json(405, {"error": "method_not_allowed"})


class ReceiverApplication:
    def __init__(self, config: AppConfig):
        token = require_auth_token(config)
        self.config = config
        self.server = ImportHTTPServer(
            (config.server.host, config.server.port), config, token
        )
        if config.server.tls_cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(config.server.tls_cert, config.server.tls_key)
            self.server.socket = context.wrap_socket(
                self.server.socket, server_side=True
            )

    def serve_forever(self) -> None:
        LOG.info(
            "receiver listening %s:%d summary=%s",
            self.config.server.host,
            self.config.server.port,
            json.dumps(redacted_config_summary(self.config), ensure_ascii=False),
        )
        self.server.serve_forever(poll_interval=0.5)

    def close(self) -> None:
        self.server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TDengine detail receiver API")
    parser.add_argument("--config", required=True, help="path to config.toml")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    configure_logging(config.log_level)
    app = ReceiverApplication(config)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

