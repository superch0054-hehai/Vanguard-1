from __future__ import annotations

import calendar
import re
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from metal_importer.workbook import iter_sheet_rows


class SummaryParseError(ValueError):
    pass


CYCLE_HEADERS = {
    (
        "Cycle_Number",
        "Charge_Capacity_(Ah)",
        "Discharge_Capacity_(Ah)",
        "Discharge_Capacity_Decay_Rate_(%)",
    ),
    (
        "Cycle_Index",
        "Charge_Capacity_(Ah)",
        "Discharge_Capacity_(Ah)",
        "Discharge_Capacity_Decay_Rate_(%)",
    ),
}

STATIS_HEADERS = {
    (
        "Cycle_Number",
        "Steps",
        "Original_Steps",
        "State",
        "Starting_Voltage_(V)",
        "Ending_Voltage_(V)",
        "Starting_Current_(mA)",
        "Ending_Current_(mA)",
        "Capacity_(Ah)",
        "Duration",
        "Relative_Time",
        "Absolute_Time",
        "Net_Discharge_Capacity_(Ah)",
        "Charge_Capacity_(Ah)",
        "Discharge_Capacity_(Ah)",
        "Net_Discharge_Energy_(Wh)",
        "Charge_Energy_(Wh)",
        "Discharge_Energy_(Wh)",
    ),
    (
        "Cycle",
        "Steps",
        "Original_Steps",
        "State",
        "Starting_Voltage_(V)",
        "Ending_Voltage_(V)",
        "Starting_Current_(mA)",
        "Ending_Current_(mA)",
        "Capacity_(Ah)",
        "Duration_(h:min:s.ms)",
        "Relative_Time_(h:min:s.ms)",
        "Absolute_Time",
        "Net_Discharge_Capacity_(Ah)",
        "Charge_Capacity_(Ah)",
        "Discharge_Capacity_(Ah)",
        "Net_Discharge_Energy_(Wh)",
        "Charge_Energy_(Wh)",
        "Discharge_Energy_(Wh)",
    ),
}

UTC8_OFFSET_SECONDS = 8 * 3600
_INTERVAL_RE = re.compile(r"^(\d+):([0-5]\d):([0-5]\d)\.(\d{3})$")
_ABS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$")
_TOLERANCE = Decimal("0.000000001")


@dataclass(frozen=True, slots=True)
class CycleRow:
    series_no: int
    cycle_no: int
    charge_capacity_ah: Decimal
    discharge_capacity_ah: Decimal
    source_retention_pct: Decimal | None
    source_row_no: int
    source_payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CycleWorkbook:
    header: tuple[str, ...]
    rows: tuple[CycleRow, ...]
    series_baselines: dict[int, tuple[int, Decimal]]


@dataclass(frozen=True, slots=True)
class StatisRow:
    series_no: int
    cycle_no: int
    step_no: int
    original_step_no: int
    work_state: str
    start_voltage_v: Decimal | None
    end_voltage_v: Decimal | None
    start_current_ma: Decimal | None
    end_current_ma: Decimal | None
    step_capacity_ah: Decimal
    duration_ms: int
    relative_ms: int
    end_ts_ms: int
    net_discharge_capacity_ah: Decimal
    charge_capacity_ah: Decimal
    discharge_capacity_ah: Decimal
    net_discharge_energy_wh: Decimal
    charge_energy_wh: Decimal
    discharge_energy_wh: Decimal
    source_row_no: int
    source_payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StatisWorkbook:
    header: tuple[str, ...]
    rows: tuple[StatisRow, ...]


def _payload(header: tuple[str, ...], raw: tuple[str | None, ...]) -> dict[str, Any]:
    return {name: value for name, value in zip(header, raw)}


def _decimal(
    value: str | None,
    field: str,
    row_no: int,
    *,
    optional: bool = False,
) -> Decimal | None:
    if value is None or value == "":
        if optional:
            return None
        raise SummaryParseError(f"row {row_no}: {field} is empty")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise SummaryParseError(f"row {row_no}: {field} is not decimal: {value!r}") from exc
    if not parsed.is_finite():
        raise SummaryParseError(f"row {row_no}: {field} is not finite")
    return parsed


def _integer(value: str | None, field: str, row_no: int, minimum: int = 1) -> int:
    if value is None or not re.fullmatch(r"[+-]?\d+", value):
        raise SummaryParseError(f"row {row_no}: {field} is not an integer")
    parsed = int(value)
    if parsed < minimum:
        raise SummaryParseError(f"row {row_no}: {field} must be >= {minimum}")
    return parsed


def _interval_ms(value: str | None, field: str, row_no: int) -> int:
    if value is None:
        raise SummaryParseError(f"row {row_no}: {field} is empty")
    match = _INTERVAL_RE.fullmatch(value)
    if not match:
        raise SummaryParseError(f"row {row_no}: invalid {field} {value!r}")
    hours, minutes, seconds, millis = (int(item) for item in match.groups())
    return hours * 3_600_000 + minutes * 60_000 + seconds * 1000 + millis


def parse_absolute_utc8(value: str | None, field: str, row_no: int) -> int:
    if value is None:
        raise SummaryParseError(f"row {row_no}: {field} is empty")
    match = _ABS_RE.fullmatch(value)
    if not match:
        raise SummaryParseError(f"row {row_no}: invalid {field} {value!r}")
    parts = tuple(int(item) for item in match.groups())
    try:
        datetime(*parts)
    except ValueError as exc:
        raise SummaryParseError(f"row {row_no}: invalid {field} {value!r}") from exc
    return (calendar.timegm((*parts, 0, 0, 0)) - UTC8_OFFSET_SECONDS) * 1000


def parse_cycle_workbook(path: str | Path) -> CycleWorkbook:
    with closing(iter_sheet_rows(path, fixed_columns=None)) as rows_iter:
        return _parse_cycle_workbook_rows(rows_iter)


def _parse_cycle_workbook_rows(rows_iter: Any) -> CycleWorkbook:
    try:
        header_row, header_values = next(rows_iter)
    except StopIteration as exc:
        raise SummaryParseError("Cycle workbook is empty") from exc
    if header_row != 1 or header_values not in CYCLE_HEADERS:
        raise SummaryParseError(f"unsupported Cycle header: {header_values!r}")
    header = tuple(str(item) for item in header_values)

    parsed_rows: list[CycleRow] = []
    baselines: dict[int, tuple[int, Decimal]] = {}
    series_no = 1
    previous_cycle: int | None = None
    previous_series_cycle: int | None = None
    for row_no, raw in rows_iter:
        cycle_no = _integer(raw[0], "Cycle", row_no)
        charge = _decimal(raw[1], "Charge_Capacity_(Ah)", row_no)
        discharge = _decimal(raw[2], "Discharge_Capacity_(Ah)", row_no)
        retention = _decimal(
            raw[3], "Discharge_Capacity_Decay_Rate_(%)", row_no, optional=True
        )
        assert charge is not None and discharge is not None
        if charge < 0 or discharge < 0:
            raise SummaryParseError(f"row {row_no}: negative cycle capacity")
        if previous_cycle is None or cycle_no <= previous_cycle:
            if previous_cycle is not None:
                series_no += 1
            if cycle_no != 1:
                raise SummaryParseError(
                    f"row {row_no}: cycle series must start at 1, got {cycle_no}"
                )
            if discharge <= 0:
                raise SummaryParseError(
                    f"row {row_no}: baseline discharge capacity must be positive"
                )
            baselines[series_no] = (cycle_no, discharge)
            if retention is not None and abs(retention - Decimal(100)) > Decimal("0.000001"):
                raise SummaryParseError(
                    f"row {row_no}: first-cycle retention must be 100, got {retention}"
                )
            previous_series_cycle = 0
        else:
            if cycle_no != previous_cycle + 1:
                raise SummaryParseError(
                    f"row {row_no}: cycle must be continuous, expected {previous_cycle + 1}"
                )
        assert previous_series_cycle is not None
        if cycle_no != previous_series_cycle + 1:
            raise SummaryParseError(f"row {row_no}: cycle sequence is inconsistent")
        previous_series_cycle = cycle_no
        previous_cycle = cycle_no
        parsed_rows.append(
            CycleRow(
                series_no=series_no,
                cycle_no=cycle_no,
                charge_capacity_ah=charge,
                discharge_capacity_ah=discharge,
                source_retention_pct=retention,
                source_row_no=row_no,
                source_payload=_payload(header, raw),
            )
        )
    if not parsed_rows:
        raise SummaryParseError("Cycle workbook contains no data rows")
    return CycleWorkbook(header=header, rows=tuple(parsed_rows), series_baselines=baselines)


def parse_statis_workbook(path: str | Path) -> StatisWorkbook:
    with closing(iter_sheet_rows(path, fixed_columns=None)) as rows_iter:
        return _parse_statis_workbook_rows(rows_iter)


def _parse_statis_workbook_rows(rows_iter: Any) -> StatisWorkbook:
    try:
        header_row, header_values = next(rows_iter)
    except StopIteration as exc:
        raise SummaryParseError("Statis workbook is empty") from exc
    if header_row != 1 or header_values not in STATIS_HEADERS:
        raise SummaryParseError(f"unsupported Statis header: {header_values!r}")
    header = tuple(str(item) for item in header_values)

    parsed_rows: list[StatisRow] = []
    series_no = 1
    previous_cycle: int | None = None
    previous_original_step: int | None = None
    expected_step_no = 1
    for row_no, raw in rows_iter:
        cycle_no = _integer(raw[0], "Cycle", row_no)
        step_no = _integer(raw[1], "Steps", row_no)
        original_step_no = _integer(raw[2], "Original_Steps", row_no)
        if step_no != expected_step_no:
            raise SummaryParseError(
                f"row {row_no}: Steps must be continuous, expected {expected_step_no}"
            )
        expected_step_no += 1
        if previous_cycle is None or cycle_no < previous_cycle:
            series_no += 1 if previous_cycle is not None else 0
            if cycle_no != 1:
                raise SummaryParseError(
                    f"row {row_no}: new Statis series must start at cycle 1"
                )
            previous_original_step = None
        elif previous_cycle is not None and cycle_no > previous_cycle + 1:
            raise SummaryParseError(
                f"row {row_no}: Statis cycle jump from {previous_cycle} to {cycle_no}"
            )
        if cycle_no != previous_cycle:
            if original_step_no != 1:
                raise SummaryParseError(
                    f"row {row_no}: Original_Steps must restart at 1"
                )
        elif previous_original_step is not None and original_step_no <= previous_original_step:
            raise SummaryParseError(
                f"row {row_no}: Original_Steps must strictly increase within cycle"
            )
        previous_cycle = cycle_no
        previous_original_step = original_step_no

        work_state = raw[3]
        if not work_state or len(work_state) > 32:
            raise SummaryParseError(f"row {row_no}: invalid State")
        start_voltage = _decimal(raw[4], "Starting_Voltage_(V)", row_no, optional=True)
        end_voltage = _decimal(raw[5], "Ending_Voltage_(V)", row_no, optional=True)
        start_current = _decimal(raw[6], "Starting_Current_(mA)", row_no, optional=True)
        end_current = _decimal(raw[7], "Ending_Current_(mA)", row_no, optional=True)
        step_capacity = _decimal(raw[8], "Capacity_(Ah)", row_no)
        duration_ms = _interval_ms(raw[9], "Duration", row_no)
        relative_ms = _interval_ms(raw[10], "Relative_Time", row_no)
        end_ts_ms = parse_absolute_utc8(raw[11], "Absolute_Time", row_no)
        net_discharge_capacity = _decimal(
            raw[12], "Net_Discharge_Capacity_(Ah)", row_no
        )
        charge_capacity = _decimal(raw[13], "Charge_Capacity_(Ah)", row_no)
        discharge_capacity = _decimal(raw[14], "Discharge_Capacity_(Ah)", row_no)
        net_discharge_energy = _decimal(
            raw[15], "Net_Discharge_Energy_(Wh)", row_no
        )
        charge_energy = _decimal(raw[16], "Charge_Energy_(Wh)", row_no)
        discharge_energy = _decimal(raw[17], "Discharge_Energy_(Wh)", row_no)
        assert (
            step_capacity is not None
            and net_discharge_capacity is not None
            and charge_capacity is not None
            and discharge_capacity is not None
            and net_discharge_energy is not None
            and charge_energy is not None
            and discharge_energy is not None
        )
        if min(step_capacity, charge_capacity, discharge_capacity, charge_energy, discharge_energy) < 0:
            raise SummaryParseError(f"row {row_no}: negative step capacity or energy")
        if abs(
            net_discharge_capacity - (discharge_capacity - charge_capacity)
        ) > _TOLERANCE:
            raise SummaryParseError(f"row {row_no}: net discharge capacity mismatch")
        if abs(net_discharge_energy - (discharge_energy - charge_energy)) > _TOLERANCE:
            raise SummaryParseError(f"row {row_no}: net discharge energy mismatch")

        parsed_rows.append(
            StatisRow(
                series_no=series_no,
                cycle_no=cycle_no,
                step_no=step_no,
                original_step_no=original_step_no,
                work_state=work_state,
                start_voltage_v=start_voltage,
                end_voltage_v=end_voltage,
                start_current_ma=start_current,
                end_current_ma=end_current,
                step_capacity_ah=step_capacity,
                duration_ms=duration_ms,
                relative_ms=relative_ms,
                end_ts_ms=end_ts_ms,
                net_discharge_capacity_ah=net_discharge_capacity,
                charge_capacity_ah=charge_capacity,
                discharge_capacity_ah=discharge_capacity,
                net_discharge_energy_wh=net_discharge_energy,
                charge_energy_wh=charge_energy,
                discharge_energy_wh=discharge_energy,
                source_row_no=row_no,
                source_payload=_payload(header, raw),
            )
        )
    if not parsed_rows:
        raise SummaryParseError("Statis workbook contains no data rows")
    return StatisWorkbook(header=header, rows=tuple(parsed_rows))


def reconcile_cycle_and_statis(
    cycle: CycleWorkbook, statis: StatisWorkbook
) -> list[dict[str, Any]]:
    cycle_series: dict[int, list[int]] = defaultdict(list)
    for row in cycle.rows:
        cycle_series[row.series_no].append(row.cycle_no)
    statis_series: dict[int, set[int]] = defaultdict(set)
    step_sums: dict[tuple[int, int], list[Decimal]] = defaultdict(
        lambda: [Decimal(0), Decimal(0), Decimal(0)]
    )
    for row in statis.rows:
        statis_series[row.series_no].add(row.cycle_no)
        item = step_sums[(row.series_no, row.cycle_no)]
        item[0] += row.charge_capacity_ah
        item[1] += row.discharge_capacity_ah
        item[2] += Decimal(1)

    if set(cycle_series) != set(statis_series):
        raise SummaryParseError("Cycle and Statis series counts differ")
    for series_no, cycles in cycle_series.items():
        if set(cycles) != statis_series[series_no]:
            raise SummaryParseError(
                f"series {series_no}: Cycle and Statis cycle sets differ"
            )
        if cycles != list(range(1, len(cycles) + 1)):
            raise SummaryParseError(f"series {series_no}: Cycle numbers are not continuous")

    warnings: list[dict[str, Any]] = []
    for row in cycle.rows:
        charge_sum, discharge_sum, step_count = step_sums[
            (row.series_no, row.cycle_no)
        ]
        if abs(row.charge_capacity_ah - charge_sum) > _TOLERANCE:
            raise SummaryParseError(
                f"series {row.series_no} cycle {row.cycle_no}: charge capacity mismatch"
            )
        if abs(row.discharge_capacity_ah - discharge_sum) > _TOLERANCE:
            raise SummaryParseError(
                f"series {row.series_no} cycle {row.cycle_no}: discharge capacity mismatch"
            )
        baseline = cycle.series_baselines[row.series_no][1]
        calculated = row.discharge_capacity_ah / baseline * 100
        if (
            row.source_retention_pct is not None
            and abs(calculated - row.source_retention_pct) > Decimal("0.000001")
        ):
            raise SummaryParseError(
                f"series {row.series_no} cycle {row.cycle_no}: retention mismatch"
            )
        if row.discharge_capacity_ah == 0:
            warnings.append(
                {
                    "issue_code": "ZERO_DISCHARGE_CAPACITY",
                    "cycle_no": row.cycle_no,
                    "step_no": None,
                    "source_row_from": row.source_row_no,
                    "source_row_to": row.source_row_no,
                    "message": (
                        f"series {row.series_no} cycle {row.cycle_no} has zero "
                        "discharge capacity; retained for review"
                    ),
                    "details": {
                        "series_no": row.series_no,
                        "step_count": int(step_count),
                    },
                }
            )
    return warnings

