from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from metal_importer.config import load_config
from metal_importer.manifest import subtable_name
from metal_importer.tdengine import TDengineClient, TDengineError

from .detail import fetch_detail_aggregates
from .sql_writer import (
    PsqlExecutionError,
    build_import_script,
    execute_psql,
    materialize,
)
from .workbooks import (
    SummaryParseError,
    parse_cycle_workbook,
    parse_statis_workbook,
    reconcile_cycle_and_statis,
)


class CliError(RuntimeError):
    pass


def _load_env_file(path: str) -> None:
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise CliError(f"invalid environment line in {path}")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
            raise CliError(f"invalid environment variable name in {path}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def command_import(args: argparse.Namespace) -> int:
    for env_file in args.env_file:
        _load_env_file(env_file)
    os.environ.setdefault("PGDATABASE", args.database)

    cycle_path = Path(args.cycle_file).resolve()
    statis_path = Path(args.statis_file).resolve()
    if not cycle_path.is_file():
        raise CliError(f"Cycle file not found: {cycle_path}")
    if not statis_path.is_file():
        raise CliError(f"Statis file not found: {statis_path}")

    cycle = parse_cycle_workbook(cycle_path)
    statis = parse_statis_workbook(statis_path)
    warnings = reconcile_cycle_and_statis(cycle, statis)

    config = load_config(args.config)
    client = TDengineClient(config.tdengine)
    try:
        aggregates = fetch_detail_aggregates(client, args.dataset_id, statis)
    finally:
        client.close()
    cycles, steps = materialize(
        args.dataset_id, cycle, statis, aggregates
    )
    if sum(item.point_count for item in steps) != sum(
        item.point_count for item in aggregates.values()
    ):
        raise CliError("Detail point totals changed during aggregation")

    detail_table = subtable_name(args.dataset_id)
    display_name = args.display_name or args.dataset_id.rsplit("/", 1)[-1]
    script = build_import_script(
        dataset_id=args.dataset_id,
        display_name=display_name,
        detail_table=detail_table,
        cycle=cycle,
        statis=statis,
        cycles=cycles,
        steps=steps,
        warnings=warnings,
        cycle_file_name=cycle_path.name,
        cycle_file_sha256=_sha256_file(cycle_path),
        statis_file_name=statis_path.name,
        statis_file_sha256=_sha256_file(statis_path),
    )
    if args.sql_output:
        Path(args.sql_output).write_text(script, encoding="utf-8")
    if not args.dry_run:
        execute_psql(script, database=args.database, psql=args.psql)

    print(
        json.dumps(
            {
                "dataset_id": args.dataset_id,
                "detail_table": detail_table,
                "cycle_rows": len(cycle.rows),
                "step_rows": len(statis.rows),
                "cycle_series": len(cycle.series_baselines),
                "detail_point_count": sum(item.point_count for item in steps),
                "warning_count": len(warnings),
                "status": "parsed" if args.dry_run else "imported",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import Cycle/Statis workbooks into PostgreSQL cycle schema"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("import-dataset")
    command.add_argument("--dataset-id", required=True)
    command.add_argument("--display-name")
    command.add_argument("--cycle-file", required=True)
    command.add_argument("--statis-file", required=True)
    command.add_argument("--config", required=True)
    command.add_argument("--env-file", action="append", default=[])
    command.add_argument("--database", default="battery_summary")
    command.add_argument("--psql", default="psql")
    command.add_argument("--sql-output")
    command.add_argument("--dry-run", action="store_true")
    command.set_defaults(func=command_import)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        CliError,
        SummaryParseError,
        TDengineError,
        PsqlExecutionError,
        OSError,
        ValueError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

