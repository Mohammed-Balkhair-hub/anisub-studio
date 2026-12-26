"""The new subtitle track must be stored beside the video it belongs to.

ffmpeg 7 and later hold a second input back while the main file carries attached fonts, and
used to write every translated line in one lump at the end of the file: players list the
track and never show a line. These tests use a file long enough, and with a font attached,
for that to happen.
"""

import bisect

import pytest

from anisub.core import binaries, extractor, muxer, pipeline
from anisub.core.cache import TranslationCache
from anisub.core.pipeline import Episode, JobSettings, Stage

from conftest import FakeProvider
from test_pipeline import ASS_HEADER, _stream_md5

pytestmark = pytest.mark.skipif(not binaries.have_ffmpeg(), reason="ffmpeg not installed")

LENGTH = 150   # seconds


def _clock(seconds: int) -> str:
    return f"0:{seconds // 60:02d}:{seconds % 60:02d}.00"


def _track(path, word="Line"):
    rows = [f"Dialogue: 0,{_clock(start)},{_clock(start + 3)},Default,,0,0,0,,{word} at {start}, Sensei."
            for start in range(2, LENGTH - 4, 4)]
    path.write_text(ASS_HEADER + "\n".join(rows) + "\n", encoding="utf-8")


@pytest.fixture
def episode(tmp_path):
    dialogue, font = tmp_path / "dialogue.ass", tmp_path / "Some Font.ttf"
    _track(dialogue)
    font.write_bytes(bytes(range(256)) * 64)
    assert muxer.event_times(dialogue)[:2] == [2.0, 6.0]
    video = tmp_path / "Show - 02.mkv"
    binaries.check([
        binaries.tool_path("ffmpeg"), "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc=duration={LENGTH}:size=160x90:rate=5",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={LENGTH}",
        "-i", str(dialogue),
        "-map", "0:v", "-map", "1:a", "-map", "2:0",
        "-c:v", "mpeg4", "-c:a", "aac", "-c:s", "ass",
        "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=Full Subtitles",
        "-attach", str(font), "-metadata:s:t:0", "mimetype=application/x-truetype-font",
        str(video),
    ])
    return video


def _worst_distance(video, stream_index: int) -> float:
    """How far, in seconds, the track's lines sit from the video stored around them."""
    proc = binaries.check([binaries.tool_path("ffprobe"), "-v", "error", "-show_entries",
                           "packet=stream_index,pts_time,pos", "-of", "csv=p=0", str(video)])
    rows = [line.split(",")[:3] for line in proc.stdout.splitlines() if "N/A" not in line and line.strip()]
    rows = [(int(stream), float(pts), int(pos)) for stream, pts, pos in rows]
    picture = sorted((pos, pts) for stream, pts, pos in rows if stream == 0)
    offsets = [pos for pos, _ in picture]
    worst = 0.0
    for stream, pts, pos in rows:
        if stream == stream_index:
            nearest = picture[min(bisect.bisect_left(offsets, pos), len(picture) - 1)]
            worst = max(worst, abs(nearest[1] - pts))
    return worst


def _embed_the_old_way(video, ass_file, tmp_path):
    """What version 0.1.0 ran: two plain inputs. Returns False where ffmpeg places it well anyway."""
    broken = tmp_path / "broken.mkv"
    binaries.check([binaries.tool_path("ffmpeg"), "-y", "-v", "error", "-i", str(video), "-i", str(ass_file),
                    "-map", "0", "-map", "1:0", "-c", "copy",
                    "-metadata:s:s:1", "language=ara", "-metadata:s:s:1", f"title={muxer.ai_title('ar')}",
                    "-metadata:s:s:1", "ANISUB_TARGET=ar", "-metadata:s:s:1", "ANISUB_MODEL=test:model",
                    "-metadata:s:s:1", "ANISUB_TRANSLATED=2026-12-26T18:46:58",
                    "-disposition:s:1", "default", "-f", "matroska", str(broken)])
    broken.replace(video)
    info = extractor.probe(video)
    return muxer.track_is_misplaced(video, info.tracks[-1].index, muxer.event_times(ass_file), info.duration)


def test_new_track_is_stored_beside_its_video(episode, tmp_path):
    translated = tmp_path / "translated.ass"
    _track(translated, word="Satr")
    before = _stream_md5(episode, "0:v"), _stream_md5(episode, "0:a")
    muxer.embed_subtitle(episode, translated, "ar", model="test:model")

    info = extractor.probe(episode)
    new = info.tracks[-1]
    assert new.is_ai and len(info.tracks) == 2
    assert _worst_distance(episode, new.index) < 15       # the muxer interleaves within ~10 s
    assert not muxer.track_is_misplaced(episode, new.index, muxer.event_times(translated), info.duration)
    assert (_stream_md5(episode, "0:v"), _stream_md5(episode, "0:a")) == before
    assert _stream_md5(episode, f"0:{new.index}") == _stream_md5(translated, "0:0")


def test_a_misplaced_track_is_repaired_without_translating_again(episode, tmp_path, monkeypatch):
    translated = tmp_path / "translated.ass"
    _track(translated, word="Satr")
    if not _embed_the_old_way(episode, translated, tmp_path):
        pytest.skip("this ffmpeg stores a second input in place by itself")
    before = _stream_md5(episode, "0:v"), _stream_md5(episode, "0:a")

    def no_ai(cfg):
        raise AssertionError("a repair must not call the AI")

    monkeypatch.setattr(pipeline, "make_provider", no_ai)
    settings = JobSettings(target_lang="ar", batch_size=50)
    ep = Episode(episode)
    pipeline.analyze_episode(ep, "auto", "ar")
    assert ep.existing.misplaced and ep.stage == Stage.PENDING      # queued, not skipped
    assert pipeline.needs_repair(ep, settings)
    assert pipeline.estimate(ep, settings, 500).input_tokens == 0   # and it costs nothing

    pipeline.run_episode(ep, settings, TranslationCache(tmp_path / "cache.sqlite3"))

    info = extractor.probe(episode)
    fixed = info.tracks[-1]
    assert len(info.tracks) == 2 and fixed.is_ai and fixed.default
    assert _worst_distance(episode, fixed.index) < 15
    assert not ep.existing.misplaced and not pipeline.needs_repair(ep, settings)
    assert fixed.tags["anisub_translated"] == "2026-12-26T18:46:58" and fixed.tags["anisub_model"] == "test:model"
    assert _stream_md5(episode, f"0:{fixed.index}") == _stream_md5(translated, "0:0")
    assert (_stream_md5(episode, "0:v"), _stream_md5(episode, "0:a")) == before
    assert len([s for s in _attachments(episode)]) == 1             # the font is still there

    again = Episode(episode)
    pipeline.analyze_episode(again, "auto", "ar")
    assert again.stage == Stage.TRANSLATED


def test_translating_an_episode_with_fonts_end_to_end(episode, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "make_provider", lambda cfg: FakeProvider())
    ep = Episode(episode)
    pipeline.analyze_episode(ep, "auto", "ar")
    pipeline.run_episode(ep, JobSettings(target_lang="ar", batch_size=50), TranslationCache(tmp_path / "c.sqlite3"))
    info = extractor.probe(episode)
    assert _worst_distance(episode, info.tracks[-1].index) < 15
    assert ep.existing is not None and not ep.existing.misplaced


def _attachments(video):
    proc = binaries.check([binaries.tool_path("ffprobe"), "-v", "error", "-select_streams", "t",
                           "-show_entries", "stream=index", "-of", "csv=p=0", str(video)])
    return proc.stdout.split()
