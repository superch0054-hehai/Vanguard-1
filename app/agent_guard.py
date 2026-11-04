#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 输出护栏：**退化重复**（模型卡在同一个 token 上）的判定。

★ 为什么单独一个文件：这是"判据"，不是传输。它被 `agent_client`（流式接收时挡正文）
  与体检/评测（判断模型当前是不是处于退化状态）两边用到，只该有**一处定义**。
★ 向后兼容：`agent_client` 重新导出 `_DEGEN_PREFIX_CHARS` / `_is_punct` / `_degenerate_prefix`，
  所以 `agent_client._degenerate_prefix(...)` 照旧可用（`selftest_ui_ai` 就是这么用的）。
★ 判据本身（阈值 12、只认 Unicode 的 P*/S*）是从原实现原样搬过来的 —— 改它会改变
  "什么算退化"这个口径，那时候要连 `agent_health` 的同口径判据一起改。
"""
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
