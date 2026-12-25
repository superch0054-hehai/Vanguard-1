"""显式选择或用文件表头探测映射；多个候选必须由调用方指定。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from adapters.base import SourceAdapter
from adapters.mapping import Mapping, MappingAdapter
from adapters.neware_csv import NewareCSVAdapter
from measurement_contract import ContractError
import paths


class AdapterRegistry:
    def __init__(self, mapping_dir: Path | None = None):
        self.mapping_dir = Path(mapping_dir) if mapping_dir is not None else paths.CONFIG_DIR / "mappings"
        if mapping_dir is None and not self.mapping_dir.is_dir():
            # 共享目录中的独立报告工具包；不依赖源仓库或设备客户端。
            self.mapping_dir = Path(__file__).resolve().parents[1] / "mappings"
        self._factories: dict[str, Callable[[Path, Mapping], SourceAdapter]] = {
            "csv": MappingAdapter, "neware_csv": NewareCSVAdapter}

    def register(self, name: str, factory: Callable[[Path, Mapping], SourceAdapter]) -> None:
        """二进制解析器等通过此接口注册；相同名称不允许静默覆盖。"""
        if not name or name in self._factories:
            raise ContractError(f"适配器已注册或名称为空: {name!r}")
        self._factories[name] = factory

    def _create(self, root: Path, mapping: Mapping) -> SourceAdapter:
        name = mapping.definition["adapter"]
        if name not in self._factories:
            raise ContractError(f"未注册适配器 {name!r}")
        return self._factories[name](root, mapping)

    def load_mapping(self, mapping: Mapping | str | Path) -> Mapping:
        """显式映射解析，不读取来源文件；快照捕获可复用。"""
        if isinstance(mapping, Mapping):
            return Mapping.from_dict(mapping.definition)
        path = Path(mapping)
        if not path.is_file():
            if path.name != str(mapping) or path.name in (".", ".."):
                raise ContractError(f"映射不存在: {mapping}")
            path = self.mapping_dir / (str(mapping) + ".json")
        return Mapping.load(path)

    def from_capture(self, mapping: Mapping, tables: dict[str, bytes]) -> SourceAdapter:
        """注册适配器须显式支持字节捕获；不回退为普通 CSV。"""
        name = mapping.definition["adapter"]
        factory = self._factories.get(name)
        capture = getattr(factory, "from_capture", None)
        if capture is None:
            raise ContractError(f"适配器 {name!r} 不支持快照输入")
        return capture(mapping, tables)

    def resolve(self, root: Path, mapping: Mapping | str | Path | None = None, *,
                table: str | None = None) -> SourceAdapter:
        root = Path(root)
        if not root.is_dir():
            raise ContractError(f"数据源目录不存在: {root}")
        def select(candidate):
            if table == "steps" and "steps" in candidate.definition["tables"]:
                # 工步分析不读取/校验无关的明细文件；明细分析仍需要完整工步定位。
                return Mapping.from_dict({**candidate.definition,
                                          "tables": {"steps": candidate.definition["tables"]["steps"]}})
            return candidate

        def create(candidate):
            adapter = self._create(root, select(candidate))
            if isinstance(adapter, MappingAdapter):
                adapter.coverage_mapping = candidate
            return adapter

        if mapping is not None:
            return create(self.load_mapping(mapping))
        candidates = []
        for path in sorted(self.mapping_dir.glob("*.json")):
            candidate = Mapping.load(path)  # 坏配置不可当作“未找到”忽略。
            try:
                candidates.append(create(candidate))
            except (ContractError, UnicodeError):
                continue
        if len(candidates) != 1:
            raise ContractError(f"来源匹配到 {len(candidates)} 个映射 "
                                f"{[a.mapping.id for a in candidates]}；请显式指定 mapping")
        return candidates[0]
