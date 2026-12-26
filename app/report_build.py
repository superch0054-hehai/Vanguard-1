#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告任务包编排器 —— 任选两个通道，一键重建整套报告任务包。

做什么（一条命令完成）：
  1. 解析两个通道的最新数据（live 优先，正式兜底）
  2. 逐通道算指标（明细层口径，剔除截断末圈）
  3. 生成 6 张对比图（第一通道蓝、第二通道红）
  4. 构建数据契约（global_context + 28 个 block_data）
  5. 组装任务包到共享目录（整目录替换）

用法：
  python3 report_build.py --ch-a 10-1 --ch-b 10-2
  python3 report_build.py --ch-a 10-3 --ch-b 10-7 --label-a 改性 --label-b 基线 \
      --mass-mg 2,1.8
  python3 report_build.py --ch-a 10-1 --ch-b 10-2 --mass-map 质量表.json

质量（活性物质质量 = 比容量的分母）：默认 2 mg，是**假设值**（2026-10-01 用户给定）。
取值优先级：`--mass-map` 的精确 key > `--mass-mg` 按位置给的值 > 默认 2 mg。
实际用了多少、从哪来，逐通道写进日志与 `global_context.json` 的 `mass` 段
（`mass_source` / `mass_assumed` / `mass_note`），不让人对着一个 2 mg 猜它是不是实测值。
"""

from __future__ import annotations

import argparse
import re
import json
import math
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
import paths

import data_contract
import figures as F
import report_datasets
import report_pack as RP

# ★ 2026-11-03：报告图改用 matplotlib。
# ★ 2026-11-04：旧的手写 SVG 引擎已删除，这里只 install 一次 matplotlib 渲染层。
#   figures_mpl 只替换 `figures.ChartSpec` 的渲染实现；六张图的取数、异常点过滤、
#   峰位标注、图注规则仍在 figures.py 里。
#   ⚠ 不静默降级：matplotlib 不可用就大声报错，避免又出一份"看起来正常、其实没画好"的报告。
try:
    import figures_mpl
    figures_mpl.install()
except Exception as e:  # noqa: BLE001 - 要把原始原因原样带出去
    raise RuntimeError(
        "报告图引擎 matplotlib 不可用：%s。"
        "盒子上它在 ~/batterylab/vendor/dh_pkgs。" % e
    ) from e

VERSION = "1.2"
HERE = paths.APP_DIR
# 静态脚手架（与通道无关，每次组装原样复制）：提示词/模板/render.py
SCAFFOLD = paths.SCAFFOLD_DIR

# 活性物质质量的默认值：**只在没人给真实质量时**才用它（见 MASS_SOURCE_DEFAULT）。
DEFAULT_MASS_MG = 2.0
# --mass-map 里"通道|测试号"那个分隔符（与 testid= 的等号区分开，避免和目录名混淆）
MASS_MAP_SEP = "|"



def _atomic_write(path: Path, text: str) -> None:
    """原子写：先写 .tmp 再 os.replace。

    ★ 为什么必须这样：Agent（容器内 root）在任务包里写过文件后，admin 直接
    `write_text` 覆盖同名文件会 PermissionError（实测把重建打断在 global_context.json 上，
    而它先 rmtree 后重建 → 任务包留在半成品状态）。改名只看**目录**写权限，目录是我们的。
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def normalize_channel(entry: str) -> str:
    """'10-1' → '27-188-10-1'；全键原样返回。"""
    e = entry.strip()
    if ":" not in e and re.fullmatch(r"\d+-\d+", e):
        return f"27-188-{e}"
    return e


def _snap_rates(rates: list) -> list:
    """把逐圈倍率标签换成"多少C"（★ 2026-10-13 用户要求：图上标 C，不标电流）。

    分档与命名规则**与表 4 同一条**（report_pack.rate_label_for：位置对齐 + 实测复核）。
    """
    i, last = -1, None
    for r in rates:
        k = r.get("rate")
        if k != last:            # 换档了
            i += 1
            last = k
        r["label"] = RP.rate_label_for(i, k)
    return rates


# ---------------------------------------------------------------------------
# 活性物质质量：来源溯源（2026-10-29）
# ---------------------------------------------------------------------------
# 为什么单开一个 --mass-map：--mass-mg 只能按"第几个通道"给，一旦通道顺序变了、
# 或者只想给某一颗电芯补真实质量，就只能整串重排 —— 而质量是比容量的分母，
# 给错一个位置就是整条曲线错一个比例，且**从报告的数字上看不出来**。
# map 的 key 直接绑通道（必要时绑到测试号），跟通道顺序无关，改一颗不影响别的。

class MassMapError(Exception):
    """--mass-map 文件本身有问题（文件不在 / JSON 坏 / 值非法）。

    单独一个异常类型，是为了让上层**当场 rc=2 退出**：质量出错不能静默回退到
    默认 2 mg —— 那等于把分母错掉却照样出一份"看着正常"的报告。
    """


def short_channel(channel: str) -> str:
    """'27-188-10-1' → '10-1'（已经是短名的原样返回）。"""
    return "-".join(str(channel).strip().split("-")[-2:])


def load_mass_map(path) -> dict[str, float]:
    """读 `--mass-map`（JSON：key → mg）。path 为空 → 空表（= 没给）。

    key 可写四种形状，越精确越优先（见 mass_map_lookup）：
      "10-1" / "27-188-10-1" / "10-1|282" / "27-188-10-1|282"

    校验从严：文件不在、JSON 解析不了、顶层不是对象、key 为空或去空白后重名、
    值不是**正数**（bool/字符串/0/负数/NaN 都算非正数）—— 一律抛 MassMapError。
    """
    if path in (None, ""):
        return {}
    p = Path(str(path))
    if not p.is_file():
        raise MassMapError(f"--mass-map 文件不存在：{p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise MassMapError(f"--mass-map 读不出来（{p}）：{e}") from e
    if not isinstance(raw, dict):
        raise MassMapError("--mass-map 顶层必须是 JSON 对象（key → mg），实际是 "
                           f"{type(raw).__name__}")
    out: dict[str, float] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key:
            raise MassMapError("--mass-map 里有空 key")
        # bool 是 int 的子类：`true` 会被当成 1 —— 必须显式挡掉
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise MassMapError(f"--mass-map 的 {key} 值必须是数字（mg），实际是 {v!r}")
        if not math.isfinite(float(v)) or float(v) <= 0:
            raise MassMapError(f"--mass-map 的 {key} 值必须是正数（mg），实际是 {v!r}")
        if key in out:
            raise MassMapError(f"--mass-map 的 key 去空白后重名：{key}")
        out[key] = float(v)
    return out


def mass_map_lookup(mass_map: dict[str, float], channel_full: str,
                    testid) -> tuple[float | None, str | None]:
    """→ (mg, 命中的 key)；一个都没命中 → (None, None)。

    **精确 key 优先**：`全名|testid` > `短名|testid` > `全名` > `短名`。
    带测试号的那两种只对**实际用到的那个测试**生效 —— 换了测试号就不该沿用
    上一轮的载量（同通道不同批次的极片质量本来就可能不同）。
    """
    if not mass_map:
        return None, None
    full = str(channel_full).strip()
    short = short_channel(full)
    keys: list[str] = []
    if testid is not None:
        keys += [f"{full}{MASS_MAP_SEP}{testid}", f"{short}{MASS_MAP_SEP}{testid}"]
    keys += [full, short]
    for k in keys:
        if k in mass_map:
            return mass_map[k], k
    return None, None


def resolve_channel_mass(mass_map: dict[str, float], channel_full: str, testid,
                         cli_mass: float, cli_given: bool) -> tuple[float, str, str | None]:
    """这颗电芯到底用多少 mg、来源是什么 → (mass_mg, source, map_key)。

    优先级（用户 2026-10-29 定）：`--mass-map` 精确 key > `--mass-mg` 按位置 > 默认 2 mg。
    source ∈ {"map", "cli", "default-2mg"}（与 report_pack 的 MASS_SOURCE_* 同值）。
    """
    mg, key = mass_map_lookup(mass_map, channel_full, testid)
    if key is not None:
        return float(mg), RP.MASS_SOURCE_MAP, key
    if cli_given:
        return float(cli_mass), RP.MASS_SOURCE_CLI, None
    return float(cli_mass), RP.MASS_SOURCE_DEFAULT, None


def main() -> int:
    p = argparse.ArgumentParser(description="按具体数据集重建报告任务包")
    p.add_argument("--dataset-a", default=None,
                   help="数据集 A 的 dataset_id（推荐；如 neware_bts_188:27-188-10-1:263）")
    p.add_argument("--dataset-b", default=None, help="数据集 B 的 dataset_id")
    p.add_argument("--dataset-c", default=None, help="对② 数据集 C 的 dataset_id")
    p.add_argument("--dataset-d", default=None, help="对② 数据集 D 的 dataset_id")
    p.add_argument("--ch-a", default=None, help="兼容旧入口：通道 A（如 10-1 或 27-188-10-1）")
    p.add_argument("--ch-b", default=None, help="兼容旧入口：通道 B（如 10-2）")
    p.add_argument("--label-a", default=None, help="样品 A 的图例名（默认通道号）")
    p.add_argument("--label-b", default=None, help="样品 B 的图例名（默认通道号）")
    p.add_argument("--testid-a", type=int, default=None,
                   help="指定通道 A 用哪一个测试（默认取最新的那个 = 当前在跑的）")
    p.add_argument("--testid-b", type=int, default=None, help="同上，通道 B")
    # ★ 2026-10-09：支持**两对** —— 对① = ch-a/ch-b（长循环），对② = ch-c/ch-d（倍率）。
    #   哪张图用哪一对由 report_pack.FIGURE_PAIRS 决定（唯一出处），这里只管取数。
    p.add_argument("--ch-c", default=None, help="兼容旧入口：对② 通道 C（如 10-3）")
    p.add_argument("--ch-d", default=None, help="兼容旧入口：对② 通道 D（如 10-4）")
    p.add_argument("--label-c", default=None)
    p.add_argument("--label-d", default=None)
    p.add_argument("--testid-c", type=int, default=None)
    p.add_argument("--testid-d", type=int, default=None)
    p.add_argument("--data-dir", default=str(paths.DATA_DIR))
    p.add_argument("--source", choices=["auto", "live", "official"], default="auto",
                   help="取数范围：auto=优先没跑完的桶；live=只用进行中的；"
                        "official=只用已结束的（两套报告都出，各自注明状态）")
    p.add_argument("--variable", default=None,
                   help="本批实验的变量（进表 1 与 4.2 机制段）；不填则用 report_pack 的本批默认值（电解液添加剂 PBSF 1 wt%%）")
    p.add_argument("--dosage", default=None, help="变量用量，如 1 wt%%")
    p.add_argument("--mass-mg", default=None,
                   help="活性物质质量 mg：一个值两通道共用，或逗号分隔各给各的"
                        "（默认 2；**没给时用的是假设值**，报告里会写明）")
    p.add_argument("--mass-map", default=None,
                   help="活性物质质量的 JSON 表（key → mg）。key 可写 10-1 / 27-188-10-1 "
                        "/ 10-1|282 / 27-188-10-1|282；带测试号的优先。"
                        "优先级：mass-map 精确 key > --mass-mg 按位置 > 默认 2 mg")
    p.add_argument("--nominal-mah", type=float, default=None,
                   help="标称容量（mAh）—— 倍率图把电流换算成 C 倍率用；不给则标 mA")
    p.add_argument("--dqdv-cycles", default="1,10,50,100,200,300",
                   help="dQ/dV 图（图 5/6）要画的圈；数据还没跑到就先缺着并在图上标注")
    p.add_argument("--dqdv-sign", choices=["dis", "chg"], default="dis",
                   help="dQ/dV 谁画成正峰：dis=还原/嵌入(放电)为正（默认，与提示词口径一致）")
    p.add_argument("--keep-paragraphs", dest="keep_paragraphs", action="store_true",
                   default=True,
                   help="重建时保留任务包里 Agent 已写的 段落/（默认开）")
    p.add_argument("--no-keep-paragraphs", dest="keep_paragraphs", action="store_false",
                   help="丢弃已有 段落/（只在确认要全部重写时用）")
    p.add_argument("--compose", choices=["off", "missing", "refresh", "all"], default="off",
                   help="填空式正文合成（5-D 主路径）：off=不由程序填（让 Agent 写）；"
                        "missing=只补空缺；refresh=重填非 AI 段（换通道/数据更新后用）；"
                        "all=全部重填（AI 段受台账保护）。**秒级出全篇**")
    p.add_argument("--paragraphs-from", default=None,
                   help="段落种子目录：把里面的 *.txt 拷进新任务包的 段落/"
                        "（用于从备份恢复；任务包自己的 段落/ 优先）")
    p.add_argument("--out", default="/home/admin/jerry/batterylab-data/报告任务",
                   help="任务包输出目录（默认 Agent 可见的共享目录）")
    p.add_argument("--scaffold-dir", default=str(SCAFFOLD),
                   help="静态脚手架目录（提示词/模板/render.py）")
    args = p.parse_args()
    if not (args.dataset_a or args.ch_a) or not (args.dataset_b or args.ch_b):
        p.error("必须选择两份具体数据集：--dataset-a/--dataset-b（或旧入口 --ch-a/--ch-b）")

    data_dir = Path(args.data_dir)
    out = Path(args.out)
    # ★ 默认值仍然是 2 mg、行为不变；但"给没给"要能分辨 —— 没给才敢说"这是假设值"。
    mass_arg = str(DEFAULT_MASS_MG) if args.mass_mg is None else str(args.mass_mg)
    mass_given = args.mass_mg is not None
    try:
        mass_parts = [float(x) for x in mass_arg.split(",")]
    except ValueError:
        print("--mass-mg 必须是数字（一个值两通道共用，或逗号分隔给两个）", file=sys.stderr)
        return 2
    if len(mass_parts) == 1:
        mass_parts = mass_parts * 2
    if len(mass_parts) != 2:
        print("--mass-mg 要么 1 个值，要么 2 个值（逗号分隔）", file=sys.stderr)
        return 2
    # ★ 质量表**先读先校验**（在任何取数/删包之前）：文件有问题就当场 rc=2，
    #   绝不带着一个"其实没用上"的质量表继续往下跑。
    try:
        mass_map = load_mass_map(args.mass_map)
    except MassMapError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2

    # ---- 1. 逐通道解析 + 算指标 ----
    dqdv_cycles = [int(x) for x in str(args.dqdv_cycles).split(",") if x.strip()]
    cells: dict[str, dict] = {}
    labels: dict[str, str] = {}
    # 每颗电芯实际用的质量与来源：{通道全名: (mass_mg, source, 命中的 map key)}
    masses: dict[str, tuple[float, str, str | None]] = {}
    map_unmatched: list[str] = []      # 给了质量表、但这颗通道没命中（只提示，不报错）
    map_used: set[str] = set()
    _slots = ((args.dataset_a or args.ch_a, args.label_a or args.dataset_a or args.ch_a, args.testid_a),
              (args.dataset_b or args.ch_b, args.label_b or args.dataset_b or args.ch_b, args.testid_b),
              (args.dataset_c or args.ch_c, args.label_c or args.dataset_c or args.ch_c, args.testid_c),
              (args.dataset_d or args.ch_d, args.label_d or args.dataset_d or args.ch_d, args.testid_d))
    for entry, label, want_tid in _slots:
        if not entry:
            continue
        parsed_ds = data_contract.parse_dataset_id(entry)
        if parsed_ds:
            key = entry
            channel_full = parsed_ds["channel"]
            want_tid = parsed_ds["testid"]
        else:
            key = normalize_channel(entry)
            channel_full = key
        _mi = len(cells) if len(cells) < len(mass_parts) else len(mass_parts) - 1
        cli_mass = mass_parts[_mi]
        cell = RP.load_cell(data_dir, key, cli_mass, dqdv_cycles,
                            args.source, testid=want_tid)
        if not cell or cell.get("error"):
            why = (cell.get("error")
                   if cell else "找不到数据目录。该通道得有测试数据（live 或正式）")
            print(f"  ❌ 数据集 {entry}：{why}", file=sys.stderr)
            continue
        mass_mg, mass_source, map_key = resolve_channel_mass(
            mass_map, channel_full, cell.get("testid"), cli_mass, mass_given)
        if mass_source == RP.MASS_SOURCE_MAP:
            map_used.add(map_key)
            if abs(mass_mg - cli_mass) > 1e-12:
                # 质量是比容量的分母：数值真的变了就必须**重算一遍**，不能只改上下文里的字
                # —— 否则报告里写着 1.7 mg、曲线还是按 2 mg 算出来的（错在比例上，看不出来）。
                cell = RP.load_cell(data_dir, key, mass_mg, dqdv_cycles,
                                    args.source, testid=want_tid)
                if not cell or cell.get("error"):
                    why = (cell.get("error") if cell else "按质量表重算时找不到数据目录")
                    print(f"  ❌ 数据集 {entry}：{why}", file=sys.stderr)
                    continue
        elif mass_map:
            map_unmatched.append(channel_full)
        if parsed_ds:
            cell["dataset_id"] = entry
        elif cell.get("dataset_id"):
            pass
        cells[key] = cell
        labels[key] = label
        masses[key] = (mass_mg, mass_source, map_key)
        _label_key = channel_full
        # ★ 2026-10-11：演示日志说"人话"—— 不打绝对路径、不打"缺哪些圈"（负面信息），
        #   说做了什么：载入谁的数、截至何时、覆盖多少圈、dQ/dV 取了哪些圈。
        _cut = str(cell.get("progress_updated") or "—")[:16].replace("T", " ")
        _r = cell.get("cycle_range") or []
        _rng = f" · 第 {_r[0]}~{_r[1]} 圈" if (len(_r) == 2 and _r[0] is not None) else ""
        _dq = cell.get("dqdv_cycles_drawn") or []
        _dqs = f" · dQ/dV 取第 {'、'.join(str(c) for c in _dq)} 圈" if _dq else ""
        _short = short_channel(_label_key)
        _tid = cell.get("testid") or ""
        _ident = f"{_short} / {_tid}" if _tid else _short
        # ★ 2026-10-29：质量的来源必须逐通道说清 —— 默认值要写"未提供真实质量"，
        #   只写一个 2 mg 会让人以为那是实测值。
        _mass_src = {
            RP.MASS_SOURCE_MAP: f"--mass-map 键 {map_key}",
            RP.MASS_SOURCE_CLI: "命令行 --mass-mg",
            RP.MASS_SOURCE_DEFAULT: "默认 2 mg（未提供真实质量）",
        }[mass_source]
        print(f"  ✓ {label}（数据集 {_ident}）· 数据截至 {_cut}{_rng}{_dqs}"
              f" · 活性物质质量 {mass_mg:g} mg（{_mass_src}）")

    if mass_map:
        if map_unmatched:
            print("  · 活性物质质量：以下通道未在 --mass-map 中命中 → "
                  + "、".join(short_channel(k) for k in map_unmatched)
                  + "（按命令行/默认值）")
        _unused = [k for k in mass_map if k not in map_used]
        if _unused:
            print("  · --mass-map 里这些 key 没有任何通道命中：" + "、".join(_unused))
    _assumed = [short_channel((cells.get(k) or {}).get("channel") or k)
                for k, v in masses.items() if v[1] == RP.MASS_SOURCE_DEFAULT]
    if _assumed:
        print(f"  ⚠️ 活性物质质量：{'、'.join(_assumed)} 未提供真实质量，"
              "按默认 2 mg 暂算 —— 比容量仅供参考（可用 --mass-map 按通道补真实质量）",
              file=sys.stderr)

    if len(cells) < 2:
        print("可用的数据集不足 2 个 —— 每一份都得有测试数据", file=sys.stderr)
        return 1

    # ★ 2026-10-23：**显示名与配色角色分开**。
    #   页面启动传的是角色名（长循环实验样/长循环对比样），命令行可能传规范名
    #   （1% PBSF/STD；历史命令里的 1% Q④ 仍认）。报告正文、图名、渲染模板必须统一用
    #   **规范名**；而 figures 的红/蓝配色要靠角色名判断（B5）。所以：
    #     labels      = 规范名 → 图名 / 图注 / 上下文 / 渲染
    #     role_labels = 角色名 → fig_cells["role"] → figures 选色
    #   以前只在 build_global_context 内部归一，fig_cells 仍用角色名 →
    #   图 5/6 生成 dQdV_长循环实验样.svg，而 render 找 dQdV_1% PBSF.svg（真机踩过）。
    #   role_hint 还兜住命令行传规范名（STD / 1% PBSF）的情况：颜色不靠 A/B 座次。
    raw_labels = dict(labels)
    labels = RP.canonical_labels(raw_labels)
    role_labels = {k: RP.role_hint(v) for k, v in raw_labels.items()}

    # ---- 2. 数据契约 ----
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    # 产物名带全部通道，身份放文件名而不是目录。
    _keys = list(cells)
    # 契约里那个单值 mass_mg 取**第一颗**实际用的质量（与旧行为一致：没 map 时
    # 它就是 mass_parts[0]）；逐通道的真实值/来源另用 mass_notes 与 per_channel 带上。
    _primary_mass, _primary_source, _ = masses[_keys[0]]
    _mass_notes = []
    for _k in cells:
        _m, _s, _hit = masses[_k]
        _src_zh = {
            RP.MASS_SOURCE_MAP: f"--mass-map 键 {_hit}",
            RP.MASS_SOURCE_CLI: "命令行 --mass-mg",
            RP.MASS_SOURCE_DEFAULT: "默认 2 mg（未提供真实质量）",
        }[_s]
        _kch = cells[_k].get("channel") or (
            (data_contract.parse_dataset_id(_k) or {}).get("channel") or _k)
        _mass_notes.append(
            f"通道 {short_channel(_kch)}（测试 {cells[_k].get('testid')}）："
            f"{_m:g} mg，来源 {_src_zh}")
    ctx = RP.build_global_context(labels, cells, _primary_mass, generated,
                                variable_type=args.variable, dosage=args.dosage,
                                mass_source=_primary_source, mass_notes=_mass_notes)
    # 逐通道的质量与来源：单值 mass_mg 说不全（两颗可能用不同质量），合并/复核要用
    _chan_of = {}
    for _k in cells:
        _parsed = data_contract.parse_dataset_id(_k) or {}
        _chan_of[_k] = (cells[_k].get("channel") or _parsed.get("channel")
                        or normalize_channel(_k))
    ctx["mass"]["per_channel"] = [
        {"channel": _chan_of[_k], "short": short_channel(_chan_of[_k]),
         "testid": cells[_k].get("testid"),
         "dataset_id": cells[_k].get("dataset_id") or "",
         "mass_mg": masses[_k][0], "source": masses[_k][1], "map_key": masses[_k][2]}
        for _k in cells]
    ctx["selection"] = {}
    _roles = ("a", "b", "c", "d")
    for _ri, _k in enumerate(_keys[:4]):
        _role = _roles[_ri]
        _short = short_channel(_chan_of[_k])
        _did = str(cells[_k].get("dataset_id") or "")
        _tid = str(cells[_k].get("testid") or "")
        ctx["selection"][f"ch_{_role}"] = _chan_of[_k]
        ctx["selection"][f"short_{_role}"] = _short
        ctx["selection"][f"label_{_role}"] = labels[_k]
        ctx["selection"][f"testid_{_role}"] = _tid
        ctx["selection"][f"tag_{_role}"] = (
            report_datasets.dataset_tag(_did) if _did else _short)
        if _did:
            ctx["selection"][f"dataset_id_{_role}"] = _did
    cutoff = max((c.get("progress_updated") or "" for c in cells.values()))
    ctx["data_cutoff"] = cutoff or generated
    # ---- 数据状态标注 ----
    # ★ 2026-10-12 用户指出：数据存储**已经合并成一处**（水桶式：一个
    #   (通道, testid) 一个桶，progress.json 记水位与是否结束）—— 所以"来源不一致"
    #   （每日增量 / 正式数据集）是**旧模型**的说法（那时确有两套目录）。
    #   真实差异是**各通道测试进度不同、数据截止时间不同**，措辞照这个写。
    kinds = sorted({c.get("kind") or "?" for c in cells.values()})
    if len(kinds) > 1:
        _zh = {"live": "进行中", "official": "已结束"}
        print(f"  ⚠️ 各通道测试进度不一致（{'、'.join(_zh.get(k, k) for k in kinds)}）"
              " —— 数据截止时间不同，横向对比请谨慎看", file=sys.stderr)
    ctx["data_source"] = kinds[0] if len(kinds) == 1 else "mixed"
    import re as _re2
    _cut = str(ctx["data_cutoff"])
    _ts = bool(_re2.match(r"\d{4}-\d{2}-\d{2}", _cut))
    ctx["data_source_label"] = {
        # 统一采集库 + 该通道的测试状态/截止时间（水桶式：一桶一测，不再有"两套目录"）
        "live": f"统一采集库 · 测试进行中（数据截至 {_cut}）",
        "official": (f"统一采集库 · 测试已结束（正式数据集，数据截至 {_cut}）" if _ts
                     else f"统一采集库 · 测试已结束（正式数据集；{_cut}）"),
        "mixed": "各通道进度不一致（部分进行中、部分已结束，截止时间不同）"
                 "—— 横向对比请谨慎",
    }.get(ctx["data_source"], "（未标注）")
    # 正式数据集里两颗若不是同一次测试，明确写"非同批"（实测踩过：旧正式集 10-1 只有 1 圈）
    if ctx["data_source"] == "official":
        import re as _re
        days = {_re.sub(r"T.*", "", str(c.get("progress_updated") or ""))
                for c in cells.values()}
        if len(days) > 1:
            ctx["batch_warning"] = ("两颗电芯的数据截止日期不同，**不是同一次测试**，"
                                    "本报告只作单颗参考，不作横向对比")

    # ---- 3. 六张图（模板的 FIGURE:1..6）----
    # 图 1 长循环 / 图 2 首效VQ / 图 3 平均电压 / 图 4 倍率 / 图 5、6 dQ/dV（每样品一张）
    fig_cells = []
    # ★ 2026-10-12：倍率换算用**标称容量**（300 mAh/g × 活性物质质量）——
    #   给了它，图 2 的档位才按 C 倍率标注（与报告 2.3 的口径一致）；不给只能标 mA。
    nominal = args.nominal_mah or (ctx.get("statistics") or {}).get("nominal_mah")
    for key in cells:
        c = cells[key]
        fig_cells.append({
            "label": labels[key], "role": role_labels[key],
            "channel": _chan_of.get(key, ""),
            "testid": c.get("testid"), "cs": c["cs_plot"],
            "rates": _snap_rates(F.rates_from_cs(c["cs_plot"], nominal)),
            "dqdv": c["dqdv"], "curves": c["vq1"],
            "dqdv_multi": c["dqdv_multi"],
            "dqdv_cycles_drawn": c["dqdv_cycles_drawn"],
            "dqdv_cycles_missing": c["dqdv_cycles_missing"],
        })
    # ★ 图号 ↔ 用哪一对：**唯一出处**在契约里（report_pack.FIGURE_PAIRS）
    # 改动
#   - 图 1/3/4/5 = 对①（长循环）；图 2 = 对②（倍率）；图 6 = 对②（倍率 dQ/dV）。
    fmap = ctx.get("figures") or {}
    vs1 = fmap.get("pair1") or "_vs_".join(labels[k] for k in cells)
    vs2 = fmap.get("pair2") or vs1
    # ★ 出图要的是"带 label 的 cell"（fig_cells），不是裸 cell —— 别取错来源
    _by_lab = {c["label"]: c for c in fig_cells}
    _l1 = [labels[k] for k in (fmap.get("ch1") or list(cells)[:2]) if k in labels]
    _l2 = [labels[k] for k in (fmap.get("ch2") or list(cells)[2:4]) if k in labels]
    p1 = [_by_lab[x] for x in _l1 if x in _by_lab]
    p2 = [_by_lab[x] for x in _l2 if x in _by_lab] or p1
    mass_flag = _primary_mass / 1000.0
    figs = {
        "对比_长循环_" + vs1: F.chart_long_cycle(f"{vs1}　（长循环）", p1,
                                                 mass_g=mass_flag),
        "对比_倍率_" + vs2: F.chart_rate(f"{vs2}　（倍率）", p2, mass_g=mass_flag),
        "对比_首效VQ_" + vs1: F.chart_vq(f"{vs1}　（首效VQ）", p1,
                                             mass_g=mass_flag),
        "对比_平均电压_" + vs1: F.chart_avgv(f"{vs1}　（平均电压）", p1),
    }
    # 图注用**裸 cell**（dropped_cycles 在它上面；fig_cells 是给画图用的另一种形状）
    drop_txt = "、".join(f"{labels[k]} 第 {'、'.join(map(str, cells[k]['dropped_cycles']))} 圈"
                        for k in cells if cells[k].get("dropped_cycles"))
    # ★ 2026-10-29：图注写**每颗实际用的**质量（不是命令行里那个位置值）——
    #   有 map 覆盖时两者会不同，图注若照旧写"2 mg"就是一句假话。
    caps = ["活性物质质量：" + "、".join(
                f"{labels[k]} {masses[k][0]:g} mg"
                + ("（默认假设）" if masses[k][1] == RP.MASS_SOURCE_DEFAULT else "")
                for k in cells)
            + ("（暂定值，待测试记录确认）"
               if any(v[1] == RP.MASS_SOURCE_DEFAULT for v in masses.values())
               else "（来源见报告数据口径）")]
    if drop_txt:
        caps.append(f"末圈未走完（进行中），已从图上剔除：{drop_txt}")
    for f in figs.values():
        # 长循环图会记录“为了不让异常点拉爆纵轴而没画”的圈数；原始数据仍保留。
        f.set_caption(caps + list(getattr(f, "plot_notes", []) or []))
    # 图 5、6：dQ/dV **每样品一张**（★ 2026-10-12 用户指定）——
    #   同一张里氧化(充电)与还原(放电)都画，按圈号**红/蓝渐变色阶**区分圈次；
    #   只画数据里真有的圈（第 200 圈没到就画到第 100 圈为止）。
    for _i, cell in enumerate(p1[:2], start=5):
        dm = cell.get("dqdv_multi") or {}
        if not dm:
            continue
        f = F.chart_dqdv_sample(f"{cell['label']}　（dQ/dV 逐圈）",
                                {"label": cell["label"], "dqdv_multi": dm},
                                reduction_positive=(args.dqdv_sign == "dis"),
                                idx=_i - 5)
        _pk_txt = []
        for _c in sorted(dm):
            _brs = dm[_c]
            # 口径与图一致：σ=-1 把"充电为正"翻成"还原(放电)为正"→ 两支都要翻符号
            _pd = F.curve_peaks([(v, -q) for v, q in (_brs.get("dis") or [])], +1,
                                rel=0.25, max_n=1)
            _pc = F.curve_peaks([(v, -q) for v, q in (_brs.get("chg") or [])], -1,
                                rel=0.25, max_n=1)
            _s = f"第 {_c} 圈 " + ("/".join(
                f"{p[0]:.2f}" for p in ([_pd[0]] if _pd else []) + ([_pc[0]] if _pc else []))
                or "—") + " V"
            _pk_txt.append(_s)
        f.set_caption([f"符号口径：还原（嵌入/放电）为正峰；已画圈 "
                       + "、".join(f"第 {c} 圈" for c in sorted(dm)),
                       "各圈主峰电压（还原/氧化）：" + "；".join(_pk_txt)] + caps[:1])
        figs[f"dQdV_{cell['label']}"] = f
    # ★ 2026-10-11：图行说人话 —— 报"第几张图·画的是什么"，不报文件名
    _FIG_ZH = (("对比_长循环", "长循环性能对比"), ("对比_倍率", "倍率性能对比"),
               ("对比_首效VQ", "首圈效率与比容量曲线"),
               ("对比_平均电压", "平均电压与电压滞后"))
    _nf = len(figs)
    for _i, (name, fig) in enumerate(figs.items(), 1):
        _zh = next((z for pre, z in _FIG_ZH if name.startswith(pre)), None)
        if _zh is None and name.startswith("dQdV_"):
            _zh = f"dQ/dV 逐圈图谱 · {name.split('_', 1)[1]}"   # 每样品一张
        _zh = _zh or name
        print(f"  ✓ 图 {_i}/{_nf} · {_zh}")

    # ---- 4. 组装任务包（整目录替换；但 Agent 已写的段落默认保住）----
    # ★ 先校验输入再删包：原来顺序反了 —— rmtree 之后才发现脚手架不存在，
    #   于是"删了旧的、建不出新的"，任务包留在半成品（2026-10-04 实测踩到）。
    scaffold = Path(args.scaffold_dir)
    if not scaffold.is_dir():
        print(f"❌ 脚手架目录不存在：{scaffold}（**未动**已有任务包）", file=sys.stderr)
        return 1
    keep: dict[str, str] = {}
    seed = Path(args.paragraphs_from) if args.paragraphs_from else None
    if seed and seed.is_dir():
        for f in seed.glob("*.txt"):
            keep[f.name] = f.read_text(encoding="utf-8-sig")
        print(f"  ✓ 沿用段落种子：{len(keep)} 段")
    if args.keep_paragraphs and (out / "段落").is_dir():
        n_old = len(keep)
        for f in (out / "段落").glob("*.txt"):
            try:
                keep[f.name] = f.read_text(encoding="utf-8-sig")   # 任务包自己的更新，覆盖种子
            except OSError:
                pass
        if len(keep) > n_old:
            print(f"  ✓ 保留 AI 已写正文 {len(keep) - n_old} 段")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for item in scaffold.iterdir():
        if item.is_dir():
            shutil.copytree(item, out / item.name)
        else:
            shutil.copy2(item, out / item.name)
    # 段落回拷（放最后：脚手架里的空 段落/ 不覆盖已有内容）
    for name, text in keep.items():
        dest = out / "段落" / name
        dest.parent.mkdir(exist_ok=True)
        _atomic_write(dest, text)

    _atomic_write(out / "global_context.json",
                  json.dumps(ctx, ensure_ascii=False, indent=1))
    bd = out / "block_data"
    bd.mkdir(exist_ok=True)
    n = 0
    for bid in ("S11", "S12", "S31A", "S31B", "S31C", "S32A", "S32B", "S32C",
                "S32D", "S33A", "S33B", "S34A", "S34B", "S34C", "S35A", "S35B", "S35C",
                "S41A", "S41B", "S41C", "S41D",
                "S42INTRO", "S42A", "S42B", "S42C", "S42D", "S42E",
                "S43A", "S43B", "S43C", "S43D",
                "S51A", "S51B", "S51C", "S52A", "S52B", "S52C", "S52D"):
        d = RP.build_block_data(bid, cells, ctx, labels)
        _atomic_write(bd / f"{bid}.json", json.dumps(d, ensure_ascii=False, indent=1))
        n += 1

    fig_dir = out / "图"
    fig_dir.mkdir(exist_ok=True)
    for fname, fig in figs.items():
        _atomic_write(fig_dir / f"{fname}.svg", fig.svg())

    # ---- 4b. 填空式正文（可选）：程序把"数据句"直接填好 ----
    if args.compose != "off":
        # compose_paragraphs.py 在脚手架里（也随包拷进去）；report_build 可能从别处运行
        # （共享目录的 报告工具/），所以先把这两个目录挂进 sys.path —— 实测漏了这步
        # 会 ModuleNotFoundError，而且它发生在 rmtree 之后，包会留在半成品。
        for _cand in (scaffold, out):
            if _cand.is_dir() and str(_cand) not in sys.path:
                sys.path.insert(0, str(_cand))
        import compose_paragraphs as CP
        n, skipped = CP.compose(out, args.compose, None)
        print(f"  ✓ 按最新数据重填 {n} 段程序正文" + (f"（沿用 {len(skipped)} 段）" if skipped else ""))


    print(f"\n✅ 分析任务包就绪：{len(cells)} 颗电芯 · 数据截至 {ctx.get('data_cutoff')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
