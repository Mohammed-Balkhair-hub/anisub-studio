from anisub.core import tags


def test_protect_hides_leading_block_and_numbers_inner_tags():
    p = tags.protect(r"{\pos(320,40)\an8}Hello{\i1} there\Nmy{\i0} friend")
    assert p.prefix == r"{\pos(320,40)\an8}"
    assert p.text == "Hello[[TAG_1]] there[[TAG_2]]my[[TAG_3]] friend"
    assert p.tags == [r"{\i1}", r"\N", r"{\i0}"]


def test_restore_round_trip():
    src = r"{\an8}Wait{\i1}, what?\NNo way{\i0}!{\fad(0,200)}"
    p = tags.protect(src)
    assert tags.restore(p, p.text) == src


def test_restore_tolerates_sloppy_placeholders():
    p = tags.protect(r"A{\i1}B\NC")
    out = tags.restore(p, "أ[[ tag_1 ]]ب[[TAG_٢]]ج")
    assert out == "أ{\\i1}ب\\Nج"


def test_lost_override_tags_are_reapplied_and_unknown_ones_dropped():
    p = tags.protect(r"A{\c&H0000FF&}B")
    assert tags.restore(p, "مرحبا [[TAG_9]]") == r"{\c&H0000FF&}مرحبا "
    assert tags.missing_placeholders(p, "مرحبا") == [1]


def test_drawings_and_karaoke_are_detected():
    assert tags.is_drawing(r"{\p1}m 0 0 l 100 0 100 100 0 100{\p0}")
    assert not tags.is_drawing(r"{\pos(1,2)}Sign")
    assert tags.is_karaoke(r"{\k20}ko{\k30}no")
    assert not tags.is_karaoke(r"{\i1}kono")


def test_plain_text():
    assert tags.plain_text(r"{\i1}Hello\Nworld{\i0}") == "Hello world"
