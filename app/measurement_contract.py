"""跨来源测量契约 v1；与既有 Agent 11 列契约并存，不改变既有分析口径。

厂商/格式由 adapter 和 mapping 解释；这里仅定义标准数据的类型、单位和缺失规则。
Dataset 的共同描述与测量表分离。新增实验类型必须注册独立表契约。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Any

SCHEMA_VERSION = "1.0"


class ContractError(ValueError):
    """带来源/字段上下文的解析、映射或标准数据错误。"""


@dataclass(frozen=True)
class Field:
    dtype: str
    unit: str | None = None
    required: bool = False


# kind 保留已有协议中有意义的工步类型；映射层把其他厂商编码转到这里。
STEP_KINDS = frozenset({"cc", "cv", "cccv", "pcccv", "cp", "cr", "pulse",
                        "dc", "dv", "cccd", "dp", "dr", "rest", "pause", "end",
                        "sim", "control"})

POINT_FIELDS = {
    "seq": Field("integer", required=True),
    "step": Field("integer", required=True),
    # 无可靠分圈依据时 null，不能把原始 cycleid 冒充标准圈号。
    "cycle": Field("integer"),
    "kind": Field("kind", required=True),
    "t_step_ms": Field("number", "ms"),
    "t_abs": Field("timestamp"),
    "voltage_v": Field("number", "V", True),
    "current_a": Field("number", "A", True),
    "capacity_ah": Field("number", "Ah"),
    "energy_wh": Field("number", "Wh"),
    "dcir_mohm": Field("number", "mOhm"),
    "source_cycle": Field("integer"),
    "step_index": Field("integer"),
}
STEP_FIELDS = {
    "step_index": Field("integer", required=True),
    "step": Field("integer", required=True),
    "cycle": Field("integer"),
    "source_cycle": Field("integer"),
    "kind": Field("kind", required=True),
    "start_seq": Field("integer"),
    "end_seq": Field("integer"),
    "duration_ms": Field("number", "ms"),
    "ended_at": Field("timestamp"),
    "start_voltage_v": Field("number", "V"),
    "end_voltage_v": Field("number", "V"),
    "start_current_a": Field("number", "A"),
    "end_current_a": Field("number", "A"),
    # 工步总量；点表里相同字段为工步内累计量，禁止混合求和。
    "capacity_ah": Field("number", "Ah"),
    "energy_wh": Field("number", "Wh"),
    "dcir_mohm": Field("number", "mOhm"),
}
EIS_FIELDS = {
    "seq": Field("integer", required=True),
    "frequency_hz": Field("number", "Hz", True),
    "z_real_ohm": Field("number", "Ohm", True),
    "z_imag_ohm": Field("number", "Ohm", True),
    "phase_deg": Field("number", "deg"),
    "potential_v": Field("number", "V"),
    "segment": Field("integer"),
}
SWEEP_FIELDS = {
    "seq": Field("integer", required=True),
    "potential_v": Field("number", "V", True),
    "current_a": Field("number", "A", True),
    "time_s": Field("number", "s"),
    "segment": Field("integer"),
    "sweep": Field("integer"),
}
TABLES = {"points": POINT_FIELDS, "steps": STEP_FIELDS,
          "eis": EIS_FIELDS, "cv": SWEEP_FIELDS, "lsv": SWEEP_FIELDS}
KINDS = {"cycler": ("points", "steps"), "eis": ("eis",),
         "cv": ("cv",), "lsv": ("lsv",)}


def validate_row(table: str, row: dict[str, Any]) -> None:
    """严格类型检查；标准输出所有已定义字段都存在，可选缺失为 None。"""
    if table not in TABLES:
        raise ContractError(f"未知测量表 {table!r}")
    fields = TABLES[table]
    if set(row) != set(fields) | {"aux"}:
        raise ContractError(f"{table}: 字段不匹配，缺失={set(fields) - set(row)}，"
                            f"未知={set(row) - set(fields) - {'aux'}}")
    for name, spec in fields.items():
        value = row[name]
        if value is None:
            if spec.required:
                raise ContractError(f"{table}.{name}: 必填值缺失")
            continue
        if spec.dtype == "integer":
            valid = type(value) is int
        elif spec.dtype == "number":
            valid = type(value) in (int, float) and math.isfinite(value)
        elif spec.dtype == "kind":
            valid = isinstance(value, str) and value in STEP_KINDS
        elif spec.dtype == "timestamp":
            try:
                valid = isinstance(value, str) and datetime.fromisoformat(value).utcoffset() is not None
            except ValueError:
                valid = False
        else:
            valid = isinstance(value, str)
        if not valid:
            raise ContractError(f"{table}.{name}: 非法 {spec.dtype} 值 {value!r}")
    for name in ("step_index", "cycle"):
        if name in row and row[name] is not None and row[name] < 1:
            raise ContractError(f"{table}.{name}: 必须从 1 起")
    if "seq" in row and row["seq"] < 0:
        raise ContractError(f"{table}.seq: 不允许负序号")
    if table == "eis" and row["frequency_hz"] <= 0:
        raise ContractError("eis.frequency_hz: 必须为正")
    if table == "steps" and ((row["start_seq"] is None) != (row["end_seq"] is None)):
        raise ContractError("steps: start_seq/end_seq 必须成对提供")
    if not isinstance(row["aux"], dict):
        raise ContractError(f"{table}.aux: 必须为字典")


def describe_schema() -> dict[str, Any]:
    """可序列化的 schema，CLI/文档/接入验证共用。"""
    return {"schema_version": SCHEMA_VERSION, "kinds": KINDS,
            "tables": {table: {name: {"type": f.dtype, "unit": f.unit,
                                      "required": f.required, "nullable": not f.required}
                               for name, f in fields.items()}
                       for table, fields in TABLES.items()}}
