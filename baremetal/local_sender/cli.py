from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .completion import DatasetNotReady
from .config import AppConfig, ConfigError, load_config
from .logging_utils import configure_logging
from .manifest import ManifestError
from .scanner import scan_root
from .service import SenderService
from .state_store import StateStore
from .uploader import SenderApiError

LOG = logging.getLogger(__name__)


class SingleInstanceError(RuntimeError):
    pass


@contextmanager
def single_instance_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SingleInstanceError(
                f"another sender process holds {path}"
            ) from exc
        yield
    finally:
        handle.close()


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def command_scan(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    candidates, errors = scan_root(config.data.root, config.data.source_groups)
    _print_json(
        {
            "datasets": [
                {
                    "dataset_id": item.dataset_id,
                    "source_file_prefix": item.files[0].prefix,
                    "expected_part_count": item.expected_part_count,
                    "files": [detail.path.name for detail in item.files],
                }
                for item in candidates
            ],
            "errors": errors,
        }
    )
    return 0


def command_send(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    service = SenderService(config)
    candidate = service.candidate_for(args.source_group, args.dataset_directory)
    result = service.send_dataset(
        candidate,
        wait_ready=not args.no_wait_ready,
        wait_import=args.wait_import,
        wait_timeout_seconds=args.wait_timeout,
    )
    _print_json(result)
    return 0


def command_send_all(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    service = SenderService(config)
    candidates, errors = service.scan()
    results: list[dict[str, object]] = []
    failed = False
    for candidate in candidates:
        try:
            result = service.send_dataset(
                candidate,
                wait_ready=not args.no_wait_ready,
                wait_import=args.wait_import,
                wait_timeout_seconds=args.wait_timeout,
            )
            results.append(
                {
                    "dataset_id": candidate.dataset_id,
                    "status": result.get("status"),
                    "upload_id": result.get("upload_id"),
                }
            )
        except (DatasetNotReady, SenderApiError, OSError, ManifestError) as exc:
            failed = True
            results.append(
                {
                    "dataset_id": candidate.dataset_id,
                    "status": "failed",
                    "error": str(exc),
                }
            )
    _print_json({"results": results, "scan_errors": errors})
    return 1 if failed else 0


def command_status(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.remote:
        service = SenderService(config)
        payload = service.refresh_all_tasks()
    else:
        payload = StateStore(config.state.db_path).list_tasks()
    _print_json(payload)
    return 0


def command_run(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    with single_instance_lock(config.state.lock_path):
        service = SenderService(config)
        while True:
            candidates, errors = service.scan()
            for error in errors:
                LOG.warning("scan error dataset=%s error=%s", error["dataset_id"], error["error"])
            for candidate in candidates:
                try:
                    result = service.send_dataset(
                        candidate,
                        wait_ready=not args.no_wait_ready,
                        wait_import=False,
                    )
                    LOG.info(
                        "dataset synchronized dataset=%s remote_status=%s",
                        candidate.dataset_id,
                        result.get("status"),
                        extra={
                            "dataset_id": candidate.dataset_id,
                            "upload_id": result.get("upload_id"),
                            "status": result.get("status"),
                        },
                    )
                except DatasetNotReady as exc:
                    LOG.info(
                        "dataset not ready dataset=%s reason=%s",
                        candidate.dataset_id,
                        exc,
                        extra={"dataset_id": candidate.dataset_id, "status": "not_ready"},
                    )
                    continue
                except Exception:
                    LOG.exception(
                        "dataset send failed",
                        extra={"dataset_id": candidate.dataset_id, "status": "failed"},
                    )
            time.sleep(config.state.scan_interval_seconds)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Battery Detail local sender")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="scan configured source groups without uploading")
    scan.add_argument("--config", required=True)
    scan.set_defaults(func=command_scan)

    send = sub.add_parser("send", help="validate and upload one dataset")
    send.add_argument("--config", required=True)
    send.add_argument("--source-group", required=True)
    send.add_argument("--dataset-directory", required=True)
    send.add_argument("--no-wait-ready", action="store_true")
    send.add_argument("--wait-import", action="store_true")
    send.add_argument("--wait-timeout", type=float, default=1800)
    send.set_defaults(func=command_send)

    send_all = sub.add_parser("send-all", help="upload every discovered dataset once")
    send_all.add_argument("--config", required=True)
    send_all.add_argument("--no-wait-ready", action="store_true")
    send_all.add_argument("--wait-import", action="store_true")
    send_all.add_argument("--wait-timeout", type=float, default=1800)
    send_all.set_defaults(func=command_send_all)

    status = sub.add_parser("status", help="show local transfer ledger")
    status.add_argument("--config", required=True)
    status.add_argument("--remote", action="store_true", help="refresh status from server")
    status.set_defaults(func=command_status)

    run = sub.add_parser("run", help="continuously scan and synchronize datasets")
    run.add_argument("--config", required=True)
    run.add_argument("--no-wait-ready", action="store_true")
    run.set_defaults(func=command_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        configure_logging(config.log_level)
        return int(args.func(args))
    except (ConfigError, ManifestError, SenderApiError, SingleInstanceError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

