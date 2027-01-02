#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东华实验解析与存储（W1，纯标准库，无网络/无 UI 依赖）。

职责：
  * 实验发现（``raw/`` 或任意样本根：含 ``.dhsln`` 的目录，或无配方但有非空
    ``.dat`` 的目录）；
  * 调用只读复用资产 ``donghua/app/pipeline/parse_dat.py:decode_summary`` 解码
    ``.dat``，归一为 SI 单位逐点文档；
  * 生成 ``experiment.json`` / ``params.json`` / ``points/<stream>.json`` /
    ``current/<experiment_id>.json`` / ``manifest.jsonl`` / ``state/parse_state.json``；
  * ``revision_id`` 幂等：同样输入不产生新 revision，旧 revision 保留。

目录（``<DATA_DIR>`` 为调用方传入的 data 根，默认 ``runtime/data``）::

    <DATA_DIR>/donghua/raw/...                       # 同步层落盘（本模块只读）
    <DATA_DIR>/donghua/parsed/<experiment_id>/<revision_id>/
    <DATA_DIR>/donghua/current/<experiment_id>.json
    <DATA_DIR>/donghua/manifest.jsonl
    <DATA_DIR>/donghua/state/parse_state.json

对外契约（00 §2.4）：``build_experiment(...)``、``rebuild_manifest(data_dir)``。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOGGER = logging.getLogger(__name__)

INSTRUMENT_ID = "donghua_dh7006b"
SCHEMA_VERSION = "donghua-experiment/1.0"
POINTS_SCHEMA_VERSION = "donghua-points/1.0"
CURRENT_SCHEMA_VERSION = "donghua-current/1.0"
PARSE_STATE_SCHEMA_VERSION = "donghua-parse-state/1.0"

RECIPE_DECODER_VERSION = "donghua_recipe/1.0"
DAT_DECODER_VERSION = "parse_dat/decode_summary/1.0"
NORMALIZER_VERSION = "donghua-normalizer/1.0"

MIN_READ_BYTES = 1_500_000
MAX_READ_BYTES = 12_000_000

TZ_OFFSET = timezone(timedelta(hours=8))

EIS_COLUMNS = [
    "z_re_ohm",
    "z_im_ohm",
    "z_abs_ohm",
    "freq_hz",
    "phase_deg",
    "z_im_abs_ohm",
    "e_v",
]
EIS_UNITS = {
    "z_re_ohm": "ohm",
    "z_im_ohm": "ohm",
    "z_abs_ohm": "ohm",
    "freq_hz": "Hz",
    "phase_deg": "deg",
    "z_im_abs_ohm": "ohm",
    "e_v": "V",
}
LSV_COLUMNS = ["time_s", "e_v", "i_a", "irand_a", "ewe_v"]
LSV_UNITS = {
    "time_s": "s",
    "e_v": "V",
    "i_a": "A",
    "irand_a": "A",
    "ewe_v": "V",
}

_EXPERIMENT_ID_RE = re.compile(r"^DH-[0-9a-f]{8}$")
_REVISION_ID_RE = re.compile(r"^r-[0-9a-f]{12}$")
_CV_RE = re.compile(r"(?i)(?:^|[^a-z])cv(?:$|[^a-z])")
_LSV_RE = re.compile(r"(?i)(?:^|[^a-z])lsv(?:$|[^a-z])")

_PARSE_DAT = None
_RECIPE_MOD = None


# ------------------------------ 基础工具 ------------------------------

def _load_recipe_module():
    global _RECIPE_MOD
    if _RECIPE_MOD is not None:
        return _RECIPE_MOD
    try:
        import donghua_recipe as mod  # type: ignore
        _RECIPE_MOD = mod
        return mod
    except Exception:
        pass
    path = Path(__file__).resolve().with_name("donghua_recipe.py")
    if path.is_file():
        spec = importlib.util.spec_from_file_location("_donghua_recipe_ro", str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _RECIPE_MOD = mod
        return mod
    raise RuntimeError("找不到 app/donghua_recipe.py")


def _load_parse_dat():
    """只读加载既有解码器 donghua/app/pipeline/parse_dat.py（不修改它）。"""
    global _PARSE_DAT
    if _PARSE_DAT is not None:
        return _PARSE_DAT
    try:
        from donghua.app.pipeline import parse_dat as mod  # type: ignore
        _PARSE_DAT = mod
        return mod
    except Exception:
        pass
    roots = []
    env_root = os.environ.get("BATTERYLAB_ROOT")
    if env_root:
        roots.append(Path(env_root))
    roots.append(Path(__file__).resolve().parents[1])
    for root in roots:
        cand = root / "donghua" / "app" / "pipeline" / "parse_dat.py"
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_donghua_parse_dat_ro", str(cand))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PARSE_DAT = mod
            return mod
    raise RuntimeError("找不到 donghua/app/pipeline/parse_dat.py")


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_sha1(obj) -> str:
    return hashlib.sha1(canonical_json(obj).encode("utf-8")).hexdigest()


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def iso_now() -> str:
    return datetime.now(TZ_OFFSET).isoformat(timespec="seconds")


def iso_from_timestamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ_OFFSET).isoformat(timespec="seconds")


def donghua_root(data_dir) -> Path:
    return Path(data_dir) / "donghua"


def raw_root(data_dir) -> Path:
    return donghua_root(data_dir) / "raw"


def is_safe_experiment_id(experiment_id) -> bool:
    return isinstance(experiment_id, str) and bool(_EXPERIMENT_ID_RE.match(experiment_id))


def is_safe_revision_id(revision_id) -> bool:
    return isinstance(revision_id, str) and bool(_REVISION_ID_RE.match(revision_id))


def normalize_rel_path(rel_path) -> str:
    """把实验相对路径规范为 ``/`` 分隔且拒绝绝对路径/``..``/盘符。"""
    if rel_path is None:
        raise ValueError("source_rel_path 不能为空")
    text = str(rel_path).replace("\\", "/").strip()
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ValueError("source_rel_path 非法（必须为相对路径）")
    parts = [part for part in text.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        raise ValueError("source_rel_path 非法（含 . / .. 或空段）")
    return "/".join(parts)


def experiment_id_for(source_rel_path: str, generation: int = 0) -> str:
    source_path = normalize_rel_path(source_rel_path)
    seed = "%s::%s#g%d" % (INSTRUMENT_ID, source_path, int(generation))
    return "DH-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:8]


def _decoder_versions() -> dict:
    return {
        "recipe": RECIPE_DECODER_VERSION,
        "dat": DAT_DECODER_VERSION,
        "normalizer": NORMALIZER_VERSION,
    }


def _read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    return data


def _write_json_file(path: Path, obj, indent: int = 2, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        if compact:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        else:
            json.dump(obj, fh, ensure_ascii=False, indent=indent, allow_nan=False)
        fh.write("\n")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".%s.tmp-%d-%s" % (path.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _atomic_write_json(path: Path, obj, indent: int = 2) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=indent, allow_nan=False) + "\n"
    _atomic_write_text(path, text)


# ------------------------------ 文件与解码 ------------------------------

def _collect_files(experiment_dir: Path) -> list:
    files = []
    try:
        entries = sorted(experiment_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return files
    for path in entries:
        try:
            if not path.is_file():
                continue
            low = path.name.lower()
            if low.endswith(".dhsln"):
                role = "recipe"
            elif low.endswith(".dat"):
                role = "data"
            elif low.endswith(".txt"):
                role = "export"
            else:
                continue
            stat = path.stat()
        except OSError:
            continue
        files.append({
            "path": path,
            "name": path.name,
            "role": role,
            "size": int(stat.st_size),
            "sha1": _sha1_file(path),
            "mtime": iso_from_timestamp(stat.st_mtime),
        })
    files.sort(key=lambda item: item["name"])
    return files


def _pick_recipe_file(files: list, label: str):
    recipes = [item for item in files if item["role"] == "recipe"]
    if not recipes:
        return None
    for item in recipes:
        if Path(item["name"]).stem == label:
            return item
    return recipes[0]


def _select_dat_files(files: list, recipe) -> tuple:
    """按配方 FileName 配对一个或多个 .dat；返回 (matched_by_name, dat_files)。"""
    dats = [item for item in files if item["role"] == "data"]
    if not dats:
        return False, []
    if recipe:
        data_file = str(recipe.get("data_file") or "").strip()
        if data_file:
            wanted = {data_file.lower(), (data_file + ".dat").lower()}
            if data_file.lower().endswith(".dat"):
                wanted.add(data_file.lower())
            matched = [item for item in dats if item["name"].lower() in wanted]
            if matched:
                return True, matched
            if len(dats) == 1:
                return False, dats
            return False, []
    return True, dats


def _decode_data_file(dat_path: Path) -> tuple:
    """调用 decode_summary 并计算读取覆盖；返回 (summary, coverage)。"""
    try:
        size = dat_path.stat().st_size
    except OSError:
        size = 0
    cap = min(max(int(size), MIN_READ_BYTES), MAX_READ_BYTES)
    bytes_read = min(int(size), int(cap))
    truncated = bytes_read < int(size)
    summary = None
    try:
        parse_dat = _load_parse_dat()
        summary = parse_dat.decode_summary(str(dat_path), max_bytes=cap)
    except Exception as exc:
        LOGGER.warning("东华 .dat 解码失败 %s: %s", dat_path.name, exc)
        summary = None
    coverage = {
        "file_size_bytes": int(size),
        "bytes_read": int(bytes_read),
        "truncated": bool(truncated),
        "complete": not truncated,
    }
    return summary, coverage


def _normalize_rows(kind: str, raw_rows: list) -> tuple:
    rows = []
    if kind == "eis":
        for row in raw_rows:
            rows.append([
                float(row[0]),
                float(row[1]),
                float(row[2]),
                float(row[3]),
                float(row[4]),
                float(row[5]),
                float(row[6]) / 1000.0,  # mV -> V
            ])
        return list(EIS_COLUMNS), dict(EIS_UNITS), rows
    if kind == "lsv":
        for row in raw_rows:
            rows.append([
                float(row[0]),
                float(row[1]) / 1000.0,  # E mV -> V
                float(row[2]) / 1000.0,  # I mA -> A
                float(row[3]) / 1000.0,  # IRand mA -> A
                float(row[4]) / 1000.0,  # Ewe mV -> V
            ])
        return list(LSV_COLUMNS), dict(LSV_UNITS), rows
    return [], {}, []


# ------------------------------ 类型/通道判定 ------------------------------

def _has_cv_marker(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    return bool(_CV_RE.search(text)) or "循环伏安" in text or "circular voltam" in low


def _has_lsv_marker(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    return bool(_LSV_RE.search(text)) or "线性扫描" in text or "linear sweep" in low


def _classify_lsv_subtype(label: str, file_names: list, recipe) -> str:
    """解码器把 CV/LSV 同归 lsv；用文件名/目录名优先、配方方法名兜底区分。"""
    name_blob = " ".join([str(label or "")] + [str(n) for n in file_names])
    if _has_cv_marker(name_blob):
        return "CV"
    if _has_lsv_marker(name_blob):
        return "LSV"
    method_names = []
    if isinstance(recipe, dict):
        for exp in recipe.get("experiments") or []:
            if isinstance(exp, dict) and exp.get("name"):
                method_names.append(str(exp.get("name")))
    method_blob = " ".join(method_names)
    if _has_cv_marker(method_blob):
        return "CV"
    if _has_lsv_marker(method_blob):
        return "LSV"
    return "unknown"


def _types_for_streams(streams: list, label: str, file_names: list, recipe) -> list:
    types = []
    for stream in streams:
        kind = stream.get("kind")
        if kind == "eis":
            value = "EIS"
        elif kind == "lsv":
            value = _classify_lsv_subtype(label, file_names, recipe)
        else:
            value = "unknown"
        if value not in types:
            types.append(value)
    if not types:
        types = ["unknown"]
    rank = {"EIS": 0, "CV": 1, "LSV": 2, "unknown": 3}
    types.sort(key=lambda item: rank.get(item, 9))
    return types


def _channel_text(files: list, recipe):
    for item in files:
        if item["role"] == "export":
            match = re.search(r"_(\d+)通道", item["name"])
            if match:
                return "%s通道" % match.group(1)
    if isinstance(recipe, dict):
        machine_id = recipe.get("machine_id")
        if machine_id not in (None, ""):
            try:
                return "%d通道" % (int(str(machine_id).strip()) + 1)
            except (TypeError, ValueError):
                pass
    for item in files:
        if item["role"] == "data":
            match = re.match(r"^(\d+)\.dat$", item["name"], re.I)
            if match:
                return "%s通道" % match.group(1)
    return None


# ------------------------------ 发现 ------------------------------

def discover_experiments(root) -> list:
    """发现实验目录（只读）。

    规则：直接含 ``.dhsln`` 的目录为一实验；不含 ``.dhsln`` 但含非空 ``.dat``
    的目录也建实验（缺配方，由调用方/解析层标 reason）。跳过 ``Projects``、
    隐藏目录与软件配置里的 0 字节占位 ``.dat``。
    """
    root_path = Path(root)
    if not root_path.is_dir():
        return []
    recipe_dirs = {}
    dat_dirs = {}
    for dirpath, dirnames, filenames in os.walk(root_path):
        dirnames[:] = sorted(
            d for d in dirnames
            if d != "__pycache__"
            and d.lower() != "projects"
            and not d.startswith(".")
        )
        current = Path(dirpath)
        if current == root_path:
            rel = current.name
        else:
            rel = current.relative_to(root_path).as_posix()
        try:
            rel = normalize_rel_path(rel)
        except ValueError:
            continue
        has_recipe = any(name.lower().endswith(".dhsln") for name in filenames)
        if has_recipe:
            recipe_dirs[current] = rel
            continue
        dat_names = [name for name in filenames if name.lower().endswith(".dat")]
        if not dat_names:
            continue
        nonempty = False
        for name in dat_names:
            try:
                if (current / name).stat().st_size > 0:
                    nonempty = True
                    break
            except OSError:
                pass
        if nonempty:
            dat_dirs[current] = rel

    recipe_set = set(recipe_dirs)
    selected = {rel: directory for directory, rel in recipe_dirs.items()}
    for current, rel in dat_dirs.items():
        nested = False
        for recipe_dir in recipe_set:
            if current == recipe_dir or current in recipe_dir.parents or recipe_dir in current.parents:
                nested = True
                break
        if not nested:
            selected[rel] = current

    experiments = []
    for rel in sorted(selected):
        directory = selected[rel]
        experiments.append({
            "experiment_dir": directory,
            "rel_path": rel,
            "label": directory.name,
        })
    experiments.sort(key=lambda item: item["rel_path"])
    return experiments


def build_all_from_root(root, data_dir, *, synced_at=None, stability_ok=True) -> list:
    """辅助入口：发现 ``root`` 下全部实验并逐个 build（本地样本/自测用）。"""
    results = []
    for item in discover_experiments(root):
        results.append(build_experiment(
            item["experiment_dir"],
            rel_path=item["rel_path"],
            data_dir=data_dir,
            synced_at=synced_at,
            stability_ok=stability_ok,
        ))
    return results


# ------------------------------ 存储读取（解析层内部用） ------------------------------

def _revision_exp_path(data_dir, experiment_id: str, revision_id: str):
    if not (is_safe_experiment_id(experiment_id) and is_safe_revision_id(revision_id)):
        return None
    root = donghua_root(data_dir)
    rev_dir = root / "parsed" / experiment_id / revision_id
    try:
        base = (root / "parsed").resolve()
        resolved = rev_dir.resolve()
        if not resolved.is_relative_to(base):
            return None
    except OSError:
        return None
    path = rev_dir / "experiment.json"
    return path if path.is_file() else None


def _read_revision_experiment(data_dir, experiment_id: str, revision_id: str):
    path = _revision_exp_path(data_dir, experiment_id, revision_id)
    if path is None:
        return None
    exp = _read_json(path)
    if not isinstance(exp, dict):
        return None
    if exp.get("experiment_id") != experiment_id:
        return None
    if exp.get("revision_id") != revision_id:
        return None
    return exp


def _scan_latest_revision(data_dir, experiment_id: str):
    base = donghua_root(data_dir) / "parsed" / experiment_id
    if not base.is_dir():
        return None
    candidates = []
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name)
    except OSError:
        entries = []
    for entry in entries:
        if not entry.is_dir() or not is_safe_revision_id(entry.name):
            continue
        exp = _read_revision_experiment(data_dir, experiment_id, entry.name)
        if exp is not None:
            candidates.append(exp)
    if not candidates:
        return None
    superseded = set()
    for exp in candidates:
        prov = exp.get("provenance")
        if isinstance(prov, dict) and prov.get("supersedes_revision"):
            superseded.add(prov.get("supersedes_revision"))
    tips = [exp for exp in candidates if exp.get("revision_id") not in superseded]
    pool = tips or candidates

    def _sort_key(exp):
        rid = str(exp.get("revision_id") or "")
        path = _revision_exp_path(data_dir, experiment_id, rid)
        try:
            mtime = path.stat().st_mtime if path is not None else 0.0
        except OSError:
            mtime = 0.0
        return (mtime, rid)

    return max(pool, key=_sort_key)


def resolve_experiment(data_dir, experiment_id):
    """按 current 指针读取 experiment.json；指针缺失/损坏时回退 parsed 最新。"""
    if not is_safe_experiment_id(experiment_id):
        return None
    pointer = _read_json(donghua_root(data_dir) / "current" / ("%s.json" % experiment_id))
    if isinstance(pointer, dict):
        rid = pointer.get("revision_id")
        exp = _read_revision_experiment(data_dir, experiment_id, rid)
        if exp is not None:
            return exp
    return _scan_latest_revision(data_dir, experiment_id)


# ------------------------------ manifest / parse_state ------------------------------

def _manifest_row(exp: dict) -> dict:
    streams = exp.get("data_streams")
    if not isinstance(streams, list):
        streams = []
    points = 0
    for stream in streams:
        if isinstance(stream, dict):
            try:
                points += int(stream.get("points") or 0)
            except (TypeError, ValueError):
                continue
    channel = exp.get("channel")
    if not isinstance(channel, dict):
        channel = {"source_channel_text": None}
    return {
        "experiment_id": exp.get("experiment_id"),
        "revision_id": exp.get("revision_id"),
        "label": exp.get("label"),
        "source_path": exp.get("source_path"),
        "types": exp.get("types") if isinstance(exp.get("types"), list) else [],
        "status": exp.get("status"),
        "points": points,
        "channel": channel,
        "synced_at": exp.get("synced_at"),
        "content_sha1": exp.get("content_sha1"),
        # Cross-instrument joins may use only identifiers already present in source metadata.
        # Never derive these from experiment labels or paths.
        "sample_id": exp.get("sample_id"),
        "barcode": exp.get("barcode"),
        "batch_id": exp.get("batch_id"),
    }


def _write_manifest_rows(data_dir, rows: list) -> None:
    ordered = sorted(rows, key=lambda row: str(row.get("experiment_id") or ""))
    lines = []
    for row in ordered:
        lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    text = ("\n".join(lines) + "\n") if lines else ""
    _atomic_write_text(donghua_root(data_dir) / "manifest.jsonl", text)


def rebuild_manifest(data_dir) -> list:
    """从 parsed/ + current/ 重建 manifest.jsonl（确定性排序、LF 行尾）。"""
    data_dir = Path(data_dir)
    root = donghua_root(data_dir)
    parsed = root / "parsed"
    rows = []
    if parsed.is_dir():
        try:
            entries = sorted(parsed.iterdir(), key=lambda p: p.name)
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_dir():
                continue
            experiment_id = entry.name
            if not is_safe_experiment_id(experiment_id):
                continue
            exp = resolve_experiment(data_dir, experiment_id)
            if exp is None:
                continue
            rows.append(_manifest_row(exp))
    rows.sort(key=lambda row: str(row.get("experiment_id") or ""))
    if root.is_dir():
        _write_manifest_rows(data_dir, rows)
    return rows


def _parse_state_path(data_dir) -> Path:
    return donghua_root(data_dir) / "state" / "parse_state.json"


def _load_parse_state(data_dir) -> dict:
    raw = _read_json(_parse_state_path(data_dir))
    experiments = {}
    if isinstance(raw, dict) and isinstance(raw.get("experiments"), dict):
        experiments = dict(raw.get("experiments"))
    return {"experiments": experiments}


def _save_parse_state(data_dir, state: dict) -> None:
    payload = {
        "schema_version": PARSE_STATE_SCHEMA_VERSION,
        "updated_at": iso_now(),
        "experiments": state.get("experiments") if isinstance(state.get("experiments"), dict) else {},
    }
    _atomic_write_json(_parse_state_path(data_dir), payload)


# ------------------------------ 写盘 ------------------------------

def _publish_revision_dir(rev_dir: Path, exp: dict, params_obj, points_docs: list) -> None:
    parent = rev_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    if rev_dir.exists():
        return
    tmp = parent / (".tmp-%s-%d-%s" % (rev_dir.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        tmp.mkdir(parents=True, exist_ok=False)
        _write_json_file(tmp / "experiment.json", exp, indent=2)
        if params_obj is not None:
            _write_json_file(tmp / "params.json", params_obj, indent=2)
        if points_docs:
            points_dir = tmp / "points"
            points_dir.mkdir()
            for stream_index, doc in points_docs:
                _write_json_file(points_dir / ("%d.json" % stream_index), doc, compact=True)
        try:
            os.replace(str(tmp), str(rev_dir))
        except OSError:
            if rev_dir.exists():
                return
            raise
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def _set_current_pointer(data_dir, experiment_id: str, exp: dict) -> bool:
    path = donghua_root(data_dir) / "current" / ("%s.json" % experiment_id)
    existing = _read_json(path)
    rid = exp.get("revision_id")
    status = exp.get("status")
    if isinstance(existing, dict) and existing.get("revision_id") == rid and existing.get("status") == status:
        return False
    payload = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "experiment_id": experiment_id,
        "revision_id": rid,
        "status": status,
        "updated_at": iso_now(),
    }
    _atomic_write_json(path, payload)
    return True


def _with_revision_id(body: dict, revision_id: str) -> dict:
    out = {}
    for key, value in body.items():
        if key == "experiment_id":
            out["experiment_id"] = value
            out["revision_id"] = revision_id
        else:
            out[key] = value
    if "revision_id" not in out:
        out["revision_id"] = revision_id
    return out


def compute_revision_id(experiment: dict) -> str:
    body = {key: value for key, value in experiment.items() if key != "revision_id"}
    return "r-" + canonical_sha1(body)[:12]


def _input_digest(source_path: str, files_out: list) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "instrument_id": INSTRUMENT_ID,
        "source_path": source_path,
        "files": files_out,
        "decoder_versions": _decoder_versions(),
        "reader_limits": {"min": MIN_READ_BYTES, "max": MAX_READ_BYTES},
    }
    return canonical_sha1(payload)


def _experiment_matches_input(exp: dict, digest: str, source_path: str) -> bool:
    if not isinstance(exp, dict):
        return False
    if exp.get("schema_version") != SCHEMA_VERSION:
        return False
    if exp.get("source_path") != source_path:
        return False
    prov = exp.get("provenance")
    if not isinstance(prov, dict) or prov.get("decoder_versions") != _decoder_versions():
        return False
    prev_files = exp.get("files")
    if not isinstance(prev_files, list):
        return False
    try:
        return _input_digest(source_path, prev_files) == digest
    except (TypeError, ValueError):
        return False


def _record_state_entry(state: dict, experiment_id: str, digest: str, exp: dict,
                        digest_key: str) -> None:
    experiments = state.setdefault("experiments", {})
    entry = experiments.get(experiment_id)
    if not isinstance(entry, dict):
        entry = {}
    digests = entry.get("digests")
    digests = dict(digests) if isinstance(digests, dict) else {}
    rid = exp.get("revision_id")
    if isinstance(rid, str):
        digests[digest_key] = rid
    experiments[experiment_id] = {
        "input_digest": digest,
        "revision_id": rid,
        "status": exp.get("status"),
        "stable": exp.get("status") != "provisional",
        "digests": digests,
        "updated_at": iso_now(),
    }


# ------------------------------ 主入口 ------------------------------

def build_experiment(experiment_dir, *, rel_path, data_dir, synced_at=None, stability_ok=True) -> dict:
    """解析一个实验目录并按契约落盘（00 §2.4）。

    - ``experiment_dir``：含 ``.dhsln`` / ``.dat`` / 可选 ``.txt`` 的实验目录；
    - ``rel_path``：该目录相对源根的路径（``/`` 分隔，用于身份与溯源）；
    - ``data_dir``：数据根（产出写到 ``<data_dir>/donghua/...``）；
    - ``synced_at``：首次拉取时间（已有记录时沿用旧值，保证幂等）；
    - ``stability_ok=False``：产出/保持 ``provisional``，不把已有稳定 revision 降级。
    """
    experiment_dir = Path(experiment_dir)
    data_dir = Path(data_dir)
    if not experiment_dir.is_dir():
        raise ValueError("experiment_dir 不存在或不是目录")
    source_path = normalize_rel_path(rel_path)
    label = source_path.rsplit("/", 1)[-1]
    stability_ok = bool(stability_ok)
    experiment_id = experiment_id_for(source_path, 0)

    files = _collect_files(experiment_dir)
    files_out = [
        {
            "name": item["name"],
            "role": item["role"],
            "size": item["size"],
            "sha1": item["sha1"],
            "mtime": item["mtime"],
        }
        for item in files
    ]
    files_out.sort(key=lambda item: item["name"])
    content_sha1 = canonical_sha1(files_out)
    digest = _input_digest(source_path, files_out)

    state = _load_parse_state(data_dir)
    prev_exp = resolve_experiment(data_dir, experiment_id)
    entry = state.get("experiments", {}).get(experiment_id)
    entry = entry if isinstance(entry, dict) else {}
    entry_digest = entry.get("input_digest")
    same_input = (
        isinstance(prev_exp, dict)
        and (
            entry_digest == digest
            or _experiment_matches_input(prev_exp, digest, source_path)
        )
    )

    # 1) 当前指针已是同一输入：稳定命中直接复用；不稳定命中也不降级
    if same_input:
        prev_status = prev_exp.get("status")
        if not stability_ok and prev_status in ("ready", "incomplete", "provisional"):
            reuse_exp = prev_exp
        elif stability_ok and prev_status in ("ready", "incomplete"):
            reuse_exp = prev_exp
        else:
            reuse_exp = None
        if reuse_exp is not None:
            actual_key = digest + ("|provisional" if prev_status == "provisional" else "|stable")
            need_state = (
                entry.get("input_digest") != digest
                or entry.get("revision_id") != reuse_exp.get("revision_id")
                or entry.get("status") != prev_status
            )
            if need_state:
                _record_state_entry(state, experiment_id, digest, reuse_exp, actual_key)
                _save_parse_state(data_dir, state)
            if not (donghua_root(data_dir) / "manifest.jsonl").is_file():
                rebuild_manifest(data_dir)
            return reuse_exp

    digest_key = digest + ("|stable" if stability_ok else "|provisional")
    digests = entry.get("digests") if isinstance(entry.get("digests"), dict) else {}
    history_rid = digests.get(digest_key)
    history_exp = None
    if isinstance(history_rid, str):
        history_exp = _read_revision_experiment(data_dir, experiment_id, history_rid)
    if history_exp is not None:
        pointer = _read_json(donghua_root(data_dir) / "current" / ("%s.json" % experiment_id))
        pointer_rid = pointer.get("revision_id") if isinstance(pointer, dict) else None
        changed = False
        if pointer_rid != history_exp.get("revision_id"):
            _set_current_pointer(data_dir, experiment_id, history_exp)
            changed = True
        if entry.get("input_digest") != digest or entry.get("revision_id") != history_exp.get("revision_id"):
            _record_state_entry(state, experiment_id, digest, history_exp, digest_key)
            _save_parse_state(data_dir, state)
            changed = True
        if changed or not (donghua_root(data_dir) / "manifest.jsonl").is_file():
            rebuild_manifest(data_dir)
        return history_exp

    # 2) 新的 revision：解析配方与数据
    recipe_mod = _load_recipe_module()
    recipe_path = _pick_recipe_file(files, label)
    recipe_obj = recipe_mod.parse_recipe(recipe_path["path"]) if recipe_path is not None else None
    matched_dat_by_name, dat_files = _select_dat_files(files, recipe_obj)

    streams = []
    points_docs = []
    coverages = []
    decode_failed = False
    for dat in dat_files:
        summary, coverage = _decode_data_file(dat["path"])
        coverages.append(coverage)
        if not isinstance(summary, dict):
            decode_failed = True
            continue
        kind = summary.get("kind")
        raw_rows = summary.get("rows")
        if kind not in ("eis", "lsv") or not isinstance(raw_rows, list) or not raw_rows:
            decode_failed = True
            continue
        try:
            columns, units, rows = _normalize_rows(kind, raw_rows)
        except (TypeError, ValueError, IndexError):
            decode_failed = True
            continue
        if not rows:
            decode_failed = True
            continue
        stream_index = len(streams)
        points_ref = "points/%d.json" % stream_index
        streams.append({
            "index": stream_index,
            "source_file": dat["name"],
            "kind": kind,
            "points": len(rows),
            "columns": columns,
            "units": units,
            "points_ref": points_ref,
            "coverage": coverage,
        })
        points_docs.append((stream_index, {
            "schema_version": POINTS_SCHEMA_VERSION,
            "stream": stream_index,
            "kind": kind,
            "columns": columns,
            "units": units,
            "points": len(rows),
            "rows": rows,
        }))

    file_names = [item["name"] for item in files]
    types = _types_for_streams(streams, label, file_names, recipe_obj)
    channel_text = _channel_text(files, recipe_obj)

    has_recipe = recipe_path is not None
    has_data = any(item["role"] == "data" for item in files)
    files_complete = bool(has_recipe and has_data)
    total_points = sum(int(stream["points"]) for stream in streams)
    truncated = any(bool(coverage.get("truncated")) for coverage in coverages)

    reasons = []
    if not has_recipe:
        reasons.append("缺少配方文件 .dhsln")
    elif recipe_obj is None:
        reasons.append("配方文件 .dhsln 解析失败")
    if not has_data:
        reasons.append("缺少数据文件 .dat")
    if recipe_obj is not None and not matched_dat_by_name and has_data:
        if dat_files:
            reasons.append("配方 FileName 与 .dat 文件名不一致（按目录内唯一 .dat 解析）")
        else:
            reasons.append("配方指向的数据文件未找到")
    if has_data and decode_failed and total_points == 0:
        reasons.append("解码失败或未识别数据格式")
    if total_points == 0:
        reasons.append("解码点数为 0（空跑/未识别）")
    if truncated:
        reasons.append("数据文件超出读取上限，已截断读取")
    if not stability_ok:
        reasons.append("文件仍在变化（稳定门未通过）")

    checks = {
        "files_complete": files_complete,
        "points": int(total_points),
        "stable": bool(stability_ok),
        "truncated": bool(truncated),
    }
    if not stability_ok:
        status = "provisional"
    elif total_points > 0:
        status = "ready"
    else:
        status = "incomplete"

    prev_rid = prev_exp.get("revision_id") if isinstance(prev_exp, dict) else None
    first_synced_at = None
    if isinstance(prev_exp, dict) and prev_exp.get("synced_at"):
        first_synced_at = prev_exp.get("synced_at")
    if not first_synced_at:
        first_synced_at = synced_at or iso_now()

    txt_present = any(item["role"] == "export" for item in files)
    provenance = {
        "decoder_versions": _decoder_versions(),
        "txt_crosscheck": "present" if txt_present else "not_run",
        "supersedes_revision": prev_rid,
    }
    body = {
        "schema_version": SCHEMA_VERSION,
        "instrument_id": INSTRUMENT_ID,
        "experiment_id": experiment_id,
        "label": label,
        "source_path": source_path,
        "status": status,
        "types": types,
        "quality": {"reasons": reasons, "checks": checks},
        "synced_at": first_synced_at,
        "started_at": None,
        "ended_at": None,
        "channel": {"source_channel_text": channel_text},
        "data_streams": streams,
        "files": files_out,
        "content_sha1": content_sha1,
        "provenance": provenance,
    }
    revision_id = compute_revision_id(body)
    exp = _with_revision_id(body, revision_id)

    revision_dir = donghua_root(data_dir) / "parsed" / experiment_id / revision_id
    existing_exp = _read_revision_experiment(data_dir, experiment_id, revision_id)
    if existing_exp is not None:
        exp = existing_exp
    else:
        _publish_revision_dir(revision_dir, exp, recipe_obj, points_docs)

    _set_current_pointer(data_dir, experiment_id, exp)
    _record_state_entry(state, experiment_id, digest, exp, digest_key)
    _save_parse_state(data_dir, state)
    rebuild_manifest(data_dir)
    return exp
