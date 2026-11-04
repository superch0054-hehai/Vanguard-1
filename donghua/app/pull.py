# -*- coding: utf-8 -*-
"""从盒子只读拉取原始文件（SSH + cat），按 sha1 校验。

盒子上的文件不移动、不修改；本地只保留本次运行的工作缓存。
"""
import hashlib
import os
import shlex
import shutil
import subprocess
from pathlib import Path


def sha1_file(path, chunk=1 << 20):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def local_path(cache_root, rel):
    return Path(cache_root) / rel.replace("/", os.sep)


def preflight(profile, cache_root):
    """只检查本地缓存，不连盒子。返回每个文件的状态。"""
    out = []
    for f in profile["files"]:
        p = local_path(cache_root, f.get("local") or f["rel"])
        state = "missing"
        if p.is_file():
            state = "ok" if sha1_file(p) == f["sha1"] else "stale"
        out.append({"rel": f["rel"], "kind": f["kind"], "state": state,
                    "size": f["size"]})
    return out


def _ssh_args(cfg):
    args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "StrictHostKeyChecking=accept-new"]
    key = cfg.get("ssh_key")
    if key:
        args += ["-i", os.path.expanduser(key), "-o", "IdentitiesOnly=yes"]
    args.append(cfg.get("box_ssh") or "ty1200")
    return args


def _fetch(cfg, remote, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    # ★ 服务在盒子上：源文件本地可读就直接复制（只读源、写自己的 cache）。
    src = Path(remote)
    if src.is_file():
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dest)
            return
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError("本地复制失败：" + str(remote) + "：" + str(exc)) from exc
    cmd = _ssh_args(cfg) + ["cat -- " + shlex.quote(remote)]
    with open(tmp, "wb") as fh:
        r = subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        msg = r.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError("拉取失败：" + str(remote) + "：" + msg)
    os.replace(tmp, dest)


def pull(profile, cache_root, cfg, emit=None):
    """确保缓存里 30 个文件都在且 sha1 正确。"""
    emit = emit or (lambda _e: None)
    root_rel = profile.get("box_root") or "/home/admin/dh-lab/inbox"
    files = profile["files"]
    total = len(files)
    fetched = 0
    for i, f in enumerate(files, 1):
        dest = local_path(cache_root, f.get("local") or f["rel"])
        if dest.is_file() and sha1_file(dest) == f["sha1"]:
            emit({"type": "pull", "done": i, "total": total,
                  "file": f["rel"], "cached": True})
            continue
        remote = root_rel.rstrip("/") + "/" + f["rel"]
        emit({"type": "log", "text": f"拉取：{f['rel']}"})
        _fetch(cfg, remote, dest)
        got = sha1_file(dest)
        if got != f["sha1"]:
            dest.unlink(missing_ok=True)
            raise RuntimeError(
                f"sha1 校验失败：{f['rel']}\n期望 {f['sha1']}\n实际 {got}")
        size = dest.stat().st_size
        if size != f["size"]:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"大小校验失败：{f['rel']} {size} != {f['size']}")
        fetched += 1
        emit({"type": "pull", "done": i, "total": total,
              "file": f["rel"], "cached": False})
    emit({"type": "log", "text": f"数据就绪：{total} 个文件（本次下载 {fetched} 个）"})
    return {"total": total, "fetched": fetched}
