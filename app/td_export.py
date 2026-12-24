#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""td_export —— 边端**交得出去的那份**导出器：桶 → 自描述 `ndjson.gz` + `meta.json` + `catalog.jsonl`。

为什么要有它（项目宗旨第 1、2、4 条）：`channel=/testid=/` 的桶是**家底**，但它是给人看的
CSV + 一堆列；要交给云端 / 别的边端去合并，必须有一份**字段写死、口径写死、能重放**的产物。
"能不能合并"取决于这一份，而不是报告长什么样。所以这份产物自己带全部口径（`meta.json`），
再配一份机器可读的索引（`catalog.jsonl`）。

产物（**名字写死，别改名**）：

| 文件 | 是什么 |
|---|---|
| `<box_id>__<短通道>__t<testid>.ndjson.gz` | 一行一个采样点；列 = `COLUMNS`（见下） |
| 同名 `.meta.json` | 自描述：口径 / 单位 / 来源 / 行数 / 产物 sha256 |
| 同目录 `catalog.jsonl` | 索引；**按 `key = "<box_id>|<通道全名>|<testid>"` 覆盖那一行**（不是无条件追加） |

★ **两处口径都复用单一出处，不在本文件里重造**：
  · 主键 `ts` = `atime` 的秒 ×1000 + **该秒内行序**（亚秒位是行序、不是采样时刻；时区写死
    **UTC+8**）—— 直接用 `td_ingest.ts_ms()` / `build_ts_list()`（连同 `bucket_rows()` 的
    "seqid 必须连续"校验）。这两条是本项目"重放不丢点"的生死线（naive 口径实测丢 6.69%）。
  · 圈号 = **工步方向序列重算**（`probe.assign_cycle_index` / `group_cycles` / `cycle_index_of`
    同一规则：放电方向工步带队开新圈、`rest` 透明、充电方向不单独开圈），落到 `steps.csv`
    的 `[startseqid, endseqid]` 上——**必须落工步表**，因为明细可能是**整桶的尾部切片**：
    只按明细重算得到的是"本段第几圈"（真夹具会算成 1..15），而真值是**绝对圈号 64..78**。
  · `TdError` 也从 `td_ingest` 复用（调用方 `except` 的必须是同一个类）。

★ **字节可重放**：`gzip.GzipFile(mtime=0)` + 写死的压缩级别 + 不带文件名 ⇒ 同一份桶导出两次，
  `ndjson.gz` 的字节**完全相同**（sha256 一样）。压缩头里带运行时刻的话，同一份数据每次
  哈希都不同 —— 合并方就没法靠哈希对账了。

★ **catalog.jsonl 的写账有进程锁**（`out_dir/catalog.lock`，见 `_catalog_lock`）：
  它的更新是"读全量 → 改一行 → 重写"，不是原子的。每晚 `--all`（cron）与手动 `--bucket`
  同时跑，后写完的那个会把别人刚记的账整段覆盖掉 —— 而且**从结果上看不出来**。
  锁只覆盖**写账那一段**（读桶 / 算指标 / 写产物都在锁外，慢活不挡别人）。

★ **本文件只有一种失败方式：抛 `TdError`**（桶没有明细行 / steps.csv 缺失或与明细对不上 /
  manifest 里没有这个桶 / catalog 读不出来 …）。不做任何"算不出来就少写一列"的静默降级 ——
  本项目最贵的教训都是"从结果上看不出来"那一类。

CLI（三种用法）：

    # 单桶
    python3 td_export.py --bucket ~/batterylab/data/channel=27-188-10-4/testid=266 \
                         --out ~/batterylab/export --box-id box-ty1200

    # 全量（扫 data-dir 下所有 channel=*/testid=*/；单个桶失败不中断其他桶）
    python3 td_export.py --all --data-dir ~/batterylab/data --out <共享目录>/导出 --box-id box-ty1200

    # 三方对账（ndjson.gz 行数 ↔ 库里 COUNT(*) ↔ 桶里 detail.csv 行数；全量覆盖的桶再做四指标）
    python3 td_export.py --check --out <共享目录>/导出 \
                         --base http://127.0.0.1:6041 --user root --password-file td.env

    # --check 的三态：ok / skipped_not_ingested（catalog 有、库里还没灌 —— 不算错）
    # / failed。要"库必须跟得上"就加 --strict（skip 也算失败）；只看几个 key 用 --keys a,b。
    python3 td_export.py --check --out <共享目录>/导出 --password-file td.env \
                         --strict --keys 'box-ty1200|27-188-10-4|266'
    """
import argparse
import json
import sys

import td_ingest as T
from td_ingest import TdError
from td_export_format import (
    COLUMNS, CYCLE_RULE, EXPORTER_VERSION, RETENTION_BASELINE_CYCLE,
    TS_BASIS, UNITS, _bucket_channel_testid, _float_cell, _int_cell,
    _manifest_row, _ndjson_gz_bytes, _points, _safe_token, _steps_rows,
    _step_seqid_ranges, _write_bytes_atomic, artifact_name, cycle_no_of_rows,
    short_channel,
)
from td_export_catalog import (
    _catalog_lock, _catalog_upsert, _pid_alive, _read_lock_pid, _try_create_lock,
)
from td_export_export import (
    _close, _covers_whole_steps, _metric_diffs, _read_points, export_all,
    export_bucket, metrics_from_points, probe_metrics_of, scan_buckets,
)
from td_export_check import _catalog_records, _check_one, check_export


def main(argv=None) -> int:
    """命令行入口：单桶导出 / 批量导出 / 三方对账。最后打印**一行 JSON 汇总**。

    退出码：`--all` 有任一桶失败 → 1；`--check` 有任一 key 不一致/查不了 → 1
    （默认**不含**「未入库」，它们记 `skipped_not_ingested`；`--strict` 时 `strict_failed`
    把它们也算进去，rc 只看 `strict_failed`）；参数错误由 argparse 给 2；成功 0。
    """
    ap = argparse.ArgumentParser(
        description="桶 → 自描述 ndjson.gz（+ meta.json + catalog.jsonl）；--all 批量；--check 三方对账")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--bucket", help="桶目录（…/channel=<全名>/testid=<号>）")
    g.add_argument("--all", action="store_true", help="扫 --data-dir 下所有桶逐个导出")
    g.add_argument("--check", action="store_true", help="对 --out 下已导出的 key 做三方对账")
    ap.add_argument("--out", required=True, help="产物目录（catalog.jsonl 也在这里）")
    ap.add_argument("--data-dir", default=None,
                    help="--all 的数据目录（含 channel=*/testid=*/）；--check 时可选，用于找不到源桶时兜底")
    ap.add_argument("--box-id", default=T.DEFAULT_BOX_ID,
                    help=f"盒标识（默认取环境变量 BOX_ID，否则 {T.DEFAULT_BOX_ID}）")
    ap.add_argument("--base", default="http://127.0.0.1:6041",
                    help="--check 的 taosAdapter 地址")
    ap.add_argument("--user", default="root", help="--check 的库用户")
    ap.add_argument("--password", default=None,
                    help="--check 的口令（会进 ps/历史 —— 优先用 --password-file）")
    ap.add_argument("--password-file", default=None,
                    help="--check 从文件读口令（td.env，形如 TD_PW=…）")
    ap.add_argument("--strict", action="store_true", help="--check 时把「未入库」也算失败")
    ap.add_argument("--keys", default="", help="--check 只对这几个 key（逗号分隔）")
    a = ap.parse_args(argv)

    if a.all:
        if not a.data_dir:
            ap.error("--all 需要 --data-dir（含 channel=*/testid=*/ 的数据根目录）")
        try:
            res = export_all(a.data_dir, a.out, a.box_id)
        except TdError as exc:
            print(f"批量导出失败：{exc}", file=sys.stderr)
            return 1
        for e in res["errors"]:
            print(f"导出失败（{e['bucket']}）：{e['error']}", file=sys.stderr)
        for r in res["results"]:
            print(json.dumps(r, ensure_ascii=False))
        print(json.dumps({"mode": "all", "ok": res["ok"], "failed": res["failed"],
                          "out": res["out"]}, ensure_ascii=False))
        return 1 if res["failed"] else 0

    if a.check:
        pw = a.password
        if not pw and a.password_file:
            try:
                pw = T.read_password_file(a.password_file)
            except TdError as exc:
                print(f"对账失败：{exc}", file=sys.stderr)
                return 1
        if not pw:
            ap.error("--check 需要 --password 或 --password-file")
        try:
            res = check_export(a.out, a.base, a.user, pw, data_dir=a.data_dir,
                               strict=a.strict,
                               keys=[k.strip() for k in a.keys.split(",") if k.strip()])
        except TdError as exc:
            print(f"对账失败：{exc}", file=sys.stderr)
            return 1
        for r in res["results"]:
            print(json.dumps(r, ensure_ascii=False))
        for r in res["results"]:
            if not r.get("ok"):
                print(f"对账不一致（{r.get('key')}）：" + "；".join(r.get("diffs") or []),
                      file=sys.stderr)
        print(json.dumps({"mode": "check", "ok": res["ok"],
                          "skipped_not_ingested": res["skipped_not_ingested"],
                          "stale_export": res["stale_export"],
                          "failed": res["failed"], "strict_failed": res["strict_failed"],
                          "strict": res["strict"],
                          "out": res["out"]}, ensure_ascii=False))
        return 1 if res["strict_failed"] else 0

    try:
        stat = export_bucket(a.bucket, a.out, a.box_id)
    except TdError as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(stat, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
