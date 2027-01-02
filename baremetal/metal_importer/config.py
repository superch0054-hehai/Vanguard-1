from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ServerSettings:
    host: str
    port: int
    tls_cert: str
    tls_key: str
    max_upload_bytes: int
    allowed_source_groups: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PathSettings:
    state_dir: Path
    staging_dir: Path
    archive_dir: Path
    ledger_db: Path
    lock_file: Path


@dataclass(frozen=True, slots=True)
class TDengineSettings:
    ws_url: str
    database: str
    stable: str
    username: str
    password: str
    max_retries: int
    connect_retries: int
    read_timeout_seconds: float
    batch_size: int


@dataclass(frozen=True, slots=True)
class WorkerSettings:
    poll_interval_seconds: float
    max_time_span_days: int


@dataclass(frozen=True, slots=True)
class AppConfig:
    server: ServerSettings
    paths: PathSettings
    tdengine: TDengineSettings
    worker: WorkerSettings
    auth_token: str
    log_level: str


def _required_section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name)
    if not isinstance(value, dict):
        raise ConfigError(f"missing config section [{name}]")
    return value


def _env_secret(explicit_env: str, fallback_name: str) -> str:
    name = explicit_env or fallback_name
    value = os.environ.get(name, "")
    if not value:
        raise ConfigError(f"required environment variable {name} is not set")
    return value


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path)
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {config_path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML config: {exc}") from exc

    server = _required_section(raw, "server")
    paths = _required_section(raw, "paths")
    tdengine = _required_section(raw, "tdengine")
    worker = _required_section(raw, "worker")

    groups = server.get("allowed_source_groups", [])
    if not isinstance(groups, list) or not groups or not all(isinstance(x, str) for x in groups):
        raise ConfigError("server.allowed_source_groups must be a non-empty string array")

    state_dir = Path(str(paths["state_dir"]))
    staging_dir = Path(str(paths.get("staging_dir", state_dir / "staging")))
    archive_dir = Path(str(paths.get("archive_dir", state_dir / "archive")))
    ledger_db = Path(str(paths.get("ledger_db", state_dir / "ledger.sqlite3")))
    lock_file = Path(str(paths.get("lock_file", state_dir / "worker.lock")))

    batch_size = int(tdengine.get("batch_size", 2000))
    max_retries = int(tdengine.get("max_retries", 5))
    connect_retries = int(tdengine.get("connect_retries", 5))
    read_timeout = float(tdengine.get("read_timeout_seconds", 300))
    max_upload = int(server.get("max_upload_bytes", 256 * 1024 * 1024))
    max_span_days = int(worker.get("max_time_span_days", 3660))
    poll_interval = float(worker.get("poll_interval_seconds", 2.0))

    if batch_size < 1 or batch_size > 5000:
        raise ConfigError("tdengine.batch_size must be between 1 and 5000")
    if max_retries < 0:
        raise ConfigError("tdengine.max_retries must be non-negative")
    if read_timeout <= 0 or poll_interval <= 0:
        raise ConfigError("timeouts and poll intervals must be positive")
    if max_upload <= 0 or max_span_days < 1 or connect_retries < 0:
        raise ConfigError("invalid size, retry, or time-span limit")

    ws_url = str(tdengine.get("ws_url", "ws://127.0.0.1:6041"))
    if not ws_url.startswith(("ws://", "wss://")):
        raise ConfigError("tdengine.ws_url must start with ws:// or wss://")

    tls_cert = str(server.get("tls_cert", ""))
    tls_key = str(server.get("tls_key", ""))
    if bool(tls_cert) != bool(tls_key):
        raise ConfigError("server.tls_cert and server.tls_key must be set together")

    token = os.environ.get("METAL_IMPORTER_TOKEN", "")
    username = os.environ.get(str(tdengine.get("username_env", "TDENGINE_USERNAME")), "")
    password = os.environ.get(str(tdengine.get("password_env", "TDENGINE_PASSWORD")), "")
    if not username:
        raise ConfigError("TDENGINE_USERNAME is not set")
    if not password:
        raise ConfigError("TDENGINE_PASSWORD is not set")

    return AppConfig(
        server=ServerSettings(
            host=str(server.get("host", "0.0.0.0")),
            port=int(server.get("port", 8443)),
            tls_cert=tls_cert,
            tls_key=tls_key,
            max_upload_bytes=max_upload,
            allowed_source_groups=tuple(groups),
        ),
        paths=PathSettings(
            state_dir=state_dir,
            staging_dir=staging_dir,
            archive_dir=archive_dir,
            ledger_db=ledger_db,
            lock_file=lock_file,
        ),
        tdengine=TDengineSettings(
            ws_url=ws_url,
            database=str(tdengine.get("database", "cycle_data")),
            stable=str(tdengine.get("stable", "detail_point_v1")),
            username=username,
            password=password,
            max_retries=max_retries,
            connect_retries=connect_retries,
            read_timeout_seconds=read_timeout,
            batch_size=batch_size,
        ),
        worker=WorkerSettings(
            poll_interval_seconds=poll_interval,
            max_time_span_days=max_span_days,
        ),
        auth_token=token,
        log_level=str(raw.get("logging", {}).get("level", "INFO")).upper(),
    )


def require_auth_token(config: AppConfig) -> str:
    if not config.auth_token or len(config.auth_token) < 32:
        raise ConfigError(
            "METAL_IMPORTER_TOKEN must be at least 32 characters for the receiver service"
        )
    if config.auth_token == "REPLACE_ME":
        raise ConfigError("METAL_IMPORTER_TOKEN still contains the example value")
    return config.auth_token


def redacted_config_summary(config: AppConfig) -> dict[str, Any]:
    return {
        "server": {
            "host": config.server.host,
            "port": config.server.port,
            "tls": bool(config.server.tls_cert),
            "allowed_source_groups": list(config.server.allowed_source_groups),
        },
        "paths": {
            "state_dir": str(config.paths.state_dir),
            "staging_dir": str(config.paths.staging_dir),
            "archive_dir": str(config.paths.archive_dir),
            "ledger_db": str(config.paths.ledger_db),
        },
        "tdengine": {
            "ws_url": config.tdengine.ws_url,
            "database": config.tdengine.database,
            "stable": config.tdengine.stable,
            "username": config.tdengine.username,
            "password": "<redacted>",
            "batch_size": config.tdengine.batch_size,
        },
    }

