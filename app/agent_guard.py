#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 输出护栏：**退化重复**判定 + **回答数字溯源**（只观察）。

第一部分（退化重复，原样保留）：
★ 为什么单独一个文件：这是"判据"，不是传输。它被 `agent_client`（流式接收时挡正文）
  与体检/评测（判断模型当前是不是处于退化状态）两边用到，只该有**一处定义**。
★ 向后兼容：`agent_client` 重新导出 `_DEGEN_PREFIX_CHARS` / `_is_punct` / `_degenerate_prefix`，
  所以 `agent_client._degenerate_prefix(...)` 照旧可用（`selftest_ui_ai` 就是这么用的）。
★ 判据本身（阈值 12、只认 Unicode 的 P*/S*）是从原实现原样搬过来的 —— 改它会改变
  "什么算退化"这个口径，那时候要连 `agent_health` 的同口径判据一起改。

第二部分（领域 Guard，批 3）：`claim_numbers` / `verify_answer` 判断回答里的数字能否
在本轮问题或工具输出里找到。它**只产出 violations，不改回答文字、不阻断回答**，结论由
`/ai/ask` 放进 `done.guard` 并落到 trace，供人回看。

★ 第一版已知误报边界（只观察，不拦截，所以先如实记下来）：
  · 模型自己算出来的差值/百分比（如两个工具数相减得到的 3.2%）不在工具原文里 → 会报；
  · 单位换算（工具给 0.8332、回答写 83.32%）→ 会报；
  · 取整/四舍五入（工具给 83.316、回答写 83.32%）→ 非百分数按 round(v,6) 精确比，会报；
  · 工具没有回显的计数（如工具只返回 4 条记录、回答写"共 4 条"）→ 会报；
  · 中文数字（"四圈"）不提取；区间/算式里的减号可能被当成负数或通道号，暂不区分。
"""
import json
import re
import unicodedata

# 退化输出的"开头护栏"：模型偶尔会重复同一个 token（真机见过一长串感叹号）直到
# max_tokens 熔断。即使上限把总时长压到 ~22 秒，那 1024 个字符也不该送到页面上。
# 规则：开头连续 **12 个非空白字符全是标点/符号** 就判退化；正常回答（含中文/
# 字母/数字）第一句就带非标点，不会被误伤。只在"还没确认正常"的开头缓冲。
_DEGEN_PREFIX_CHARS = 12


def _is_punct(ch: str) -> bool:
    """标点/符号（Unicode 的 P* / S*）；中文、字母、数字都不算。"""
    cat = unicodedata.category(ch)
    return cat.startswith("P") or cat.startswith("S")


def _degenerate_prefix(text: str) -> bool:
    """开头足够长且全是标点/符号 → 判为退化重复（如 '！！！！…'）。"""
    s = "".join(ch for ch in str(text or "") if not ch.isspace())
    if len(s) < _DEGEN_PREFIX_CHARS:
        return False
    return all(_is_punct(ch) for ch in s[:_DEGEN_PREFIX_CHARS])


# ============================================================================
# 领域 Guard（批 3）：回答数字溯源 —— 只判定，不改文字、不阻断
# ============================================================================
# 归一：全角百分号 → 半角；千分位逗号只在"数字,三位数字"之间去掉（别把列表
# "83.3, 84.0" 粘成一个数）。
_FULLWIDTH_PCT = str.maketrans({"％": "%"})
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")

# 先屏蔽"长得像数字、但不是指标"的东西，再提取数字。顺序有讲究：
#   · 日期先于年份/通道：2026-12-09 整段屏蔽后，里面的 2026、12、09 都不再出现；
#   · dataset_id 先于通道：ID 里可能带 `-数字`，整段吃掉更稳；
#   · `10-1`（短通道名）与 `27-188-10-1`（全名）都要屏蔽 —— 计划里的
#     `\d+-\d+-\d+` 只覆盖全名，这里放宽成 2~4 段数字，避免短通道误报；
#   · `(?<![\d.])` / `(?!\d)` 防止从一个小数/长数字中间截一段来屏蔽。
_MASK_PATTERNS = (
    re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"),                    # 日期
    re.compile(r"(?<!\d)\d{2}:\d{2}(?::\d{2})?(?!\d)"),               # 时间
    re.compile(r"testid=\s*\d+"),                                     # 测试号
    re.compile(r'''dataset_id=[^\s｜，。；、）)】」』"']+'''),           # 数据集标识
    re.compile(r"第\s*\d+\s*圈"),                                     # 圈号（标识，不是指标）
    re.compile(r"(?<![\d.])\d+(?:-\d+){1,3}(?!\d)"),                  # 10-1 / 27-188-10-1
    re.compile(r"(?<!\d)20\d{2}(?!\d)"),                              # 年份
)

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?%?")

_RAW_LIMIT = 20          # violations 里不带过长原文（只留能定位的短串）


def _short(raw: str) -> str:
    return str(raw or "")[:_RAW_LIMIT]


def claim_numbers(text) -> list[dict]:
    """提取一段文字里的**主张数字**：[{value: float, is_pct: bool, raw: str}]。

    先做归一/屏蔽（见 `_MASK_PATTERNS`），再抓 `-?\\d+(?:\\.\\d+)?%?`。
    `raw` 是归一后的原样短串（≤20 字），用于把 violation 指回回答里的位置。
    """
    s = str(text or "").translate(_FULLWIDTH_PCT)
    s = _THOUSANDS_RE.sub("", s)
    for pattern in _MASK_PATTERNS:
        s = pattern.sub(" ", s)
    claims: list[dict] = []
    for match in _NUMBER_RE.finditer(s):
        raw = match.group(0)
        is_pct = raw.endswith("%")
        core = raw[:-1] if is_pct else raw
        try:
            value = float(core)
        except ValueError:            # 理论上不会发生；真坏了就跳过，不炸
            continue
        claims.append({"value": value, "is_pct": is_pct, "raw": _short(raw)})
    return claims


def _as_text(output) -> str:
    """工具返回统一成文本（与 agent_trace 的口径一致；dict/list 用 JSON）。"""
    if isinstance(output, str):
        return output
    if isinstance(output, (dict, list)):
        try:
            return json.dumps(output, ensure_ascii=False)
        except (TypeError, ValueError):
            return ""
    if output is None:
        return ""
    return str(output)


def _same_number(claim: dict, allowed: dict) -> bool:
    """百分数 ±0.5 容差；非百分数归一后精确相等（round(v, 6)）。

    ★ 百分数只跟百分数比、非百分数只跟非百分数比：否则工具里一个相邻的普通数字
      就能"顺带"把编造的百分数放过去。单位换算（0.8332 vs 83.32%）因此会报，
      见模块头的误报边界。
    """
    if claim["is_pct"] != allowed["is_pct"]:
        return False
    if claim["is_pct"]:
        return abs(claim["value"] - allowed["value"]) <= 0.5 + 1e-9
    return round(claim["value"], 6) == round(allowed["value"], 6)


def verify_answer(question, answer, tool_outputs, tools_used) -> dict:
    """核对回答里的数字：允许集 = 问题里的数字 + 本轮所有工具输出文本里的数字。

    返回 `{checked: int, violations: list}`：
      · 问题/工具输出是**原文**；这里只提取数字，不修改回答；
      · `tools_used == 0` 且答案有数字 → 每个数字一条
        `{value, raw, reason: "no_tool_call_with_numbers"}`（没查数据就不该有数）；
      · 否则逐个未命中 → `{value, raw, reason: "unverified_number"}`。
    ★ 只判定、不改文字、不阻断；`raw` 截到 20 字以内。
    """
    claims = claim_numbers(answer)
    if not claims:
        return {"checked": 0, "violations": []}
    if int(tools_used or 0) == 0:
        # 零工具调用：答案里每个数字都是"没有来源"的，不再逐个数去问题里找。
        return {"checked": len(claims),
                "violations": [{"value": c["value"], "raw": c["raw"],
                                "reason": "no_tool_call_with_numbers"}
                               for c in claims]}
    allowed = claim_numbers(question)
    if tool_outputs is None:
        outputs = []
    elif isinstance(tool_outputs, (list, tuple)):
        outputs = tool_outputs
    else:
        outputs = [tool_outputs]
    for output in outputs:
        allowed.extend(claim_numbers(_as_text(output)))
    violations = []
    for claim in claims:
        if not any(_same_number(claim, item) for item in allowed):
            violations.append({"value": claim["value"], "raw": claim["raw"],
                               "reason": "unverified_number"})
    return {"checked": len(claims), "violations": violations}
