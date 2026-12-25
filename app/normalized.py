"""统一的只读数据入口：先解释来源，再按实验类型提供标准测量表。

没有自动回填或物化；原始文件不可改。分析/报告经 analysis_data 读取，TDengine 保持既有出口。
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
import hashlib
import json
from pathlib import Path
from typing import Any, Iterator

from adapters.base import SourceAdapter, UnsupportedTable
from adapters.mapping import Mapping
from adapters.registry import AdapterRegistry
import data_quality
from data_paths import source_file
from measurement_contract import ContractError, SCHEMA_VERSION, TABLES, describe_schema, validate_row
import probe

NORMALIZER_VERSION = "1.0"


def _signature(path: Path) -> tuple:
    try:
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    except FileNotFoundError:
        return ()


def _read_object(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(obj, dict):
            raise ValueError("必须是 JSON object")
        return obj
    except (OSError, ValueError) as exc:
        raise ContractError(f"{path.name}: {exc}") from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False).encode()).hexdigest()


def assign_step_cycles(steps: list[dict], mapping: Mapping) -> list[int] | None:
    """已标准化工步的分圈规则；文件和快照共用，保持既有算法。"""
    if mapping.definition["kind"] != "cycler" or mapping.definition["cycle_rule"] != "step_sequence":
        return []
    indices = probe.cycle_index_of(steps)
    for i, row in enumerate(steps):
        row["cycle"] = indices[i] if indices else None
    return indices


class NormalizedDataset:
    def __init__(self, source: SourceAdapter, *, dataset_id: str | None = None,
                 subjects: dict[str, str | None] | None = None):
        self.source = source
        self.kind = source.kind
        self._files = source.source_files()
        self._watched = {**self._files, "progress": source.root / "progress.json"}
        if (source.root / "source.json").exists():
            self._watched["binding"] = source.root / "source.json"
        for path in self._watched.values():
            source_file(source.root, path.name)
        self._signatures = {name: _signature(path) for name, path in self._watched.items()}
        self._hashes = {name: data_quality.hash_file(path) or None for name, path in self._watched.items()}
        self._assert_snapshot()
        self._identity = source.identity()
        if dataset_id is not None:
            if not isinstance(dataset_id, str) or not dataset_id.strip():
                raise ContractError("dataset_id 必须是非空稳定标识")
            self._identity["dataset_id"] = dataset_id
        if not self._identity.get("dataset_id"):
            raise ContractError("该来源不能推导身份；请显式提供 dataset_id，不能用内容哈希冒充身份")
        allowed = {"project_id", "experiment_id", "sample_id", "batch_id", "protocol_id"}
        self._subjects = dict.fromkeys(sorted(allowed))
        if subjects:
            if set(subjects) - allowed or any(v is not None and (not isinstance(v, str) or not v.strip()) for v in subjects.values()):
                raise ContractError("subjects 只能包含非空的项目/实验/样品/批次/方案标识或 null")
            self._subjects.update(subjects)
        self._progress = _read_object(self._watched["progress"])
        finished = self._progress.get("finished")
        if finished is not None and type(finished) is not bool:
            raise ContractError("progress.finished 必须是 bool 或 null")
        self._steps = list(source.iter_table("steps")) if "steps" in self._files else []
        if any(a["step_index"] >= b["step_index"] for a, b in zip(self._steps, self._steps[1:])):
            raise ContractError("steps.step_index: 乱序或重复；全局工步序位必须严格递增")
        self._ranges: list[tuple[int, int, int, int | None]] = []
        self._notes = []
        if self.kind == "cycler" and source.mapping.definition["cycle_rule"] == "step_sequence":
            self._prepare_cycles()
        self._starts = [r[0] for r in self._ranges]
        self._assert_snapshot()

    def _assert_snapshot(self) -> None:
        if self.source.source_files() != self._files:
            raise ContractError("输入文件集合发生变化，请重新打开数据集")
        for name, path in self._watched.items():
            if _signature(path) != self._signatures[name]:
                raise ContractError(f"{path.name}: 数据在读取期间发生变化，请重新打开数据集")

    def _prepare_cycles(self) -> None:
        indices = assign_step_cycles(self._steps, self.source.mapping)
        if not indices:
            self._notes.append("工步方向序列不足以可靠分圈；cycle 为 null，source_cycle 保留原值")
        intervals = [r["start_seq"] is not None for r in self._steps]
        if any(intervals) and not all(intervals):
            raise ContractError("部分工步缺少定位区间，不能给明细分配绝对圈号")
        for row in self._steps:
            if row["start_seq"] is None:
                continue
            start, end = row["start_seq"], row["end_seq"]
            if start > end:
                continue  # 空工步仍参与分圈，但不覆盖明细。
            if self._ranges and start <= self._ranges[-1][1]:
                raise ContractError("工步明细区间重叠或倒序")
            self._ranges.append((start, end, row["step_index"], row["cycle"]))
        if not self._ranges:
            self._notes.append("没有工步明细对应区间；点表 cycle/step_index 不推测，保留 null")

    def table_names(self) -> tuple[str, ...]:
        return tuple(self._files)

    def iter_table(self, table: str = "points") -> Iterator[dict[str, Any]]:
        """明细流式读取；工步表常驻内存。消费途中原文件变化会明确失败。"""
        self._assert_snapshot()
        if table not in self._files:
            raise UnsupportedTable(f"{self.kind}: 未提供 {table}")
        if table == "steps":
            # 返回独立副本，避免调用方修改影响后续读取。
            for row in self._steps:
                yield json.loads(json.dumps(row))
            self._assert_snapshot()
            return
        previous = None
        for row in self.source.iter_table(table):
            if "seq" in row:
                if previous is not None and row["seq"] <= previous:
                    raise ContractError(f"{table}.seq: 乱序或重复 {row['seq']}")
                previous = row["seq"]
            if table == "points" and self._ranges:
                n = bisect_right(self._starts, row["seq"]) - 1
                if n < 0 or row["seq"] > self._ranges[n][1]:
                    raise ContractError(f"seq={row['seq']}: 不在任何工步明细区间内")
                _, _, index, cycle = self._ranges[n]
                row["step_index"], row["cycle"] = index, cycle
            validate_row(table, row)
            yield row
        self._assert_snapshot()

    def metadata(self) -> dict[str, Any]:
        self._assert_snapshot()
        mapping = self.source.mapping
        content = _digest({name: self._hashes[name] for name in sorted(self._files)})
        # 新威保留与 data_quality 同一套组合内容版本。
        if self.source.adapter_id == "neware_csv":
            content = data_quality.content_digest(self._hashes.get("points"), self._hashes.get("steps"))
        from analysis_profile import profile_spec
        configuration = profile_spec(mapping.definition.get("analysis_profile"), required=False)
        recipe = {"analysis_configuration_v1": configuration, "schema_version": SCHEMA_VERSION, "adapter": self.source.adapter_id,
                  "adapter_version": self.source.adapter_version, "mapping_id": mapping.id,
                  "mapping_version": mapping.definition["version"], "mapping_sha256": mapping.sha256,
                  "normalizer_version": NORMALIZER_VERSION,
                  "cycle_implementation_sha256": data_quality.hash_file(Path(probe.__file__)) if self.kind == "cycler" else None}
        # 规则版本与原始内容版本分别表达；水位会影响末圈剔除，独立计入标准视图版本。
        view = _digest({"content_sha256": content, "progress_sha256": self._hashes["progress"], "recipe": recipe})
        finished = self._progress.get("finished")
        tables = {name: {"file": path.name, "columns": list(TABLES[name]),
                         "units": {k: f.unit for k, f in TABLES[name].items() if f.unit}}
                  for name, path in self._files.items()}
        return {"schema_version": SCHEMA_VERSION, "dataset_id": self._identity["dataset_id"],
                "kind": self.kind, "source": {"vendor": mapping.definition["vendor"], **self._identity},
                "subjects": dict(self._subjects), "binding_status": "bound" if self._subjects["sample_id"] else "unbound",
                "acquisition": {"finished": finished,
                                "status": "complete" if finished is True else "collecting" if finished is False else "unknown",
                                "rows_collected": self._progress.get("rows_collected"),
                                "total_on_device": self._progress.get("total_on_device")},
                "provenance": {**recipe, "content_sha256": content, "view_sha256": view,
                               "source_files": {name: {"path": path.name, "sha256": self._hashes[name],
                                                       "bytes": path.stat().st_size if path.exists() else None}
                                                for name, path in self._watched.items()}},
                "analysis_profile": mapping.definition.get("analysis_profile"),
                "tables": tables, "notes": list(self._notes)}

    def analyze(self, requested, *, table="steps", mode="absolute") -> dict:
        """Explicit v2 result envelope; never added to legacy MCP meta."""
        from analysis_v2 import analyze
        self._assert_snapshot()
        result = analyze(self, requested, table=table, mode=mode)
        self._assert_snapshot()
        return result

    def coverage(self) -> dict:
        from source_coverage import source_coverage
        self._assert_snapshot()
        result = source_coverage(self.source.root, getattr(self.source, "coverage_mapping", self.source.mapping))
        result["dataset_id"] = self._identity["dataset_id"]
        result["read_scope"] = list(self._files)
        result["provenance"] = self.metadata()["provenance"]
        self._assert_snapshot()
        return result

    def quality(self) -> dict[str, Any]:
        self._assert_snapshot()
        q = data_quality.read_quality(self.source.root)
        if q is None:
            return {"status": "unassessed", "report": None}
        expected = {"content_sha256": self.metadata()["provenance"]["content_sha256"],
                    "progress_sha256": self._hashes["progress"]}
        source = q.get("source")
        if not isinstance(source, dict):
            status = "unverified"
        elif self.source.adapter_id == "neware_csv" and set(self._files) != {"points", "steps"}:
            status = "scope_mismatch"
        elif any(source.get(k) != v for k, v in expected.items()) or q.get("checks_version") != data_quality.checks_version():
            status = "stale"
        else:
            status = "current"
        return {"status": status, "report": q}


def open_dataset(root: str | Path, *, mapping: Mapping | str | Path | None = None,
                 registry: AdapterRegistry | None = None, dataset_id: str | None = None,
                 subjects: dict[str, str | None] | None = None,
                 table: str | None = None) -> NormalizedDataset:
    """通用入口；自动探测存在歧义时拒绝，支持显式 mapping。"""
    from source_binding import read_binding
    binding = read_binding(Path(root))
    if binding:
        selected = Mapping.from_dict(binding["mapping"])
        if mapping is not None:
            explicit = (registry or AdapterRegistry()).load_mapping(mapping)
            if explicit.sha256 != selected.sha256:
                raise ContractError("显式映射与已登记来源绑定不一致")
        if dataset_id is not None and dataset_id != binding["dataset_id"]:
            raise ContractError("数据集身份与来源绑定不一致")
        mapping, dataset_id = selected, binding["dataset_id"]
        if subjects is not None and any(binding["subjects"].get(k) != v for k, v in subjects.items()):
            raise ContractError("样品绑定变更必须显式迁移")
        subjects = binding["subjects"]
    source = (registry or AdapterRegistry()).resolve(Path(root), mapping, table=table)
    return NormalizedDataset(source, dataset_id=dataset_id, subjects=subjects)


def iter_canonical(root: str | Path, table: str = "points", **kwargs) -> Iterator[dict]:
    return open_dataset(root, **kwargs).iter_table(table)


def load_canonical(root: str | Path, table: str = "points", **kwargs) -> list[dict]:
    """小数据/测试方便入口；大明细使用 iter_canonical。"""
    return list(iter_canonical(root, table, **kwargs))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="只读标准数据预览；不写原始数据或派生文件")
    parser.add_argument("--schema", action="store_true", help="输出字段、单位、类型和必填规则")
    parser.add_argument("--bucket")
    parser.add_argument("--mapping")
    parser.add_argument("--dataset-id")
    parser.add_argument("--table", default="points")
    parser.add_argument("--coverage", action="store_true", help="完整来源覆盖报告（额外扫描全部文件）")
    parser.add_argument("--analyze", nargs="+", help="v2 按请求分析指标")
    parser.add_argument("--mode", choices=["absolute", "legacy"], default="absolute")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args(argv)
    if args.schema:
        print(json.dumps(describe_schema(), ensure_ascii=False, indent=2))
        return 0
    if not args.bucket or args.limit < 0:
        parser.error("需要 --bucket，--limit 必须 >= 0")
    try:
        from itertools import islice
        ds = open_dataset(args.bucket, mapping=args.mapping, dataset_id=args.dataset_id)
        if args.coverage:
            print(json.dumps(ds.coverage(), ensure_ascii=False, indent=2))
            return 0
        if args.analyze:
            print(json.dumps(ds.analyze(args.analyze, table=args.table, mode=args.mode), ensure_ascii=False, indent=2))
            return 0
        rows = list(islice(ds.iter_table(args.table), args.limit))
        print(json.dumps({"meta": ds.metadata(), "quality": ds.quality(), "preview": rows,
                          "preview_limit": args.limit}, ensure_ascii=False, indent=2))
        return 0
    except (ContractError, OSError, UnicodeError) as exc:
        print(f"标准化失败: {exc}", file=__import__('sys').stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
