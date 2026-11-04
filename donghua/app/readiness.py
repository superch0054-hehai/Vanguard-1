# -*- coding: utf-8 -*-
"""实验就绪门：45 秒稳定 + 无 .part/.tmp + 可选 .ready。

只在服务自己的状态目录写快照；盒子 inbox 仍然只读。
"""
import hashlib
import json
import os
import time
from pathlib import Path

from catalog import _root_of


def _snapshot(files):
    return [{"rel": f["rel"], "size": int(f.get("size") or 0),
             "mtime": round(float(f.get("mtime") or 0.0), 3)}
            for f in sorted(files, key=lambda x: x["rel"])]


def check(cfg, files, stable_s=None):
    """files: [{rel,size,mtime,sha1?}]；返回 {ready,remaining_s,reasons,...}。"""
    stable_s = float(stable_s if stable_s is not None
                     else os.environ.get("DH_STABLE_S") or cfg.get("stable_s") or 45)
    files = list(files or [])
    reasons = []
    snap = _snapshot(files)

    bad_tmp = [f["rel"] for f in files if f["rel"].endswith((".part", ".tmp"))]
    if bad_tmp:
        reasons.append(f"目录里还有临时文件（{len(bad_tmp)} 个 .part/.tmp，实验可能还在写）")

    inbox = Path(cfg.get("box_inbox") or "/home/admin/dh-lab/inbox")
    roots = sorted({_root_of(f["rel"])[0] for f in files if f.get("rel")})
    ready_marker = any((inbox / r / ".ready").is_file() for r in roots) if roots else False

    key = hashlib.sha1("\n".join(sorted(f["rel"] for f in files)).encode("utf-8")).hexdigest()[:16]
    state_dir = Path(cfg.get("state_dir") or (Path(cfg.get("dataset_dir") or ".").parent / "dh_state")) / "ready"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / f"{key}.json"
    now = time.time()
    prev = {}
    if state_file.is_file():
        try:
            prev = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    if ready_marker:
        ready = True
        remaining = 0
        first_seen = prev.get("first_seen") or now
    elif bad_tmp:
        ready = False
        remaining = int(stable_s)
        first_seen = now
    else:
        same = prev.get("snapshot") == snap
        first_seen = float(prev.get("first_seen") or now) if same else now
        elapsed = now - first_seen
        ready = same and elapsed >= stable_s
        remaining = 0 if ready else max(0, int(round(stable_s - elapsed)))
        if same and not ready:
            reasons.append(f"文件还在稳定期内（还需约 {remaining} 秒）")

    rec = {
        "key": key,
        "roots": roots,
        "files": len(files),
        "snapshot": snap,
        "first_seen": first_seen,
        "last_seen": now,
        "stable_s": stable_s,
        "ready": bool(ready),
        "ready_by_marker": bool(ready_marker),
        "reasons": reasons,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, state_file)
    return {"ready": bool(ready), "remaining_s": int(remaining),
            "reasons": reasons, "ready_by_marker": bool(ready_marker),
            "checked_at": rec["checked_at"], "files": len(files)}
