#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设备适配器包。

S1 先放只读闸 `ReadOnlyClient`；214 的实时适配器（S1-8）之后加在这里。
"""

from __future__ import annotations

def __getattr__(name):
    if name in {"READONLY_COMMANDS", "ReadOnlyClient"}:
        from . import readonly
        return getattr(readonly, name)
    raise AttributeError(name)

__all__ = ["READONLY_COMMANDS", "ReadOnlyClient"]
