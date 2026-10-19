#!/usr/bin/env python3
"""一次性：去掉 detail.csv 里重复的 seqid（保第一份）。用完即删，git 历史留档。

    python3 修桶_去重.py --channel 27-188-10-2 --testid 264 --dry-run
    python3 修桶_去重.py --channel 27-188-10-2 --testid 264
"""
import argparse
import csv
import hashlib
import os
from pathlib import Path

from collector import dedupe_detail_rows


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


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
    lock = ddir / "collector.lock"
    if lock.exists() and not a.dry_run:
        print(f"桶里有锁文件（{lock}）—— 采集器可能正在写，拒绝执行；确认没在跑后手工删除它")
        return 2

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

    rep = ddir / "_repair"
    rep.mkdir(exist_ok=True)
    bak = rep / "detail.csv.dup_20261019.bak"
    before = _sha(detail)
    if bak.exists() and _sha(bak) != before:
        print(f"备份已存在且与当前文件不同（{bak}）—— 拒绝覆盖，人工看一眼")
        return 2
    if not bak.exists():
        bak.write_bytes(detail.read_bytes())

    tmp = ddir / f"detail.csv.{os.getpid()}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(kept)
    with open(tmp, encoding="utf-8-sig", newline="") as fh:
        back = list(csv.DictReader(fh))
    ids = [int(float(str(r["seqid"]).strip())) for r in back]
    if len(back) != len(kept) or ids != sorted(set(ids)):
        print("写回核对失败（行数或 seqid 顺序不对）—— 不替换，原文件保持原样")
        return 2
    os.replace(tmp, detail)

    after = _sha(detail)
    rec = rep / "去重记录_20261019.md"
    rec.write_text(
        f"# 10-2/264 去重记录（2026-10-19）\n\n"
        f"- 桶：`{ddir}`\n"
        f"- 原：{len(rows)} 行，sha256 `{before}`\n"
        f"- 现：{len(kept)} 行，sha256 `{after}`\n"
        f"- 删除：{info['dropped']} 行（重复 seqid {info['dropped_first']}..{info['dropped_last']}，保第一份）\n"
        f"- 判据：同一 seqid 两份**逐字段相同**（工具已重验）；保第一份 = 恢复「文件顺序=seqid顺序」的只追加前提。\n"
        f"- 备份：`{bak}`\n"
        f"- 回滚：`cp {bak} {detail}`（回滚后把 progress.json 的 rows_collected 改回 {len(rows)}）\n",
        encoding="utf-8")
    print(f"已重写：{len(kept)} 行；记录 {rec}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
