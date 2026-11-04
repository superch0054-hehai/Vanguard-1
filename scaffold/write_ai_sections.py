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
  · ★ 2026-10-15：这次调用改**流式**（用户实测"这一步没有流式吐字"）——边收边把 JSON 里
    的**判断正文**抠出来写进 `段落/_正在写.txt`（界面实时显示"模型在写"，每写完一段补一行
    进度）；流式失败自动退回一次性调用。**解析 / 校验 / 落盘那条路径一个字没动**：
    这里累加出来的整段文本 = 原来非流式接口的返回值。

用法（在任务包目录里跑）：
    python3 write_ai_sections.py            # 写 21 段 + 拆段 + 校验（失败自动重试一次）
    python3 write_ai_sections.py --dry-run  # 只打印提示词长度与将调用的模型，不真调
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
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

# 「本轮 AI 写作失败」的现场（都相对任务包）：
#   旧段挪进 _stale_ai/<时间戳>/（归档而不是删除 —— 要能回看上一轮模型写了什么），
#   失败原因写进 _ai_failed.json（一份，只描述**本轮**）。
STALE_AI_DIR = "_stale_ai"
AI_FAILED_NAME = "_ai_failed.json"


def invalidate_ai_paragraphs(pkg: Path, blocks, reason: str) -> list[str]:
    """把指定 AI 段落从 `段落/` 移到 `_stale_ai/<时间戳>/`，并写 `_ai_failed.json`。

    ★ 为什么必须"移走"而不是"留在原地"：`report_build --keep-paragraphs` 会保留上一轮
      AI 段；本轮模型失败时若不移走，`render.py` 会把**旧 AI 判断**和新数据装订成一份
      看起来正常的报告（2026-10-26 真机事故：新数据 + 旧 AI，从产物上看不出来）。
      移走之后 `render.py` 会如实报「段落文件缺失」，外层验收闸门当场 rc=1 ——
      这是既有的显式失败路径，我们只是让缺段**显形**，而不是拿旧判断冒充新判断。

    ★ 白名单只认 `AI_BLOCKS`：传进来的名字若不是 AI 段（例如 `S01` 这类程序段），
      **一律不动** —— 程序段本来就要按新数据重填，误删它会让报告缺一整节。

    ★ 归档而不是删除：被移走的是上一轮模型写的东西，出问题时要能回看、能比对。
      重复调用是安全的（文件已经不在就跳过）；同一秒内再次归档也不会覆盖前一次。

    blocks 可以是 dict（取键）、list/tuple，或单个字符串；返回实际移走的块名列表。
    """
    pkg = Path(pkg)
    par = pkg / "段落"
    if isinstance(blocks, dict):
        wanted = list(blocks.keys())
    elif isinstance(blocks, str):
        wanted = [blocks]
    else:
        wanted = list(blocks or [])
    allowed = {str(b) for b in AI_BLOCKS}
    wanted = [str(b) for b in wanted if str(b) in allowed]

    arch = pkg / STALE_AI_DIR / time.strftime("%Y%m%d_%H%M%S")
    moved: list[str] = []
    for bid in wanted:
        src = par / f"{bid}.txt"
        if not src.is_file():
            continue
        try:
            arch.mkdir(parents=True, exist_ok=True)
            dest = arch / src.name
            n = 1
            while dest.exists():              # 同一秒内重复调用：不覆盖上一次的归档
                n += 1
                dest = arch / f"{bid}~{n}.txt"
            shutil.move(str(src), str(dest))
            moved.append(bid)
        except OSError as e:
            # 移不走就**大声说**（旧 AI 段留在包里正是这次要堵的洞），但不在这里抛：
            # 调用方已经在失败路径上，抛出去会把退出码变成另一个数，外层闸门就看不到
            # 这段它本来准备好的失败原因了。
            print(f"⚠️ 旧 AI 段移不走（{bid}）：{type(e).__name__}: {e}", file=sys.stderr)

    info = {
        "reason": reason,
        "blocks": moved,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "archived_to": f"{STALE_AI_DIR}/{arch.name}",
    }
    try:
        (pkg / AI_FAILED_NAME).write_text(
            json.dumps(info, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except OSError as e:
        print(f"⚠️ 写 {AI_FAILED_NAME} 失败：{type(e).__name__}: {e}", file=sys.stderr)
    if moved:
        print(f"  ✗ 已移出 {len(moved)} 段旧 AI 段落（{reason}）：{'、'.join(moved)}",
              file=sys.stderr)
    return moved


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


# ---------------------------------------------------------------------------
# ★ 2026-10-15：真流式 —— 让界面看到"模型在写"（用户实测：这一步一个字都不出）
#
# 为什么这层**只影响显示、不参与解析**：模型被要求返回**一整个 JSON**（{"S31C": "…", …}），
# 直接把 SSE 的正文显示出来就是一堆 JSON 语法（观众看到的是代码，不是文章）。所以这里起
# 一个小状态机，只把 **value 里的字符串**边收边解码吐出去；键名 / 括号 / 引号都不显示。
# 正文的真身仍是 call_model 的累加结果 → parse_blocks → 批量稿.json，那条路一个字没动。

LIVE_REL = ("段落", "_正在写.txt")     # 相对任务包；控制台按共享目录读它（T2）


def live_file(pkg: Path) -> Path:
    """「正在写」的正文落在哪：<任务包>/段落/_正在写.txt。"""
    return pkg.joinpath(*LIVE_REL)


class LiveFileSink:
    """把正文追加进 _正在写.txt —— 每块都 flush（页面靠它；不 flush 就看不到）。"""

    def __init__(self, path: Path):
        self.path = path

    def write(self, text: str) -> None:
        if not text:
            return
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(text)
            f.flush()

    def seg_end(self) -> None:
        """一段写完（段落边界信号）。文件里不插东西：页面显示的是连续正文。"""


def open_live_sink(pkg: Path) -> LiveFileSink:
    """开工：`段落/` 没有就建、`_正在写.txt` **清空**（陈旧正文不能冒充这一轮）。"""
    p = live_file(pkg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    return LiveFileSink(p)


_ESC_MAP = {'"': '"', "\\": "\\", "/": "/",
            "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class LiveProse:
    """边收边把 JSON 里 **value 的正文**抠出来写给 sink；只认 JSON 形状，认不出就不吐。

    sink 只需两个小协议：write(正文块) / seg_end(一段写完)。

    状态机语义（feed 可以收到**任意切分** —— 一个字符、一整段都行，状态跨调用保持）：
      · 只在见到第一个 `{` 之后工作（模型前面可能写"好的，这是 JSON："或 ```json 围栏）；
        500 字符内没出现 `{` → 判形状不对，**此后不再吐正文**；
      · 认到 `"<键>" : "` 进入"正在写正文"；键名（S31C 这种）不显示；
      · 转义边收边解：\\" \\\\ \\/ \\b \\f \\n \\r \\t \\uXXXX —— **可能被切在两块之间**；
      · 遇到**未转义的 `"`** = 这段写完 → sink.seg_end() + 一行进度日志；
      · 值不是字符串（`{` / `[` / 数字 / null）→ 判形状不对，**停止吐正文**（不吐垃圾）。

    ⚠️ 它只给界面看：这里认不出形状也只是"不显示"，绝不改变最终落盘的内容。
    """

    _LIMIT = 500          # 第一个 { 之前允许的"废话"上限

    def __init__(self, sink, total: int):
        self.sink = sink
        self.total = int(total)
        self.done = 0                      # 已写完的段数（进度行用）
        self._state = "scan"               # scan→pair→key→colon→value→text→esc→u
        self._scanned = 0                  # scan 阶段共看过多少字符
        self._key = ""                     # 正在读的键名（只进进度行，不进正文）
        self._hex = ""                     # \uXXXX 收到一半的十六进制
        self._hi = 0                       # 待配对的高代理码元
        self._buf: list = []               # 本次已解出、还没交给 sink 的正文

    # ---- 小工具 ----
    def _flush(self) -> None:
        if self._buf:
            text = "".join(self._buf)
            self._buf.clear()
            self.sink.write(text)

    def _seg_end(self) -> None:
        self._flush()                      # 先把这段的正文写完，再报"这段完了"
        self.done += 1
        self.sink.seg_end()
        print(f"  ✓ 第 {self.done}/{self.total} 段写完（{self._key}）", flush=True)

    def _unicode(self, code: int) -> None:
        """\\uXXXX 解出的码元：代理对拼成一个字符，孤立代理丢掉（落盘会炸）。"""
        if 0xD800 <= code <= 0xDBFF:       # 高代理：等下一半
            self._hi = code
        elif 0xDC00 <= code <= 0xDFFF:     # 低代理：与高代理拼成一个字符
            if self._hi:
                self._buf.append(chr(0x10000 + ((self._hi - 0xD800) << 10) + (code - 0xDC00)))
            self._hi = 0
        else:
            self._hi = 0
            self._buf.append(chr(code))

    def feed(self, chunk: str) -> None:
        for ch in chunk:
            st = self._state
            if st == "dead":               # 已判形状不对：闭嘴，不再吐一个字
                return
            if st == "scan":
                if ch == "{":
                    if self._scanned >= self._LIMIT:
                        self._state = "dead"
                        return
                    self._state = "pair"   # 进了 JSON 对象
                else:
                    self._scanned += 1
                    if self._scanned >= self._LIMIT:
                        self._state = "dead"
                        return
            elif st == "pair":             # 等下一个键的引号（跳过逗号/空白）
                if ch.isspace() or ch == ",":
                    continue
                if ch == '"':
                    self._state, self._key = "key", ""
                else:
                    self._state = "dead"   # 对象结束或形状不对
            elif st == "key":
                if ch == "\\":
                    self._state = "key_esc"
                elif ch == '"':
                    self._state = "colon"
                else:
                    self._key += ch
            elif st == "key_esc":          # 键名里的转义（罕见）：原样留着，只用于显示
                self._key += ch
                self._state = "key"
            elif st == "colon":
                if ch.isspace():
                    continue
                self._state = "value" if ch == ":" else "dead"
            elif st == "value":            # 值的第一个非空白字符：必须是引号
                if ch.isspace():
                    continue
                self._state = "text" if ch == '"' else "dead"
            elif st == "text":
                if ch == "\\":
                    self._state = "esc"    # 转义可能在本块末尾被切开 —— 交给下一个字符
                elif ch == '"':            # 未转义的引号 = 这段写完
                    self._seg_end()
                    self._state = "pair"
                else:
                    self._hi = 0           # 正常字符：代理对只可能在两个 \u 之间
                    self._buf.append(ch)
            elif st == "esc":
                if ch == "u":
                    self._hex = ""
                    self._state = "u"
                else:
                    self._hi = 0
                    c = _ESC_MAP.get(ch)
                    if c is None:          # \x 之类：JSON 里本来就不合法 → 判形状不对
                        self._state = "dead"
                        return
                    self._buf.append(c)
                    self._state = "text"
            elif st == "u":
                if ch in "0123456789abcdefABCDEF":
                    self._hex += ch
                    if len(self._hex) == 4:
                        self._unicode(int(self._hex, 16))
                        self._state = "text"
                else:
                    self._state = "dead"
                    return
        self._flush()

    def finish(self) -> None:
        """流结束：把缓冲收尾（半截的转义是残片，丢掉 —— 吐出来就是垃圾）。"""
        self._flush()
        self._hex = ""
        self._hi = 0


def _read_lines(resp):
    """把 HTTP 响应按行读出来（SSE 一行一帧）。readline() 收到一行就给一行，不等满缓冲。"""
    while True:
        raw = resp.readline()
        if not raw:
            return
        yield raw.decode("utf-8", errors="replace")


def read_stream_text(lines, live: "LiveProse | None" = None) -> tuple:
    """把 SSE 行流里的 delta 正文累加出来 —— 累加结果 = 非流式接口的 message.content。

    只认 `data:` 开头的行；`data: [DONE]` 结束；其余 json.loads 后取
    `choices[0].delta.content`（没有该键就跳过 —— role 帧、心跳帧、usage 帧都走这里）。
    返回 (整段文本, 是否见到 [DONE])。

    ★ 保命②：**中途断流**时把已收到的照样返回（主流程会拿它试解析，解析不出来才退回
      一次性调用）；开局就断（一个字符都没有）则原样抛出，由保命① 接住。
    """
    chunks: list = []
    done = False
    try:
        for raw in lines:
            line = raw.strip()
            if not line.startswith("data:"):
                continue                   # 空行 / ": ping" / event: 之类，不是正文
            payload = line[5:].strip()
            if payload == "[DONE]":
                done = True
                break
            try:
                obj = json.loads(payload)
            except ValueError:
                continue                   # 半行/心跳帧：跳过，正文照收
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            text = delta.get("content")
            if not text or not isinstance(text, str):
                continue
            chunks.append(text)
            if live is not None:
                try:
                    live.feed(text)
                except Exception as e:     # 写「正在写」失败：不吐字了，**正文照收**
                    print(f"⚠️ 写「正在写」文件失败（{type(e).__name__}）—— 停止吐字，正文照收",
                          file=sys.stderr)
                    live = None
    except Exception as e:
        if not chunks:
            raise
        print(f"⚠️ 流式读到一半断开（{type(e).__name__}: {str(e)[:80]}）—— 用已收到的内容试解析",
              file=sys.stderr)
    return "".join(chunks), done


def call_model(prompt: str, max_tokens: int = 12000, live: "LiveProse | None" = None) -> str:
    """调模型拿整段输出。

    `live` 不为 None → 走**流式**，边收边把正文喂给它（只影响显示）；
    返回值与原来**完全一样**：各 delta.content 拼起来的整段文本
    （= 非流式接口的 message.content），后面 parse_blocks 那一套一个字不改。
    """
    body = {"model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False}}
    if live is None:                           # 今天的老路：一次性调用（行为一字不改）
        req = urllib.request.Request(MODEL_BASE + "/chat/completions",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=1800) as r:
            return json.load(r)["choices"][0]["message"]["content"]
    body["stream"] = True
    req = urllib.request.Request(MODEL_BASE + "/chat/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1800) as r:
            text, _done = read_stream_text(_read_lines(r), live)
        return text
    finally:
        try:
            live.finish()
        except Exception:                      # 收尾失败不该掩盖正文
            pass


def parse_blocks(text: str) -> dict:
    """从模型输出里抠出 JSON（容忍代码块围栏、前后多余解释）。"""
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("输出里找不到 JSON")
    return json.loads(s[i:j + 1])


def _parses(text) -> bool:
    """收到的内容能不能按 JSON 拆出各段（流式中途断流时的第一次判断就靠它）。"""
    try:
        parse_blocks(text)
        return True
    except Exception:                                # noqa: BLE001
        return False


def call_model_resilient(prompt: str, pkg: Path, total: int) -> str:
    """★ 主流程调模型的唯一入口：能流式就流式，出事就退回**今天的一次性调用**。

    四道保命里的前三道都在这里（第四道：`_正在写.txt` 由 main 的 finally 删）：
      ① 流式**开头**失败（连不上 / 非 200 / 抛异常）→ 退回一次性调用；
      ② 流式**中途断**（没等到 [DONE]，收到的拼不成 JSON）→ 退回一次性调用；
      ③ 一次性也失败 → 异常抛给调用方（main 沿用今天的告警 + 跳过 AI 撰写，不让链路断）。
    """
    live = None
    try:
        live = LiveProse(open_live_sink(pkg), total=total)
    except OSError as e:                       # 写不了就不流式 —— 不影响正文
        print(f"⚠️ 建不了「正在写」文件（{type(e).__name__}: {str(e)[:80]}）—— 本次不流式",
              file=sys.stderr)
        live = None
    if live is not None:
        try:
            out = call_model(prompt, live=live)
            if _parses(out):
                return out
            print("⚠️ 流式结果解析不出来（可能中途断流）—— 退回一次性调用", file=sys.stderr)
        except Exception as e:                 # noqa: BLE001
            print(f"⚠️ 流式调模型失败（{type(e).__name__}: {str(e)[:80]}）—— 退回一次性调用",
                  file=sys.stderr)
    return call_model(prompt)                  # ← 今天的老行为


def main() -> int:
    ap = argparse.ArgumentParser(description="调本机模型写判断类章节（21 段）")
    ap.add_argument("--package", default=".")
    ap.add_argument("--only", default=None, help="只写点名的单元，逗号分隔")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    pkg = Path(args.package).resolve()
    try:
        return _write_sections(pkg, args)
    finally:
        # ★ 保命④：收工**一定要删**「正在写」—— 留着会让页面以为"还在写"（陈旧正文更误导）。
        live_file(pkg).unlink(missing_ok=True)


def _leased_call(fn, job="soh"):
    """报告任务的 35B 租约：同一时刻只允许一份报告写 AI（Agent 不抢）。"""
    try:
        import report_lease as L
    except ImportError:
        # 目录整理后 report_lease 在 <root>/app；任务包可能被拷到共享目录，
        # 不能靠 parent.parent 猜。优先 BATTERYLAB_ROOT，其次仓库根，最后旧默认。
        _here = Path(__file__).resolve()
        _root = Path(os.environ.get("BATTERYLAB_ROOT") or "")
        _cands = []
        if str(_root):
            _cands += [_root / "app", _root]
        _cands += [_here.parents[1] / "app", _here.parents[1],
                   Path.home() / "batterylab" / "app", Path.home() / "batterylab"]
        for p in _cands:
            if p.is_dir() and str(p) not in sys.path:
                sys.path.append(str(p))      # append：不遮住同名的本地模块
        import report_lease as L
    lease = L.acquire("neware", job,
                      wait_s=float(os.environ.get("REPORT_LEASE_WAIT_S", "3600")))
    try:
        return fn()
    finally:
        L.release(lease)


def _write_sections(pkg: Path, args) -> int:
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

    # ★ 上一轮的失败标记不能留到这一轮：这一轮若成功、旧标记还在，读的人会以为这次也失败了
    #   （"从结果上看不出来"正是本项目最贵的一类错）。归档目录 _stale_ai/ 保留作历史。
    (pkg / AI_FAILED_NAME).unlink(missing_ok=True)

    try:
        out = _leased_call(lambda: call_model_resilient(prompt, pkg, len(todo)),
                           job=pkg.name)
    except Exception as e:                       # 模型不可用不该让整条链断掉（保命③）
        if type(e).__name__ == "LeaseBusy":
            print(f"❌ 35B 报告租约等待失败：{e}", file=sys.stderr)
            invalidate_ai_paragraphs(pkg, AI_BLOCKS, "租约等待失败")
            return 2
        print(f"⚠️ 调模型失败（{type(e).__name__}: {str(e)[:120]}）—— 跳过 AI 撰写，"
              "报告将只有程序段", file=sys.stderr)
        if "404" in str(e) or "Not Found" in str(e):
            print(f"   ↳ 多半是**模型名对不上**：服务端在服务 {_served or '（问不到）'}，"
                  f"而本脚本请求的是 {MODEL}。"
                  f"改法：设 MODEL_NAME，或看 模型运维/模型切换.sh（启动脚本里挂别名）。",
                  file=sys.stderr)
        # ★ 关键：失败时**不许**把上一轮的 AI 段留在包里（见 invalidate_ai_paragraphs）
        invalidate_ai_paragraphs(pkg, AI_BLOCKS, f"调模型失败：{type(e).__name__}")
        return 0
    try:
        blocks = parse_blocks(out)
    except Exception as e:
        print(f"⚠️ 解析模型输出失败：{str(e)[:120]}（原样存 /tmp/ai_raw.txt 供排查）", file=sys.stderr)
        try:
            Path("/tmp/ai_raw.txt").write_text(out, encoding="utf-8")
        except OSError as _we:
            # 盒子（Linux）上这行一定能写；Windows 本地没有 /tmp 时也不能因此**跳过**
            # 下面的作废动作 —— 否则旧 AI 段就悄悄留在包里了。
            print(f"   （原始输出没存下来：{type(_we).__name__}）", file=sys.stderr)
        invalidate_ai_paragraphs(pkg, AI_BLOCKS, "模型输出解析失败")
        return 0
    got = {k: v for k, v in blocks.items() if k in todo}
    # ★ 模型漏返回的段同样危险：`--keep-paragraphs` 会让上一轮的旧段留在包里，而
    #   split_batch 只校验它**收到**的段 ⇒ 旧判断静悄悄冒充这一轮。这里点名作废它们。
    missing = [b for b in todo if b not in got]
    if missing:
        print(f"⚠️ 模型没有返回 {len(missing)} 段：{'、'.join(missing)}"
              "（旧段落会被移走，让缺段显式暴露）", file=sys.stderr)
        invalidate_ai_paragraphs(pkg, missing, "模型没有返回这些段落")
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
            # ★ 不合格的 AI 段**不能留在包里**：render 只认"文件在不在"，
            #   留着它就会把没过校验的正文（甚至上一轮的旧判断）装进这一轮的新数据。
            #   只移坏块（解析不出坏块时说明 split_batch 本身异常，整批 todo 都不可信），
            #   其它这轮新写、且过了校验的段照留。
            bad_bids = [bid for bid, _msg in bad]
            invalidate_ai_paragraphs(pkg, bad_bids or todo, "最终校验未过")
            print("⚠️ 仍有不合格段落（已尽力）：不合格的 AI 段已移出任务包 —— "
                  "渲染时会按「段落文件缺失」当场失败，不会拿旧 AI 段充数", file=sys.stderr)
            return 0
        repair = {bid: [msg.strip()] for bid, msg in bad}
        print(f"  ↻ {len(repair)} 段未过自动校验 → 已自动回灌重写：{'、'.join(repair)}")
        try:
            # ★ 回灌重写这次调用也走**同样两条路**（能流式就流式、失败退回一次性）
            out2 = _leased_call(lambda: call_model_resilient(
                build_prompt(pkg, list(repair), repair), pkg, len(repair)), job=pkg.name)
            got2 = {k: v for k, v in parse_blocks(out2).items() if k in repair}
            got.update(got2)
            batch.write_text(json.dumps(got, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            # 重写没成功 ⇒ 这几段仍是**没过校验**的正文，必须移出包（其余段照留）。
            if type(e).__name__ == "LeaseBusy":
                print(f"❌ 重写时 35B 报告租约等待失败：{e}", file=sys.stderr)
                invalidate_ai_paragraphs(pkg, repair, "重写时租约等待失败")
                return 2
            print(f"⚠️ 重写调用失败：{str(e)[:120]}", file=sys.stderr)
            invalidate_ai_paragraphs(pkg, repair, f"重写调用失败：{type(e).__name__}")
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
