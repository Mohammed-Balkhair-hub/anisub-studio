"""Rough token counting without a tokenizer (good enough for a cost estimate)."""

from __future__ import annotations

import math
import re


def _span(first: int, last: int) -> str:
    return f"{chr(first)}-{chr(last)}"


# Kana, CJK ideographs, Hangul, full-width forms: roughly one token per character.
_CJK_RE = re.compile(
    "[" + _span(0x3040, 0x30FF) + _span(0x3400, 0x9FFF) + _span(0xAC00, 0xD7AF)
    + _span(0xFF00, 0xFFEF) + "]"
)
# Cyrillic, Hebrew, Arabic: denser than Latin text.
_DENSE_RE = re.compile("[" + _span(0x0400, 0x04FF) + _span(0x0590, 0x06FF) + _span(0x0750, 0x077F) + "]")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    dense = len(_DENSE_RE.findall(text))
    rest = len(text) - cjk - dense
    return math.ceil(cjk * 1.1 + dense / 2.2 + rest / 3.8)
