"""One episode from start to finish: extract → translate → fix → mux."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pysubs2

from . import arabic_rtl, cost, extractor, languages, muxer, paths
from .cache import CacheKey, TranslationCache
from .extractor import MediaInfo, SubTrack
from .glossary import Glossary
from .llm import LLMConfig, make_provider
from .translator import (
    DEFAULT_BATCH_SIZE, DEFAULT_CONTEXT_LINES, Translator, Unit, apply_translations,
    build_system_prompt, build_units, display_text, load_cached,
)

EMBED, SIDECAR = "embed", "sidecar"


class Stage:
    ANALYZING = "analyzing"
    OCR = "ocr"                       # reading an image-based track with local OCR
    PENDING = "pending"
    QUEUED = "queued"
    EXTRACTING = "extracting"
    TRANSLATING = "translating"
    MUXING = "muxing"
    DONE = "done"
    TRANSLATED = "translated"         # already carried an AniSub translation when it was added
    ERROR = "error"
    CANCELLED = "cancelled"
    NO_SUBS = "no_subs"

    BUSY = (QUEUED, EXTRACTING, TRANSLATING, MUXING)


class PipelineError(RuntimeError):
    pass


@dataclass
class JobSettings:
    source_lang: str = languages.AUTO
    target_lang: str = "ar"
    llm: LLMConfig = field(default_factory=lambda: LLMConfig("openai", "gpt-6-luna"))
    glossary: Glossary = field(default_factory=Glossary)
    output_mode: str = EMBED
    batch_size: int = DEFAULT_BATCH_SIZE
    context_lines: int = DEFAULT_CONTEXT_LINES
    arabic_font: str = arabic_rtl.DEFAULT_FONT
    make_default: bool = True

    def system_prompt(self) -> str:
        return build_system_prompt(self.source_lang, self.target_lang, self.glossary)


@dataclass
class Existing:
    """An AniSub translation that is already present for the chosen target language."""

    target_lang: str
    when: str = ""                # ISO date-time of the translation ("" for older files)
    model: str = ""
    where: str = "embedded"       # "embedded" | "sidecar" | "copy" (the .mkv next to an .mp4)
    misplaced: bool = False       # stored where players never reach it (see muxer); needs a repair

    @property
    def date(self) -> str:
        return self.when[:10]


@dataclass
class Episode:
    path: Path
    info: MediaInfo | None = None
    track_index: int | None = None
    stage: str = Stage.ANALYZING
    progress: float = 0.0
    error: str = ""
    output: Path | None = None
    has_ai: bool = False
    manual_track: bool = False      # the user overrode the smart selection
    no_subs_reason: str = ""        # "image" (only PGS / VobSub tracks) or "none"
    existing: Existing | None = None    # translation found in the file for the target language
    force: bool = False             # the user asked to translate it again anyway

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def track(self) -> SubTrack | None:
        if self.info is None or self.track_index is None:
            return None
        return self.info.track(self.track_index)

    @property
    def busy(self) -> bool:
        return self.stage in Stage.BUSY or self.stage in (Stage.ANALYZING, Stage.OCR)


@dataclass
class PreviewRow:
    unit_id: int
    start: int
    end: int
    original: str
    translated: str
    edited: bool = False


StageFn = Callable[[str, float], None]


# ------------------------------------------------------------------------------- analysis


def _existing_in_tracks(info: MediaInfo, video: Path, target_lang: str, where: str) -> Existing | None:
    title = muxer.ai_title(target_lang).lower()
    for track in info.tracks:
        if not track.is_ai:
            continue
        if track.tags.get(muxer.TAG_TARGET.lower()) == target_lang or track.title.strip().lower() == title:
            if track.misplaced is None and track.ready:   # checked once per track: it reads the file
                track.misplaced = muxer.track_is_misplaced(
                    video, track.index, muxer.event_times(track.path), info.duration)
            return Existing(target_lang, track.tags.get(muxer.TAG_WHEN.lower(), ""),
                            track.tags.get(muxer.TAG_MODEL.lower(), ""), where, bool(track.misplaced))
    return None


def _settled(ep: Episode) -> bool:
    """Already translated, in good shape, and not asked for again: nothing left to do."""
    return bool(ep.existing and not ep.existing.misplaced and not ep.force)


def find_existing(ep: Episode, target_lang: str) -> Existing | None:
    """Look for an AniSub translation into ``target_lang`` that this episode already has:
    an embedded track, a sidecar file, or (for an MP4) the ``.mkv`` copy written next to it."""
    if ep.info is not None:
        found = _existing_in_tracks(ep.info, ep.path, target_lang, "embedded")
        if found:
            return found
    sidecar = muxer.sidecar_path(ep.path, target_lang)
    if sidecar.exists():
        try:
            head = sidecar.read_text("utf-8-sig", "replace")[:4000]
        except OSError:
            head = ""
        if extractor.AI_TAG in head:
            when = re.search(r"^AniSub-Translated:\s*(\S+)", head, re.M)
            model = re.search(r"^AniSub-Model:\s*(.+)$", head, re.M)
            return Existing(target_lang, when.group(1) if when else "",
                            model.group(1).strip() if model else "", "sidecar")
    sibling = muxer.output_path(ep.path)
    if sibling != ep.path and sibling.exists():
        try:
            return _existing_in_tracks(extractor.probe(sibling), sibling, target_lang, "copy")
        except Exception:
            return None
    return None


def detect_ai_output(ep: Episode, target_lang: str) -> bool:
    """Does this episode carry any AniSub output at all (so "Remove AI track" applies)?"""
    if ep.info is not None and ep.info.ai_tracks:
        return True
    if find_existing(ep, target_lang) is not None:
        return True
    sibling = muxer.output_path(ep.path)
    return sibling != ep.path and sibling.exists() and muxer.has_ai_track(sibling)


def refresh_existing(ep: Episode, target_lang: str) -> None:
    """Re-evaluate "already translated" after the target language changed."""
    ep.existing = find_existing(ep, target_lang)
    ep.has_ai = detect_ai_output(ep, target_lang)
    if ep.stage in (Stage.PENDING, Stage.TRANSLATED):
        ep.stage = Stage.TRANSLATED if _settled(ep) else Stage.PENDING


def analyze_episode(
    ep: Episode,
    source_lang: str,
    target_lang: str,
    *,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> None:
    """Probe + extract + score (+ OCR for an image track); picks the dialogue track unless the
    user already chose one. ``progress`` reports OCR progress as (done, total)."""
    ep.info = extractor.analyze(ep.path, source_lang, progress=progress, cancel=cancel, log=log)
    chosen = ep.track if ep.track_index is not None else None
    if chosen is None or not chosen.usable or not chosen.lines:
        best = extractor.best_track(ep.info)
        ep.track_index = best.index if best else None
    elif chosen.is_image and not chosen.ready:              # a hand-picked image track
        extractor.ocr_track(ep.info, chosen, progress=progress, cancel=cancel, log=log)
    ep.existing = find_existing(ep, target_lang)
    ep.has_ai = detect_ai_output(ep, target_lang)
    if ep.track_index is None:
        ep.stage = Stage.NO_SUBS
    else:
        # Already translated into this language: show it instead of queueing it again.
        ep.stage = Stage.TRANSLATED if _settled(ep) else Stage.PENDING
    # Left with nothing: either there are no subtitles at all, or only image-based ones that
    # could not be read (no OCR engine here, an exotic format, or pictures without text).
    ep.no_subs_reason = "" if ep.track_index is not None else (
        "image" if any(not t.is_text for t in ep.info.tracks) else "none")
    ep.error = ""


def prepare_track(
    ep: Episode,
    *,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> None:
    """Make the selected track's text available (runs OCR when an image track was picked)."""
    track = ep.track
    if ep.info is None or track is None:
        raise PipelineError("No subtitle track is selected.")
    if track.is_image and not track.ready:
        extractor.ocr_track(ep.info, track, progress=progress, cancel=cancel, log=log)
    elif not track.ready:
        extractor.extract_tracks(ep.info, [track])
    if track.stats is None or not track.content_hash:
        extractor.analyze_track(track)


def _carry_over(old: MediaInfo, new: MediaInfo) -> None:
    """After a remux the original tracks are unchanged: reuse their extracted files."""
    for track in new.tracks:
        previous = old.track(track.index)
        if previous and (previous.codec, previous.language, previous.title) == (
                track.codec, track.language, track.title):
            track.path, track.stats = previous.path, previous.stats
            track.raw_path, track.image_count = previous.raw_path, previous.image_count
            track.content_hash, track.score = previous.content_hash, previous.score
    new.source_lang = old.source_lang


# ------------------------------------------------------------------------ units and preview


def _ensure_extracted(ep: Episode) -> SubTrack:
    track = ep.track
    if ep.info is None or track is None:
        raise PipelineError("No subtitle track was found in this file.")
    if not track.usable:
        raise PipelineError("This image-based subtitle track cannot be read on this computer.")
    prepare_track(ep)
    return track


def load_units(ep: Episode) -> tuple[pysubs2.SSAFile, list[Unit]]:
    track = _ensure_extracted(ep)
    subs = extractor.load_subs(track.path)
    return subs, build_units(subs)


def cache_key(ep: Episode, settings: JobSettings) -> CacheKey:
    track = _ensure_extracted(ep)
    return CacheKey(track.content_hash, track.index, settings.target_lang,
                    settings.llm.cache_id, settings.glossary.hash())


def preview_rows(ep: Episode, settings: JobSettings, cache: TranslationCache) -> list[PreviewRow]:
    """Rows for the side-by-side editor: source text, cached translation and manual edits."""
    _, units = load_units(ep)
    key = cache_key(ep, settings)
    load_cached(units, cache, key, settings.batch_size, settings.context_lines)
    edits = cache.get_edits(key)
    rows = []
    for unit in units:
        edit = edits.get(unit.id)
        translated = edit if edit is not None else (
            display_text(unit, unit.translated) if unit.translated is not None else "")
        rows.append(PreviewRow(unit.id, unit.start, unit.end, _editor_text(display_text(unit)),
                               _editor_text(translated), edit is not None))
    return rows


def _editor_text(text: str) -> str:
    """Show hard line breaks as real new lines in the editor (saved back as \\N)."""
    return text.replace("\\N", "\n")


def save_edits(ep: Episode, settings: JobSettings, cache: TranslationCache,
               edits: dict[int, str | None]) -> None:
    cache.set_edits(cache_key(ep, settings), edits)


def needs_repair(ep: Episode, settings: JobSettings | None = None) -> bool:
    """The embedded translation is intact but stored out of place: it is put back, not redone."""
    return bool(ep.existing and ep.existing.misplaced and ep.existing.where != "sidecar"
                and not ep.force and (settings is None or settings.output_mode != SIDECAR))


def estimate(ep: Episode, settings: JobSettings, system_tokens: int) -> cost.Estimate:
    track = ep.track
    if track is None or track.stats is None or needs_repair(ep, settings):
        return cost.Estimate()
    return cost.estimate_episode(
        track.stats, system_tokens=system_tokens, target_lang=settings.target_lang,
        provider=settings.llm.provider, model=settings.llm.model,
        batch_size=settings.batch_size, context_lines=settings.context_lines,
    )


# ----------------------------------------------------------------------------- the output


def build_output(ep: Episode, settings: JobSettings, units: list[Unit],
                 edits: dict[int, str] | None = None) -> pysubs2.SSAFile:
    """A fresh copy of the source track with every translated line written in."""
    track = _ensure_extracted(ep)
    subs = extractor.load_subs(track.path)
    target = languages.get(settings.target_lang)
    font = settings.arabic_font or arabic_rtl.DEFAULT_FONT
    if track.path.suffix.lower() != ".ass":
        extractor.apply_default_style(subs, font if target.rtl else "Arial")
    touched = apply_translations(subs, units, edits)
    if target.key == "ar":
        arabic_rtl.prepare(subs, touched, font)
    subs.info["Title"] = f"{ep.path.stem} — {muxer.ai_title(settings.target_lang)}"
    subs.info["AniSub-Translated"] = muxer.timestamp()      # read back by find_existing()
    subs.info["AniSub-Target"] = settings.target_lang
    subs.info["AniSub-Model"] = settings.llm.cache_id
    return subs


def _work_file(ep: Episode, settings: JobSettings) -> Path:
    folder = paths.tracks_dir() / extractor.fingerprint(ep.path)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"translated_{ep.track_index}.{settings.target_lang}.ass"


def write_output(ep: Episode, settings: JobSettings, subs: pysubs2.SSAFile) -> Path:
    """Embed the finished subtitles (or save them as a sidecar). Returns the file written."""
    if settings.output_mode == SIDECAR:
        target = muxer.sidecar_path(ep.path, settings.target_lang)
        arabic_rtl.save_ass(subs, target)
        return target

    work = _work_file(ep, settings)
    arabic_rtl.save_ass(subs, work)
    old_info = ep.info
    final = muxer.embed_subtitle(ep.path, work, settings.target_lang,
                                 make_default=settings.make_default,
                                 model=settings.llm.cache_id,
                                 when=subs.info.get("AniSub-Translated", ""))
    if final == ep.path and old_info is not None:
        # The MKV was rewritten in place: refresh the stream list, keep the extracted tracks.
        new_info = extractor.probe(final)
        _carry_over(old_info, new_info)
        ep.info = new_info
    return final


def run_episode(
    ep: Episode,
    settings: JobSettings,
    cache: TranslationCache,
    *,
    cancel: threading.Event | None = None,
    on_stage: StageFn | None = None,
    log: Callable[[str], None] | None = None,
) -> Path:
    """Translate one episode and write the result. Raises on failure or cancellation."""
    on_stage = on_stage or (lambda stage, progress: None)
    log = log or (lambda msg: None)
    prefix = f"[{ep.name}] "

    if needs_repair(ep, settings):
        on_stage(Stage.MUXING, 0.0)
        final = muxer.output_path(ep.path)
        muxer.repair_misplaced(final, settings.target_lang)
        if final == ep.path and ep.info is not None:
            new_info = extractor.probe(final)
            _carry_over(ep.info, new_info)
            ep.info = new_info
        ep.output, ep.has_ai = final, True
        ep.existing = find_existing(ep, settings.target_lang)
        log(f"{prefix}Repaired the existing translation (nothing was translated again) → {final}")
        on_stage(Stage.DONE, 1.0)
        return final

    on_stage(Stage.EXTRACTING, 0.0)
    subs, units = load_units(ep)
    if not units:
        raise PipelineError("The selected track has no translatable dialogue.")
    key = cache_key(ep, settings)
    track = ep.track
    log(f"{prefix}{len(units)} lines to translate from track #{track.sub_index + 1} "
        f"with {settings.llm.cache_id}.")

    on_stage(Stage.TRANSLATING, 0.0)
    provider = make_provider(settings.llm)
    try:
        translator = Translator(
            provider=provider,
            system_prompt=settings.system_prompt(),
            cache=cache, key=key,
            batch_size=settings.batch_size,
            context_lines=settings.context_lines,
            cancel=cancel,
            on_progress=lambda done, total: on_stage(Stage.TRANSLATING, done / max(1, total)),
            log=lambda msg: log(prefix + msg),
        )
        translator.run(units)
    finally:
        provider.close()
    log(f"{prefix}Translation finished ({translator.api_calls} API calls, "
        f"{translator.cached_batches} batches from cache).")

    on_stage(Stage.MUXING, 0.0)
    output = build_output(ep, settings, units, cache.get_edits(key))
    final = write_output(ep, settings, output)
    ep.output = final
    ep.has_ai, ep.force = True, False
    ep.existing = find_existing(ep, settings.target_lang)
    log(f"{prefix}Saved → {final}")
    on_stage(Stage.DONE, 1.0)
    return final


def rebuild_output(ep: Episode, settings: JobSettings, cache: TranslationCache) -> Path:
    """Re-create the output from cached translations + manual edits, without any API call."""
    _, units = load_units(ep)
    key = cache_key(ep, settings)
    filled = load_cached(units, cache, key, settings.batch_size, settings.context_lines)
    edits = cache.get_edits(key)
    if not filled and not edits:
        raise PipelineError("Nothing has been translated yet for this episode.")
    final = write_output(ep, settings, build_output(ep, settings, units, edits))
    ep.output = final
    ep.has_ai = True
    ep.existing = find_existing(ep, settings.target_lang)
    return final


def remove_ai_output(ep: Episode, target_lang: str) -> int:
    """Undo: strip embedded AniSub tracks and delete our sidecar. Returns what was removed."""
    removed = 0
    target = muxer.output_path(ep.path)
    if target.exists():
        old_info = ep.info
        removed += muxer.remove_ai_tracks(target)
        if removed and target == ep.path and old_info is not None:
            new_info = extractor.probe(target)
            _carry_over(old_info, new_info)
            ep.info = new_info
    if muxer.remove_sidecar(ep.path, target_lang):
        removed += 1
    ep.existing = find_existing(ep, target_lang)
    ep.has_ai = detect_ai_output(ep, target_lang)
    return removed
