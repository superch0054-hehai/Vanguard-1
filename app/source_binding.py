"""离线来源登记与绑定。source.json 是绑定真相，manifest 只负责发现。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

from adapters.mapping import Mapping
from adapters.registry import AdapterRegistry
from data_paths import contained_path, source_file
from measurement_contract import ContractError

BINDING_FILE = 'source.json'
# 本版本复用已验收的分析算法，不猜测其他电池体系。
from analysis_profile import SUPPORTED_PROFILES


def read_binding(bucket: Path) -> dict | None:
    path = source_file(bucket, BINDING_FILE)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        import data_contract
        if (not isinstance(data, dict) or data.get('version') != 1
                or data_contract.parse_dataset_id(data.get('dataset_id')) is None):
            raise ValueError('invalid_binding')
        mapping = Mapping.from_dict(data['mapping'])
        if mapping.sha256 != data['mapping_sha256']:
            raise ValueError('mapping_digest_mismatch')
        if data.get('analysis_profile') not in SUPPORTED_PROFILES:
            raise ValueError('unsupported_analysis_profile')
        if mapping.definition.get('analysis_profile') != data['analysis_profile']:
            raise ValueError('analysis_profile_mismatch')
        subjects = data.get('subjects')
        allowed = {'project_id', 'experiment_id', 'sample_id', 'batch_id', 'protocol_id'}
        if (not isinstance(subjects, dict) or set(subjects) != allowed
                or any(v is not None and (not isinstance(v, str) or not v.strip())
                       for v in subjects.values())):
            raise ValueError('invalid_subject_binding')
        if mapping.definition['kind'] != 'cycler':
            raise ValueError('unsupported_analysis_kind')
        return data
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise ContractError('来源绑定无效，请检查 source.json') from exc


def bound_mapping(bucket: Path) -> Mapping | None:
    binding = read_binding(bucket)
    return Mapping.from_dict(binding['mapping']) if binding else None


def table_path(bucket: Path, table: str) -> Path | None:
    binding = read_binding(bucket)
    if binding:
        spec = binding['mapping']['tables'].get(table)
        return source_file(bucket, spec['file']) if spec else None
    filename = {'steps': 'steps.csv', 'points': 'detail.csv'}.get(table)
    return source_file(bucket, filename) if filename else None


def registered_records(root: Path) -> list[dict]:
    """共用 manifest 的来源发现；独立报告包也可用，无控制台依赖。"""
    path = source_file(root, "manifest.jsonl")
    if not path.exists():
        return []
    latest = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("source_binding"):
            latest[rec.get("key") or rec.get("dataset_id")] = rec
    return list(latest.values())


def registered_directory(root: Path, rec: dict) -> Path | None:
    raw = Path(str(rec.get("dir") or ""))
    path = raw if raw.is_absolute() else Path(root) / raw
    contained_path(root, path)
    return path if path.is_dir() else None


def register_source(root: Path, bucket: Path, *, dataset_id: str,
                    mapping: Mapping | str | Path, subjects: dict | None = None) -> dict:
    """本地显式写操作；校验来源成功后登记。无需 HTTP 写接口或新服务。

    不覆盖已有不同绑定；重复相同登记幂等。原始测量文件保持不变。
    """
    import data_contract
    from normalized import open_dataset
    root, bucket = Path(root).resolve(), Path(bucket).resolve()
    contained_path(root, bucket)
    if bucket == root or not bucket.is_dir():
        raise ContractError('来源必须是数据根下的既有独立目录')
    parsed = data_contract.parse_dataset_id(dataset_id)
    if parsed is None:
        raise ContractError('非法 dataset_id')
    selected = AdapterRegistry().load_mapping(mapping)
    if selected.definition.get('analysis_profile') not in SUPPORTED_PROFILES:
        raise ContractError('必须显式绑定已支持的 analysis_profile')
    if selected.definition['kind'] != 'cycler':
        raise ContractError('本次业务登记支持 cycler；其他实验仍走各自测量契约')
    reserved = {'source.json', 'progress.json', 'collector.lock', 'source_registration.lock', 'manifest.jsonl'}
    files = [spec['file'] for spec in selected.definition['tables'].values()]
    if set(files) & reserved or len(files) != len(set(files)):
        raise ContractError('测量文件不可使用元数据/锁文件名，不同表不能声明同一文件')
    manifest = source_file(root, 'manifest.jsonl')
    lock = source_file(root, 'source_registration.lock')
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ContractError('来源登记正在进行，请稍后重试') from exc
    try:
        os.close(fd)
        collector_lock = source_file(bucket, 'collector.lock')
        from dataset_access import _acquire_lock, _release_lock
        own, stat_key = _acquire_lock(collector_lock)
        try:
            view = open_dataset(bucket, mapping=selected, dataset_id=dataset_id, subjects=subjects)
            missing_tables = sorted(set(selected.definition['tables']) - set(view.table_names()))
            if missing_tables:
                raise ContractError('缺少已声明的测量文件：' + '、'.join(missing_tables))
            counts = {table: sum(1 for _ in view.iter_table(table)) for table in view.table_names()}
            meta = view.metadata()
            existing = read_binding(bucket)
            binding = {'version': 1, 'dataset_id': dataset_id,
                       'mapping': selected.definition, 'mapping_sha256': selected.sha256,
                       'analysis_profile': selected.definition['analysis_profile'],
                       'subjects': meta['subjects']}
            if existing and existing != binding:
                raise ContractError('来源已有不同绑定，必须显式迁移，禁止覆盖')
            records = []
            if manifest.exists():
                for line in manifest.read_text(encoding='utf-8-sig').splitlines():
                    if line.strip():
                        records.append(json.loads(line))
            for rec in records:
                if not isinstance(rec, dict):
                    raise ContractError('manifest 含非法记录，停止登记')
                same_id = data_contract.dataset_id_for_record(rec) == dataset_id
                same_pair = (str(rec.get('channel')) == parsed['channel']
                             and str(rec.get('testid')) == parsed['testid'])
                rec_path = Path(str(rec.get('dir') or ''))
                rec_path = rec_path if rec_path.is_absolute() else root / rec_path
                same_path = rec_path.resolve() == bucket
                if same_id or same_pair or same_path:
                    if (not same_id or not same_path or not rec.get('source_binding')
                            or rec.get('mapping_sha256') != selected.sha256):
                        raise ContractError('数据集身份、通道测试组合或目录已占用')
            existing_record = next(
                (rec for rec in reversed(records)
                 if isinstance(rec, dict)
                 and data_contract.dataset_id_for_record(rec) == dataset_id
                 and rec.get('source_binding')
                 and rec.get('mapping_sha256') == selected.sha256),
                None)
            binding_path = source_file(bucket, BINDING_FILE)
            if not existing:
                tmp_fd, tmp_name = tempfile.mkstemp(prefix='.source-', dir=bucket)
                try:
                    with os.fdopen(tmp_fd, 'w', encoding='utf-8') as fh:
                        json.dump(binding, fh, ensure_ascii=False, sort_keys=True)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp_name, binding_path)
                finally:
                    Path(tmp_name).unlink(missing_ok=True)
            record = {'key': dataset_id, 'dataset_id': dataset_id,
                      'instrument_id': parsed['instrument_id'], 'channel': parsed['channel'],
                      'testid': parsed['testid'], 'dir': bucket.relative_to(root).as_posix(),
                      'source_binding': BINDING_FILE, 'mapping_sha256': selected.sha256,
                      'collected_at': datetime.now(timezone.utc).isoformat(),
                      'step_count': counts.get('steps', 0), 'detail_count': counts.get('points', 0),
                      'upload_complete': meta['acquisition']['finished'] is True,
                      'vendor': selected.definition['vendor'], 'subjects': meta['subjects'],
                      'fingerprint': {'content_sha256': meta['provenance']['content_sha256']}}
            if existing and existing_record is not None:
                old = {k: v for k, v in existing_record.items() if k != 'collected_at'}
                new = {k: v for k, v in record.items() if k != 'collected_at'}
                if old == new:
                    return existing_record
            # 与现有 collector 相同的 append-only manifest，不建立第二份清单。
            encoded = (json.dumps(record, ensure_ascii=False) + '\n').encode('utf-8')
            out_fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if os.write(out_fd, encoded) != len(encoded):
                    raise OSError('manifest_short_write')
                os.fsync(out_fd)
            finally:
                os.close(out_fd)
            return record
        finally:
            _release_lock(collector_lock, own, stat_key)
    finally:
        lock.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description='登记已存在的离线来源，不改写测量文件')
    parser.add_argument('--data-root', required=True, type=Path)
    parser.add_argument('--bucket', required=True, type=Path)
    parser.add_argument('--dataset-id', required=True)
    parser.add_argument('--mapping', required=True)
    args = parser.parse_args()
    from dataset_access import DatasetAccessError
    try:
        record = register_source(args.data_root, args.bucket, dataset_id=args.dataset_id,
                                 mapping=args.mapping)
    except DatasetAccessError as exc:
        print('登记暂不可用：' + exc.status)
        return 2
    except (OSError, ValueError) as exc:
        print('登记失败：' + str(exc))
        return 1
    print(json.dumps(record, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
