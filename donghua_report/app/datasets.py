# -*- coding: utf-8 -*-
"""数据集档案：datasets/*.json（metrics_v2.json / report_data.json 不是档案）。"""
import json
from pathlib import Path

SKIP = {"metrics_v2.json", "report_data.json"}


class Datasets:
    def __init__(self, datasets_dir, cache_root):
        self.dir = Path(datasets_dir)
        self.cache_root = Path(cache_root)
        self.items = {}
        self._load()

    def _load(self):
        for p in sorted(self.dir.glob("*.json")):
            if p.name in SKIP:
                continue
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not d.get("id") or not d.get("files") or not d.get("config"):
                continue
            d["_path"] = str(p)
            self.items[d["id"]] = d

    def get(self, dataset_id):
        return self.items.get(dataset_id)

    def reload(self):
        self.items = {}
        self._load()
        return self.items

    def _pre_version(self):
        try:
            from precompute_client import PRECOMPUTE_VERSION
            return PRECOMPUTE_VERSION
        except Exception:
            return None

    def status(self, d):
        """盒子数据源 = 档案里的角色数；原始缓存和预计算缓存分开统计。"""
        files = d.get("files") or []
        base = self.cache_root / d["id"]
        pre_root = base / "precomputed" / "files"
        pv = self._pre_version()
        raw = pre = 0
        for f in files:
            rel = f.get("local") or f["rel"]
            p = base / rel
            if p.is_file() and p.stat().st_size == f.get("size"):
                raw += 1
            pp = pre_root / (f["rel"] + ".json")
            if pp.is_file():
                try:
                    j = json.loads(pp.read_text(encoding="utf-8"))
                    s = j.get("source") or {}
                    if (s.get("sha1") == f.get("sha1")
                            and j.get("schema") == 1
                            and (pv is None or j.get("parser_version") == pv)):
                        pre += 1
                except Exception:
                    pass
        return {"source_total": len(files), "raw_cached": raw,
                "precomputed_cached": pre, "precomputed_total": len(files),
                "total": len(files)}

    def list(self):
        rows = []
        for d in self.items.values():
            st = self.status(d)
            rows.append({
                "id": d["id"],
                "name": d.get("name", d["id"]),
                "description": d.get("description", ""),
                "groups": d.get("groups", []),
                "files": len(d["files"]),
                "bytes": d.get("total_bytes", 0),
                "cached": st["raw_cached"],
                "raw_cached": st["raw_cached"],
                "source_total": st["source_total"],
                "precomputed_cached": st["precomputed_cached"],
                "precomputed_total": st["precomputed_total"],
                "drift": d.get("drift", {}).get("count", 0),
            })
        return rows
