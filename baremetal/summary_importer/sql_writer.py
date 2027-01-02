from __future__ import annotations

import base64
import json
import os
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from .detail import DetailStepAggregate
from .workbooks import CycleWorkbook, StatisWorkbook

UTC8 = timezone(timedelta(hours=8))


class PsqlExecutionError(RuntimeError):
    pass


def _text(value: str | None) -> str:
    if value is None:
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


def _jsonb(value: Any) -> str:
    encoded = base64.b64encode(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    return f"convert_from(decode('{encoded}','base64'),'UTF8')::jsonb"


def _timestamptz(epoch_ms: int | None) -> str:
    if epoch_ms is None:
        return "NULL"
    value = datetime.fromtimestamp(epoch_ms / 1000, UTC8).isoformat(
        timespec="milliseconds"
    )
    return f"{_text(value)}::timestamptz"


def _decimal(value: Decimal | None) -> str:
    if value is None:
        return "NULL"
    return format(value, "f")


def _integer(value: int | None) -> str:
    return "NULL" if value is None else str(int(value))


@dataclass(frozen=True, slots=True)
class CycleMaterialized:
    dataset_id: str
    series_no: int
    cycle_no: int
    charge_capacity_ah: Decimal
    discharge_capacity_ah: Decimal
    source_retention_pct: Decimal | None
    start_ts_ms: int | None
    end_ts_ms: int | None
    duration_ms: int | None
    step_count: int
    point_count: int
    qc_point_count: int
    source_row_no: int
    source_payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StepMaterialized:
    dataset_id: str
    series_no: int
    cycle_no: int
    step_no: int
    original_step_no: int
    work_state: str
    start_ts_ms: int
    end_ts_ms: int
    duration_ms: int
    relative_ms: int
    start_voltage_v: Decimal | None
    end_voltage_v: Decimal | None
    start_current_ma: Decimal | None
    end_current_ma: Decimal | None
    step_capacity_ah: Decimal
    net_discharge_capacity_ah: Decimal
    charge_capacity_ah: Decimal
    discharge_capacity_ah: Decimal
    net_discharge_energy_wh: Decimal
    charge_energy_wh: Decimal
    discharge_energy_wh: Decimal
    first_source_seq: int
    last_source_seq: int
    point_count: int
    qc_point_count: int
    source_row_no: int
    source_payload: dict[str, Any]


def materialize(
    dataset_id: str,
    cycle: CycleWorkbook,
    statis: StatisWorkbook,
    aggregates: dict[tuple[int, int], DetailStepAggregate],
) -> tuple[list[CycleMaterialized], list[StepMaterialized]]:
    steps: list[StepMaterialized] = []
    by_cycle: dict[tuple[int, int], list[StepMaterialized]] = defaultdict(list)
    for row in statis.rows:
        aggregate = aggregates[(row.cycle_no, row.step_no)]
        item = StepMaterialized(
            dataset_id=dataset_id,
            series_no=row.series_no,
            cycle_no=row.cycle_no,
            step_no=row.step_no,
            original_step_no=row.original_step_no,
            work_state=row.work_state,
            start_ts_ms=aggregate.start_ts_ms,
            end_ts_ms=row.end_ts_ms,
            duration_ms=row.duration_ms,
            relative_ms=row.relative_ms,
            start_voltage_v=row.start_voltage_v,
            end_voltage_v=row.end_voltage_v,
            start_current_ma=row.start_current_ma,
            end_current_ma=row.end_current_ma,
            step_capacity_ah=row.step_capacity_ah,
            net_discharge_capacity_ah=row.net_discharge_capacity_ah,
            charge_capacity_ah=row.charge_capacity_ah,
            discharge_capacity_ah=row.discharge_capacity_ah,
            net_discharge_energy_wh=row.net_discharge_energy_wh,
            charge_energy_wh=row.charge_energy_wh,
            discharge_energy_wh=row.discharge_energy_wh,
            first_source_seq=aggregate.first_source_seq,
            last_source_seq=aggregate.last_source_seq,
            point_count=aggregate.point_count,
            qc_point_count=aggregate.qc_point_count,
            source_row_no=row.source_row_no,
            source_payload=row.source_payload,
        )
        steps.append(item)
        by_cycle[(row.series_no, row.cycle_no)].append(item)

    cycles: list[CycleMaterialized] = []
    for row in cycle.rows:
        cycle_steps = by_cycle[(row.series_no, row.cycle_no)]
        cycles.append(
            CycleMaterialized(
                dataset_id=dataset_id,
                series_no=row.series_no,
                cycle_no=row.cycle_no,
                charge_capacity_ah=row.charge_capacity_ah,
                discharge_capacity_ah=row.discharge_capacity_ah,
                source_retention_pct=row.source_retention_pct,
                start_ts_ms=min(item.start_ts_ms for item in cycle_steps),
                end_ts_ms=max(
                    aggregates[(item.cycle_no, item.step_no)].end_ts_ms
                    for item in cycle_steps
                ),
                duration_ms=sum(item.duration_ms for item in cycle_steps),
                step_count=len(cycle_steps),
                point_count=sum(item.point_count for item in cycle_steps),
                qc_point_count=sum(item.qc_point_count for item in cycle_steps),
                source_row_no=row.source_row_no,
                source_payload=row.source_payload,
            )
        )
    return cycles, steps


def build_import_script(
    *,
    dataset_id: str,
    display_name: str,
    detail_table: str,
    cycle: CycleWorkbook,
    statis: StatisWorkbook,
    cycles: list[CycleMaterialized],
    steps: list[StepMaterialized],
    warnings: list[dict[str, Any]],
    cycle_file_name: str,
    cycle_file_sha256: str,
    statis_file_name: str,
    statis_file_sha256: str,
) -> str:
    lines: list[str] = [
        "\\set ON_ERROR_STOP on",
        "BEGIN;",
        f"""
INSERT INTO cycle.dataset_registry(
    dataset_id, display_name, identity_status,
    detail_database, detail_stable, detail_table, updated_at
) VALUES (
    {_text(dataset_id)}, {_text(display_name)}, 'provisional',
    'cycle_data', 'detail_point_v1', {_text(detail_table)}, now()
)
ON CONFLICT (dataset_id) DO UPDATE SET
    display_name = EXCLUDED.display_name,
    detail_database = EXCLUDED.detail_database,
    detail_stable = EXCLUDED.detail_stable,
    detail_table = EXCLUDED.detail_table,
    updated_at = now();
""".strip(),
        f"""
INSERT INTO cycle.import_batch(
    dataset_id, materialization_type, source_file_name, source_file_sha256,
    sheet_name, schema_version, status, row_count, started_at, finished_at
) VALUES (
    {_text(dataset_id)}, 'source_cycle', {_text(cycle_file_name)},
    {_text(cycle_file_sha256)}, 'Cycle', 'cycle-pg-v1', 'done',
    {len(cycle.rows)}, now(), now()
)
ON CONFLICT (dataset_id, materialization_type, source_file_sha256, sheet_name)
DO UPDATE SET
    status = 'done', row_count = EXCLUDED.row_count, error_message = NULL,
    started_at = now(), finished_at = now()
RETURNING batch_id AS cycle_batch_id \\gset
""".strip(),
        f"""
INSERT INTO cycle.import_batch(
    dataset_id, materialization_type, source_file_name, source_file_sha256,
    sheet_name, schema_version, status, row_count, started_at, finished_at
) VALUES (
    {_text(dataset_id)}, 'source_statis', {_text(statis_file_name)},
    {_text(statis_file_sha256)}, 'Statis', 'cycle-pg-v1', 'done',
    {len(statis.rows)}, now(), now()
)
ON CONFLICT (dataset_id, materialization_type, source_file_sha256, sheet_name)
DO UPDATE SET
    status = 'done', row_count = EXCLUDED.row_count, error_message = NULL,
    started_at = now(), finished_at = now()
RETURNING batch_id AS statis_batch_id \\gset
""".strip(),
    ]

    for row in sorted(
        cycle.series_baselines.items(), key=lambda item: item[0]
    ):
        series_no, (baseline_cycle_no, baseline_capacity) = row
        lines.append(
            f"""
INSERT INTO cycle.cycle_series(
    dataset_id, series_no, baseline_cycle_no,
    baseline_discharge_capacity_ah, baseline_batch_id, updated_at
) VALUES (
    {_text(dataset_id)}, {series_no}, {baseline_cycle_no},
    {_decimal(baseline_capacity)}, :'cycle_batch_id', now()
)
ON CONFLICT (dataset_id, series_no) DO UPDATE SET
    baseline_cycle_no = EXCLUDED.baseline_cycle_no,
    baseline_discharge_capacity_ah = EXCLUDED.baseline_discharge_capacity_ah,
    baseline_batch_id = EXCLUDED.baseline_batch_id,
    updated_at = now();
""".strip()
        )

    for row in cycles:
        lines.append(
            f"""
INSERT INTO cycle.cycle_summary(
    dataset_id, series_no, batch_id, cycle_no, charge_capacity_ah,
    discharge_capacity_ah, source_retention_pct, start_ts, end_ts,
    duration_ms, step_count, point_count, qc_point_count,
    source_row_no, source_payload, computed_at
) VALUES (
    {_text(row.dataset_id)}, {row.series_no}, :'cycle_batch_id', {row.cycle_no},
    {_decimal(row.charge_capacity_ah)}, {_decimal(row.discharge_capacity_ah)},
    {_decimal(row.source_retention_pct)}, {_timestamptz(row.start_ts_ms)},
    {_timestamptz(row.end_ts_ms)}, {_integer(row.duration_ms)},
    {row.step_count}, {row.point_count}, {row.qc_point_count},
    {row.source_row_no}, {_jsonb(row.source_payload)}, now()
)
ON CONFLICT (dataset_id, series_no, cycle_no) DO UPDATE SET
    batch_id = EXCLUDED.batch_id,
    charge_capacity_ah = EXCLUDED.charge_capacity_ah,
    discharge_capacity_ah = EXCLUDED.discharge_capacity_ah,
    source_retention_pct = EXCLUDED.source_retention_pct,
    start_ts = EXCLUDED.start_ts, end_ts = EXCLUDED.end_ts,
    duration_ms = EXCLUDED.duration_ms, step_count = EXCLUDED.step_count,
    point_count = EXCLUDED.point_count, qc_point_count = EXCLUDED.qc_point_count,
    source_row_no = EXCLUDED.source_row_no,
    source_payload = EXCLUDED.source_payload, computed_at = now();
""".strip()
        )

    for row in steps:
        lines.append(
            f"""
INSERT INTO cycle.step_summary(
    dataset_id, series_no, batch_id, cycle_no, step_no, original_step_no,
    work_state, start_ts, end_ts, duration_ms, relative_ms,
    start_voltage_v, end_voltage_v, start_current_ma, end_current_ma,
    step_capacity_ah, net_discharge_capacity_ah, charge_capacity_ah,
    discharge_capacity_ah, net_discharge_energy_wh, charge_energy_wh,
    discharge_energy_wh, first_source_seq, last_source_seq, point_count,
    qc_point_count, source_row_no, source_payload, computed_at
) VALUES (
    {_text(row.dataset_id)}, {row.series_no}, :'statis_batch_id',
    {row.cycle_no}, {row.step_no}, {row.original_step_no},
    {_text(row.work_state)}, {_timestamptz(row.start_ts_ms)},
    {_timestamptz(row.end_ts_ms)}, {row.duration_ms}, {row.relative_ms},
    {_decimal(row.start_voltage_v)}, {_decimal(row.end_voltage_v)},
    {_decimal(row.start_current_ma)}, {_decimal(row.end_current_ma)},
    {_decimal(row.step_capacity_ah)}, {_decimal(row.net_discharge_capacity_ah)},
    {_decimal(row.charge_capacity_ah)}, {_decimal(row.discharge_capacity_ah)},
    {_decimal(row.net_discharge_energy_wh)}, {_decimal(row.charge_energy_wh)},
    {_decimal(row.discharge_energy_wh)}, {row.first_source_seq},
    {row.last_source_seq}, {row.point_count}, {row.qc_point_count},
    {row.source_row_no}, {_jsonb(row.source_payload)}, now()
)
ON CONFLICT (dataset_id, series_no, cycle_no, step_no) DO UPDATE SET
    batch_id = EXCLUDED.batch_id,
    original_step_no = EXCLUDED.original_step_no,
    work_state = EXCLUDED.work_state, start_ts = EXCLUDED.start_ts,
    end_ts = EXCLUDED.end_ts, duration_ms = EXCLUDED.duration_ms,
    relative_ms = EXCLUDED.relative_ms,
    start_voltage_v = EXCLUDED.start_voltage_v,
    end_voltage_v = EXCLUDED.end_voltage_v,
    start_current_ma = EXCLUDED.start_current_ma,
    end_current_ma = EXCLUDED.end_current_ma,
    step_capacity_ah = EXCLUDED.step_capacity_ah,
    net_discharge_capacity_ah = EXCLUDED.net_discharge_capacity_ah,
    charge_capacity_ah = EXCLUDED.charge_capacity_ah,
    discharge_capacity_ah = EXCLUDED.discharge_capacity_ah,
    net_discharge_energy_wh = EXCLUDED.net_discharge_energy_wh,
    charge_energy_wh = EXCLUDED.charge_energy_wh,
    discharge_energy_wh = EXCLUDED.discharge_energy_wh,
    first_source_seq = EXCLUDED.first_source_seq,
    last_source_seq = EXCLUDED.last_source_seq,
    point_count = EXCLUDED.point_count,
    qc_point_count = EXCLUDED.qc_point_count,
    source_row_no = EXCLUDED.source_row_no,
    source_payload = EXCLUDED.source_payload, computed_at = now();
""".strip()
        )

    lines.append(
        "DELETE FROM cycle.import_issue "
        "WHERE batch_id IN (:'cycle_batch_id', :'statis_batch_id');"
    )
    for item in warnings:
        lines.append(
            f"""
INSERT INTO cycle.import_issue(
    batch_id, severity, issue_code, cycle_no, step_no,
    source_row_from, source_row_to, message, details
) VALUES (
    :'cycle_batch_id', 'warning', {_text(item['issue_code'])},
    {_integer(item.get('cycle_no'))}, {_integer(item.get('step_no'))},
    {_integer(item.get('source_row_from'))}, {_integer(item.get('source_row_to'))},
    {_text(item['message'])}, {_jsonb(item.get('details', {}))}
);
""".strip()
        )
    lines.append("COMMIT;")
    return "\n\n".join(lines) + "\n"


def execute_psql(script: str, *, database: str, psql: str = "psql") -> str:
    env = os.environ.copy()
    command = [
        psql,
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        database,
        "-f",
        "-",
    ]
    completed = subprocess.run(
        command,
        input=script,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )
    if completed.returncode != 0:
        raise PsqlExecutionError(
            f"psql exited with {completed.returncode}: {completed.stderr.strip()}"
        )
    return completed.stdout

