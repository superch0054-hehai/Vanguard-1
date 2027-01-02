from __future__ import annotations

import calendar
import math
import posixpath
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from zipfile import BadZipFile, ZipFile


EXPECTED_HEADER = (
    "Data_Sequence",
    "State",
    "Jump",
    "Cycle_Number",
    "Steps",
    "Current_(mA)",
    "Voltage_(V)",
    "Capacity_(Ah)",
    "Energy_(Wh)",
    "Relative_Time",
    "Absolute_Time",
)
EXPECTED_HEADER_V2 = (
    "Record_Number",
    "State",
    "Jump",
    "Cycle",
    "Steps",
    "Current_(mA)",
    "Voltage_(V)",
    "Capacity_(Ah)",
    "Energy_(Wh)",
    "Relative_Time_(h:min:s.ms)",
    "Absolute_Time_(h:min:s.ms)",
)
SUPPORTED_HEADERS = (EXPECTED_HEADER, EXPECTED_HEADER_V2)

UTC8_OFFSET_SECONDS = 8 * 3600
_INT_RE = re.compile(r"^[+-]?\d+$")
_REL_RE = re.compile(r"^(\d+):([0-5]\d):([0-5]\d)\.(\d{3})$")
_ABS_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$")
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


class WorkbookError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class DetailRow:
    source_seq: int
    work_state: str
    jump_no: int
    cycle_no: int
    step_no: int
    current_ma: float
    voltage_v: float
    step_capacity_ah: float
    step_energy_wh: float
    step_elapsed_ms: int
    absolute_sec: int

    def canonical(self) -> tuple[Any, ...]:
        return (
            self.source_seq,
            self.work_state,
            self.jump_no,
            self.cycle_no,
            self.step_no,
            self.current_ma,
            self.voltage_v,
            self.step_capacity_ah,
            self.step_energy_wh,
            self.step_elapsed_ms,
            self.absolute_sec,
        )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _column_index(reference: str) -> int:
    match = _CELL_REF_RE.fullmatch(reference)
    if not match:
        raise WorkbookError(f"invalid cell reference: {reference}")
    value = 0
    for char in match.group(1):
        value = value * 26 + (ord(char) - ord("A") + 1)
    return value


def _worksheet_path(archive: ZipFile) -> str:
    try:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError) as exc:
        raise WorkbookError("invalid workbook metadata") from exc

    targets: dict[str, tuple[str, str]] = {}
    for rel in rels:
        if _local_name(rel.tag) != "Relationship":
            continue
        rel_id = rel.attrib.get("Id")
        target = rel.attrib.get("Target")
        rel_type = rel.attrib.get("Type", "")
        if rel_id and target:
            targets[rel_id] = (target, rel_type)

    worksheets: list[str] = []
    for elem in workbook.iter():
        if _local_name(elem.tag) != "sheet":
            continue
        rel_id = None
        for key, value in elem.attrib.items():
            if key.endswith("}id") or key == "r:id":
                rel_id = value
                break
        if rel_id is None or rel_id not in targets:
            raise WorkbookError("worksheet relationship is missing")
        target, rel_type = targets[rel_id]
        if not rel_type.endswith("/worksheet"):
            continue
        if target.startswith("/"):
            normalized = target.lstrip("/")
        else:
            normalized = posixpath.normpath(posixpath.join("xl", target))
        worksheets.append(normalized)

    if len(worksheets) != 1:
        raise WorkbookError(f"expected exactly one worksheet, found {len(worksheets)}")
    path = worksheets[0]
    if path not in archive.namelist():
        raise WorkbookError(f"worksheet XML is missing: {path}")
    return path


def _load_shared_strings(archive: ZipFile) -> list[str]:
    try:
        handle = archive.open("xl/sharedStrings.xml")
    except KeyError:
        return []
    strings: list[str] = []
    try:
        with handle:
            for event, elem in ET.iterparse(handle, events=("end",)):
                if _local_name(elem.tag) == "si":
                    strings.append("".join(elem.itertext()))
                    elem.clear()
    except ET.ParseError as exc:
        raise WorkbookError(f"invalid sharedStrings.xml: {exc}") from exc
    return strings


def _cell_value(cell: ET.Element, shared_strings: list[str]) -> str | None:
    cell_type = cell.attrib.get("t")
    if cell_type == "inlineStr":
        inline = next((child for child in cell if _local_name(child.tag) == "is"), None)
        if inline is None:
            return None
        return "".join(inline.itertext())
    value_element = next((child for child in cell if _local_name(child.tag) == "v"), None)
    if value_element is None or value_element.text is None:
        return None
    raw = value_element.text
    if cell_type == "s":
        try:
            return shared_strings[int(raw)]
        except (ValueError, IndexError) as exc:
            raise WorkbookError(f"invalid shared string index: {raw}") from exc
    return raw


def iter_sheet_rows(
    path: str | Path,
    *,
    fixed_columns: int | None = len(EXPECTED_HEADER),
) -> Iterator[tuple[int, tuple[str | None, ...]]]:
    workbook_path = Path(path)
    width = fixed_columns or 0
    try:
        with ZipFile(workbook_path) as archive:
            worksheet = _worksheet_path(archive)
            shared_strings = _load_shared_strings(archive)
            with archive.open(worksheet) as handle:
                previous_row_no = 0
                for event, elem in ET.iterparse(handle, events=("end",)):
                    if _local_name(elem.tag) != "row":
                        continue
                    row_no = int(elem.attrib.get("r", "0"))
                    if row_no <= previous_row_no:
                        raise WorkbookError("worksheet rows are not strictly ordered")
                    previous_row_no = row_no
                    cells: list[tuple[int, str | None]] = []
                    for cell in elem:
                        if _local_name(cell.tag) != "c":
                            continue
                        reference = cell.attrib.get("r", "")
                        column = _column_index(reference)
                        if fixed_columns is not None and column > fixed_columns:
                            raise WorkbookError(
                                f"row {row_no} has an extra column at {reference}"
                            )
                        cells.append((column, _cell_value(cell, shared_strings)))
                    if fixed_columns is None and cells:
                        width = max(width, max(column for column, _ in cells))
                    values: list[str | None] = [None] * width
                    for column, value in cells:
                        values[column - 1] = value
                    yield row_no, tuple(values)
                    elem.clear()
    except BadZipFile as exc:
        raise WorkbookError(f"invalid xlsx zip container: {workbook_path.name}") from exc
    except ET.ParseError as exc:
        raise WorkbookError(f"invalid worksheet XML in {workbook_path.name}: {exc}") from exc


def iter_detail_rows(
    path: str | Path,
) -> Iterator[tuple[int, tuple[str | None, ...]]]:
    rows = iter_sheet_rows(path)
    try:
        header_row, header = next(rows)
    except StopIteration as exc:
        raise WorkbookError("worksheet is empty") from exc
    if header_row != 1 or header not in SUPPORTED_HEADERS:
        raise WorkbookError(f"unexpected Detail header: {header!r}")
    for row_no, row in rows:
        if len(row) != len(EXPECTED_HEADER):
            raise WorkbookError(f"row {row_no} does not contain 11 columns")
        yield row_no, row


def _parse_int(value: str | None, field: str, row_no: int, minimum: int, maximum: int) -> int:
    if value is None or not _INT_RE.fullmatch(value):
        raise WorkbookError(f"row {row_no}: {field} is not an integer")
    parsed = int(value)
    if not minimum <= parsed <= maximum:
        raise WorkbookError(f"row {row_no}: {field} is out of range")
    return parsed


def _parse_float(value: str | None, field: str, row_no: int) -> float:
    if value is None or not value.strip():
        raise WorkbookError(f"row {row_no}: {field} is empty")
    try:
        parsed = float(value)
    except ValueError as exc:
        raise WorkbookError(f"row {row_no}: {field} is not a float") from exc
    if not math.isfinite(parsed):
        raise WorkbookError(f"row {row_no}: {field} is not finite")
    return parsed


def _parse_relative_ms(value: str | None, row_no: int) -> int:
    if value is None:
        raise WorkbookError(f"row {row_no}: Relative_Time is empty")
    match = _REL_RE.fullmatch(value)
    if not match:
        raise WorkbookError(f"row {row_no}: invalid Relative_Time {value!r}")
    hours, minutes, seconds, millis = (int(item) for item in match.groups())
    return hours * 3_600_000 + minutes * 60_000 + seconds * 1000 + millis


def parse_absolute_time_utc8(value: str | None, row_no: int) -> int:
    if value is None:
        raise WorkbookError(f"row {row_no}: Absolute_Time is empty")
    match = _ABS_RE.fullmatch(value)
    if not match:
        raise WorkbookError(f"row {row_no}: invalid Absolute_Time {value!r}")
    parts = tuple(int(item) for item in match.groups())
    try:
        datetime(*parts)
    except ValueError as exc:
        raise WorkbookError(f"row {row_no}: invalid Absolute_Time {value!r}") from exc
    return calendar.timegm((*parts, 0, 0, 0)) - UTC8_OFFSET_SECONDS


def parse_detail_row(
    values: tuple[str | None, ...], row_no: int
) -> DetailRow:
    if len(values) != len(EXPECTED_HEADER):
        raise WorkbookError(f"row {row_no} does not contain 11 columns")
    if any(value is None or value == "" for value in values):
        raise WorkbookError(f"row {row_no} contains an empty required value")

    work_state = values[1]
    assert work_state is not None
    if len(work_state) > 32:
        raise WorkbookError(f"row {row_no}: State exceeds 32 characters")

    return DetailRow(
        source_seq=_parse_int(values[0], "Data_Sequence", row_no, 1, 9_223_372_036_854_775_807),
        work_state=work_state,
        jump_no=_parse_int(values[2], "Jump", row_no, -(2**31), 2**31 - 1),
        cycle_no=_parse_int(values[3], "Cycle_Number", row_no, -(2**31), 2**31 - 1),
        step_no=_parse_int(values[4], "Steps", row_no, -(2**31), 2**31 - 1),
        current_ma=_parse_float(values[5], "Current_(mA)", row_no),
        voltage_v=_parse_float(values[6], "Voltage_(V)", row_no),
        step_capacity_ah=_parse_float(values[7], "Capacity_(Ah)", row_no),
        step_energy_wh=_parse_float(values[8], "Energy_(Wh)", row_no),
        step_elapsed_ms=_parse_relative_ms(values[9], row_no),
        absolute_sec=parse_absolute_time_utc8(values[10], row_no),
    )

