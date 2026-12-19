import json

import pysubs2
import pytest

from anisub.core import translator as tr
from anisub.core.cache import CacheKey, TranslationCache
from anisub.core.glossary import Glossary, parse_scan

from conftest import FakeProvider


def make_subs(n: int) -> pysubs2.SSAFile:
    subs = pysubs2.SSAFile()
    for i in range(n):
        subs.append(pysubs2.SSAEvent(start=i * 2000, end=i * 2000 + 1500,
                                     text=f"Line {i}\\Nsecond half", name="Naruto"))
    return subs


def test_parse_response_accepts_fences_and_wrappers():
    raw = '```json\n[{"id": 1, "translated": "أ"}, {"id": 2, "translated": "ب"}]\n```'
    assert tr.parse_response(raw, [1, 2]) == {1: "أ", 2: "ب"}
    wrapped = json.dumps({"translations": [{"id": 1, "translated": "x"}]})
    assert tr.parse_response(wrapped, [1]) == {1: "x"}
    chatty = 'Here you go:\n[{"id": 1, "translated": "x"}]\nHope it helps!'
    assert tr.parse_response(chatty, [1]) == {1: "x"}


@pytest.mark.parametrize("raw", [
    "not json at all",
    '[{"id": 1, "translated": "a"}]',                                   # one line short
    '[{"id": 1, "translated": "a"}, {"id": 3, "translated": "b"}]',     # wrong id
    '[{"id": 1, "translated": "a"}, {"id": 2}]',                        # missing text
])
def test_parse_response_rejects_mismatches(raw):
    with pytest.raises(ValueError):
        tr.parse_response(raw, [1, 2])


def test_units_skip_drawings_comments_karaoke_and_merge_duplicates():
    subs = pysubs2.SSAFile()
    subs.append(pysubs2.SSAEvent(start=0, end=1000, text=r"{\p1}m 0 0 l 10 0 10 10{\p0}"))
    subs.append(pysubs2.SSAEvent(start=0, end=1000, text="note", type="Comment"))
    subs.append(pysubs2.SSAEvent(start=0, end=1000, text=r"{\k20}la{\k20}la"))
    subs.append(pysubs2.SSAEvent(start=2000, end=3000, text=r"{\pos(10,10)}SHOP"))
    subs.append(pysubs2.SSAEvent(start=2000, end=3000, text=r"{\pos(12,12)\blur2}SHOP"))
    subs.append(pysubs2.SSAEvent(start=4000, end=5000, text="Hello"))
    units = tr.build_units(subs)
    assert [u.source for u in units] == ["SHOP", "Hello"]
    assert units[0].event_indices == [3, 4]
    stats = tr.track_stats(units)
    assert (stats.lines, stats.units) == (3, 2)


def test_batches_and_context_window():
    units = tr.build_units(make_subs(250))
    batches = tr.make_batches(units, 100)
    assert [len(b) for b in batches] == [100, 100, 50]
    assert [len(b) for b in tr.make_batches(units[:205], 100)] == [100, 105]   # no tiny tail

    provider = FakeProvider()
    tr.Translator(provider, "sys", batch_size=100, context_lines=8).run(units)
    assert provider.calls == 3
    assert provider.requests[0]["context"] == []
    assert len(provider.requests[1]["context"]) == 8
    assert provider.requests[1]["context"][-1]["original"] == units[99].source
    assert provider.requests[1]["lines"][0] == {"id": 1, "text": units[100].source, "speaker": "Naruto"}
    assert all(u.translated for u in units)


def test_retry_then_split_on_bad_replies():
    units = tr.build_units(make_subs(10))
    provider = FakeProvider(fail_first=1)
    tr.Translator(provider, "sys", batch_size=100).run(units)
    assert provider.calls == 2 and all(u.translated for u in units)

    units = tr.build_units(make_subs(8))
    provider = FakeProvider(drop_line_when_over=4)    # always loses a line on big batches
    logs = []
    tr.Translator(provider, "sys", batch_size=100, log=logs.append).run(units)
    assert all(u.translated for u in units)
    assert any("Splitting" in line for line in logs)


def test_cache_resume_spends_no_api_calls(tmp_path):
    cache = TranslationCache(tmp_path / "c.sqlite3")
    key = CacheKey("hash", 2, "ar", "fake:fake-1", Glossary().hash())
    units = tr.build_units(make_subs(230))

    first = FakeProvider()
    tr.Translator(first, "sys", cache=cache, key=key, batch_size=100).run(units)
    assert first.calls == 3 and cache.count_batches(key) == 3

    again = tr.build_units(make_subs(230))
    second = FakeProvider()
    t = tr.Translator(second, "sys", cache=cache, key=key, batch_size=100)
    t.run(again)
    assert second.calls == 0 and t.cached_batches == 3
    assert [u.translated for u in again] == [u.translated for u in units]

    # A different glossary or model is a different key: nothing is reused.
    other = CacheKey("hash", 2, "ar", "fake:fake-1", Glossary("X", [("a", "b")]).hash())
    assert tr.load_cached(tr.build_units(make_subs(230)), cache, other, 100) == 0
    assert tr.load_cached(tr.build_units(make_subs(230)), cache, key, 100) == 230


def test_apply_translations_keeps_tags_and_honours_edits():
    subs = pysubs2.SSAFile()
    subs.append(pysubs2.SSAEvent(start=0, end=1000, text=r"{\an8}Hi{\i1} you\Nthere{\fad(0,100)}"))
    subs.append(pysubs2.SSAEvent(start=2000, end=3000, text="Bye"))
    units = tr.build_units(subs)
    units[0].translated = "أهلا[[TAG_1]] بك[[TAG_2]]هناك"
    units[1].translated = "وداعا"
    assert tr.display_text(units[0]) == r"Hi{\i1} you\Nthere"
    touched = tr.apply_translations(subs, units, {2: "إلى اللقاء"})
    assert touched == {0, 1}
    assert subs[0].text == r"{\an8}أهلا{\i1} بك\Nهناك{\fad(0,100)}"
    assert subs[1].text == "إلى اللقاء"


def test_prompt_mentions_rules_and_glossary():
    prompt = tr.build_system_prompt("ja", "ar", Glossary("Naruto", [("Hokage", "هوكاجي")]))
    for needle in ("فصحى", "سينباي", "تشان", "ناكاما", "Hokage → هوكاجي", "[[TAG_1]]", "Japanese"):
        assert needle in prompt
    english = tr.build_system_prompt("auto", "en")
    assert "Senpai" in english and "فصحى" not in english


def test_glossary_hash_and_scan_parsing():
    a = Glossary("Show", [("Luffy", "لوفي"), ("Zoro", "زورو")])
    b = Glossary("Show", [("Zoro", "زورو"), ("Luffy", "لوفي"), ("", "")])
    assert a.hash() == b.hash() != Glossary("Show", [("Luffy", "لوفي")]).hash()
    assert a.merge([("luffy", "x"), ("Nami", "نامي")]) == 1
    raw = 'Sure!\n```json\n[{"original": "Nami", "target": "نامي"}, {"original": "", "target": "x"}]\n```'
    assert parse_scan(raw) == [("Nami", "نامي")]
