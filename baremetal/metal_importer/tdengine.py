from __future__ import annotations

import importlib
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from urllib.parse import quote, urlsplit

from .config import TDengineSettings
from .manifest import subtable_name

LOG = logging.getLogger(__name__)
UTC8 = timezone(timedelta(hours=8))


class TDengineError(RuntimeError):
    pass


class TDengineTransientError(TDengineError):
    pass


class SchemaMismatchError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class InsertRow:
    ts_ms: int
    source_seq: int
    cycle_no: int
    step_no: int
    jump_no: int
    work_state: str
    step_elapsed_ms: int
    current_ma: float
    voltage_v: float
    step_capacity_ah: float
    step_energy_wh: float
    qc_flags: int


def sql_string(value: str) -> str:
    if "\x00" in value:
        raise ValueError("NUL is not allowed in SQL string literals")
    escaped = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f"'{escaped}'"


def sql_float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("non-finite float cannot be written")
    return repr(float(value))


def row_sql(row: InsertRow) -> str:
    return (
        f"({row.ts_ms},{row.source_seq},{row.cycle_no},{row.step_no},{row.jump_no},"
        f"{sql_string(row.work_state)},{row.step_elapsed_ms},"
        f"{sql_float(row.current_ma)},{sql_float(row.voltage_v)},"
        f"{sql_float(row.step_capacity_ah)},{sql_float(row.step_energy_wh)},"
        f"{row.qc_flags})"
    )


def build_insert_sql(table: str, rows: Sequence[InsertRow]) -> str:
    if not rows:
        raise ValueError("rows must not be empty")
    return f"INSERT INTO {table} VALUES " + ",".join(row_sql(row) for row in rows)


def _is_transient_exception(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    message = str(exc).lower()
    if isinstance(exc, (OSError, TimeoutError)):
        return True
    transient_names = ("connectionerror", "timeout", "networkerror", "brokenpipe")
    if any(token in name for token in transient_names):
        return True
    transient_messages = (
        "connection reset",
        "connection refused",
        "broken pipe",
        "timed out",
        "timeout",
        "network is unreachable",
        "transport is closing",
        "use of closed network connection",
        "unexpected eof",
    )
    return any(token in message for token in transient_messages)


class TDengineClient:
    """Official taosws WebSocket writer with reconnect and deterministic batch retry."""

    def __init__(self, settings: TDengineSettings):
        self.settings = settings
        self._connection: Any | None = None
        self._taosws: Any | None = None
        self._connect()

    def _build_dsn(self) -> str:
        parsed = urlsplit(self.settings.ws_url)
        if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
            raise TDengineError("tdengine.ws_url must be ws:// or wss:// with a host")
        if parsed.username is not None or parsed.password is not None:
            raise TDengineError(
                "credentials must be supplied through environment variables, not tdengine.ws_url"
            )
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise TDengineError(
                "tdengine.ws_url must contain only scheme, host, and optional port"
            )
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = parsed.port or (443 if parsed.scheme == "wss" else 6041)
        user = quote(self.settings.username, safe="")
        password = quote(self.settings.password, safe="")
        database = quote(self.settings.database, safe="")
        params = (
            "timezone=Asia%2FShanghai"
            f"&conn_retries={self.settings.connect_retries}"
            "&retry_backoff_ms=200"
            "&retry_backoff_max_ms=2000"
            f"&read_timeout={self.settings.read_timeout_seconds}"
            "&compression=false"
        )
        return (
            f"{parsed.scheme}://{user}:{password}@{host}:{port}/{database}?{params}"
        )

    def _connect(self) -> None:
        try:
            self._taosws = importlib.import_module("taosws")
        except ImportError as exc:
            raise TDengineError(
                "taosws is not installed; install taos-ws-py==0.7.1"
            ) from exc
        try:
            self._connection = self._taosws.connect(self._build_dsn())
        except Exception as exc:
            raise TDengineError(f"TDengine WebSocket connection failed: {exc}") from exc

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                LOG.debug("ignoring connection close failure", exc_info=True)

    def _run(self, operation: Any, description: str) -> Any:
        attempts = self.settings.max_retries + 1
        for attempt in range(1, attempts + 1):
            if self._connection is None:
                self._connect()
            try:
                return operation(self._connection)
            except Exception as exc:
                if not _is_transient_exception(exc):
                    raise TDengineError(f"{description} failed: {exc}") from exc
                self.close()
                if attempt == attempts:
                    raise TDengineTransientError(
                        f"{description} failed after {attempts} attempts: {exc}"
                    ) from exc
                delay = min(30.0, 0.5 * (2 ** (attempt - 1)))
                LOG.warning(
                    "transient WebSocket failure; reconnecting in %.1fs (attempt %d/%d)",
                    delay,
                    attempt,
                    attempts,
                )
                time.sleep(delay)
        raise AssertionError("unreachable")

    def execute(self, sql: str) -> Any:
        return self._run(
            lambda connection: connection.execute(sql),
            "TDengine WebSocket execute",
        )

    def query(self, sql: str) -> list[list[Any]]:
        result = self._run(
            lambda connection: connection.query(sql),
            "TDengine WebSocket query",
        )
        try:
            if hasattr(result, "fetchall"):
                rows = result.fetchall()
            else:
                rows = list(result)
        except Exception as exc:
            raise TDengineError(f"failed to read WebSocket query result: {exc}") from exc
        return [list(row) for row in rows]

    def insert_rows(self, table: str, rows: Sequence[InsertRow]) -> None:
        if not rows:
            return
        if len(rows) > self.settings.batch_size:
            raise TDengineError(
                f"batch has {len(rows)} rows, exceeding configured limit "
                f"{self.settings.batch_size}"
            )
        self.execute(build_insert_sql(table, rows))


def _flatten_text(payload: Any) -> str:
    pieces: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            pieces.append(value)
        elif isinstance(value, (bytes, bytearray)):
            pieces.append(value.decode("utf-8", "replace"))
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)

    walk(payload)
    return " ".join(pieces)


def _normalize_sql(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "")).strip().lower()


class SchemaChecker:
    def __init__(self, client: TDengineClient, database: str, stable: str):
        self.client = client
        self.database = database
        self.stable = stable

    def verify(self, dataset_id: str) -> str:
        table = subtable_name(dataset_id)
        db_create = _normalize_sql(
            _flatten_text(
                self.client.query(f"SHOW CREATE DATABASE {self.database}")
            )
        )
        if self.database.lower() not in db_create or not re.search(
            r"precision\s+'?ms'?", db_create
        ):
            raise SchemaMismatchError("cycle_data must exist with PRECISION 'ms'")

        stable_create = _normalize_sql(
            _flatten_text(
                self.client.query(
                    f"SHOW CREATE STABLE {self.database}.{self.stable}"
                )
            )
        )
        expected_columns = {
            "ts": "timestamp",
            "source_seq": "bigint",
            "cycle_no": "int",
            "step_no": "int",
            "jump_no": "int",
            "work_state": "varchar(32)",
            "step_elapsed_ms": "bigint",
            "current_ma": "double",
            "voltage_v": "double",
            "step_capacity_ah": "double",
            "step_energy_wh": "double",
            "qc_flags": "tinyint unsigned",
        }
        for column, sql_type in expected_columns.items():
            if not re.search(
                rf"\b{re.escape(column)}\s+{re.escape(sql_type)}(?=\s|,|\))",
                stable_create,
            ):
                raise SchemaMismatchError(
                    f"stable column mismatch: {column} {sql_type}"
                )
        if not re.search(r"\bdataset_id\s+nchar\(64\)(?=\s|,|\))", stable_create):
            raise SchemaMismatchError("stable tag mismatch: dataset_id NCHAR(64)")
        if not re.search(
            r"\bidentity_status\s+varchar\(16\)(?=\s|,|\))", stable_create
        ):
            raise SchemaMismatchError(
                "stable tag mismatch: identity_status VARCHAR(16)"
            )

        child_create = _normalize_sql(
            _flatten_text(
                self.client.query(
                    f"SHOW CREATE TABLE {self.database}.{table}"
                )
            )
        )
        if table.lower() not in child_create or f"using {self.stable}".lower() not in child_create:
            raise SchemaMismatchError(f"child table is not bound to {self.stable}: {table}")
        if dataset_id.lower() not in child_create:
            raise SchemaMismatchError("child table dataset_id tag does not match manifest")
        if "provisional" not in child_create:
            raise SchemaMismatchError("child table identity_status must be provisional")
        return table


_TS_PATTERNS = (
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
)


def tdengine_timestamp_ms(value: Any) -> int:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value)
    if not isinstance(value, str):
        raise ValueError(f"unsupported timestamp value: {value!r}")
    text = value.strip()
    if re.fullmatch(r"\d+", text):
        number = int(text)
        return number if number > 100_000_000_000 else number * 1000
    zoned_local = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?"
        r"(?:\s+(?:CST|UTC\+08:00|Asia/Shanghai))?",
        text,
    )
    if zoned_local:
        base_text = zoned_local.group(1)
        fraction = zoned_local.group(2)
        if fraction is None:
            parsed_local = datetime.strptime(base_text, "%Y-%m-%d %H:%M:%S")
        else:
            parsed_local = datetime.strptime(
                base_text + "." + fraction.ljust(6, "0"), "%Y-%m-%d %H:%M:%S.%f"
            )
        parsed_local = parsed_local.replace(tzinfo=UTC8)
        return int(parsed_local.timestamp() * 1000)
    if text.endswith("Z"):
        parsed = datetime.fromisoformat(text[:-1] + "+00:00")
    else:
        parsed = None
        for fmt in _TS_PATTERNS:
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError(f"unsupported timestamp string: {value!r}")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC8)
    return int(parsed.timestamp() * 1000)

