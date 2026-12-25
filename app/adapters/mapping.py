"""声明式映射：严格校验字段/单位/枚举，CSV 只负责结构解析。

不执行配置中的代码或表达式。专有二进制由单独 adapter 解析后遵守同一契约。
"""
from __future__ import annotations

import codecs
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
from pathlib import Path
import re
from typing import Any, Iterator

from data_paths import source_file
from adapters.base import UnsupportedTable
from measurement_contract import ContractError, KINDS, SCHEMA_VERSION, STEP_KINDS, TABLES, validate_row

# (物理维度, 到基准单位的倍率, 偏移)。不接受未声明单位或跨维度换算。
UNITS = {
    "V": ("voltage", 1., 0.), "mV": ("voltage", .001, 0.),
    "A": ("current", 1., 0.), "mA": ("current", .001, 0.),
    "uA": ("current", 1e-6, 0.), "nA": ("current", 1e-9, 0.),
    "Ah": ("capacity", 1., 0.), "mAh": ("capacity", .001, 0.),
    "Wh": ("energy", 1., 0.), "mWh": ("energy", .001, 0.),
    "Ohm": ("resistance", 1., 0.), "mOhm": ("resistance", .001, 0.),
    "s": ("time", 1., 0.), "ms": ("time", .001, 0.),
    "Hz": ("frequency", 1., 0.), "kHz": ("frequency", 1000., 0.),
    "deg": ("angle", 1., 0.), "rad": ("angle", 180. / math.pi, 0.),
    "degC": ("temperature", 1., 0.), "K": ("temperature", 1., -273.15),
}
ALIASES = {"Ω": "Ohm", "ohm": "Ohm", "mΩ": "mOhm", "µA": "uA", "μA": "uA", "°C": "degC"}


def unit_conversion(source: str, target: str) -> tuple[float, float]:
    if not isinstance(source, str) or not isinstance(target, str):
        raise ContractError("输入和输出单位必须显式声明为字符串")
    source, target = ALIASES.get(source, source), ALIASES.get(target, target)
    if source not in UNITS or target not in UNITS or UNITS[source][0] != UNITS[target][0]:
        raise ContractError(f"无法换算单位 {source!r} → {target!r}")
    _, a, b = UNITS[source]
    _, c, d = UNITS[target]
    return a / c, (b - d) / c


def source_timezone(text: str) -> timezone:
    if not isinstance(text, str) or not re.fullmatch(r"[+-]\d{2}:\d{2}", text):
        raise ContractError("timezone 必须显式写成 +08:00 这样的 UTC 偏移")
    hours, minutes = int(text[1:3]), int(text[4:6])
    if hours > 23 or minutes > 59:
        raise ContractError(f"非法时区 {text!r}")
    return timezone((1 if text[0] == "+" else -1) * timedelta(hours=hours, minutes=minutes))


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ContractError(f"映射含重复 JSON 键 {key!r}")
        result[key] = value
    return result


@dataclass(frozen=True)
class Mapping:
    definition: dict[str, Any]
    sha256: str

    @classmethod
    def load(cls, path: str | Path) -> Mapping:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=_no_duplicates)
        except (OSError, ValueError) as exc:
            raise ContractError(f"映射读取失败 {path}: {exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Mapping:
        # 深拷贝；版本由配置内容而非路径确定。
        data = json.loads(json.dumps(data, allow_nan=False))
        _validate_mapping(data)
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                           ensure_ascii=False).encode()).hexdigest()
        return cls(data, digest)

    @property
    def id(self) -> str:
        return self.definition["id"]

    def validate_header(self, table: str, header: list[str] | None) -> None:
        if not header or len(header) != len(set(header)) or any(not h for h in header):
            raise ContractError(f"{table}: 表头为空或重复")
        required = {rule["source"] for target, rule in self.definition["tables"][table]["columns"].items()
                    if TABLES[table][target].required and not (table == "steps" and target == "step_index")}
        if self.definition["kind"] == "cycler" and self.definition["cycle_rule"] == "source":
            required.add(self.definition["tables"][table]["columns"]["source_cycle"]["source"])
        spec = self.definition["tables"][table]
        consumed = {r["source"] for r in spec["columns"].values()} | set(spec.get("extras", {}))
        unknown = {self.definition["vendor"] + "." + h for h in set(header) - consumed}
        if unknown & {r["name"] for r in spec.get("extras", {}).values()}:
            raise ContractError("aux 扩展名称与未知来源列冲突")
        if not required <= set(header):
            raise ContractError(f"{table}: 缺少来源列 {required - set(header)}")

    def convert_rows(self, table: str, rows) -> Iterator[dict[str, Any]]:
        """文件读取与已捕获快照共用的映射；不访问来源路径。"""
        for ordinal, raw in enumerate(rows, 1):
            if ordinal == 1:
                self.validate_header(table, list(raw))
            if None in raw or any(v is None for v in raw.values()):
                raise ContractError("数据行列数与表头不符")
            result = self.convert(table, raw, ordinal)
            if self.definition["current_sign"] == "charge_negative":
                for key in ("current_a", "start_current_a", "end_current_a"):
                    if result.get(key) is not None:
                        result[key] = -result[key]
            yield result

    def convert(self, table: str, raw: dict[str, Any], ordinal: int) -> dict[str, Any]:
        spec = self.definition["tables"][table]
        output = dict.fromkeys(TABLES[table])
        consumed = set()
        for target, rule in spec["columns"].items():
            source = rule["source"]
            consumed.add(source)
            output[target] = _convert_value(raw.get(source), rule, TABLES[table][target].dtype,
                                            TABLES[table][target].unit, self.definition)
        if table == "steps" and output["step_index"] is None:
            output["step_index"] = ordinal  # 文件里的工步序位；不是循环内 stepid。
        if self.definition["kind"] == "cycler":
            if self.definition["cycle_rule"] == "source":
                value = output["source_cycle"]
                if value is None:
                    raise ContractError(f"{table}: source 规则需要非空 source_cycle")
                output["cycle"] = value + 1 - self.definition["cycle_base"]
        aux = {}
        for source, rule in spec.get("extras", {}).items():
            consumed.add(source)
            aux[rule["name"]] = {
                "value": _convert_value(raw.get(source), {"source": source, "unit": rule["source_unit"]},
                                        "number", rule["unit"], self.definition),
                "unit": rule["unit"], "source_column": source,
            }
        for source, value in raw.items():
            if source not in consumed:
                # 未知字段原样保留；不知道单位就明确 null，不编造温度等物理含义。
                aux[f"{self.definition['vendor']}.{source}"] = {
                    "value": value, "unit": None, "source_column": source}
        output["aux"] = aux
        validate_row(table, output)
        return output


def _validate_mapping(data: dict[str, Any]) -> None:
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ContractError("映射 schema_version 不受支持")
    allowed = {"schema_version", "id", "vendor", "version", "adapter", "kind", "encoding",
               "delimiter", "timezone", "timestamp_format", "current_sign", "cycle_rule",
               "cycle_base", "analysis_profile", "tables"}
    if set(data) - allowed:
        raise ContractError(f"未知映射选项 {set(data) - allowed}")
    for key in ("id", "vendor", "version", "adapter"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ContractError(f"映射缺少 {key}")
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ContractError(f"不受支持的数据种类 {kind!r}")
    from analysis_profile import profile_spec
    profile_spec(data.get("analysis_profile"), required=False)
    source_timezone(data.get("timezone"))
    try:
        codecs.lookup(data.get("encoding", "utf-8-sig"))
    except (LookupError, TypeError) as exc:
        raise ContractError("未知编码") from exc
    if not isinstance(data.get("delimiter", ","), str) or len(data.get("delimiter", ",")) != 1:
        raise ContractError("delimiter 必须为一个字符")
    if data.get("timestamp_format", "iso8601") not in ("iso8601", "neware"):
        raise ContractError("未知 timestamp_format")
    if data.get("current_sign") not in ("charge_positive", "charge_negative", "as_measured"):
        raise ContractError("必须声明 current_sign")
    if kind == "cycler":
        if data["current_sign"] == "as_measured":
            raise ContractError("cycler 必须声明充电电流正负方向")
        if data.get("cycle_rule") not in ("step_sequence", "source"):
            raise ContractError("cycler 必须声明 cycle_rule")
        if data["cycle_rule"] == "source" and (type(data.get("cycle_base")) is not int or data["cycle_base"] not in (0, 1)):
            raise ContractError("source 圈号规则必须声明 cycle_base=0 或 1")
    tables = data.get("tables")
    if not isinstance(tables, dict) or not tables or set(tables) - set(KINDS[kind]):
        raise ContractError("测量表与 kind 不匹配")
    for table, spec in tables.items():
        if not isinstance(spec, dict) or set(spec) - {"file", "columns", "extras"}:
            raise ContractError(f"{table}: 非法表映射")
        filename = spec.get("file")
        if not isinstance(filename, str) or Path(filename).name != filename or filename in ("", ".", "..") or "\\" in filename:
            raise ContractError(f"{table}: file 必须是目录内的文件名")
        columns = spec.get("columns")
        if not isinstance(columns, dict) or set(columns) - set(TABLES[table]):
            raise ContractError(f"{table}: 未知标准字段")
        # 圈号由规则生成，不允许直接把厂商圈号重命名为标准圈号。
        if "cycle" in columns:
            raise ContractError("cycle 是规则计算字段；原始圈号映射到 source_cycle")
        required = {k for k, v in TABLES[table].items() if v.required} - ({"step_index"} if table == "steps" else set())
        if not required <= set(columns):
            raise ContractError(f"{table}: 缺少必填字段映射 {required - set(columns)}")
        if kind == "cycler" and data["cycle_rule"] == "source" and "source_cycle" not in columns:
            raise ContractError(f"{table}: source 规则需要 source_cycle")
        sources = []
        for target, rule in columns.items():
            _validate_rule(rule, TABLES[table][target].dtype, TABLES[table][target].unit)
            sources.append(rule["source"])
        if len(sources) != len(set(sources)):
            raise ContractError(f"{table}: 同一来源列映射多次")
        names = set()
        extras = spec.get("extras", {})
        if not isinstance(extras, dict):
            raise ContractError(f"{table}: extras 必须为字典")
        for source, rule in extras.items():
            if source in sources or not isinstance(rule, dict) or set(rule) != {"name", "unit", "source_unit"} or not isinstance(rule.get("name"), str) or not rule["name"] or rule["name"] in names:
                raise ContractError(f"{table}: 扩展列有重复或缺少名称")
            names.add(rule["name"])
            _validate_rule({"source": source, "unit": rule["source_unit"]}, "number", rule["unit"])


def _validate_rule(rule: dict[str, Any], dtype: str, target_unit: str | None) -> None:
    if not isinstance(rule, dict) or set(rule) - {"source", "unit", "enum"} or not isinstance(rule.get("source"), str) or not rule["source"]:
        raise ContractError(f"非法列映射 {rule!r}")
    if target_unit is not None:
        unit_conversion(rule.get("unit"), target_unit)
    elif "unit" in rule:
        raise ContractError("无量纲字段不能配置单位")
    if "enum" in rule:
        enum = rule["enum"]
        if dtype != "kind" or not isinstance(enum, dict) or not enum or any(not isinstance(v, str) or v not in STEP_KINDS for v in enum.values()):
            raise ContractError("enum 只能映射到已声明的工步类型")


def _convert_value(value: Any, rule: dict, dtype: str, unit: str | None, mapping: dict) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    text = str(value).strip()
    if dtype == "kind":
        if "enum" in rule:
            if text not in rule["enum"]:
                raise ContractError(f"未知工步编码 {text!r}")
            return rule["enum"][text]
        return text.lower()
    if dtype == "timestamp":
        try:
            if mapping.get("timestamp_format") == "neware":
                from probe import _parse_atime
                dt = _parse_atime(text)
                if dt is None:
                    raise ValueError(text)
            else:
                dt = datetime.fromisoformat(text)
            if dt.utcoffset() is None:
                dt = dt.replace(tzinfo=source_timezone(mapping["timezone"]))
            return dt.isoformat()
        except ValueError as exc:
            raise ContractError(f"无法解析时间 {text!r}") from exc
    try:
        number = Decimal(text)
        if not number.is_finite() or (dtype == "integer" and number != number.to_integral_value()):
            raise ValueError(text)
        if dtype == "integer":
            return int(number)
        number = float(number)
        if unit:
            scale, offset = unit_conversion(rule["unit"], unit)
            number = number * scale + offset
        if not math.isfinite(number):
            raise ValueError(text)
        return number
    except (ValueError, InvalidOperation, OverflowError) as exc:
        raise ContractError(f"{rule['source']}: 非法数值 {text!r}") from exc


class MappingAdapter:
    """通用 CSV 适配器；只读文件，内存随单行大小增长。"""
    adapter_id = "csv"
    adapter_version = "1.0"

    def __init__(self, root: Path, mapping: Mapping):
        self.root, self.mapping = Path(root), mapping
        self.kind = mapping.definition["kind"]
        self._files = {table: self.root / spec["file"]
                       for table, spec in mapping.definition["tables"].items()
                       if (self.root / spec["file"]).is_file()}
        if not self._files:
            raise ContractError(f"{root}: 没有 {mapping.id} 声明的输入文件")
        for table, path in self._files.items():
            with self._reader(path) as fh:
                reader = csv.DictReader(fh, delimiter=mapping.definition.get("delimiter", ","))
                self._validate_header(table, reader.fieldnames)

    @classmethod
    def from_capture(cls, mapping: Mapping, tables: dict[str, bytes]):
        """从已捕获字节建立 CSV 适配器，转换期间不访问来源目录。"""
        adapter = cls.__new__(cls)
        adapter.root = Path(".")
        adapter.mapping = mapping
        adapter.kind = mapping.definition["kind"]
        adapter._files = {table: Path(mapping.definition["tables"][table]["file"])
                          for table in tables}
        adapter._captured = {adapter._files[table]: raw for table, raw in tables.items()}
        return adapter

    def _reader(self, path: Path):
        encoding = self.mapping.definition.get("encoding", "utf-8-sig")
        if hasattr(self, "_captured"):
            return io.StringIO(self._captured[path].decode(encoding), newline="")
        path = source_file(self.root, path.name)
        return path.open("r", encoding=encoding, newline="")

    def _validate_header(self, table: str, header: list[str] | None) -> None:
        self.mapping.validate_header(table, header)

    def source_files(self) -> dict[str, Path]:
        if hasattr(self, "_captured"):
            return dict(self._files)
        return {table: self.root / spec["file"]
                for table, spec in self.mapping.definition["tables"].items()
                if (self.root / spec["file"]).is_file()}

    def identity(self) -> dict[str, Any]:
        return {}

    def iter_table(self, table: str) -> Iterator[dict[str, Any]]:
        if table not in self._files:
            raise UnsupportedTable(f"{self.mapping.id}: 未提供 {table}")
        path = self._files[table]
        with self._reader(path) as fh:
            reader = csv.DictReader(fh, delimiter=self.mapping.definition.get("delimiter", ","), strict=True)
            self._validate_header(table, reader.fieldnames)
            try:
                yield from self.mapping.convert_rows(table, reader)
            except (ContractError, ValueError, csv.Error) as exc:
                raise ContractError(f"{path.name}:{reader.line_num} [{self.mapping.id}] {exc}") from exc
