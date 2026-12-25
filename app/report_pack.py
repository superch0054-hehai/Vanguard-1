#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告数据包构建 —— 把采集数据换算成提示词体系的数据契约。

产出（写入 --out，默认 ./报告任务）：
  global_context.json        全局上下文（每次模型调用携带）
  block_data/S31A.json …     块级数据包（字段名沿用《提示词体系》第 2/3 章）

分工（见 提示词文件/先看这个.md）：程序算全部数字，模型只写段落。
本脚本算出的每个数字都会进报告，所以**缺的数据填 null，绝不填 0 或估算值**
（体系文档第 2.2 节的明文规定）。

用法：
  python3 report_pack.py --data-dir ./data/live --mass-mg 2 \
      --channels 27-188-10-1,27-188-10-2 --out ./报告任务
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import paths
from report_pack_spec import (
    BASELINE_CYCLE, BLOCK_REFS, DEFAULT_DOSAGE, DEFAULT_VARIABLE, DQDV_CYCLES,
    FIGURE_PAIRS, LEGACY_MASS_NOTE, MASS_SOURCE_CLI, MASS_SOURCE_DEFAULT,
    MASS_SOURCE_MAP, MASS_SOURCE_UNKNOWN, MECHANISM_KB, NEXT_STEPS,
    NOMINAL_MAH_PER_G, OUTLOOK, RATE_PROGRAM_C, ROLE_TO_LABEL, SUGGESTIONS,
    SYSTEM_STD_Q, TEST_COND, THRESHOLDS, VERSION, VOLTAGE_WINDOW_SET,
    _PROHIBIT,
)
from report_pack_context import (
    _control_exp_keys, _is_std_q_pair, _phenomena, build_global_context,
    canonical_labels, figure_map, mass_note_text, mechanism_for, role_hint,
    split_notes,
)
from report_pack_stats import (
    _dim_row, _retention_last, dimension_summary, peaks, rate_label_for,
    rate_step_stats, verdict_for,
)
from report_pack_cells import (
    _ee_vs_ce, cell_first, cell_last, first_cycle, load_cell, load_cell_v2,
    platform_share_by_cycle, platform_share_of_cycle,
)
from report_pack_blocks import build_block_data

def main() -> int:
    p = argparse.ArgumentParser(description="报告数据包构建（提示词体系数据契约）")
    p.add_argument("--data-dir", default=str(paths.DATA_DIR))
    p.add_argument("--mass-mg", type=float, default=2.0,
                   help="活性物质质量（mg）—— 暂定值，待测试记录确认")
    p.add_argument("--channels", default="27-188-10-1,27-188-10-2",
                   help="要对比的通道，逗号分隔（至少 2 个）")
    p.add_argument("--out", default="./报告任务")
    args = p.parse_args()

    data = Path(args.data_dir)
    out = Path(args.out)
    chs = [c.strip() for c in args.channels.split(",") if c.strip()]
    if len(chs) < 2:
        print("至少要 2 个通道", file=sys.stderr)
        return 2
    labels = {c: c for c in chs}        # demo 阶段用通道号当样品名

    cells = {}
    for ch in chs:
        cell = load_cell(data, ch, args.mass_mg)
        if not cell:
            print(f"  ⚠️  {ch}：找不到数据目录，跳过", file=sys.stderr)
            continue
        cells[ch] = cell
        print(f"  {ch}: test {cell['testid']}  有效圈 {cell['effective_cycles']}"
              f"  末圈比容量 {cell['dis_sp_last']} mAh/g")

    if len(cells) < 2:
        print("可用的通道不足 2 个", file=sys.stderr)
        return 1

    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    ctx = build_global_context(labels, cells, args.mass_mg, generated)

    out.mkdir(parents=True, exist_ok=True)
    (out / "global_context.json").write_text(
        json.dumps(ctx, ensure_ascii=False, indent=1), encoding="utf-8")
    bd = out / "block_data"
    bd.mkdir(exist_ok=True)
    n = 0
    for bid in ("S11", "S12", "S31A", "S31B", "S31C", "S32A", "S32B", "S32C",
                "S33A", "S33B", "S34A", "S34B", "S35A", "S35B", "S35C",
                "S41A", "S41B", "S41C", "S41D", "S43A", "S43B", "S43C",
                "S51A", "S51B", "S51C", "S52A", "S52B", "S52C"):
        d = build_block_data(bid, cells, ctx, labels)
        (bd / f"{bid}.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        n += 1
    print(f"  数据包 {n} 个 → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
