"""分析层的数据边界：标准字段优先，兼容既有原始行调用。

读取统一经过 normalized；字段兼容只供现有算法过渡，不产生第二份测量数据。
"""
from __future__ import annotations

from pathlib import Path

from measurement_contract import ContractError

LEGACY_FIELDS = {
    "seq": "seqid", "step": "stepid", "source_cycle": "cycleid",
    "kind": "steptype", "t_step_ms": "testtime", "t_abs": "atime",
    "voltage_v": "volt", "current_a": "curr", "capacity_ah": "cap",
    "energy_wh": "eng", "dcir_mohm": "dcir", "step_index": "stepindex",
    "start_seq": "startseqid", "end_seq": "endseqid",
    "start_current_a": "startcurr", "end_current_a": "endcurr",
    "start_voltage_v": "startvolt", "end_voltage_v": "endvolt",
}


def value(row: dict, field: str, default=None):
    """标准值为 null 时仍保持 null，不能用旧字段或 0 覆盖它。"""
    if field in row:
        return row[field]
    return row.get(LEGACY_FIELDS[field], default)


def load_measurements(path: str | Path, table: str, **kwargs) -> list[dict]:
    """既有按文件取数的调用约定；返回标准行，解析错误交给调用方处理。"""
    from normalized import open_dataset
    from source_binding import read_binding
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    if not read_binding(path.parent) and not (path.parent.name.startswith("testid=") and path.parent.parent.name.startswith("channel=")):
        # 独立文件的只读分析身份；业务数据集仍由调用方传入稳定 dataset_id。
        kwargs.setdefault("dataset_id", f"file:{path.resolve()}")
    ds = open_dataset(path.parent, table=table, **kwargs)
    selected = ds.source.source_files().get(table)
    if selected is None or selected.resolve() != path.resolve():
        raise ContractError(f"{path.name}: 映射未将该文件声明为 {table}")
    if ds.kind != "cycler":
        raise ContractError(f"充放电分析不能处理 {ds.kind} 数据")
    from analysis_profile import require_profile
    require_profile(ds.source.mapping)
    rows = list(ds.iter_table(table))
    require_capacity(rows, table)
    return rows


def require_capacity(rows: list[dict], table: str = "steps") -> None:
    """标准读取和快照分析共用容量前提，不将缺失容量算成零。"""
    # 缺少容量不能退化成一条全零曲线；原始数据仍可通过标准入口读取。
    active = {"cc", "cv", "cccv", "pcccv", "cp", "cr", "pulse", "dc", "dv", "cccd", "dp", "dr"}
    if any(row["kind"] in active and row["capacity_ah"] is None for row in rows):
        raise ContractError(f"{table}: 缺少 capacity_ah，无法进行容量分析")


def capabilities(rows: list[dict]) -> dict:
    """内部能力说明，不扩展严格的公共 MCP meta。按活动行检查缺失覆盖。"""
    active = [r for r in rows if value(r, "kind") in {
        "cc", "cv", "cccv", "pcccv", "cp", "cr", "pulse", "dc", "dv", "cccd", "dp", "dr"}]
    result = {}
    for name, fields in {"capacity": ("capacity_ah",),
                         "energy": ("energy_wh",),
                         "energy_efficiency": ("capacity_ah", "energy_wh")}.items():
        missing = sum(any(value(row, f) is None for f in fields) for row in active)
        result[name] = {"status": "unavailable" if not active or missing == len(active)
                        else "partial" if missing else "available",
                        "missing_rows": missing, "active_rows": len(active)}
    return result
