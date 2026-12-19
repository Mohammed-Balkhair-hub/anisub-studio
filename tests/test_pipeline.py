"""End-to-end: build a real MKV with ffmpeg, translate it with a fake LLM, check the mux."""

import pytest

from anisub.core import binaries, extractor, muxer, pipeline
from anisub.core.cache import TranslationCache
from anisub.core.pipeline import Episode, JobSettings, Stage

from conftest import FakeProvider

pytestmark = pytest.mark.skipif(not binaries.have_ffmpeg(), reason="ffmpeg not installed")

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Open Sans,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,60,60,40,1
Style: Sign,Impact,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,8,60,60,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _ts(ms: int) -> str:
    return f"0:00:{ms // 1000:02d}.{(ms % 1000) // 10:02d}"


def _dialogue_track(path, lines=24):
    rows = [
        f"Dialogue: 0,{_ts(i * 100)},{_ts(i * 100 + 90)},Default,Sakura,0,0,0,,"
        + (r"Naruto-kun, {\i1}wait{\i0} for me!\NPlease!" if i % 2 else f"Line number {i}, Sensei.")
        for i in range(lines)
    ]
    rows.append(r"Dialogue: 1,0:00:00.50,0:00:01.50,Sign,,0,0,0,,{\p1}m 0 0 l 50 0 50 50 0 50{\p0}")
    path.write_text(ASS_HEADER + "\n".join(rows) + "\n", encoding="utf-8")


def _signs_track(path):
    rows = [rf"Dialogue: 0,{_ts(i * 500)},{_ts(i * 500 + 400)},Sign,,0,0,0,,{{\pos(640,80)}}Ramen Shop {i}"
            for i in range(3)]
    path.write_text(ASS_HEADER + "\n".join(rows) + "\n", encoding="utf-8")


def _stream_md5(video, spec):
    proc = binaries.check([binaries.tool_path("ffmpeg"), "-v", "error", "-i", str(video),
                           "-map", spec, "-c", "copy", "-f", "md5", "-"])
    return proc.stdout.strip()


@pytest.fixture
def episode(tmp_path):
    signs, dialogue = tmp_path / "signs.ass", tmp_path / "dialogue.ass"
    _signs_track(signs)
    _dialogue_track(dialogue)
    video = tmp_path / "Show - 01.mkv"
    binaries.check([
        binaries.tool_path("ffmpeg"), "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=duration=3:size=320x180:rate=12",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-i", str(signs), "-i", str(dialogue),
        "-map", "0:v", "-map", "1:a", "-map", "2:0", "-map", "3:0",
        "-c:v", "mpeg4", "-c:a", "aac", "-c:s", "ass",
        "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=Signs & Songs",
        "-metadata:s:s:1", "language=eng", "-metadata:s:s:1", "title=Full Subtitles",
        "-disposition:s:0", "default", "-disposition:s:1", "0",
        str(video),
    ])
    return video


def test_smart_track_selection(episode):
    ep = Episode(episode)
    pipeline.analyze_episode(ep, "auto", "ar")
    assert ep.stage == Stage.PENDING
    assert [t.title for t in ep.info.tracks] == ["Signs & Songs", "Full Subtitles"]
    assert ep.track.title == "Full Subtitles"          # not the default-flagged signs track
    assert ep.track.stats.lines == 24                  # the drawing line is not counted
    assert not ep.has_ai


def test_translate_embed_resume_and_undo(episode, tmp_path, monkeypatch):
    providers = []

    def fake_make_provider(cfg):
        providers.append(FakeProvider())
        return providers[-1]

    monkeypatch.setattr(pipeline, "make_provider", fake_make_provider)
    cache = TranslationCache(tmp_path / "cache.sqlite3")
    settings = JobSettings(target_lang="ar", batch_size=10)

    video_md5, audio_md5 = _stream_md5(episode, "0:v"), _stream_md5(episode, "0:a")
    ep = Episode(episode)
    pipeline.analyze_episode(ep, "auto", "ar")

    stages = []
    out = pipeline.run_episode(ep, settings, cache, on_stage=lambda s, p: stages.append(s))
    assert out == episode and ep.has_ai
    assert stages[0] == Stage.EXTRACTING and stages[-1] == Stage.DONE and Stage.MUXING in stages
    assert providers[0].calls == 3                     # 24 lines / 10 → 10 + 14 … see make_batches

    info = extractor.probe(episode)
    assert [t.title for t in info.tracks] == ["Signs & Songs", "Full Subtitles", "Arabic [AniSub AI]"]
    ai = info.tracks[-1]
    assert ai.language == "ara" and ai.default and not info.tracks[0].default
    # Lossless: the video and audio packets are bit-identical to the original.
    assert _stream_md5(episode, "0:v") == video_md5
    assert _stream_md5(episode, "0:a") == audio_md5
    assert not list(episode.parent.glob("*.anisub-tmp*"))

    # The embedded track really is the Arabic one, with tags and RTL marks intact.
    extractor.extract_tracks(info, [ai])
    text = ai.path.read_text(encoding="utf-8-sig")
    assert "مرحبا" in text and r"{\i1}" in text and chr(0x202B) in text
    assert r"{\p1}m 0 0 l 50 0" in text                # drawing untouched
    assert ",178" in text.split("[Events]")[0]

    # Second run: everything comes from the checkpoint cache and replaces the old track.
    pipeline.run_episode(ep, settings, cache)
    assert providers[1].calls == 0
    assert len(extractor.probe(episode).tracks) == 3

    # Manual edit wins on the next mux.
    pipeline.save_edits(ep, settings, cache, {1: "سطر معدّل يدويًا"})
    rows = pipeline.preview_rows(ep, settings, cache)
    assert rows[0].edited and rows[0].translated == "سطر معدّل يدويًا" and rows[1].translated
    pipeline.run_episode(ep, settings, cache)
    info = extractor.probe(episode)
    extractor.extract_tracks(info, [info.tracks[-1]])
    assert "سطر معدّل يدويًا" in info.tracks[-1].path.read_text(encoding="utf-8-sig")

    # Undo.
    assert pipeline.remove_ai_output(ep, "ar") == 1
    info = extractor.probe(episode)
    assert [t.title for t in info.tracks] == ["Signs & Songs", "Full Subtitles"]
    assert info.tracks[0].default and not ep.has_ai
    assert _stream_md5(episode, "0:v") == video_md5


def test_sidecar_mode(episode, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "make_provider", lambda cfg: FakeProvider())
    cache = TranslationCache(tmp_path / "cache.sqlite3")
    settings = JobSettings(target_lang="ar", output_mode=pipeline.SIDECAR)
    before = episode.stat().st_mtime_ns
    ep = Episode(episode)
    pipeline.analyze_episode(ep, "auto", "ar")
    out = pipeline.run_episode(ep, settings, cache)
    assert out.name == "Show - 01.ar.ass" and out.read_bytes().startswith(b"\xef\xbb\xbf")
    assert episode.stat().st_mtime_ns == before          # the video itself is never touched
    assert pipeline.remove_ai_output(ep, "ar") == 1 and not out.exists()


def test_mp4_gets_a_sibling_mkv(episode, tmp_path, monkeypatch):
    mp4 = tmp_path / "clip.mp4"
    binaries.check([binaries.tool_path("ffmpeg"), "-y", "-v", "error", "-i", str(episode),
                    "-map", "0:v", "-map", "0:a", "-map", "0:s:1", "-c:v", "copy", "-c:a", "copy",
                    "-c:s", "mov_text", str(mp4)])
    monkeypatch.setattr(pipeline, "make_provider", lambda cfg: FakeProvider())
    ep = Episode(mp4)
    pipeline.analyze_episode(ep, "auto", "ar")
    assert ep.track is not None and ep.track.codec == "mov_text"
    out = pipeline.run_episode(ep, JobSettings(), TranslationCache(tmp_path / "c.sqlite3"))
    assert out == tmp_path / "clip.mkv" and mp4.exists()
    titles = [t.title for t in extractor.probe(out).tracks]
    assert titles[-1] == "Arabic [AniSub AI]" and len(titles) == 2
    assert muxer.has_ai_track(out)


def test_already_translated_episodes_are_recognised_when_added_again(episode, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "make_provider", lambda cfg: FakeProvider())
    cache = TranslationCache(tmp_path / "cache.sqlite3")
    settings = JobSettings(target_lang="ar", batch_size=50)
    first = Episode(episode)
    pipeline.analyze_episode(first, "auto", "ar")
    assert first.stage == Stage.PENDING and first.existing is None
    pipeline.run_episode(first, settings, cache)
    assert first.existing is not None and first.existing.where == "embedded"

    # The stamp travels inside the file, on the track itself.
    ai = extractor.probe(episode).tracks[-1]
    assert ai.tags["anisub_target"] == "ar" and ai.tags["anisub_model"] == settings.llm.cache_id
    assert ai.tags["anisub_translated"][:10] == muxer.timestamp()[:10]

    # A fresh session, the same folder dropped in again:
    again = Episode(episode)
    pipeline.analyze_episode(again, "auto", "ar")
    assert again.stage == Stage.TRANSLATED and again.has_ai
    assert again.existing.date == muxer.timestamp()[:10] and again.existing.model == settings.llm.cache_id
    assert again.track.title == "Full Subtitles"          # still points at the source track

    # ...but it is only "done" for that language.
    pipeline.refresh_existing(again, "es")
    assert again.stage == Stage.PENDING and again.existing is None
    pipeline.refresh_existing(again, "ar")
    assert again.stage == Stage.TRANSLATED

    # "Translate again" overrides the skip; removing the track clears the status.
    again.force = True
    pipeline.analyze_episode(again, "auto", "ar")
    assert again.stage == Stage.PENDING and again.existing is not None
    assert pipeline.remove_ai_output(again, "ar") == 1 and again.existing is None
    fresh = Episode(episode)
    pipeline.analyze_episode(fresh, "auto", "ar")
    assert fresh.stage == Stage.PENDING


def test_sidecar_translations_are_recognised_too(episode, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "make_provider", lambda cfg: FakeProvider())
    settings = JobSettings(target_lang="ar", output_mode=pipeline.SIDECAR)
    ep = Episode(episode)
    pipeline.analyze_episode(ep, "auto", "ar")
    pipeline.run_episode(ep, settings, TranslationCache(tmp_path / "c.sqlite3"))
    again = Episode(episode)
    pipeline.analyze_episode(again, "auto", "ar")
    assert again.stage == Stage.TRANSLATED and again.existing.where == "sidecar"
    assert again.existing.date == muxer.timestamp()[:10] and again.existing.model == settings.llm.cache_id
    # A subtitle file the user made themselves is never mistaken for ours.
    other = Episode(episode)
    muxer.sidecar_path(episode, "es").write_text("[Script Info]\nTitle: my own subs\n", encoding="utf-8")
    pipeline.analyze_episode(other, "auto", "es")
    assert other.stage == Stage.PENDING and other.existing is None
