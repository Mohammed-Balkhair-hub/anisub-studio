"""Lossless MKV muxing: add (or remove) the AI subtitle track without re-encoding.

Everything is stream-copied (``ffmpeg -c copy``) into a temporary file next to the
original; the result is verified with ffprobe and only then swapped in atomically, so a
crash or a full disk can never leave a damaged video behind.
"""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from . import binaries, languages
from .extractor import AI_TAG, MediaInfo, SubTrack, probe

PREV_DEFAULT_TAG = "ANISUB_PREV_DEFAULT"   # remembers which tracks were "default" before us
_MKV_SUFFIXES = (".mkv", ".mka", ".mks")
# Subtitle codecs that cannot be stream-copied from MP4 into Matroska.
_NEEDS_CONVERSION = {"mov_text": "srt"}


class MuxError(RuntimeError):
    pass


def ai_title(target_lang: str) -> str:
    return f"{languages.get(target_lang).english} {AI_TAG}"


def sidecar_path(video: Path, target_lang: str) -> Path:
    """Episode 01.mkv -> Episode 01.ar.ass"""
    return video.with_name(f"{video.stem}.{languages.get(target_lang).key}.ass")


def output_path(video: Path) -> Path:
    """Where the embedded result lives: the MKV itself, or a new MKV next to an MP4."""
    return video if video.suffix.lower() in _MKV_SUFFIXES else video.with_suffix(".mkv")


def _temp_path(final: Path) -> Path:
    return final.with_name(f"{final.stem}.anisub-tmp.mkv")


def _check_space(video: Path) -> None:
    try:
        free = shutil.disk_usage(video.parent).free
        size = video.stat().st_size
    except OSError:
        return
    if free < size * 1.02 + 50 * 1024 * 1024:
        raise MuxError(
            f"Not enough free disk space to remux {video.name} "
            f"({size / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free)."
        )


def _disposition_value(track: SubTrack, *, default: bool) -> str:
    flags = [name for name, on in track.dispositions.items() if on and name != "default"]
    if default:
        flags.insert(0, "default")
    return "+".join(flags) if flags else "0"


def _verify(tmp: Path, source: MediaInfo, expected_subs: int) -> None:
    try:
        out = probe(tmp)
    except Exception as exc:
        raise MuxError(f"The remuxed file could not be read back: {exc}") from exc
    if out.video_streams != source.video_streams or out.audio_streams != source.audio_streams:
        raise MuxError("The remuxed file is missing video or audio streams; original kept.")
    if len(out.tracks) != expected_subs:
        raise MuxError("The remuxed file has an unexpected number of subtitle tracks; original kept.")
    if source.duration and out.duration and abs(out.duration - source.duration) > 2.0:
        raise MuxError("The remuxed file has a different duration; original kept.")


def _finish(cmd: list[str], tmp: Path, final: Path, source: MediaInfo, expected_subs: int) -> None:
    try:
        binaries.check(cmd, timeout=6 * 3600)
        _verify(tmp, source, expected_subs)
        os.replace(tmp, final)   # atomic on the same volume
    except PermissionError as exc:
        raise MuxError(
            f"{final.name} is open in another program. Close the player and try again."
        ) from exc
    except binaries.BinaryError as exc:
        raise MuxError(str(exc)) from exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _base_maps(info: MediaInfo, is_mkv: bool, drop: list[SubTrack]) -> list[str]:
    if is_mkv:
        maps = ["-map", "0"]                       # everything: chapters, fonts, cover art…
    else:
        maps = ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]   # skip MP4 data/timecode streams
    for track in drop:
        maps += ["-map", f"-0:{track.index}"]
    return maps


TAG_WHEN, TAG_MODEL, TAG_TARGET = "ANISUB_TRANSLATED", "ANISUB_MODEL", "ANISUB_TARGET"


def timestamp() -> str:
    """Local date and time of a translation, e.g. 2026-12-19T18:55:04."""
    return datetime.now().replace(microsecond=0).isoformat()


def embed_subtitle(video: Path, ass_file: Path, target_lang: str, *,
                   make_default: bool = True, model: str = "", when: str = "") -> Path:
    """Add ``ass_file`` to ``video`` as a new tagged subtitle track. Returns the output path.

    An existing AniSub track for the same language is replaced, so re-running never piles
    up duplicates. MKV files are updated in place; an MP4 gets a sibling ``.mkv``.
    """
    video, ass_file = Path(video), Path(ass_file)
    info = probe(video)
    is_mkv = video.suffix.lower() in _MKV_SUFFIXES
    final = output_path(video)
    tmp = _temp_path(final)
    _check_space(video)

    lang = languages.get(target_lang)
    title = ai_title(target_lang)
    replaced = [t for t in info.tracks if t.is_ai and t.title.strip().lower() == title.lower()]
    kept = [t for t in info.tracks if t not in replaced]
    new_index = len(kept)

    cmd = [binaries.tool_path("ffmpeg"), "-y", "-v", "error", "-nostdin",
           "-i", str(video), "-i", str(ass_file)]
    cmd += _base_maps(info, is_mkv, replaced)
    cmd += ["-map", "1:0", "-c", "copy"]
    for position, track in enumerate(kept):
        if track.codec in _NEEDS_CONVERSION:
            cmd += [f"-c:s:{position}", _NEEDS_CONVERSION[track.codec]]
    cmd += [
        f"-metadata:s:s:{new_index}", f"language={lang.iso3}",
        f"-metadata:s:s:{new_index}", f"title={title}",
        # A stamp on the track itself: when the file is added again later, the app can tell
        # it was already translated, into which language, when and with which model.
        f"-metadata:s:s:{new_index}", f"{TAG_WHEN}={when or timestamp()}",
        f"-metadata:s:s:{new_index}", f"{TAG_TARGET}={lang.key}",
        f"-metadata:s:s:{new_index}", f"{TAG_MODEL}={model}",
    ]
    if make_default:
        previous = [pos for pos, t in enumerate(kept) if t.default and not t.is_ai]
        for position, track in enumerate(kept):
            if track.default:
                cmd += [f"-disposition:s:{position}", _disposition_value(track, default=False)]
        cmd += [f"-disposition:s:{new_index}", "default"]
        # Only record the pre-AniSub state once, so "Remove AI Track" can restore it.
        if PREV_DEFAULT_TAG.lower() not in info.tags:
            cmd += ["-metadata", f"{PREV_DEFAULT_TAG}={','.join(map(str, previous)) or 'none'}"]
    else:
        cmd += [f"-disposition:s:{new_index}", "0"]
    cmd += ["-f", "matroska", str(tmp)]

    _finish(cmd, tmp, final, info, expected_subs=len(kept) + 1)
    return final


def has_ai_track(video: Path) -> bool:
    try:
        return bool(probe(video).ai_tracks)
    except Exception:
        return False


def remove_ai_tracks(video: Path) -> int:
    """Strip every AniSub track from an MKV (lossless). Returns how many were removed."""
    video = Path(video)
    if video.suffix.lower() not in _MKV_SUFFIXES:
        return 0
    info = probe(video)
    removed = info.ai_tracks
    if not removed:
        return 0
    _check_space(video)
    kept = [t for t in info.tracks if not t.is_ai]
    tmp = _temp_path(video)

    cmd = [binaries.tool_path("ffmpeg"), "-y", "-v", "error", "-nostdin", "-i", str(video)]
    cmd += _base_maps(info, True, removed)
    cmd += ["-c", "copy"]

    recorded = info.tags.get(PREV_DEFAULT_TAG.lower(), "")
    if recorded:
        wanted = {int(tok) for tok in recorded.split(",") if tok.strip().isdigit()}
        for position, track in enumerate(kept):
            if position in wanted and not track.default:
                cmd += [f"-disposition:s:{position}", _disposition_value(track, default=True)]
        cmd += ["-metadata", f"{PREV_DEFAULT_TAG}="]   # an empty value deletes the tag
    cmd += ["-f", "matroska", str(tmp)]

    _finish(cmd, tmp, video, info, expected_subs=len(kept))
    return len(removed)


def remove_sidecar(video: Path, target_lang: str) -> bool:
    """Delete the sidecar we wrote for ``video`` (only if it carries our marker)."""
    path = sidecar_path(Path(video), target_lang)
    try:
        head = path.read_text(encoding="utf-8-sig", errors="replace")[:4000]
    except OSError:
        return False
    if AI_TAG not in head:
        return False   # not ours: leave the user's own subtitle file alone
    path.unlink()
    return True
