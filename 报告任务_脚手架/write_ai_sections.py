#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 撰写判断类章节：调本机模型把 3.6/4.1/4.2/4.3/5.2 共 21 段一次写完。

为什么由脚本调模型、而不是等 Agent 自己写：
    实测 QwenPaw **不会每次重读工作流** —— 它记得"生成报告=跑那三条命令"就照旧执行，
    于是"让 AI 写判断章节"这条永远落不了地（用户连续两次验证"无效"）。
    把它变成**流水线内部的一步**，才是机械保证：谁来触发都一样。

要点：
  · 一次调用写完 21 段（逐段调用要一个小时；批量只付一次固定开销）；
  · 数字纪律：AI 段里不许出现测试数值（表/图号、1 wt%、n=1 除外）—— 写进提示词，也由校验器兜底；
  · 写完交给 split_batch.py 拆段 + 过闸；不合格的**自动回灌重写一次**（只重写不合格的那几段）。

用法（在任务包目录里跑）：
    python3 write_ai_sections.py            # 写 21 段 + 拆段 + 校验（失败自动重试一次）
    python3 write_ai_sections.py --dry-run  # 只打印提示词长度与将调用的模型，不真调
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODEL_BASE = os.environ.get("MODEL_BASE", "http://10.201.9.180:12345/v1")
# ★ 2026-10-13：盒子换成 Qwen3.6-35B-A3B-W4A8（容器 qwen36），旧的 27B 已停。
#   服务端**同时挂着旧名的别名**，所以旧名字也还能用；但日志要报真话，默认值就写新的。
MODEL = os.environ.get("MODEL_NAME", "Qwen3.6-35B-A3B-W4A8")


def served_models() -> list:
    """问服务端"你现在在服务哪些模型名"（/v1/models）。拿不到就返回空 —— 不阻塞流程。

    为什么值得问一句：模型换代/别名被去掉时，如果只是"请求失败"，日志里看不出原因；
    把服务端实际在服务的名字打出来，日志就永远说真话（这也是 QA 第一步）。
    """
    try:
        with urllib.request.urlopen(MODEL_BASE + "/models", timeout=10) as r:
            return [m.get("id") for m in json.load(r).get("data", [])]
    except Exception:                                # noqa: BLE001
        return []

# 要 AI 写的章节（判断类）：3.6 横向对比 / 4.1 核心结论 / 4.2 机制 / 4.3 建议 / 5.2 展望
# ★ 清单只有一处出处：validate_paragraphs.AI_BLOCKS（那边还负责"AI 段不许写测试数值"的判定）
sys.path.insert(0, str(HERE))
try:
    from validate_paragraphs import AI_BLOCKS
except Exception:                      # 兜底：极端情况下不因为导入失败而罢工
    AI_BLOCKS = ["S35A", "S35B", "S35C", "S41A", "S41B", "S41C", "S41D",
                 "S42INTRO", "S42A", "S42B", "S42C", "S42D", "S42E",
                 "S43A", "S43B", "S43C", "S43D", "S52A", "S52B", "S52C", "S52D"]

NO_NUMBER_RULE = """\
【最重要的一条】你写的内容里**不许出现任何测试数值** —— 容量、比容量、库伦效率、保持率、
ΔV、峰位/峰间距、圈数、衰减速率……一个都不要写（数字由程序段承载，会随每日数据自动更新；
你写了数字，数据一变它就成了过期的假数）。要引用数据就写「见表 X」「见图 X」。
允许出现的只有：章节号与图表号（4.1、表 4、图 3）、变量定义（1 wt%、PBSF）、样本量口径（n = 1、单颗电芯）。
"""


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig") if p.exists() else ""


def build_prompt(pkg: Path, only: list[str] | None = None,
                 repair: dict[str, list[str]] | None = None) -> str:
    blocks = only or AI_BLOCKS
    l1 = _read(pkg / "_system_prompt.txt")
    parts = [
        "你是电化学测试数据分析专家。下面要你**一次写完**若干报告段落的正文，"
        "输出一个 JSON（键=单元号，值=该段纯文本，段内换行用 \\n）。",
        "严格纪律：① 只用给定素材里的信息，不重算、不编造；② 缺数据就写「（该项数据未提供）」；"
        "③ 措辞克制，机制类只用「可能/推测/提示」，不得写「证明/表明/证实」；"
        "④ n=1 的段落必须出现「波动范围」或「复测」或「可能」之一。",
        NO_NUMBER_RULE,
        "【系统提示词（L1）节选】" + l1[:2500],
    ]
    if repair:
        parts.append("【上一次这些段不合格，逐条改掉】")
        for bid, reasons in repair.items():
            parts.append(f"- {bid}：" + "；".join(reasons))
    for bid in blocks:
        spec = _read(pkg / "提示词" / f"{bid}.txt")
        # ★ n=1 硬要求（校验器会拦）：实测有 4~5 段漏写"需复测/波动范围"而被判不合格，
        #   所以在这一层再点一次名（提示词里原有这条，但模型会漏）。
        if bid.startswith(("S41", "S42", "S43", "S51", "S52")):
            spec += (chr(10) + "★ 本段正文里**必须出现**「波动范围」或「复测」或「需验证」或「可能」"
                     "其中之一（校验器硬性要求，漏了就算不合格）。")
        data = _read(pkg / "block_data" / f"{bid}.json")
        parts.append(f"\n=== 单元 {bid} ===\n【写法要求】\n{spec}\n【可用素材（唯一数值来源）】\n{data[:2600]}")
    parts.append(f"\n【输出】只输出 JSON，包含这 {len(blocks)} 个键："
                 + "、".join(blocks) + "；不要解释、不要代码块。")
    return "\n".join(parts)


_CLOSE_HINT = ("复测", "表征验证", "进一步验证", "后续工作", "需验证")


def trim_repeated_closings(text: str) -> str:
    """同一段里重复的"需验证 / 需复测确认"类收束句**最多留两句**。

    ★ 2026-10-13 用户指出：4.2 收尾连写三句同义话
    （"…需在后续工作中验证。" / "以上判断需以平行样品复测确认。" / "上述机制属推测，需以 XPS、EIS 等表征验证。"）。

    ⚠️ 两条硬约束（都踩过）：
      1. N1 尾句与机制措辞句是**校验器强制要求**的（split_batch 还有程序兜底会补）。
         只按"删短句"来收敛，会把带关键词的那句删掉 → 兜底再补一句 → 三句又回来
         （实测：批量稿 81 字，落盘又变回 123 字）。
         所以这里按**能否满足关键词**打分：先保"最有用"的一句，缺哪类关键词再补一句。
      2. 只删"收束句"（含 复测/表征验证/进一步验证/后续工作/需验证 的句子），
         正文句一句不动。
    """
    parts = re.split(r"(?<=[。！？])", text)
    idx = [i for i, x in enumerate(parts)
           if len(x.strip()) >= 8 and any(k in x for k in _CLOSE_HINT)]
    if len(idx) <= 2:
        return text
    need_n1 = ("波动范围", "复测", "需验证", "可能", "不确定")
    need_mech = ("可能", "推测", "提示", "倾向")

    def score(i: int) -> int:
        x = parts[i]
        return (1 if any(k in x for k in need_mech) else 0) +                (1 if any(k in x for k in need_n1) else 0)

    best = max(idx, key=lambda i: (score(i), len(parts[i])))
    keep = {best}
    for need in (need_mech, need_n1):          # 缺哪类关键词，再保一句能补上的
        if not any(k in parts[best] for k in need):
            cand = [i for i in idx if any(k in parts[i] for k in need)]
            if cand:
                keep.add(max(cand, key=lambda i: len(parts[i])))
    return "".join(x for i, x in enumerate(parts) if i in keep or i not in idx)


N1_TAIL_VARIANTS = (
    "该差异的量级小于或处于单颗电芯的个体波动范围，需以平行样品复测确认。",
    "上述差异处于单颗电芯的个体波动范围内，需平行样品复测进一步确认。",
    "差异幅度未超出单颗电芯的个体波动范围，结论仍需平行样品复测确认。",
    "该判断受单颗电芯个体波动范围的限制，需以平行样品复测验证。",
)


def vary_repeated_tails(blocks: dict) -> dict:
    """跨段去重：多段收尾用了**同一句** n=1 限定语时，换成等义的不同说法。

    ★ 2026-10-13 用户指出"最后结论部分重复"（4.1 几段结尾一模一样）。
    ⚠️ 这类句子里的「波动范围 / 复测」是校验器**强制要求**的（N1 硬性项），不能删 ——
    所以这里**换措辞不删句**：每段仍满足 N1，读起来不再像复制粘贴。
    只动"整句不含数字、且同时含 波动范围+复测"的收尾句，别的句子一个字不碰。
    """
    def tail_of(t: str):
        parts = re.split(r"(?<=[。！？])", t.rstrip())
        for i in range(len(parts) - 1, -1, -1):
            x = parts[i].strip()
            if not x:
                continue
            # ★ 2026-10-13 第二版：判据放宽到「波动范围 / 复测 / 需验证」任一 ——
            #   第一版只认"波动范围"，于是模型自己写的收尾（"该推测需以平行样品复测确认，并需验证相关机理"）
            #   两段一模一样也抓不到（实测）。仍要求：无数字（收束句不带数据）、够长（不是正文短句）。
            if (len(x) >= 10 and not re.search(r"\d", x)
                    and any(w in x for w in ("波动范围", "复测", "需验证"))):
                return i, parts
            return None, parts
        return None, parts

    seen: dict = {}
    out = dict(blocks)
    for k, v in blocks.items():
        if not isinstance(v, str):
            continue
        i, parts = tail_of(v)
        if i is None:
            continue
        key = re.sub(r"\s+", "", parts[i])
        # ⚠️ seen 是 {段号: 句子}，判断"这句用过没有"必须查 **values** ——
        #    写 `key in seen` 查的是键（段号），永远 False，等于没去重（实测踩过）
        if key in seen.values():            # 这句在别的段里已经用过 → 换一个没用过的说法
            used = set(seen.values())
            for cand in N1_TAIL_VARIANTS:
                if cand not in used:
                    parts[i] = cand
                    break
            seen[k] = re.sub(r"\s+", "", parts[i])
            out[k] = "".join(parts)
        else:
            seen[k] = key
    return out


def skipped_blocks(pkg: Path) -> set:
    """块数据里标了 skip 的块（本批数据下不生成，例如"知识库没有第 4 条机制"）。"""
    out = set()
    for b in AI_BLOCKS:
        f = pkg / "block_data" / (b + ".json")
        try:
            if f.exists() and json.loads(f.read_text(encoding="utf-8-sig")).get("skip"):
                out.add(b)
        except Exception:                                # noqa: BLE001
            pass
    return out


def call_model(prompt: str, max_tokens: int = 12000) -> str:
    body = {"model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(MODEL_BASE + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.load(r)["choices"][0]["message"]["content"]


def parse_blocks(text: str) -> dict:
    """从模型输出里抠出 JSON（容忍代码块围栏、前后多余解释）。"""
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("输出里找不到 JSON")
    return json.loads(s[i:j + 1])


def main() -> int:
    ap = argparse.ArgumentParser(description="调本机模型写判断类章节（21 段）")
    ap.add_argument("--package", default=".")
    ap.add_argument("--only", default=None, help="只写点名的单元，逗号分隔")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    pkg = Path(args.package).resolve()
    only = [x.strip() for x in args.only.split(",")] if args.only else None
    _skip = skipped_blocks(pkg)
    # ★ 2026-10-13：数据里没有对应内容的小节**不发给模型**（否则它会拿别的条目重复充数）
    todo = [b for b in (only or list(AI_BLOCKS)) if b not in _skip]
    if _skip:
        print(f"  · 跳过 {len(_skip)} 段（本批数据无对应内容）：{'、'.join(sorted(_skip))}")

    prompt = build_prompt(pkg, todo)
    _served = served_models()
    _note = "✓" if (not _served or MODEL in _served) else "⚠"
    print(f"  {_note} 服务端模型：{_served or '（没问出来，照常试）'}｜本次用 {MODEL}")
    print(f"  ✍ 本地大模型（{MODEL}）撰写 {len(todo)} 段判断正文 · 提示词 {len(prompt)/10000:.1f} 万字")
    if args.dry_run:
        return 0

    try:
        out = call_model(prompt)
    except Exception as e:                       # 模型不可用不该让整条链断掉
        print(f"⚠️ 调模型失败（{type(e).__name__}: {str(e)[:120]}）—— 跳过 AI 撰写，"
              "报告将只有程序段", file=sys.stderr)
        if "404" in str(e) or "Not Found" in str(e):
            print(f"   ↳ 多半是**模型名对不上**：服务端在服务 {_served or '（问不到）'}，"
                  f"而本脚本请求的是 {MODEL}。"
                  f"改法：设 MODEL_NAME，或看 模型运维/模型切换.sh（启动脚本里挂别名）。",
                  file=sys.stderr)
        return 0
    try:
        blocks = parse_blocks(out)
    except Exception as e:
        print(f"⚠️ 解析模型输出失败：{str(e)[:120]}（原样存 /tmp/ai_raw.txt 供排查）", file=sys.stderr)
        Path("/tmp/ai_raw.txt").write_text(out, encoding="utf-8")
        return 0
    got = {k: v for k, v in blocks.items() if k in todo}
    # ★ 2026-10-12：术语归一 —— 正文/表格统一「库伦效率」，模型偶写「库仑」会与表格
    #   不一致（用户实指出）。这里做一次定点替换，只动这四个字，不碰别的。
    got = {k: (v.replace("库仑效率", "库伦效率") if isinstance(v, str) else v)
           for k, v in got.items()}
    # ★ 2026-10-13：同一段里重复的收束句收敛（4.2 结尾连写三句同义话，用户实指出）
    got = {k: (trim_repeated_closings(v) if isinstance(v, str) else v)
           for k, v in got.items()}
    # ★ 2026-10-13：跨段去重 —— 多段收尾同一句 N1 限定语时换成等义说法（不删句）
    got = vary_repeated_tails(got)
    batch = pkg / "批量稿.json"
    batch.write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  ✓ 模型返回 {len(blocks)} 段，采信 {len(got)} 段")

    # 拆段 + 过闸；不合格就带原因回灌重写一次（只重写不合格的那几段）
    for attempt in (1, 2):
        r = subprocess.run([sys.executable, "split_batch.py", str(batch)],
                           cwd=str(pkg), capture_output=True, text=True, encoding="utf-8")
        print((r.stdout or "").strip()[-600:])
        if r.returncode == 0:
            return 0
        bad = re.findall(r"✗ (\w+): (.+)", r.stdout or "")
        if not bad or attempt == 2:
            print("⚠️ 仍有不合格段落（已尽力），报告会照常生成，请看上面的原因", file=sys.stderr)
            return 0
        repair = {bid: [msg.strip()] for bid, msg in bad}
        print(f"  ↻ {len(repair)} 段未过自动校验 → 已自动回灌重写：{'、'.join(repair)}")
        try:
            out2 = call_model(build_prompt(pkg, list(repair), repair))
            got2 = {k: v for k, v in parse_blocks(out2).items() if k in repair}
            got.update(got2)
            batch.write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            print(f"⚠️ 重写调用失败：{str(e)[:120]}", file=sys.stderr)
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
