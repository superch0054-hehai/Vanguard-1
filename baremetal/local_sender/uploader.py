from __future__ import annotations

import http.client
import json
import ssl
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .config import ServerSettings
from .manifest import Manifest

class SenderApiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, transient: bool = False):
        super().__init__(message)
        self.status = status
        self.transient = transient


@dataclass(frozen=True, slots=True)
class ApiResponse:
    status: int
    payload: dict[str, object]


class SenderHttpClient:
    def __init__(self, settings: ServerSettings):
        self.settings = settings
        if not settings.token:
            raise SenderApiError("sender token is required for server requests")
        parsed = urlsplit(settings.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("invalid server.base_url")
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port = parsed.port
        self.base_path = parsed.path.rstrip("/")
        self.ssl_context: ssl.SSLContext | None = None
        if self.scheme == "https":
            if settings.verify_tls:
                self.ssl_context = ssl.create_default_context(
                    cafile=settings.ca_cert or None
                )
            else:
                self.ssl_context = ssl._create_unverified_context()
            if settings.client_cert:
                self.ssl_context.load_cert_chain(
                    settings.client_cert, settings.client_key
                )

    def _connection(self) -> http.client.HTTPConnection:
        if self.scheme == "https":
            return http.client.HTTPSConnection(
                self.host,
                self.port,
                timeout=self.settings.timeout_seconds,
                context=self.ssl_context,
            )
        return http.client.HTTPConnection(
            self.host, self.port, timeout=self.settings.timeout_seconds
        )

    def _path(self, path: str) -> str:
        return self.base_path + path

    @staticmethod
    def _decode(response: http.client.HTTPResponse) -> tuple[int, dict[str, object]]:
        raw = response.read()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"error": raw[:500].decode("utf-8", "replace")}
        if not isinstance(payload, dict):
            payload = {"error": "server returned a non-object JSON response"}
        return response.status, payload

    def _retry_sleep(self, attempt: int) -> None:
        delay = min(30.0, self.settings.retry_base_seconds * (2 ** (attempt - 1)))
        if delay > 0:
            time.sleep(delay)

    def create_manifest(self, manifest: Manifest) -> ApiResponse:
        path = self._path("/api/v1/import-datasets")
        body = json.dumps(
            manifest.api_payload(), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.settings.token}",
            "Content-Type": "application/json; charset=utf-8",
            "Content-Length": str(len(body)),
            "Connection": "close",
            "Accept": "application/json",
        }
        attempts = self.settings.max_retries + 1
        for attempt in range(1, attempts + 1):
            connection = self._connection()
            try:
                connection.request("POST", path, body=body, headers=headers)
                response = connection.getresponse()
                status, payload = self._decode(response)
            except (OSError, http.client.HTTPException) as exc:
                if attempt == attempts:
                    raise SenderApiError(f"manifest request failed: {exc}", transient=True) from exc
                self._retry_sleep(attempt)
                continue
            finally:
                connection.close()
            if status in (200, 201):
                return ApiResponse(status, payload)
            if status == 429 or 500 <= status < 600:
                if attempt < attempts:
                    self._retry_sleep(attempt)
                    continue
                raise SenderApiError(
                    f"manifest request HTTP {status}: {payload}", status=status, transient=True
                )
            raise SenderApiError(
                f"manifest request HTTP {status}: {payload}", status=status
            )
        raise AssertionError("unreachable")

    def upload_part(
        self,
        upload_id: str,
        dataset_id: str,
        part_no: int,
        path: Path,
        file_size: int,
        sha256: str,
    ) -> tuple[ApiResponse, int]:
        request_path = self._path(
            f"/api/v1/import-datasets/{upload_id}/parts/{part_no}"
        )
        attempts = self.settings.max_retries + 1
        for attempt in range(1, attempts + 1):
            connection = self._connection()
            try:
                connection.putrequest("PUT", request_path, skip_accept_encoding=True)
                headers = {
                    "Authorization": f"Bearer {self.settings.token}",
                    "X-File-SHA256": sha256,
                    "X-File-Size": str(file_size),
                    "X-Idempotency-Key": f"{dataset_id}:{part_no}:{sha256}",
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(file_size),
                    "Connection": "close",
                    "Accept": "application/json",
                }
                for key, value in headers.items():
                    connection.putheader(key, value)
                connection.endheaders()
                sent = 0
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        connection.send(chunk)
                        sent += len(chunk)
                if sent != file_size:
                    raise SenderApiError(
                        f"local file size changed during upload: {path.name}"
                    )
                response = connection.getresponse()
                status, payload = self._decode(response)
            except SenderApiError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                if attempt == attempts:
                    raise SenderApiError(
                        f"part upload failed: {exc}", transient=True
                    ) from exc
                self._retry_sleep(attempt)
                continue
            finally:
                connection.close()

            if status in (200, 201):
                return ApiResponse(status, payload), attempt
            if status == 429 or 500 <= status < 600:
                if attempt < attempts:
                    self._retry_sleep(attempt)
                    continue
                raise SenderApiError(
                    f"part upload HTTP {status}: {payload}", status=status, transient=True
                )
            raise SenderApiError(
                f"part upload HTTP {status}: {payload}", status=status
            )
        raise AssertionError("unreachable")

    def get_task(self, upload_id: str) -> ApiResponse:
        path = self._path(f"/api/v1/import-datasets/{upload_id}")
        headers = {
            "Authorization": f"Bearer {self.settings.token}",
            "Connection": "close",
            "Accept": "application/json",
        }
        attempts = self.settings.max_retries + 1
        for attempt in range(1, attempts + 1):
            connection = self._connection()
            try:
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                status, payload = self._decode(response)
            except (OSError, http.client.HTTPException) as exc:
                if attempt == attempts:
                    raise SenderApiError(
                        f"status request failed: {exc}", transient=True
                    ) from exc
                self._retry_sleep(attempt)
                continue
            finally:
                connection.close()
            if status == 200:
                return ApiResponse(status, payload)
            if status == 429 or 500 <= status < 600:
                if attempt < attempts:
                    self._retry_sleep(attempt)
                    continue
                raise SenderApiError(
                    f"status request HTTP {status}: {payload}", status=status, transient=True
                )
            raise SenderApiError(
                f"status request HTTP {status}: {payload}", status=status
            )
        raise AssertionError("unreachable")

