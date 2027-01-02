from __future__ import annotations

import argparse
import logging
import os
import signal
import time
from pathlib import Path
from typing import Any

from .config import AppConfig, load_config
from .engine import (
    PreflightError,
    VerificationError,
    import_dataset,
    preflight_dataset,
    verify_dataset,
)
from .ledger import Ledger, utc_now
from .logging_utils import configure_logging
from .tdengine import SchemaChecker, SchemaMismatchError, TDengineClient
from .workbook import WorkbookError

LOG = logging.getLogger(__name__)
_STOP = False


def _request_stop(signum: int, _frame: Any) -> None:
    global _STOP
    _STOP = True
    LOG.info("worker stop requested", extra={"status": f"signal_{signum}"})


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:2000]


def process_dataset(
    record: dict[str, Any],
    config: AppConfig,
    ledger: Ledger,
    client: TDengineClient,
) -> None:
    upload_id = record["dataset"]["upload_id"]
    dataset_id = record["dataset"]["dataset_id"]
    log_context = {"upload_id": upload_id, "dataset_id": dataset_id}
    try:
        archive_root = config.paths.archive_dir.resolve()
        for part in record["parts"]:
            stored_path = Path(part["stored_path"]).resolve()
            if not stored_path.is_relative_to(archive_root):
                raise RuntimeError("part path is outside the configured archive directory")
        checker = SchemaChecker(
            client, config.tdengine.database, config.tdengine.stable
        )
        table = checker.verify(dataset_id)
        ledger.update_status(upload_id, "preflighting")
        stats, counter = preflight_dataset(
            record["parts"],
            max_time_span_days=config.worker.max_time_span_days,
        )
        ledger.save_preflight(upload_id, [item.as_db_dict() for item in stats.files])
        ledger.update_status(upload_id, "importing")

        def on_part_complete(result: Any) -> None:
            ledger.mark_part_imported(
                upload_id,
                result.part_no,
                ts_min=result.ts_min,
                ts_max=result.ts_max,
                qc_counts=result.qc_counts,
                duplicate_row_count=result.duplicate_row_count,
            )

        imported = import_dataset(
            record["parts"],
            stats,
            counter,
            client,
            table,
            batch_size=config.tdengine.batch_size,
            progress_callback=on_part_complete,
        )
        verification = verify_dataset(client, table, stats, imported)
        ledger.mark_verified(upload_id)
        LOG.info(
            "dataset verified rows=%s table=%s",
            verification["total_rows"],
            table,
            extra={**log_context, "status": "verified"},
        )
    except (PreflightError, WorkbookError) as exc:
        ledger.update_status(upload_id, "preflight_failed", _error_text(exc))
        LOG.exception("dataset preflight failed", extra=log_context)
    except Exception as exc:
        ledger.update_status(upload_id, "failed", _error_text(exc))
        LOG.exception("dataset import failed", extra=log_context)


def run_worker(config: AppConfig, *, once: bool = False) -> int:
    global _STOP
    _STOP = False
    if os.name != "posix":
        LOG.error("the production importer worker requires a POSIX/Linux host")
        return 2
    import fcntl

    config.paths.state_dir.mkdir(parents=True, exist_ok=True)
    lock_handle = config.paths.lock_file.open("a+b")
    client: TDengineClient | None = None
    try:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.error("another importer worker already holds %s", config.paths.lock_file)
            return 2

        ledger = Ledger(config.paths.ledger_db)
        recovered = ledger.recover_in_progress()
        if recovered:
            LOG.warning("recovered %d interrupted import task(s)", recovered)
        client = TDengineClient(config.tdengine)
        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)

        while not _STOP:
            record = ledger.claim_next_dataset()
            if record is None:
                if once:
                    return 0
                time.sleep(config.worker.poll_interval_seconds)
                continue
            process_dataset(record, config, ledger, client)
            if once:
                return 0
        return 0
    finally:
        if client is not None:
            client.close()
        lock_handle.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TDengine detail import worker")
    parser.add_argument("--config", required=True, help="path to config.toml")
    parser.add_argument("--once", action="store_true", help="process at most one task and exit")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    configure_logging(config.log_level)
    LOG.info("worker starting at %s", utc_now())
    return run_worker(config, once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())

