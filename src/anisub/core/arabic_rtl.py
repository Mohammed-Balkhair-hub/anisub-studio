"""Make Arabic ASS subtitles render correctly in libass players (VLC, IINA, mpv) and VSFilter.

Three problems are solved here:

* **Punctuation flipping.** libass lays every line out left-to-right unless the style
  encoding is -1, so a trailing ``!`` or ``...`` in an Arabic sentence lands on the wrong
  side. Each visual line is wrapped in RIGHT-TO-LEFT EMBEDDING … POP DIRECTIONAL FORMATTING
  (U+202B … U+202C), with a RIGHT-TO-LEFT MARK (U+200F) pinned after trailing punctuation.
  Renderers strip these invisible characters after bidi resolution.
* **Charset.** Styles get ``Encoding = 178`` (ARABIC_CHARSET) and the file is saved as
  UTF-8 with a BOM, which is what GDI-based renderers on Windows need.
* **Font.** Dialogue styles switch to a font that actually has Arabic glyphs.
"""

from __future__ import annotations

import re
from pathlib import Path

import pysubs2

RLE = chr(0x202B)   # RIGHT-TO-LEFT EMBEDDING
PDF = chr(0x202C)   # POP DIRECTIONAL FORMATTING
RLM = chr(0x200F)   # RIGHT-TO-LEFT MARK
ARABIC_CHARSET = 178

FONT_FALLBACKS = ("Noto Sans Arabic", "Arial", "Segoe UI")
DEFAULT_FONT = "Arial"   # ships with both macOS and Windows and covers Arabic


def _span(first: int, last: int) -> str:
    return f"{chr(first)}-{chr(last)}"


# Arabic, Arabic Supplement, Arabic Extended-A, Presentation Forms A and B.
_ARABIC = (_span(0x0600, 0x06FF) + _span(0x0750, 0x077F) + _span(0x08A0, 0x08FF)
           + _span(0xFB50, 0xFDFF) + _span(0xFE70, 0xFEFC))
_ARABIC_RE = re.compile(f"[{_ARABIC}]")
# Every explicit bidi control: embeddings/overrides, isolates, LRM and RLM.
_CONTROLS_RE = re.compile(
    "[" + _span(0x202A, 0x202E) + _span(0x2066, 0x2069) + chr(0x200E) + chr(0x200F) + "]"
)
_BREAK_RE = re.compile(r"(\\[Nn])")
_BLOCK_RE = re.compile(r"(\{[^{}]*\})")
_SEGMENT_RE = re.compile(r"^((?:\s*\{[^{}]*\})*\s*)(.*?)((?:\s*\{[^{}]*\})*\s*)$", re.DOTALL)
_TRAILING_NEUTRAL_RE = re.compile(r"[!?.,:;…\-–—\"'»«)(\]\[؟،؛~*♪]$")


def has_arabic(text: str) -> bool:
    return bool(_ARABIC_RE.search(text))


def strip_controls(text: str) -> str:
    return _CONTROLS_RE.sub("", text)


def _outside_tags(text: str, fn) -> str:
    """Apply ``fn`` to the parts of ``text`` that are not inside {override blocks}."""
    parts = _BLOCK_RE.split(text)
    return "".join(part if part.startswith("{") and part.endswith("}") else fn(part)
                   for part in parts)


def fix_punctuation(text: str) -> str:
    """Use Arabic question mark / comma / semicolon after Arabic words."""

    def _fix(chunk: str) -> str:
        chunk = re.sub(f"(?<=[{_ARABIC}])(\\s*)\\?", "\\1؟", chunk)
        chunk = re.sub(f"(?<=[{_ARABIC}]),", "،", chunk)
        chunk = re.sub(f"(?<=[{_ARABIC}]);", "؛", chunk)
        return chunk

    return _outside_tags(text, _fix)


def _wrap_segment(segment: str) -> str:
    if not has_arabic(_BLOCK_RE.sub("", segment)):
        return segment
    match = _SEGMENT_RE.match(segment)
    if not match:
        return segment
    lead, body, trail = match.groups()
    if not body:
        return segment
    mark = RLM if _TRAILING_NEUTRAL_RE.search(body) else ""
    return f"{lead}{RLE}{body}{mark}{PDF}{trail}"


def rtl_wrap(text: str) -> str:
    """Wrap every visual line (split at \\N / \\n) of an ASS event text for RTL display."""
    text = strip_controls(text)
    pieces = _BREAK_RE.split(text)
    return "".join(p if _BREAK_RE.fullmatch(p) else _wrap_segment(p) for p in pieces)


def fix_line(text: str) -> str:
    return rtl_wrap(fix_punctuation(text))


def apply_styles(subs: pysubs2.SSAFile, font: str | None, style_names: set[str] | None = None) -> None:
    """Set the Arabic charset on every style and an Arabic-capable font on the used ones."""
    for name, style in subs.styles.items():
        style.encoding = ARABIC_CHARSET
        if font and (style_names is None or name in style_names):
            style.fontname = font


def prepare(subs: pysubs2.SSAFile, translated_indices: set[int], font: str | None = DEFAULT_FONT) -> None:
    """Apply every Arabic fix in place to the translated events of ``subs``."""
    used_styles: set[str] = set()
    for i in translated_indices:
        event = subs[i]
        event.text = fix_line(event.text)
        used_styles.add(event.style)
    apply_styles(subs, font, used_styles)


def save_ass(subs: pysubs2.SSAFile, path: Path) -> None:
    """Write ``subs`` as UTF-8 **with BOM** so every renderer detects the encoding."""
    path = Path(path)
    tmp = path.with_name(path.name + ".part")
    subs.save(str(tmp), encoding="utf-8-sig", format_="ass")
    tmp.replace(path)
