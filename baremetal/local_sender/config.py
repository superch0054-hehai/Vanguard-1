from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class DataSettings:
    root: Path
    source_groups: tuple[str, ...]
    use_ready_marker: bool
    stability_checks: int
    stability_interval_seconds: float
    min_stable_seconds: float
    verify_zip: bool


@dataclass(frozen=True, slots=True)
class ServerSettings:
    base_url: str
    token: str
    verify_tls: bool
    ca_cert: str
    client_cert: str
    client_key: str
    timeout_seconds: float
    max_retries: int
    retry_base_seconds: float
    poll_interval_seconds: float


@dataclass(frozen=True, slots=True)
class StateSettings:
    db_path: Path
    lock_path: Path
    scan_interval_seconds: float


@dataclass(frozen=True, slots=True)
class AppConfig:
    data: DataSettings
    server: ServerSettings
    state: StateSettings
    log_level: str


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name)
    if not isinstance(value, dict):
        raise ConfigError(f"missing config section [{name}]")
    return value


def _relative_path(value: str, config_dir: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = config_dir / path
    return path.resolve()


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).resolve()
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {config_path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML config: {exc}") from exc

    data = _section(raw, "data")
    server = _section(raw, "server")
    state = _section(raw, "state")
    groups = data.get("source_groups")
    if (
        not isinstance(groups, list)
        or not groups
        or not all(isinstance(item, str) and item for item in groups)
    ):
        raise ConfigError("data.source_groups must be a non-empty string array")

    token_env = str(server.get("token_env", "METAL_IMPORTER_TOKEN"))
    token = os.environ.get(token_env, "")

    base_url = str(server.get("base_url", "")).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError("server.base_url must start with http:// or https://")

    verify_tls = bool(server.get("verify_tls", True))
    client_cert = str(server.get("client_cert", ""))
    client_key = str(server.get("client_key", ""))
    if bool(client_cert) != bool(client_key):
        raise ConfigError("server.client_cert and server.client_key must be set together")

    stability_checks = int(data.get("stability_checks", 2))
    stability_interval = float(data.get("stability_interval_seconds", 5))
    min_stable = float(data.get("min_stable_seconds", 30))
    if stability_checks < 2 or stability_interval < 0 or min_stable < 0:
        raise ConfigError("invalid readiness/stability settings")

    state_dir = config_path.parent
    db_path = _relative_path(str(state.get("db_path", "state/local_sender.sqlite3")), state_dir)
    lock_path = _relative_path(
        str(state.get("lock_path", db_path.with_suffix(".lock"))), state_dir
    )

    ca_cert = (
        str(_relative_path(str(server["ca_cert"]), state_dir))
        if server.get("ca_cert")
        else ""
    )
    client_cert = (
        str(_relative_path(client_cert, state_dir)) if client_cert else ""
    )
    client_key = str(_relative_path(client_key, state_dir)) if client_key else ""

    return AppConfig(
        data=DataSettings(
            root=_relative_path(str(data["root"]), state_dir),
            source_groups=tuple(groups),
            use_ready_marker=bool(data.get("use_ready_marker", True)),
            stability_checks=stability_checks,
            stability_interval_seconds=stability_interval,
            min_stable_seconds=min_stable,
            verify_zip=bool(data.get("verify_zip", True)),
        ),
        server=ServerSettings(
            base_url=base_url,
            token=token,
            verify_tls=verify_tls,
            ca_cert=ca_cert,
            client_cert=client_cert,
            client_key=client_key,
            timeout_seconds=float(server.get("timeout_seconds", 120)),
            max_retries=int(server.get("max_retries", 5)),
            retry_base_seconds=float(server.get("retry_base_seconds", 0.5)),
            poll_interval_seconds=float(server.get("poll_interval_seconds", 2.0)),
        ),
        state=StateSettings(
            db_path=db_path,
            lock_path=lock_path,
            scan_interval_seconds=float(state.get("scan_interval_seconds", 30)),
        ),
        log_level=str(raw.get("logging", {}).get("level", "INFO")).upper(),
    )

