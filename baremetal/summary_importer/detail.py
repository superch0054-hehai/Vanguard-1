from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from metal_importer.manifest import subtable_name
from metal_importer.tdengine import TDengineClient, tdengine_timestamp_ms

from .workbooks import StatisWorkbook, SummaryParseError


@dataclass(frozen=True, slots=True)
class DetailStepAggregate:
    cycle_no: int
    step_no: int
    point_count: int
    first_source_seq: int
    last_source_seq: int
    start_ts_ms: int
    end_ts_ms: int
    qc_point_count: int


def fetch_detail_aggregates(
    client: TDengineClient,
    dataset_id: str,
    statis: StatisWorkbook,
) -> dict[tuple[int, int], DetailStepAggregate]:
    table = subtable_name(dataset_id)
    base_rows = client.query(
        f"""
        SELECT cycle_no, step_no, COUNT(*), MIN(source_seq), MAX(source_seq),
               MIN(ts), MAX(ts)
        FROM cycle_data.{table}
        GROUP BY cycle_no, step_no
        """
    )
    qc_rows = client.query(
        f"""
        SELECT cycle_no, step_no, COUNT(*)
        FROM cycle_data.{table}
        WHERE qc_flags <> 0
        GROUP BY cycle_no, step_no
        """
    )
    qc_counts: dict[tuple[int, int], int] = {}
    for row in qc_rows:
        qc_counts[(int(row[0]), int(row[1]))] = int(row[2])

    aggregates: dict[tuple[int, int], DetailStepAggregate] = {}
    for row in base_rows:
        key = (int(row[0]), int(row[1]))
        if key in aggregates:
            raise SummaryParseError(f"duplicate Detail aggregate key: {key}")
        try:
            start_ms = tdengine_timestamp_ms(row[5])
            end_ms = tdengine_timestamp_ms(row[6])
        except ValueError as exc:
            raise SummaryParseError(f"invalid Detail timestamp for {key}: {exc}") from exc
        aggregates[key] = DetailStepAggregate(
            cycle_no=key[0],
            step_no=key[1],
            point_count=int(row[2]),
            first_source_seq=int(row[3]),
            last_source_seq=int(row[4]),
            start_ts_ms=start_ms,
            end_ts_ms=end_ms,
            qc_point_count=qc_counts.get(key, 0),
        )

    expected = {(row.cycle_no, row.step_no) for row in statis.rows}
    actual = set(aggregates)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing or extra:
        raise SummaryParseError(
            f"Detail/Statis step keys differ; missing={missing[:10]} extra={extra[:10]}"
        )
    return aggregates

