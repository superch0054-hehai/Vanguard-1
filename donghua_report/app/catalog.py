# -*- coding: utf-8 -*-
"""盒子 inbox 全量目录：SSH 扫描一次，缓存成 roots + files。

只读：只执行 find，不写盒子。
"""
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

DATE_RE = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,2})")


def _ssh_args(cfg):
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=accept-new"]
    key = cfg.get("ssh_key")
    if key:
        args += ["-i", os.path.expanduser(key), "-o", "IdentitiesOnly=yes"]
    args.append(cfg.get("box_ssh") or "ty1200")
    return args


def _root_of(rel):
    """路径里包含日期的那一层作为“实验目录”，返回该前缀。"""
    parts = rel.split("/")
    for i, part in enumerate(parts[:-1]):
        if DATE_RE.search(part):
            return "/".join(parts[:i + 1]), part, parts[i - 1] if i else ""
    return "/".join(parts[:-1]), "", parts[-2] if len(parts) > 1 else ""


class Catalog:
    def __init__(self, cache_path, cfg):
        self.path = Path(cache_path)
        self.cfg = cfg
        self.data = {"scanned_at": None, "roots": [], "files": []}
        self._load()

    def _load(self):
        if self.path.is_file():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                pass

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def _scan(self):
        inbox_s = self.cfg.get("box_inbox") or "/home/admin/dh-lab/inbox"
        inbox = Path(inbox_s)
        files = []
        if inbox.is_dir():
            # ★ 服务就在盒子上：直接本地只读扫描（不写、不移动原始文件）。
            for fp in inbox.rglob("*"):
                if not fp.is_file() or fp.suffix not in (".dat", ".dhsln"):
                    continue
                try:
                    st = fp.stat()
                except OSError:
                    continue
                rel = fp.relative_to(inbox).as_posix()
                files.append({"rel": rel, "size": st.st_size,
                              "mtime": round(st.st_mtime, 3),
                              "type": rel.split("/")[0]})
        else:
            sep = chr(92)                      # 反斜杠：避免和 Python 转义打架
            fmt = "%P" + sep + "t%s" + sep + "t%T@" + sep + "n"
            remote = ("find " + shlex.quote(inbox_s) + " -type f " +
                      sep + "( -name '*.dat' -o -name '*.dhsln' " + sep + ") " +
                      "-printf " + shlex.quote(fmt))
            r = subprocess.run(_ssh_args(self.cfg) + [remote],
                               capture_output=True, timeout=120)
            if r.returncode != 0:
                msg = r.stderr.decode("utf-8", "replace").strip()
                raise RuntimeError(f"扫描盒子目录失败：{msg}")
            for ln in r.stdout.decode("utf-8", "replace").splitlines():
                parts = ln.split(chr(9))
                if len(parts) < 2 or not parts[0]:
                    continue
                rel = parts[0].replace(chr(92), "/")
                files.append({"rel": rel, "size": int(parts[1] or 0),
                              "mtime": float(parts[2]) if len(parts) > 2 and parts[2] else 0.0,
                              "type": rel.split("/")[0]})
        files.sort(key=lambda x: x["rel"])
        roots = {}
        for f in files:
            root, date, sample = _root_of(f["rel"])
            key = (f["type"], root)
            r = roots.setdefault(key, {
                "type": f["type"], "root": root, "date": date,
                "sample": sample, "files": 0, "dat": 0, "bytes": 0,
            })
            r["files"] += 1
            r["bytes"] += f["size"]
            if f["rel"].endswith(".dat"):
                r["dat"] += 1

        self.data = {
            "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "files": files,
            "roots": sorted(roots.values(), key=lambda x: (x["type"], x["root"])),
        }
        self._save()
        return self.data
    def ensure(self, max_age=3600):
        if not self.data.get("scanned_at"):
            self._scan()
        return self.data

    def refresh(self):
        return self._scan()

    def roots(self, type=None):
        self.ensure()
        rows = self.data.get("roots", [])
        return [r for r in rows if not type or r["type"] == type]

    def files_under(self, root):
        self.ensure()
        root = (root or "").rstrip("/")
        return [f for f in self.data.get("files", [])
                if f["rel"] == root or f["rel"].startswith(root + "/")]

    def summary(self):
        d = self.ensure()
        return {
            "scanned_at": d.get("scanned_at"),
            "files": len(d.get("files", [])),
            "roots": len(d.get("roots", [])),
        }
