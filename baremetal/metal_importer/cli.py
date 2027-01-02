from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .config import load_config
from .engine import preflight_dataset
from .ledger import Ledger, LedgerError
from .logging_utils import configure_logging
from .manifest import (
    ManifestError,
    build_manifest,
    discover_detail_files,
    parse_detail_filename,
)
from .tdengine import SchemaChecker, SchemaMismatchError, TDengineClient, TDengineError


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _load_env_file(path: str) -> None:
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ManifestError("invalid environment file line")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
            raise ManifestError("invalid environment variable name")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def command_preflight(args: argparse.Namespace) -> int:
    configure_logging("INFO")
    dataset_dir = Path(args.dataset_dir)
    files = discover_detail_files(dataset_dir)
    parsed = parse_detail_filename(files[0][1].name)
    if parsed is None:
        raise ManifestError("unable to determine file prefix")
    prefix = parsed[0]
    parts = []
    for part_no, path in files:
        stat = path.stat()
        parts.append(
            {
                "part_no": part_no,
                "filename": path.name,
                "file_size": stat.st_size,
                "stored_path": str(path.resolve()),
                # preflight_dataset recomputes and checks hashes, so use the
                # independently calculated value below.
                "sha256": "",
            }
        )
    # Compute expected hashes using the same manifest builder as a sender.
    manifest = build_manifest(
        args.source_group,
        args.dataset_directory,
        dataset_dir,
        [args.source_group],
        max(part["file_size"] for part in parts) + 1,
    )
    hashes = {spec.part_no: spec for spec in manifest.files}
    for part in parts:
        part["sha256"] = hashes[part["part_no"]].sha256
    stats, _counter = preflight_dataset(
        parts, max_time_span_days=args.max_time_span_days
    )
    _print_json(
        {
            "dataset_id": manifest.dataset_id,
            "source_file_prefix": prefix,
            "expected_part_count": manifest.expected_part_count,
            "preflight": stats.as_dict(),
        }
    )
    return 0


def command_manifest(args: argparse.Namespace) -> int:
    manifest = build_manifest(
        args.source_group,
        args.dataset_directory,
        args.dataset_dir,
        [args.source_group],
        args.max_file_size,
    )
    payload = json.loads(manifest.canonical_json())
    payload["manifest_sha256"] = manifest.manifest_sha256
    _print_json(payload)
    return 0


def command_check_schema(args: argparse.Namespace) -> int:
    if args.env_file:
        _load_env_file(args.env_file)
    config = load_config(args.config)
    configure_logging(config.log_level)
    client = TDengineClient(config.tdengine)
    table = SchemaChecker(
        client, config.tdengine.database, config.tdengine.stable
    ).verify(args.dataset_id)
    _print_json({"status": "ok", "dataset_id": args.dataset_id, "table": table})
    return 0


def command_show(args: argparse.Namespace) -> int:
    if args.env_file:
        _load_env_file(args.env_file)
    config = load_config(args.config)
    ledger = Ledger(config.paths.ledger_db)
    _print_json(ledger.get_dataset(args.upload_id))
    return 0


def command_retry(args: argparse.Namespace) -> int:
    if args.env_file:
        _load_env_file(args.env_file)
    config = load_config(args.config)
    ledger = Ledger(config.paths.ledger_db)
    ledger.retry_dataset(args.upload_id)
    _print_json({"upload_id": args.upload_id, "status": "ready_for_import"})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="TDengine detail importer utilities")
    sub = parser.add_subparsers(dest="command", required=True)

    preflight = sub.add_parser(
        "preflight", help="read-only preflight of a local dataset directory"
    )
    preflight.add_argument("--source-group", required=True)
    preflight.add_argument("--dataset-directory", required=True)
    preflight.add_argument("--dataset-dir", required=True)
    preflight.add_argument("--max-time-span-days", type=int, default=3660)
    preflight.set_defaults(func=command_preflight)

    manifest = sub.add_parser("manifest", help="build a sender manifest JSON")
    manifest.add_argument("--source-group", required=True)
    manifest.add_argument("--dataset-directory", required=True)
    manifest.add_argument("--dataset-dir", required=True)
    manifest.add_argument("--max-file-size", type=int, default=256 * 1024 * 1024)
    manifest.set_defaults(func=command_manifest)

    check = sub.add_parser("check-schema", help="verify deployed TDengine schema")
    check.add_argument("--config", required=True)
    check.add_argument("--env-file")
    check.add_argument("--dataset-id", required=True)
    check.set_defaults(func=command_check_schema)

    show = sub.add_parser("show", help="show a receiver/import task")
    show.add_argument("--config", required=True)
    show.add_argument("--env-file")
    show.add_argument("--upload-id", required=True)
    show.set_defaults(func=command_show)

    retry = sub.add_parser("retry", help="requeue a failed task whose parts are complete")
    retry.add_argument("--config", required=True)
    retry.add_argument("--env-file")
    retry.add_argument("--upload-id", required=True)
    retry.set_defaults(func=command_retry)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ManifestError, LedgerError, SchemaMismatchError, TDengineError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

