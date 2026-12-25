"""Read-only source coverage, derived from the existing mapping and binding."""
import csv
import json
from pathlib import Path

from adapters.mapping import Mapping
from data_paths import contained_path, source_file
from data_quality import hash_file
from measurement_contract import ContractError

METADATA = {"progress.json", "source.json", "meta.json"}
DERIVED = {"quality.json", "fingerprint.json", "collector.lock"}


def _signature(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _inventory(root):
    result = {}
    for path in root.rglob("*"):
        contained_path(root, path)
        if path.is_file():
            result[path.relative_to(root).as_posix()] = _signature(path)
    return result


def source_coverage(root, mapping):
    """Audit CSV rows independently, including rejected rows; never publish repaired data."""
    root = Path(root)
    mapping = Mapping.from_dict(mapping.definition)
    before = _inventory(root)
    entries = []
    declared = [(spec["file"], table, spec) for table, spec in mapping.definition["tables"].items()]
    declared_names = {name for name, _, _ in declared}
    inputs = declared + [(name, None, None) for name in set(before) - declared_names]
    for name, table, spec in sorted(inputs, key=lambda item: (item[0], item[1] or "")):
        path = source_file(root, name) if "/" not in name else contained_path(root, root / name)
        exists = name in before
        role = "measurement" if table else "metadata" if name in METADATA else "derived" if name in DERIVED else "attachment"
        entry = {"path": name, "declared": table is not None, "table": table, "role": role,
                 "bytes": path.stat().st_size if exists else None,
                 "sha256": hash_file(path) if exists and role != "derived" else None,
                 "status": "missing" if not exists else "excluded" if role == "derived" else "preserved_uninterpreted",
                 "accepted": 0, "rejected": 0, "ignored": 0, "reasons": [], "columns": {}}
        entries.append(entry)
        if not exists or role in {"derived", "attachment"}:
            if role == "attachment":
                entry["reasons"].append("unsupported_format_or_undeclared_file; bytes_preserved")
            continue
        if role == "metadata":
            try:
                obj = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(obj, dict):
                    raise ValueError("metadata_not_object")
                entry["status"], entry["accepted"] = "parsed_metadata", 1
            except (ValueError, UnicodeError) as exc:
                entry["status"], entry["rejected"] = "rejected_metadata", 1
                entry["reasons"].append({"reason": type(exc).__name__})
            continue
        if mapping.definition["adapter"] not in {"csv", "neware_csv"}:
            entry["status"] = "unsupported_not_parsed"
            entry["reasons"].append("adapter_has_no_coverage_parser")
            continue
        entry["status"] = "parsed"
        try:
            with path.open(encoding=mapping.definition.get("encoding", "utf-8-sig"), newline="") as stream:
                reader = csv.reader(stream, delimiter=mapping.definition.get("delimiter", ","), strict=True)
                header = next(reader, None)
                mapping.validate_header(table, header)
                targets = {rule["source"]: target for target, rule in spec["columns"].items()}
                extras = spec.get("extras", {})
                for column in header:
                    entry["columns"][column] = ({"target": targets[column], "status": "mapped"} if column in targets else
                        {"target": "aux." + extras[column]["name"], "unit": extras[column]["unit"], "status": "extension"} if column in extras else
                        {"target": "aux." + mapping.definition["vendor"] + "." + column, "unit": None, "status": "uninterpreted"})
                ordinal = 0
                for raw in reader:
                    if not raw:
                        entry["ignored"] += 1
                        entry["reasons"].append({"line": reader.line_num, "reason": "blank_record", "action": "ignored"})
                        continue
                    ordinal += 1
                    try:
                        if len(raw) != len(header):
                            raise ContractError("数据行列数与表头不符")
                        mapping.convert(table, dict(zip(header, raw)), ordinal)
                        entry["accepted"] += 1
                    except (ContractError, ValueError) as exc:
                        entry["rejected"] += 1
                        entry["reasons"].append({"line": reader.line_num, "reason": str(exc), "action": "rejected"})
        except (ContractError, ValueError, UnicodeError, csv.Error) as exc:
            entry["rejected"] += 1
            entry["reasons"].append({"reason": str(exc), "action": "rejected", "scope": "remaining_file_not_validated"})
            entry["status"] = "incomplete"
        if entry["rejected"] and entry["status"] != "incomplete":
            entry["status"] = "contains_rejected_rows"
    after = _inventory(root)
    if before != after:
        raise ContractError("输入文件集合或字节在覆盖检查期间发生变化，请重新打开")
    return {"version": "source-coverage-v1", "mapping_id": mapping.id, "mapping_sha256": mapping.sha256,
            "scope": "declared_mapping_and_source_tree", "files": entries,
            "notes": ["Accepted counts validate individual CSV records; cross-record and physical checks remain in normalized/quality."]}
