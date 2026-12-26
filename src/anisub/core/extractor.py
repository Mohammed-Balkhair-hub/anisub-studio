"""Inspect video files, extract their subtitle tracks and pick the dialogue track.

Text tracks (ASS, SRT…) are extracted as they are. Image tracks (Blu-ray PGS, DVD VobSub)
are copied out, decoded and read with the local OCR engine into a text track, after which
they behave exactly like any other.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pysubs2

from . import binaries, bitmap_subs, languages, ocr, paths
from .llm import Cancelled
from .translator import TrackStats, Unit, build_units, track_stats

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".m4v")
AI_TAG = "[AniSub AI]"

_ASS_CODECS = {"ass", "ssa"}
_TEXT_CODECS = _ASS_CODECS | {"subrip", "srt", "mov_text", "webvtt", "text"}

_SIGNS_RE = re.compile(r"sign|song|s\s*&\s*s|karaoke|forced|\btitles?\b|typeset|\bop\b|\bed\b", re.I)
_DIALOGUE_RE = re.compile(r"dialog|full|complete|honorific", re.I)
_COMMENTARY_RE = re.compile(r"commentary|\bsdh\b|description", re.I)

ProgressFn = Callable[[int, int], None]


class ExtractError(RuntimeError):
    pass


@dataclass
class SubTrack:
    index: int                    # absolute stream index in the container
    sub_index: int                # position among subtitle streams (0 = first)
    codec: str
    language: str = ""
    title: str = ""
    default: bool = False
    forced: bool = False
    dispositions: dict[str, int] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)   # track tags, lower-cased keys
    misplaced: bool | None = None  # AniSub tracks: stored out of place? (None = not checked yet)
    path: Path | None = None      # text of the track (extracted, or produced by OCR)
    raw_path: Path | None = None  # image tracks: the untouched stream copied out of the video
    image_count: int = 0          # image tracks: number of subtitle pictures
    stats: TrackStats | None = None
    content_hash: str = ""
    score: float = 0.0

    @property
    def is_text(self) -> bool:
        return self.codec in _TEXT_CODECS

    @property
    def is_image(self) -> bool:
        """Image-based (PGS / VobSub): pictures of text that must be read with OCR."""
        return self.codec in bitmap_subs.IMAGE_CODECS

    @property
    def usable(self) -> bool:
        """Can this track be translated on this machine?"""
        return self.is_text or (self.is_image and ocr.available())

    @property
    def ready(self) -> bool:
        """Is the track's text on disk (extracted, or already read by OCR)?"""
        return self.path is not None and self.path.exists()

    @property
    def is_ai(self) -> bool:
        return AI_TAG.lower() in self.title.lower()

    @property
    def lines(self) -> int:
        return self.stats.lines if self.stats else self.image_count

    def label(self) -> str:
        lang = languages.identify(self.language)
        parts = [f"#{self.sub_index + 1} {lang.english if lang else (self.language or 'und')}"]
        if self.is_text:
            if self.stats:
                parts.append(f"{self.stats.lines} lines")
        elif self.usable:
            parts.append(f"{self.stats.lines} lines (OCR)" if self.stats
                         else f"image, ~{self.image_count} lines")
        else:
            parts.append("image-based, unsupported")
        if self.title:
            parts.append(self.title)
        return " · ".join(parts)


@dataclass
class MediaInfo:
    path: Path
    duration: float = 0.0
    tracks: list[SubTrack] = field(default_factory=list)
    video_streams: int = 0
    audio_streams: int = 0
    stream_types: list[str] = field(default_factory=list)   # codec_type per stream index
    stream_codecs: list[str] = field(default_factory=list)
    tags: dict[str, str] = field(default_factory=dict)      # container tags, lower-cased keys
    source_lang: str = languages.AUTO                       # language hint used for OCR

    def track(self, index: int) -> SubTrack | None:
        return next((t for t in self.tracks if t.index == index), None)

    @property
    def text_tracks(self) -> list[SubTrack]:
        return [t for t in self.tracks if t.is_text]

    @property
    def usable_tracks(self) -> list[SubTrack]:
        return [t for t in self.tracks if t.usable]

    @property
    def ai_tracks(self) -> list[SubTrack]:
        return [t for t in self.tracks if t.is_ai]


def find_videos(path: Path, recursive: bool = False) -> list[Path]:
    """Video files for a dropped path: the file itself, or the videos inside a folder."""
    path = Path(path)
    if path.is_file():
        return [path] if path.suffix.lower() in VIDEO_EXTENSIONS else []
    if not path.is_dir():
        return []
    pattern = "**/*" if recursive else "*"
    found = [
        p for p in path.glob(pattern)
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
        and not p.name.startswith(".") and ".anisub-tmp" not in p.name
    ]
    return sorted(found, key=natural_key)


def natural_key(path: Path) -> list:
    """Sort "Episode 2" before "Episode 10"."""
    return [int(tok) if tok.isdigit() else tok.lower()
            for tok in re.split(r"(\d+)", str(path))]


def probe(path: Path) -> MediaInfo:
    """Read the stream layout of a video with ffprobe."""
    path = Path(path)
    proc = binaries.check([
        binaries.tool_path("ffprobe"), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ], timeout=120)
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ExtractError(f"Could not read {path.name}.") from exc

    fmt = data.get("format") or {}
    info = MediaInfo(path=path)
    try:
        info.duration = float(fmt.get("duration") or 0)
    except ValueError:
        info.duration = 0.0
    info.tags = {str(k).lower(): str(v) for k, v in (fmt.get("tags") or {}).items()}

    sub_index = 0
    for stream in data.get("streams") or []:
        kind = stream.get("codec_type", "")
        info.stream_types.append(kind)
        info.stream_codecs.append(stream.get("codec_name", ""))
        disposition = stream.get("disposition") or {}
        if kind == "video" and not disposition.get("attached_pic"):
            info.video_streams += 1
        elif kind == "audio":
            info.audio_streams += 1
        elif kind == "subtitle":
            tags = {str(k).lower(): str(v) for k, v in (stream.get("tags") or {}).items()}
            info.tracks.append(SubTrack(
                index=int(stream.get("index", len(info.stream_types) - 1)),
                sub_index=sub_index,
                codec=stream.get("codec_name", ""),
                language=tags.get("language", ""),
                title=tags.get("title", ""),
                default=bool(disposition.get("default")),
                forced=bool(disposition.get("forced")),
                dispositions={k: int(v) for k, v in disposition.items() if v},
                tags=tags,
            ))
            sub_index += 1
    return info


def fingerprint(path: Path) -> str:
    """Cheap identity for a file on disk (path + size + mtime), used for the extraction cache."""
    stat = Path(path).stat()
    raw = f"{Path(path).resolve()}|{stat.st_size}|{stat.st_mtime_ns}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def extract_tracks(info: MediaInfo, tracks: list[SubTrack] | None = None) -> None:
    """Copy subtitle tracks out in a single ffmpeg pass (video and audio are not decoded).

    Text tracks land as ``.ass`` / ``.srt``; image tracks as a raw ``.sup`` (PGS) or a
    subtitle-only Matroska file (VobSub), ready for :func:`ocr_track`.
    """
    tracks = [t for t in (tracks if tracks is not None else info.tracks) if t.is_text or t.is_image]
    if not tracks:
        return
    out_dir = paths.tracks_dir() / fingerprint(info.path)
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [binaries.tool_path("ffmpeg"), "-y", "-v", "error", "-nostdin", "-i", str(info.path)]
    pending = []
    for track in tracks:
        if track.is_text:
            is_ass = track.codec in _ASS_CODECS
            target = out_dir / f"track_{track.index}.{'ass' if is_ass else 'srt'}"
            track.path = target
            args = ["-map", f"0:{track.index}", "-c:s", "copy" if is_ass else "srt", str(target)]
        else:
            target = out_dir / f"track_{track.index}{bitmap_subs.raw_suffix(track.codec)}"
            track.raw_path = target
            args = bitmap_subs.extraction_args(track.index, track.codec, target)
        if target.exists() and target.stat().st_size > 0:
            continue
        cmd += args
        pending.append(track)
    if pending:
        binaries.check(cmd, timeout=3600)


def load_subs(path: Path) -> pysubs2.SSAFile:
    try:
        return pysubs2.load(str(path), encoding="utf-8")
    except UnicodeDecodeError:
        return pysubs2.load(str(path), encoding="latin-1")


def content_hash(subs: pysubs2.SSAFile) -> str:
    """Fingerprint of what the track says and when — stable across renames and remuxes."""
    digest = hashlib.sha1()
    for event in subs:
        if not event.is_comment:
            digest.update(f"{event.start}|{event.end}|{event.style}|{event.text}\n".encode("utf-8"))
    return digest.hexdigest()


def apply_default_style(subs: pysubs2.SSAFile, font: str = "Arial",
                        width: int = 1920, height: int = 1080) -> None:
    """Sources without styling (SRT, MP4 text, OCR output) get a clean, readable default."""
    scale = height / 1080
    subs.info["PlayResX"] = str(width)
    subs.info["PlayResY"] = str(height)
    subs.info["WrapStyle"] = "0"
    subs.info["ScaledBorderAndShadow"] = "yes"
    style = subs.styles.get("Default") or pysubs2.SSAStyle()
    style.fontname = font
    style.fontsize = round(62 * scale)
    style.bold = False
    style.outline = round(3.2 * scale, 1)
    style.shadow = round(1.0 * scale, 1)
    style.marginl = style.marginr = round(90 * scale)
    style.marginv = round(58 * scale)
    subs.styles["Default"] = style


# -------------------------------------------------------------------------------- OCR


def _ocr_cache_file(raw_path: Path, lang_key: str, engine_name: str) -> Path:
    digest = hashlib.sha1()
    with open(raw_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    folder = paths.cache_dir() / "ocr"
    folder.mkdir(parents=True, exist_ok=True)
    # Keyed by the subtitle stream itself, so a remuxed or renamed video is not read twice.
    return folder / f"{digest.hexdigest()[:24]}.{lang_key}.{engine_name}.v1.ass"


def subs_from_images(images: list[bitmap_subs.SubImage], texts: list[str]) -> pysubs2.SSAFile:
    """Turn OCR results into a normal subtitle file (timing and top/bottom placement kept)."""
    subs = pysubs2.SSAFile()
    width, height = (images[0].canvas_width, images[0].canvas_height) if images else (1920, 1080)
    apply_default_style(subs, "Arial", width, height)
    previous: pysubs2.SSAEvent | None = None
    for image, text in zip(images, texts):
        text = text.strip()
        if not text:
            continue
        body = ("{\\an8}" if image.is_top else "") + text.replace("\n", "\\N")
        # Discs often re-send the same picture (fades, palette changes): keep one event.
        if previous is not None and previous.text == body and image.start - previous.end <= 150:
            previous.end = max(previous.end, image.end)
            continue
        previous = pysubs2.SSAEvent(start=image.start, end=image.end, text=body)
        subs.append(previous)
    return subs


def ocr_track(
    info: MediaInfo,
    track: SubTrack,
    *,
    progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> None:
    """Read an image subtitle track with local OCR; afterwards it is an ordinary text track."""
    if not track.is_image:
        raise ExtractError("This track is not image-based.")
    if track.raw_path is None or not track.raw_path.exists():
        extract_tracks(info, [track])
    lang_key = ocr.resolve_language(track.language, info.source_lang)
    engine = ocr.engine_for(lang_key)                      # raises OcrUnavailable
    cached = _ocr_cache_file(track.raw_path, lang_key, engine.name)
    if not cached.exists():
        started = time.monotonic()
        images = bitmap_subs.load_images(track.raw_path, track.codec)
        texts = ocr.read_images(images, lang_key, engine=engine, progress=progress, cancel=cancel)
        subs = subs_from_images(images, texts)
        subs.info["Title"] = f"OCR ({engine.name}, {lang_key})"
        tmp = cached.with_name(cached.name + ".part")
        subs.save(str(tmp), encoding="utf-8", format_="ass")
        tmp.replace(cached)
        if log:
            log(f"[{info.path.name}] OCR read {len(subs)} lines from {len(images)} subtitle "
                f"images with {engine.name} ({lang_key}) in {time.monotonic() - started:.1f}s.")
    track.path = cached
    analyze_track(track)


def analyze_track(track: SubTrack) -> list[Unit]:
    """Load a track's text and record its statistics. Returns its translation units."""
    if track.path is None:
        raise ExtractError("Track has not been extracted yet.")
    subs = load_subs(track.path)
    units = build_units(subs)
    track.stats = track_stats(units)
    track.content_hash = content_hash(subs)
    return units


def score_tracks(info: MediaInfo, source_lang: str = languages.AUTO) -> None:
    """Rate every track; the highest score is the full dialogue track."""
    wanted = None if source_lang == languages.AUTO else languages.get(source_lang)
    by_lang: dict[str, int] = {}
    for track in info.usable_tracks:
        lang = languages.identify(track.language)
        key = lang.key if lang else track.language
        by_lang[key] = max(by_lang.get(key, 0), track.lines)

    for track in info.tracks:
        if not track.usable:
            track.score = float("-inf")
            continue
        lang = languages.identify(track.language)
        key = lang.key if lang else track.language
        score = min(track.lines, 2000) * 0.5
        if track.lines == 0:
            score -= 2000
        if track.is_ai:
            score -= 5000            # never re-translate our own output by default
        if track.is_image:
            score -= 150             # an equally good text track is exact; OCR is not
        if _SIGNS_RE.search(track.title):
            score -= 1000
        if _COMMENTARY_RE.search(track.title):
            score -= 600
        if _DIALOGUE_RE.search(track.title):
            score += 300
        if track.forced:
            score -= 600
        # A track with far fewer lines than its same-language sibling is signs & songs.
        if by_lang.get(key, 0) and track.lines < 0.4 * by_lang[key]:
            score -= 500
        if wanted is not None:
            score += 800 if (lang and lang.key == wanted.key) else 0
        elif lang is not None:
            # Auto: English scripts are the most common and the best-supported source.
            score += {"en": 250, "ja": 100}.get(lang.key, 50)
        if track.default:
            score += 40
        track.score = score


def best_track(info: MediaInfo) -> SubTrack | None:
    candidates = [t for t in info.usable_tracks if t.lines > 0]
    return max(candidates, key=lambda t: t.score, default=None)


def analyze(
    path: Path,
    source_lang: str = languages.AUTO,
    *,
    progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> MediaInfo:
    """Probe a video, extract its tracks, gather stats, score them and OCR the chosen one
    when it is image-based."""
    info = probe(path)
    info.source_lang = source_lang
    extract_tracks(info, info.usable_tracks)
    for track in info.usable_tracks:
        try:
            if track.is_text:
                analyze_track(track)
            elif track.raw_path is not None:
                track.image_count = bitmap_subs.count_events(track.raw_path, track.codec)
        except Exception:   # one unreadable track must not hide the others
            track.stats = TrackStats()
    score_tracks(info, source_lang)

    # Only the track that will be translated is read with OCR; the others wait until chosen.
    tried: set[int] = set()
    while True:
        chosen = best_track(info)
        if chosen is None or not chosen.is_image or chosen.ready or chosen.index in tried:
            break
        tried.add(chosen.index)
        try:
            ocr_track(info, chosen, progress=progress, cancel=cancel, log=log)
        except (ocr.OcrUnavailable, Cancelled):
            raise
        except Exception as exc:   # unreadable stream: fall back to the next best track
            if log:
                log(f"[{info.path.name}] OCR failed for track #{chosen.sub_index + 1}: {exc}")
            chosen.stats, chosen.image_count = TrackStats(), 0
        score_tracks(info, source_lang)
    return info
