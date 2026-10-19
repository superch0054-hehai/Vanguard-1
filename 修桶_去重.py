#!/usr/bin/env python3
"""一次性：去掉 detail.csv 里重复的 seqid（保第一份）。用完即删，git 历史留档。

    python3 修桶_去重.py --channel 27-188-10-2 --testid 264 --dry-run
    python3 修桶_去重.py --channel 27-188-10-2 --testid 264

安全边界：
  · 真跑前用 O_CREAT|O_EXCL 原子拿桶锁（collector.lock），**读取前**就拦住采集器并发；
    dry-run 不取锁。
  · 备份、写回都先落临时文件、核对 sha256，再 os.replace；任何核对失败都不动原文件。
  · 删之前先核对 progress.json 的水位（行数 / 末行 seqid）—— 不匹配就拒绝，
    否则采集器下次追加会因「文件行数 ≠ 水位」直接拒绝。
"""
import argparse
import csv
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from collector import Collector, dedupe_detail_rows


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _seqid(v) -> int:
    """与 Collector._as_int 同一套解析：None → 空串（拒绝）；整数 0 是合法值。"""
    raw = "" if v is None else str(v).strip()
    return Collector._as_int(raw)


def _present(v) -> bool:
    """水位字段是否「非空」：None / 空串 / 纯空白都算没记录（老桶兼容）。"""
    return v is not None and str(v).strip() != ""


def _release_lock(path: Path, fd: int | None) -> None:
    """只在锁内容仍是自己 pid 时才删除；同时关掉自己打开的句柄。"""
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    if not path.exists():
        return
    try:
        mine = path.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if mine == str(os.getpid()):
        try:
            path.unlink()
        except OSError:
            pass


def _check_progress(ppath: Path, kept: list[dict]) -> tuple[bool, str]:
    """Q6：动文件之前核对水位。返回 (能不能继续, 写进记录的说明)。"""
    if not ppath.is_file():
        return True, "无 progress.json（老桶，跳过水位预检）"
    try:
        prog = json.loads(ppath.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"progress.json 读不出来（{exc}）—— 拒绝执行（水位不明时不动文件）")
        return False, ""
    if not isinstance(prog, dict):
        print("progress.json 不是对象 —— 拒绝执行（水位不明时不动文件）")
        return False, ""

    checked: list[str] = []
    wm = prog.get("rows_collected")
    if _present(wm):
        try:
            wm_i = Collector._as_int(wm)
        except (TypeError, ValueError, OverflowError) as exc:
            print(f"progress.json 的 rows_collected 不是整数（{wm!r}：{exc}）—— "
                  f"先处理水位，否则采集器会拒绝追加")
            return False, ""
        if wm_i != len(kept):
            print(f"水位 rows_collected={wm_i} ≠ 保留行数 {len(kept)} —— "
                  f"先处理水位，否则采集器会拒绝追加")
            return False, ""
        checked.append(f"rows_collected={wm_i}")

    last = prog.get("last_seqid")
    if _present(last):
        try:
            last_i = Collector._as_int(last)
        except (TypeError, ValueError, OverflowError) as exc:
            print(f"progress.json 的 last_seqid 不是整数（{last!r}：{exc}）—— "
                  f"先处理水位，否则采集器会拒绝追加")
            return False, ""
        try:
            last_kept = _seqid(kept[-1]["seqid"]) if kept else None
        except (TypeError, ValueError, OverflowError):
            last_kept = None
        if last_kept is None or last_i != last_kept:
            print(f"水位 last_seqid={last_i} ≠ 保留末行 seqid {last_kept} —— "
                  f"先处理水位，否则采集器会拒绝追加")
            return False, ""
        checked.append(f"last_seqid={last_i}")

    if not checked:
        return True, "progress.json 缺 rows_collected / last_seqid（老桶，跳过水位预检）"
    return True, "水位已核对（" + "，".join(checked) + "）"


def _update_manifest(mpath: Path, key: str, rows: int) -> str:
    """Q5：复制该 key 最后一行 manifest，更新行数与时间后追加。返回记录用说明。"""
    if not mpath.is_file():
        return "manifest.jsonl 不存在，跳过"
    found = None
    try:
        for line in mpath.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("key") == key:
                found = obj                 # 同 key 取最后一行（与 Manifest.load_all 一致）
    except OSError as exc:
        return f"manifest.jsonl 读不到（{exc}），跳过"
    if found is None:
        return f"manifest.jsonl 里没有 {key} 的记录，跳过"
    rec = dict(found)
    rec["detail_count"] = rows
    rec["collected_at"] = datetime.now().isoformat(timespec="seconds")
    try:
        with open(mpath, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        return f"manifest.jsonl 追加失败（{exc}），跳过"
    return f"已追加同 key 记录（detail_count={rows}）"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--channel", required=True)
    ap.add_argument("--testid", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    ddir = Path(a.data_dir) / f"channel={a.channel}" / f"testid={a.testid}"
    detail = ddir / "detail.csv"
    if not detail.is_file():
        print(f"找不到 {detail}")
        return 2

    # ---- Q1：读取前原子拿桶锁；dry-run 不取锁 ----
    lock = ddir / "collector.lock"
    lock_fd: int | None = None
    try:
        if not a.dry_run:
            try:
                lock_fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                print(f"桶里有锁文件（{lock}）—— 采集器可能正在写，拒绝执行；"
                      f"确认没在跑后手工删除它")
                return 2
            os.write(lock_fd, str(os.getpid()).encode("ascii"))

        with open(detail, encoding="utf-8-sig", newline="") as fh:
            rd = csv.DictReader(fh)
            fields = rd.fieldnames or []
            rows = list(rd)
        kept, info = dedupe_detail_rows(rows)
        if not info.get("ok"):
            print(f"拒绝去重：{info.get('reason')}")
            return 2
        print(f"原 {len(rows)} 行 → 保留 {len(kept)} 行（删 {info['dropped']} 行，"
              f"重复 seqid {info.get('dropped_first')}..{info.get('dropped_last')}）")
        if a.dry_run or not info["dropped"]:
            return 0

        # ---- Q6：备份/替换前先核对水位 ----
        ok, progress_note = _check_progress(ddir / "progress.json", kept)
        if not ok:
            return 2

        # ---- Q4：备份原子化（先 tmp、核 sha256、再 replace）----
        rep = ddir / "_repair"
        rep.mkdir(exist_ok=True)
        bak = rep / "detail.csv.dup_20261019.bak"
        before = _sha(detail)
        if bak.exists() and _sha(bak) != before:
            print(f"备份已存在且与当前文件不同（{bak}）—— 拒绝覆盖，人工看一眼")
            return 2
        if not bak.exists():
            btmp = rep / f"{bak.name}.{os.getpid()}.tmp"
            try:
                btmp.write_bytes(detail.read_bytes())
                if _sha(btmp) != before:
                    print("备份核对失败（sha256 不一致）—— 不替换，原文件保持原样")
                    return 2
                os.replace(btmp, bak)
            finally:
                btmp.unlink(missing_ok=True)

        # ---- Q2 + Q8：写 tmp → 重读核对 → replace；失败清 tmp ----
        tmp = ddir / f"detail.csv.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", newline="", encoding="utf-8-sig") as fh:
                wr = csv.DictWriter(fh, fieldnames=fields)
                wr.writeheader()
                wr.writerows(kept)
            with open(tmp, encoding="utf-8-sig", newline="") as fh:
                back = list(csv.DictReader(fh))
            try:
                ids = [_seqid(r.get("seqid")) for r in back]
            except (TypeError, ValueError, OverflowError) as exc:
                print(f"写回核对失败（seqid 解析不了：{exc}）—— 不替换，原文件保持原样")
                return 2
            if len(back) != len(kept):
                print("写回核对失败（行数不对）—— 不替换，原文件保持原样")
                return 2
            if len(kept) + info["dropped"] != len(rows):
                print("写回核对失败（保留 + 删除 ≠ 原行数）—— 不替换，原文件保持原样")
                return 2
            if not ids or ids != list(range(ids[0], ids[0] + len(ids))):
                print("写回核对失败（seqid 不连续）—— 不替换，原文件保持原样")
                return 2
            os.replace(tmp, detail)
        finally:
            tmp.unlink(missing_ok=True)

        after = _sha(detail)

        # ---- Q5：让页面 / datasets.md 不再显示旧行数 ----
        manifest_note = _update_manifest(Path(a.data_dir) / "manifest.jsonl",
                                         f"{a.channel}|{a.testid}", len(kept))

        rec = rep / "去重记录_20261019.md"
        rec.write_text(
            f"# {a.channel}/{a.testid} 去重记录（2026-10-19）\n\n"
            f"- 桶：`{ddir}`\n"
            f"- 原：{len(rows)} 行，sha256 `{before}`\n"
            f"- 现：{len(kept)} 行，sha256 `{after}`\n"
            f"- 删除：{info['dropped']} 行（重复 seqid {info['dropped_first']}..{info['dropped_last']}，保第一份）\n"
            f"- 判据：同一 seqid 两份**逐字段相同**（工具已重验）；保第一份 = 恢复「文件顺序=seqid顺序」的只追加前提。\n"
            f"- 水位：{progress_note}\n"
            f"- manifest：{manifest_note}\n"
            f"- 备份：`{bak}`\n"
            f"- 回滚：`cp {bak} {detail}`（回滚后把 progress.json 的 rows_collected 改回 {len(rows)}）\n",
            encoding="utf-8")
        print(f"已重写：{len(kept)} 行；记录 {rec}")
        return 0
    finally:
        _release_lock(lock, lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())
