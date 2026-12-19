import pysubs2

from anisub.core import arabic_rtl as ar


def test_each_visual_line_is_wrapped_and_punctuation_pinned():
    out = ar.rtl_wrap(r"{\an8}مرحبا!\Nكيف حالك؟")
    first, second = out.split(r"\N")
    assert first == "{\\an8}" + ar.RLE + "مرحبا!" + ar.RLM + ar.PDF
    assert second == ar.RLE + "كيف حالك؟" + ar.RLM + ar.PDF


def test_latin_only_lines_are_left_alone():
    assert ar.rtl_wrap("Tokyo Tower") == "Tokyo Tower"


def test_wrapping_is_idempotent():
    once = ar.rtl_wrap("ماذا...")
    assert ar.rtl_wrap(once) == once


def test_arabic_punctuation_outside_tags_only():
    assert ar.fix_punctuation("ماذا? نعم, لا;") == "ماذا؟ نعم، لا؛"
    assert ar.fix_punctuation(r"{\fad(100,200)}ماذا?") == r"{\fad(100,200)}ماذا؟"
    assert ar.fix_punctuation("What? 1,000") == "What? 1,000"


def test_prepare_sets_charset_font_and_bom(tmp_path):
    subs = pysubs2.SSAFile()
    subs.styles["Signs"] = pysubs2.SSAStyle(fontname="Fancy Font")
    subs.append(pysubs2.SSAEvent(start=0, end=1000, text="مرحبا!"))
    subs.append(pysubs2.SSAEvent(start=0, end=1000, text="Sign", style="Signs"))
    ar.prepare(subs, {0}, "Noto Sans Arabic")
    assert subs.styles["Default"].encoding == 178
    assert subs.styles["Default"].fontname == "Noto Sans Arabic"
    assert subs.styles["Signs"].encoding == 178
    assert subs.styles["Signs"].fontname == "Fancy Font"      # untouched style keeps its font
    assert subs[0].text.startswith(ar.RLE) and subs[1].text == "Sign"

    path = tmp_path / "out.ar.ass"
    ar.save_ass(subs, path)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                      # UTF-8 BOM
    assert ",178" in raw.decode("utf-8-sig").split("[Events]")[0]


def test_punctuation_lands_on_the_correct_side_in_a_left_to_right_renderer():
    """Simulate libass: it lays lines out as LEFT-TO-RIGHT paragraphs unless Encoding is -1.

    Unfixed, the sentence-final punctuation of an Arabic line is pushed to the far right
    (visually the *start* of the sentence). With the embedding marks it must come out at the
    far left, where an Arabic sentence ends.
    """
    import pytest

    bidi = pytest.importorskip("bidi")
    controls = {chr(c) for c in (0x202A, 0x202B, 0x202C, 0x200E, 0x200F)}

    def on_screen(text: str) -> str:
        shown = bidi.get_display(text, base_dir="L")
        return "".join(ch for ch in shown if ch not in controls)

    for raw, mark in (("ماذا قلت للتو!", "!"), ("انتظريني...", "."), ("لن أتركك يا Ren-سان!", "!"),
                      ("هل أنت بخير؟", "؟")):
        if mark != "؟":   # the Arabic question mark is a strong RTL character, never misplaced
            assert on_screen(raw).endswith(mark)                # the bug being fixed
        fixed = on_screen(ar.fix_line(raw))
        assert fixed.startswith(mark), raw                      # punctuation at the left edge
        assert fixed.endswith(raw[0]), raw                      # first letter at the right edge
