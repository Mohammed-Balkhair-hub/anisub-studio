"""Image-based subtitles: decoding PGS / VobSub, preparing pictures, OCR and the full pipeline."""

import difflib
from pathlib import Path

import pytest
from PIL import Image

import pgs_writer as pw
from anisub.core import binaries, bitmap_subs as bs, extractor, ocr, pipeline
from anisub.core.cache import TranslationCache
from anisub.core.pipeline import Episode, JobSettings, Stage

from conftest import FakeProvider

needs_font = pytest.mark.skipif(pw.find_font(40) is None, reason="no TrueType font to render with")
needs_ffmpeg = pytest.mark.skipif(not binaries.have_ffmpeg(), reason="ffmpeg not installed")

LINES = [
    "Sensei, is it true that the festival\nstarts tonight?",
    "Haruka-chan! Wait for me!",
    "Don't worry, Onii-chan.\nI'll protect everyone.",
    "Captain Ren-sama has ordered us to retreat.",
    "We are nakama. I won't leave you behind.",
    "Five hundred years... and nothing has changed.",
]


def _events(lines, canvas=(1920, 1080), size=54, top_every=0):
    events = []
    for i, text in enumerate(lines):
        image = pw.render_text(text, size)
        top = bool(top_every) and i % top_every == top_every - 1
        y = 40 if top else canvas[1] - 60 - image.height
        events.append((i * 3000 + 500, i * 3000 + 2800, image, (canvas[0] - image.width) // 2, y))
    return events


# ---------------------------------------------------------------------------- decoding


@needs_font
def test_pgs_stream_is_decoded_with_timing_position_and_pixels(tmp_path):
    events = _events(LINES, top_every=3)
    pw.write_sup(tmp_path / "a.sup", events)
    decoded = bs.parse_sup(tmp_path / "a.sup")
    assert len(decoded) == len(LINES) == bs.count_sup_events(tmp_path / "a.sup")
    for (start, end, image, x, y), sub in zip(events, decoded):
        assert (sub.start, sub.end) == (start, end)
        assert (sub.x, sub.y) == (x, y) and sub.image.size == image.size
        assert (sub.canvas_width, sub.canvas_height) == (1920, 1080)
        # Same shape: the opaque area of the decoded picture matches the rendered text.
        assert sub.image.getchannel("A").getbbox() == image.getchannel("A").getbbox()
    assert [sub.is_top for sub in decoded] == [False, False, True, False, False, True]


@needs_font
def test_faded_in_subtitles_keep_their_most_opaque_picture(tmp_path):
    pw.write_sup(tmp_path / "fade.sup", _events(LINES[:2]), fade_in=True)
    decoded = bs.parse_sup(tmp_path / "fade.sup")
    assert len(decoded) == 2                                  # the palette update is not a new line
    assert decoded[0].image.getchannel("A").getextrema()[1] > 240


def test_pgs_run_length_decoding():
    # 3 literal pixels, a run of 5 x colour 7, a run of 70 zeros (14-bit form), end of line.
    data = bytes([1, 2, 3, 0, 0x85, 7, 0, 0x40, 70, 0, 0])
    row = bs._decode_pgs_rle(data, 78, 1)
    assert row == bytes([1, 2, 3]) + bytes([7]) * 5 + bytes(70)
    assert bs._decode_pgs_rle(bytes([9, 0, 0]), 4, 2) == bytes([9, 0, 0, 0, 0, 0, 0, 0])   # padded


def test_damaged_or_empty_streams_do_not_crash(tmp_path):
    (tmp_path / "bad.sup").write_bytes(b"PG" + b"\x00" * 5 + b"garbage" * 20)
    assert bs.parse_sup(tmp_path / "bad.sup") == []
    (tmp_path / "empty.sup").write_bytes(b"")
    assert bs.parse_sup(tmp_path / "empty.sup") == [] and bs.count_sup_events(tmp_path / "empty.sup") == 0


@needs_font
@needs_ffmpeg
def test_dvd_vobsub_packets_are_decoded(tmp_path):
    events = _events(LINES, canvas=(720, 480), size=26)
    pw.write_sup(tmp_path / "dvd.sup", events, canvas=(720, 480))
    mkv = tmp_path / "dvd.mkv"
    proc = binaries.run([
        binaries.tool_path("ffmpeg"), "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=black:s=720x480:d=20:r=2", "-i", str(tmp_path / "dvd.sup"),
        "-map", "0:v", "-map", "1:0", "-c:v", "mpeg4", "-c:s", "dvdsub", str(mkv)])
    if proc.returncode != 0:
        pytest.skip("this ffmpeg build cannot encode DVD subtitles")
    info = extractor.probe(mkv)
    track = info.tracks[0]
    assert track.codec == "dvd_subtitle" and track.is_image
    extractor.extract_tracks(info, [track])
    decoded = bs.load_images(track.raw_path, track.codec)
    assert len(decoded) == len(LINES) == bs.count_events(track.raw_path, track.codec)
    first = decoded[0]
    # (ffmpeg rebases a subtitle-only input to start at zero, so compare spacing, not offsets.)
    assert abs((decoded[1].start - first.start) - 3000) <= 60
    # This fixture carries no explicit end time; an event then lasts until the next one at most.
    assert first.start < first.end <= decoded[1].start
    assert (first.canvas_width, first.canvas_height) == (720, 480)
    assert abs(first.image.width - events[0][2].width) <= 30 and not first.is_top   # cropped to ink


# ------------------------------------------------------------------------- preparation


@needs_font
def test_pictures_become_dark_text_on_white_and_dvd_sizes_are_enlarged():
    white = pw.render_text("Hello there", 54)
    prepared = ocr.reading_image(white, 1080, 1080)
    assert prepared.mode == "L" and prepared.getpixel((2, 2)) == 255          # white margin
    assert prepared.getextrema()[0] < 40                                      # dark glyphs
    assert prepared.size == (white.width + 2 * ocr.PADDING, white.height + 2 * ocr.PADDING)
    # The black outline merges into the background instead of doubling every stroke.
    dark_share = prepared.histogram()[0:80]
    assert sum(dark_share) < 0.5 * prepared.width * prepared.height

    yellow = ocr.reading_image(pw.render_text("Hello there", 54, color=(250, 240, 90)), 1080, 1080)
    assert yellow.getextrema()[0] < 60

    small = pw.render_text("Hello there", 26)
    enlarged = ocr.reading_image(small, 480, 2160)
    assert enlarged.width > 4 * small.width                                   # 480p -> x4.5


def test_sheets_group_pictures_and_lines_are_mapped_back():
    pictures = [Image.new("L", (300 + 40 * i, 120), 255) for i in range(7)]
    sheets = ocr.build_sheets(pictures, max_height=700, max_count=10)
    assert [len(slots) for _, slots in sheets] == [3, 3, 1]
    assert sorted(slot.index for _, slots in sheets for slot in slots) == list(range(7))
    sheet, slots = sheets[0]
    assert sheet.width == 380 and all(slot.bottom - slot.top == 120 for slot in slots)

    class Engine(ocr.OcrEngine):
        sheet_height, sheet_count = 700, 10

        def recognize(self, image, lang_key):
            # Two rows per picture, returned out of order; the lower row comes in two pieces.
            lines = []
            for n in range(image.height // 176):
                top = ocr.GAP // 2 + n * (120 + 56)
                lines += [ocr.OcrLine("you?", 200, top + 70, 260, top + 100),
                          ocr.OcrLine("How are", 40, top + 72, 180, top + 102),
                          ocr.OcrLine("Hello.", 60, top + 20, 200, top + 50)]
            return lines

    images = [bs.SubImage(i * 1000, i * 1000 + 900, Image.new("RGBA", (300, 64), (255, 255, 255, 255)))
              for i in range(4)]
    progress = []
    texts = ocr.read_images(images, "en", engine=Engine(), progress=lambda d, t: progress.append((d, t)))
    assert texts == ["Hello.\nHow are you?"] * 4 and progress[-1] == (4, 4)


def test_typical_ocr_slips_are_repaired_for_english_only():
    fixes = {
        "Ill protect everyone.": "I'll protect everyone.",
        "I'II be back. We'Il see.": "I'll be back. We'll see.",
        '"IIlusion" is the word.': '"Illusion" is the word.',
        "lt's fine, l'm okay. lf l go...": "It's fine, I'm okay. If I go...",
        "Wait .. what ?": "Wait... what?",
        "-Is that all?": "- Is that all?",
        "I will go. Illusion. I'm ill.": "I will go. Illusion. I'm ill.",      # left alone
    }
    for raw, fixed in fixes.items():
        assert ocr.clean_text(raw, "en") == fixed
    assert ocr.clean_text("Ill  y a un problème", "fr") == "Ill y a un problème"   # not English
    assert ocr.resolve_language("jpn", "auto") == "ja"
    assert ocr.resolve_language("", "es") == "es" and ocr.resolve_language("und", "auto") == "en"


def test_ocr_results_become_a_normal_subtitle_file():
    blank = Image.new("RGBA", (400, 60), (255, 255, 255, 255))
    images = [bs.SubImage(0, 1000, blank, 760, 950), bs.SubImage(1050, 2000, blank, 760, 950),
              bs.SubImage(3000, 4000, blank, 760, 40), bs.SubImage(5000, 6000, blank, 760, 950)]
    subs = extractor.subs_from_images(images, ["Same line", "Same line", "Top sign\nsecond row", ""])
    assert [(e.start, e.end, e.text) for e in subs] == [
        (0, 2000, "Same line"),                               # re-sent picture merged
        (3000, 4000, r"{\an8}Top sign\Nsecond row"),          # top of the frame, two rows
    ]
    assert subs.info["PlayResY"] == "1080" and subs.styles["Default"].fontsize == 62


# --------------------------------------------------------------------------- pipeline


def _mkv_with_pgs(tmp_path, lines, *, with_text_signs=False):
    pw.write_sup(tmp_path / "full.sup", _events(lines))
    cmd = [binaries.tool_path("ffmpeg"), "-y", "-v", "error",
           "-f", "lavfi", "-i", "testsrc=duration=20:size=320x180:rate=4",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=20", "-i", str(tmp_path / "full.sup")]
    maps = ["-map", "0:v", "-map", "1:a", "-map", "2:0"]
    meta = ["-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "title=English (PGS)"]
    if with_text_signs:
        signs = tmp_path / "signs.srt"
        signs.write_text("1\n00:00:01,000 --> 00:00:02,000\nRAMEN SHOP\n", encoding="utf-8")
        cmd += ["-i", str(signs)]
        maps += ["-map", "3:0"]
        meta += ["-metadata:s:s:1", "language=eng", "-metadata:s:s:1", "title=Signs"]
    video = tmp_path / "Disc Rip - 01.mkv"
    binaries.check(cmd + maps + ["-c:v", "mpeg4", "-c:a", "aac", "-c:s:0", "copy"]
                   + (["-c:s:1", "srt"] if with_text_signs else []) + meta + [str(video)])
    return video


class _FakeEngine(ocr.OcrEngine):
    name = "fake"


@pytest.fixture
def fake_ocr(monkeypatch):
    """Replace the recogniser itself, so the pipeline test runs on machines without OCR."""
    calls = []

    def read(images, lang_key, *, engine=None, progress=None, cancel=None):
        calls.append((len(images), lang_key))
        if progress:
            progress(len(images), len(images))
        return [LINES[i % len(LINES)] for i in range(len(images))]

    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "engine_for", lambda lang_key, preferred="auto": _FakeEngine())
    monkeypatch.setattr(ocr, "read_images", read)
    return calls


@needs_font
@needs_ffmpeg
def test_image_only_episode_is_read_translated_and_embedded(tmp_path, monkeypatch, fake_ocr):
    video = _mkv_with_pgs(tmp_path, LINES * 3)
    monkeypatch.setattr(pipeline, "make_provider", lambda cfg: FakeProvider())
    ep = Episode(video)
    seen = []
    pipeline.analyze_episode(ep, "auto", "ar", progress=lambda d, t: seen.append((d, t)))

    assert ep.stage == Stage.PENDING and ep.track.codec == "hdmv_pgs_subtitle"
    assert ep.track.ready and ep.track.stats.lines == 18 and seen[-1] == (18, 18)
    assert "18 lines (OCR)" in ep.track.label() and fake_ocr == [(18, "en")]
    text = ep.track.path.read_text(encoding="utf-8")
    assert r"Don't worry, Onii-chan.\NI'll protect everyone." in text

    out = pipeline.run_episode(ep, JobSettings(batch_size=10), TranslationCache(tmp_path / "c.sqlite3"))
    tracks = extractor.probe(out).tracks
    assert [t.codec for t in tracks] == ["hdmv_pgs_subtitle", "ass"]          # the original stays
    assert tracks[1].title == "Arabic [AniSub AI]" and tracks[1].language == "ara"

    # Adding the remuxed file again reuses the OCR result instead of reading it twice.
    again = Episode(out)
    pipeline.analyze_episode(again, "auto", "ar")
    assert again.track.codec == "hdmv_pgs_subtitle" and len(fake_ocr) == 1


@needs_font
@needs_ffmpeg
def test_full_image_track_beats_a_tiny_text_signs_track(tmp_path, fake_ocr):
    video = _mkv_with_pgs(tmp_path, LINES * 4, with_text_signs=True)
    ep = Episode(video)
    pipeline.analyze_episode(ep, "auto", "ar")
    assert [t.codec for t in ep.info.tracks] == ["hdmv_pgs_subtitle", "subrip"]
    assert ep.track.codec == "hdmv_pgs_subtitle"

    # Picking the other track by hand, then the image one again, needs no second OCR pass.
    ep.track_index = ep.info.tracks[1].index
    pipeline.prepare_track(ep)
    ep.track_index = ep.info.tracks[0].index
    pipeline.prepare_track(ep)
    assert len(fake_ocr) == 1


@needs_font
@needs_ffmpeg
def test_without_an_ocr_engine_the_episode_is_reported_not_crashed(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    ep = Episode(_mkv_with_pgs(tmp_path, LINES))
    pipeline.analyze_episode(ep, "auto", "ar")
    assert ep.stage == Stage.NO_SUBS and ep.no_subs_reason == "image"
    assert "unsupported" in ep.info.tracks[0].label()


# ------------------------------------------------------------------- the real engines


def _real_engines():
    found = []
    for name in ("vision", "rapidocr"):
        try:
            found.append(ocr.get_engine(name))
        except ocr.OcrUnavailable:
            pass
    return found


@needs_font
@pytest.mark.parametrize("engine", _real_engines(), ids=lambda e: e.name)
def test_real_engine_reads_rendered_subtitles(engine, tmp_path):
    pw.write_sup(tmp_path / "real.sup", _events(LINES, top_every=4))
    images = bs.parse_sup(tmp_path / "real.sup")
    texts = ocr.read_images(images, "en", engine=engine)
    scores = [difflib.SequenceMatcher(None, got, want).ratio() for got, want in zip(texts, LINES)]
    # Thresholds leave room for font-rendering differences between machines.
    assert min(scores) > 0.9, list(zip(texts, LINES))
    assert sum(scores) / len(scores) > 0.97, list(zip(texts, LINES))
