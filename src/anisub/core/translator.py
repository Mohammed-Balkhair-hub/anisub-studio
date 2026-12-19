"""Batching, prompting, validation and checkpointing for subtitle translation."""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from typing import Callable

import pysubs2

from . import languages, tags
from .cache import CacheKey, TranslationCache, batch_hash
from .glossary import Glossary
from .tokens import estimate_tokens
from .llm import Cancelled, LLMError, Provider, Truncated, complete_with_retry

PROMPT_VERSION = "3"   # bump to invalidate cached batches when the prompt changes materially
DEFAULT_BATCH_SIZE = 100
MIN_BATCH_SIZE, MAX_BATCH_SIZE = 80, 120
DEFAULT_CONTEXT_LINES = 8

_HONORIFICS_AR = (
    "-san → سان, -kun → كون, -chan → تشان, -sama → ساما, -dono → دونو, Senpai → سينباي, "
    "Sensei → سينسي, Kouhai → كوهاي, Onii-chan → أوني-تشان, Onee-chan → أونيه-تشان, "
    "Nii-san → ني-سان, Nee-san → نيه-سان, Nakama → ناكاما"
)


# ------------------------------------------------------------------------------ the prompt


def build_system_prompt(source_lang: str, target_lang: str, glossary: Glossary | None = None) -> str:
    target = languages.get(target_lang)
    source = None if source_lang == languages.AUTO else languages.get(source_lang)
    title = (glossary.title.strip() if glossary else "")

    parts: list[str] = []
    parts.append(
        f"You are an expert anime localizer writing {target.english} subtitles for anime fans"
        + (f" of \"{title}\"" if title else "")
        + ". You are not a literal machine translator: you write each line the way a skilled "
        "professional subtitler would, so it sounds natural and expressive in "
        f"{target.english} while staying faithful to the character's voice, emotion and "
        "register. "
        + (f"The source subtitles are in {source.english}."
           if source else "Detect the source language of the subtitles yourself.")
    )

    parts.append(
        "INPUT\n"
        "A JSON object with two keys:\n"
        "- \"context\": the previous lines with their finished translations. Read-only: use "
        "them to keep speakers, grammatical gender, tone and terminology consistent. Never "
        "translate them again.\n"
        "- \"lines\": the lines to translate now, each with an \"id\" and \"text\", sometimes a "
        "\"speaker\"."
    )

    parts.append(
        "OUTPUT\n"
        "Return only a JSON array with exactly one object per input line, in the same order, "
        "reusing the same ids:\n"
        "[{\"id\": 1, \"translated\": \"...\"}, {\"id\": 2, \"translated\": \"...\"}]\n"
        "No markdown fences, no notes, no extra keys. Every input line must come back as "
        "exactly one output line: never merge, split, drop or reorder lines, even when a "
        "sentence runs across several of them. If a line holds nothing translatable (a sound "
        "effect symbol, a lone name already in the target script), return it as it should "
        "appear on screen."
    )

    parts.append(
        "FORMATTING TOKENS\n"
        "Tokens such as [[TAG_1]] stand for subtitle formatting codes (italics, colour, "
        "line breaks). Copy every token of a line into its translation exactly once, "
        "unchanged, at the matching position in the sentence. Never translate, renumber, "
        "add or remove them."
    )

    rules = [
        "Japanese honorifics and iconic anime terms are part of the experience: never "
        "translate them into awkward equivalents and never drop them. Keep them attached to "
        "the name, transliterated naturally.",
        "Character names, Japanese place names and the names of attacks, techniques, weapons "
        "and organisations are transliterated by sound, not translated by dictionary meaning "
        "(\"Rasengan\" stays Rasengan, it does not become \"spiral sphere\"). Spell each one the "
        "same way every time; the glossary and the context lines are the reference.",
        "Keep subtitles readable: about the same length as the source, no explanations in "
        "brackets, no translator notes.",
        "Carry over the delivery: shouting, stutters (\"W-wait!\"), trailing off (\"...\"), "
        "interruptions (\"—\") and emphasis.",
        "Translate on-screen signs concisely and song lyrics with some rhythm.",
    ]
    if target.key == "ar":
        rules = [
            "Write natural, expressive Modern Standard Arabic (فصحى) of the kind anime fans "
            "enjoy: vivid and emotional, never stiff like a news bulletin, and never a "
            "regional dialect.",
            "Get grammatical gender right. Verbs, pronouns and adjectives must agree with the "
            "gender of the speaker and of the person addressed (أنتَ / أنتِ, قال / قالت, "
            "ذاهب / ذاهبة). Work it out from the speaker field, the names and the context "
            "lines. When it truly cannot be known, choose wording that avoids the issue.",
            f"Transliterate honorifics into Arabic script: {_HONORIFICS_AR}.",
            "Write names, places and technique names in Arabic script by sound.",
            "Use Arabic punctuation (؟ ، ؛). Do not add full diacritics (تشكيل); use a single "
            "mark only where a word would otherwise be misread.",
        ] + rules
    else:
        rules = [
            "Keep honorifics in their familiar romanised form (-san, -kun, -chan, -sama, "
            "Senpai, Sensei, Onii-chan, Nakama).",
        ] + rules
    parts.append("LOCALIZATION RULES\n" + "\n".join(f"- {rule}" for rule in rules))

    if glossary and glossary.entries:
        parts.append(
            "SERIES GLOSSARY\n"
            "Whenever a term on the left appears, write it exactly as shown on the right:\n"
            + glossary.to_prompt()
        )
    return "\n\n".join(parts)


# -------------------------------------------------------------------------------- the units


@dataclass
class Unit:
    """One thing to translate; maps to one or more identical subtitle events."""

    id: int                               # 1-based, stable for a given track
    event_indices: list[int]
    protected: tags.Protected
    start: int                            # ms
    end: int                              # ms
    speaker: str = ""
    translated: str | None = None         # model output for ``protected.text``

    @property
    def source(self) -> str:
        return self.protected.text


@dataclass
class TrackStats:
    lines: int = 0      # subtitle events that will be translated
    chars: int = 0
    units: int = 0      # distinct lines sent to the model
    tokens: int = 0     # estimated source tokens


def is_translatable(event: pysubs2.SSAEvent) -> bool:
    if event.is_comment or not event.text.strip():
        return False
    if tags.is_drawing(event.text) or tags.is_karaoke(event.text):
        return False
    return bool(tags.plain_text(event.text))


def build_units(subs: pysubs2.SSAFile) -> list[Unit]:
    """Turn a subtitle file into translation units, in playback order.

    Consecutive events with identical visible text (layered typesetting, frame-by-frame
    signs) collapse into one unit, so they are translated once and identically.
    """
    order = sorted(
        (i for i, ev in enumerate(subs) if is_translatable(ev)),
        key=lambda i: (subs[i].start, subs[i].end, i),
    )
    units: list[Unit] = []
    previous_plain = None
    for i in order:
        event = subs[i]
        protected = tags.protect(event.text)
        plain = tags.plain_text(event.text)
        if units and plain == previous_plain and protected.text == units[-1].protected.text:
            units[-1].event_indices.append(i)
            units[-1].end = max(units[-1].end, event.end)
            continue
        units.append(Unit(len(units) + 1, [i], protected, event.start, event.end,
                          (event.name or "").strip()))
        previous_plain = plain
    return units


def track_stats(units: list[Unit]) -> TrackStats:
    return TrackStats(
        lines=sum(len(u.event_indices) for u in units),
        chars=sum(len(u.source) for u in units),
        units=len(units),
        tokens=sum(estimate_tokens(u.source) for u in units),
    )


def make_batches(units: list[Unit], size: int) -> list[list[Unit]]:
    size = max(1, size)
    batches = [units[i:i + size] for i in range(0, len(units), size)]
    # Avoid a tiny final batch with almost no context of its own.
    if len(batches) > 1 and len(batches[-1]) < size // 5:
        batches[-2].extend(batches.pop())
    return batches


# ------------------------------------------------------------------------ response parsing

_FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def _load_json(raw: str):
    text = _FENCE_RE.sub("", raw.strip()).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Pull the outermost array (or object) out of any surrounding chatter.
    for opener, closer in (("[", "]"), ("{", "}")):
        start, end = text.find(opener), text.rfind(closer)
        if 0 <= start < end:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("reply is not valid JSON")


def parse_response(raw: str, expected_ids: list[int]) -> dict[int, str]:
    """Validate the model's reply. Raises ValueError when it does not match the batch."""
    data = _load_json(raw)
    if isinstance(data, dict):
        # Some models wrap the array: {"translations": [...]} / {"lines": [...]}.
        arrays = [v for v in data.values() if isinstance(v, list)]
        if len(arrays) != 1:
            raise ValueError("reply is a JSON object, expected an array")
        data = arrays[0]
    if not isinstance(data, list):
        raise ValueError("reply is not a JSON array")
    if len(data) != len(expected_ids):
        raise ValueError(f"expected {len(expected_ids)} lines, got {len(data)}")

    result: dict[int, str] = {}
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("array items must be objects")
        text = item.get("translated", item.get("translation", item.get("text")))
        try:
            line_id = int(item.get("id"))
        except (TypeError, ValueError):
            raise ValueError("an item has no numeric id") from None
        if not isinstance(text, str):
            raise ValueError(f"line {line_id} has no translated text")
        result[line_id] = text
    if set(result) != set(expected_ids):
        raise ValueError("the ids in the reply do not match the ids that were sent")
    return result


# ---------------------------------------------------------------------------- the translator


@dataclass
class Translator:
    provider: Provider
    system_prompt: str
    cache: TranslationCache | None = None
    key: CacheKey | None = None
    batch_size: int = DEFAULT_BATCH_SIZE
    context_lines: int = DEFAULT_CONTEXT_LINES
    cancel: threading.Event | None = None
    on_progress: Callable[[int, int], None] | None = None     # (units done, units total)
    log: Callable[[str], None] = field(default=lambda msg: None)
    api_calls: int = 0
    cached_batches: int = 0

    def _salt(self) -> str:
        return f"{PROMPT_VERSION}|{self.context_lines}"

    def _user_message(self, batch: list[Unit], context: list[Unit], note: str = "") -> str:
        payload = {
            "context": [
                {"original": u.source, "translated": u.translated}
                for u in context if u.translated
            ],
            "lines": [
                {"id": n, "text": u.source, **({"speaker": u.speaker} if u.speaker else {})}
                for n, u in enumerate(batch, start=1)
            ],
        }
        message = json.dumps(payload, ensure_ascii=False)
        message += (
            f"\n\nTranslate the {len(batch)} entries of \"lines\". Reply with a JSON array of "
            f"exactly {len(batch)} objects, ids 1 to {len(batch)}."
        )
        if note:
            message += f"\nYour previous reply was rejected: {note}. Follow the format exactly."
        return message

    def _translate(self, batch: list[Unit], context: list[Unit], depth: int = 0) -> list[str]:
        """Translate one batch; on repeated failure split it in half and recurse."""
        ids = list(range(1, len(batch) + 1))
        note = ""
        attempts = 3 if depth == 0 else 2
        for attempt in range(attempts):
            try:
                self.api_calls += 1
                raw = complete_with_retry(
                    self.provider, self.system_prompt,
                    self._user_message(batch, context, note),
                    cancel=self.cancel, log=self.log,
                )
                parsed = parse_response(raw, ids)
                return [parsed[n] for n in ids]
            except Truncated as exc:
                note = str(exc)
                break   # asking again for the same amount of text will truncate again
            except ValueError as exc:
                note = str(exc)
                self.log(f"Batch reply rejected ({note}); attempt {attempt + 1}/{attempts}.")

        if len(batch) == 1:
            self.log(f"Line could not be translated ({note}); keeping the original text.")
            return [batch[0].source]

        self.log(f"Splitting a batch of {len(batch)} lines in two ({note}).")
        mid = len(batch) // 2
        left_units, right_units = batch[:mid], batch[mid:]
        left = self._translate(left_units, context, depth + 1)
        for unit, text in zip(left_units, left):
            unit.translated = text
        right_context = (context + left_units)[-self.context_lines:] if self.context_lines else []
        right = self._translate(right_units, right_context, depth + 1)
        return left + right

    def run(self, units: list[Unit]) -> None:
        """Fill ``unit.translated`` for every unit, resuming from the cache where possible."""
        total = len(units)
        done = 0
        batches = make_batches(units, self.batch_size)
        for index, batch in enumerate(batches):
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled()
            digest = batch_hash([u.source for u in batch], self._salt())
            cached = self.cache.get_batch(self.key, index, digest) if self.cache and self.key else None
            if cached is not None and len(cached) == len(batch):
                translations = cached
                self.cached_batches += 1
            else:
                first = batch[0].id - 1
                context = units[max(0, first - self.context_lines):first] if self.context_lines else []
                translations = self._translate(batch, context)
                if self.cache and self.key:
                    self.cache.put_batch(self.key, index, digest, translations)
            for unit, text in zip(batch, translations):
                unit.translated = text
            done += len(batch)
            if self.on_progress:
                self.on_progress(done, total)
        if self.cached_batches:
            self.log(f"Resumed {self.cached_batches}/{len(batches)} batches from the cache.")


def load_cached(units: list[Unit], cache: TranslationCache, key: CacheKey,
                batch_size: int, context_lines: int = DEFAULT_CONTEXT_LINES) -> int:
    """Fill units from the cache without calling any API. Returns how many were filled."""
    salt = f"{PROMPT_VERSION}|{context_lines}"
    filled = 0
    for index, batch in enumerate(make_batches(units, batch_size)):
        cached = cache.get_batch(key, index, batch_hash([u.source for u in batch], salt))
        if cached is not None and len(cached) == len(batch):
            for unit, text in zip(batch, cached):
                unit.translated = text
            filled += len(batch)
    return filled


def display_text(unit: Unit, text: str | None = None) -> str:
    """Unit text with real ASS codes instead of [[TAG_n]] (what the editor shows)."""
    return tags.restore_body(unit.protected, unit.source if text is None else text)


def apply_translations(subs: pysubs2.SSAFile, units: list[Unit],
                       edits: dict[int, str] | None = None) -> set[int]:
    """Write translations into the events of a freshly loaded ``subs``.

    ``edits`` maps unit id -> hand-edited text in raw ASS form (as shown by
    :func:`display_text`); an edit replaces the model's line. Returns the touched indices.
    """
    edits = edits or {}
    touched: set[int] = set()
    for unit in units:
        edit = edits.get(unit.id)
        if edit is None and unit.translated is None:
            continue
        for i in unit.event_indices:
            # Each event keeps its own leading/trailing override blocks (positions differ
            # between layered copies of the same sign).
            protected = tags.protect(subs[i].text)
            if edit is not None:
                body = edit.replace("\r", "").replace("\n", "\\N")
            else:
                body = tags.restore_body(protected, unit.translated)
            subs[i].text = protected.prefix + body + protected.suffix
            touched.add(i)
    return touched
