"""Protect ASS override tags from the LLM and put them back afterwards.

``{\\pos(320,40)}Hello{\\i1} there\\Nfriend`` is sent to the model as
``Hello[[TAG_1]] there[[TAG_2]]friend``; the leading block never leaves the machine.
After translation every ``[[TAG_n]]`` is swapped back for the original code, so
positioning, italics, karaoke timing and line breaks survive untouched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# An override block {...}, or one of the inline escapes \N (hard break), \n (soft break),
# \h (hard space).
TOKEN_RE = re.compile(r"\{[^{}]*\}|\\[Nnh]")
_BLOCK_RE = re.compile(r"\{[^{}]*\}")
_LEADING_RE = re.compile(r"^(?:\s*\{[^{}]*\})+\s*")
_TRAILING_RE = re.compile(r"(?:\s*\{[^{}]*\})+\s*$")
_DRAWING_RE = re.compile(r"\\p[1-9]")
_KARAOKE_RE = re.compile(r"\\(?:kf|ko|k|K)\d")
# Tolerant placeholder matcher: models sometimes add spaces, change case, or use
# Arabic-Indic digits / lookalike brackets.
_PLACEHOLDER_RE = re.compile(
    r"[\[［]{2}\s*TAG[\s_\-]*([0-9٠-٩۰-۹]+)\s*[\]］]{2}", re.IGNORECASE
)
_DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def is_drawing(text: str) -> bool:
    """True for vector-drawing lines ({\\p1}m 0 0 l 10 0 ...): shapes, not dialogue."""
    return any(_DRAWING_RE.search(block) for block in _BLOCK_RE.findall(text))


def is_karaoke(text: str) -> bool:
    """True for syllable-timed karaoke lines, whose timing cannot survive translation."""
    return any(_KARAOKE_RE.search(block) for block in _BLOCK_RE.findall(text))


def plain_text(text: str) -> str:
    """Human-readable text of an event: no override blocks, breaks become spaces."""
    text = _BLOCK_RE.sub("", text)
    text = text.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
    return re.sub(r"\s+", " ", text).strip()


def placeholder(n: int) -> str:
    return f"[[TAG_{n}]]"


@dataclass
class Protected:
    text: str                                  # what the model sees
    tags: list[str] = field(default_factory=list)   # tags[n-1] is the code behind [[TAG_n]]
    prefix: str = ""                           # leading override blocks, kept locally
    suffix: str = ""                           # trailing override blocks, kept locally


def protect(text: str) -> Protected:
    prefix = suffix = ""
    lead = _LEADING_RE.match(text)
    if lead:
        prefix, text = lead.group(0), text[lead.end():]
    trail = _TRAILING_RE.search(text)
    if trail:
        suffix, text = trail.group(0), text[: trail.start()]

    tags: list[str] = []

    def _swap(match: re.Match) -> str:
        tags.append(match.group(0))
        return placeholder(len(tags))

    return Protected(TOKEN_RE.sub(_swap, text), tags, prefix, suffix)


def restore_body(protected: Protected, translated: str) -> str:
    """The translated line with its inner codes back in place (no leading/trailing blocks)."""
    used: set[int] = set()

    def _swap(match: re.Match) -> str:
        n = int(match.group(1).translate(_DIGIT_MAP))
        if 1 <= n <= len(protected.tags) and n not in used:
            used.add(n)
            return protected.tags[n - 1]
        return ""  # unknown or duplicated placeholder: drop it rather than show it on screen

    body = _PLACEHOLDER_RE.sub(_swap, translated.strip())
    body = body.replace("\r", "").replace("\n", "\\N")  # a raw newline means a line break

    # Override blocks the model lost still matter (colour, italics, position): re-apply them
    # at the start of the line. Lost line breaks are simply let go.
    lost = [
        tag for i, tag in enumerate(protected.tags, start=1)
        if i not in used and tag.startswith("{")
    ]
    return "".join(lost) + body


def restore(protected: Protected, translated: str) -> str:
    """Rebuild an ASS event text from the model's translation of ``protected.text``."""
    return protected.prefix + restore_body(protected, translated) + protected.suffix


def missing_placeholders(protected: Protected, translated: str) -> list[int]:
    seen = {int(m.group(1).translate(_DIGIT_MAP)) for m in _PLACEHOLDER_RE.finditer(translated)}
    return [n for n in range(1, len(protected.tags) + 1) if n not in seen]
