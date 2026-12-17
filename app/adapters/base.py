"""离线数据源适配协议；与现有实时设备适配器各自独立。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Protocol

from measurement_contract import ContractError


class UnsupportedTable(ContractError):
    """数据种类不提供此表，或来源未交付此表。"""


class SourceAdapter(Protocol):
    root: Path
    kind: str
    adapter_id: str
    adapter_version: str
    mapping: Any

    def source_files(self) -> dict[str, Path]: ...
    def iter_table(self, table: str) -> Iterator[dict[str, Any]]: ...
    def identity(self) -> dict[str, Any]: ...
