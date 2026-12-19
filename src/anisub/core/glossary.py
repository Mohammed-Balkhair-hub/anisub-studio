"""Series glossary: keep names, attacks and ranks spelled identically in every episode."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import languages, paths
from .llm import Provider, complete_with_retry

MAX_SCAN_CHARS = 60_000   # roughly one full episode of dialogue


@dataclass
class Glossary:
    title: str = ""
    entries: list[tuple[str, str]] = field(default_factory=list)

    def cleaned(self) -> list[tuple[str, str]]:
        seen: set[str] = set()
        result = []
        for original, target in self.entries:
            original, target = original.strip(), target.strip()
            if original and target and original.lower() not in seen:
                seen.add(original.lower())
                result.append((original, target))
        return result

    def hash(self) -> str:
        """Stable fingerprint; part of the translation cache key."""
        payload = json.dumps(
            {"title": self.title.strip(), "entries": sorted(self.cleaned())},
            ensure_ascii=False, sort_keys=True,
        )
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]

    def to_prompt(self) -> str:
        return "\n".join(f"{original} → {target}" for original, target in self.cleaned())

    def merge(self, new_entries: list[tuple[str, str]]) -> int:
        """Add entries that are not present yet (existing spellings win). Returns the count added."""
        known = {original.strip().lower() for original, _ in self.entries}
        added = 0
        for original, target in new_entries:
            if original.strip() and original.strip().lower() not in known:
                self.entries.append((original.strip(), target.strip()))
                known.add(original.strip().lower())
                added += 1
        return added

    # ------------------------------------------------------------- persistence

    def to_dict(self) -> dict:
        return {"title": self.title, "entries": [list(pair) for pair in self.entries]}

    @classmethod
    def from_dict(cls, data: dict) -> "Glossary":
        entries = [
            (str(pair[0]), str(pair[1]))
            for pair in data.get("entries", [])
            if isinstance(pair, (list, tuple)) and len(pair) >= 2
        ]
        return cls(str(data.get("title", "")), entries)


def _slug(title: str) -> str:
    slug = re.sub(r"[^\w\-]+", "-", title.strip().lower(), flags=re.UNICODE).strip("-")
    return slug or "default"


def glossary_path(title: str, target_lang: str) -> Path:
    return paths.glossaries_dir() / f"{_slug(title)}.{target_lang}.json"


def save(glossary: Glossary, target_lang: str) -> Path:
    path = glossary_path(glossary.title, target_lang)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(glossary.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def load(title: str, target_lang: str) -> Glossary | None:
    path = glossary_path(title, target_lang)
    try:
        return Glossary.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------- auto-generation


def _scan_system_prompt(source_lang: str, target_lang: str, title: str) -> str:
    target = languages.get(target_lang)
    arabic = target.key == "ar"
    how = (
        "transliterate names and techniques by sound into Arabic script"
        if arabic else
        f"keep names and techniques in their usual romanised {target.english} spelling"
    )
    example = (
        '[{"original": "Naruto", "target": "ناروتو"}]'
        if arabic else '[{"original": "Hokage", "target": "Hokage"}]'
    )
    intro = "You prepare terminology glossaries for anime subtitle translators."
    if title:
        intro += f' The series is "{title}".'
    if source_lang != languages.AUTO:
        intro += f" The dialogue is in {languages.get(source_lang).english}."
    return (
        intro
        + "\n\nFrom the dialogue you are given, list the proper nouns and series-specific "
        "terms a translator must spell consistently: character names (given and family "
        "names), nicknames, places, organisations, attack and technique names, weapons, "
        "ranks, titles and invented words. Skip ordinary vocabulary, honorifics on their own "
        "and anything that appears only as a common noun.\n\n"
        f"For each term give the form to use in {target.english} subtitles: {how} (do not "
        "translate their dictionary meaning); translate ranks and titles only when an "
        "established natural equivalent exists.\n\n"
        "Reply with only a JSON array, most frequent terms first, at most 80 items:\n"
        + example
    )


def parse_scan(raw: str) -> list[tuple[str, str]]:
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw.strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("["), text.rfind("]")
        if not 0 <= start < end:
            raise ValueError("The model did not return a glossary.") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            raise ValueError("The model did not return a glossary.") from None
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if lists else []
    entries: list[tuple[str, str]] = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict):
            original = str(item.get("original", "")).strip()
            target = str(item.get("target", item.get("translation", ""))).strip()
            if original and target:
                entries.append((original, target))
    return entries


def scan_episode(
    provider: Provider,
    lines: list[str],
    source_lang: str,
    target_lang: str,
    title: str = "",
    cancel: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> list[tuple[str, str]]:
    """Ask the LLM for recurring names and terms in one episode's dialogue."""
    text, size = [], 0
    for line in lines:
        if size + len(line) > MAX_SCAN_CHARS:
            if log:
                log(f"Glossary scan: using the first {len(text)} of {len(lines)} lines.")
            break
        text.append(line)
        size += len(line) + 1
    raw = complete_with_retry(
        provider, _scan_system_prompt(source_lang, target_lang, title.strip()),
        "DIALOGUE:\n" + "\n".join(text), cancel=cancel, log=log,
    )
    return parse_scan(raw)
