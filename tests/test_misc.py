import re
from pathlib import Path

from anisub.core import cost, languages, llm, updater
from anisub.core.extractor import MediaInfo, SubTrack, best_track, find_videos, natural_key, score_tracks
from anisub.core.pipeline import Stage
from anisub.core.translator import TrackStats

SRC = Path(__file__).resolve().parents[1] / "src" / "anisub"


def test_every_ui_string_exists_in_both_languages():
    from anisub.ui.i18n import STRINGS

    used = set()
    for path in (SRC / "ui").glob("*.py"):
        used |= set(re.findall(r'\btrb?\(\s*"([a-z_]+\.[a-z_0-9]+)"', path.read_text(encoding="utf-8")))
    used |= {f"status.{value}" for name, value in vars(Stage).items()
             if name.isupper() and isinstance(value, str)}
    assert len(used) > 80
    for lang, table in STRINGS.items():
        missing = sorted(used - set(table))
        assert not missing, f"{lang} is missing {missing}"
    assert set(STRINGS["en"]) == set(STRINGS["ar"])
    for key, text in STRINGS["en"].items():   # same placeholders in both languages
        assert set(re.findall(r"\{(\w+)\}", text)) == set(re.findall(r"\{(\w+)\}", STRINGS["ar"][key])), key


def _track(index, title, lines, lang="eng", **kw):
    track = SubTrack(index=index, sub_index=index - 2, codec=kw.pop("codec", "ass"),
                     language=lang, title=title, **kw)
    track.stats = TrackStats(lines=lines, chars=lines * 30, units=lines)
    return track


def test_dialogue_track_beats_signs_default_and_bitmap_tracks():
    info = MediaInfo(Path("x.mkv"), tracks=[
        _track(2, "Signs & Songs", 38, default=True, forced=True),
        _track(3, "Full Subtitles", 356),
        _track(4, "Japanese", 349, lang="jpn"),
        _track(5, "English (DVB)", 0, codec="dvb_subtitle"),
        _track(6, "Arabic [AniSub AI]", 356, lang="ara"),
    ])
    score_tracks(info, languages.AUTO)
    assert best_track(info).index == 3
    score_tracks(info, "ja")                       # an explicit source language wins
    assert best_track(info).index == 4
    assert "unsupported" in info.tracks[3].label() and "356 lines" in info.tracks[1].label()


def test_image_only_files_are_explained():
    from anisub.core import pipeline
    from anisub.ui.i18n import i18n
    from anisub.ui.queue_table import status_text, status_tooltip

    i18n.lang = "en"
    ep = pipeline.Episode(Path("x.mkv"), stage=Stage.NO_SUBS, no_subs_reason="image")
    assert status_text(ep) == "Image subtitles only" and "OCR" in status_tooltip(ep)
    ep.no_subs_reason = "none"
    assert status_text(ep) == "No subtitles found" and "no subtitle track" in status_tooltip(ep)


def test_untitled_tracks_fall_back_to_line_count():
    info = MediaInfo(Path("x.mkv"), tracks=[_track(2, "", 41), _track(3, "", 388)])
    score_tracks(info)
    assert best_track(info).index == 3


def test_find_videos_and_natural_sort(tmp_path):
    for name in ("Ep 10.mkv", "Ep 2.mkv", "notes.txt", "Ep 1.mp4", ".hidden.mkv"):
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "Extras").mkdir()
    (tmp_path / "Extras" / "OVA.mkv").write_bytes(b"")
    assert [p.name for p in find_videos(tmp_path)] == ["Ep 1.mp4", "Ep 2.mkv", "Ep 10.mkv"]
    assert len(find_videos(tmp_path, recursive=True)) == 4
    assert find_videos(tmp_path / "notes.txt") == []
    assert natural_key(Path("e2")) < natural_key(Path("e10"))


def test_cost_estimate_scales_and_formats():
    stats = TrackStats(lines=350, chars=350 * 38, units=350, tokens=3500)
    common = dict(system_tokens=700, target_lang="ar", batch_size=100, context_lines=8)
    mini = cost.estimate_episode(stats, provider=llm.OPENAI, model="gpt-6-luna", **common)
    big = cost.estimate_episode(stats, provider=llm.OPENAI, model="gpt-6.3-astra", **common)
    local = cost.estimate_episode(stats, provider=llm.CUSTOM, model="llama3.1", **common)
    assert 0 < mini.cost < big.cost < 1 and local.cost is None
    assert mini.input_tokens > 3500 and mini.output_tokens > 3500
    total = mini + mini
    assert total.episodes == 2 and abs(total.cost - 2 * mini.cost) < 1e-9
    assert cost.format_cost(total, llm.OPENAI).startswith(("~$", "< $"))
    assert cost.format_cost(local, llm.CUSTOM) == "Free (local)"
    assert cost.price_for(llm.ANTHROPIC, "claude-sonnet-5-5") == (2.0, 10.0)
    assert cost.price_for(llm.GEMINI, "gemini-3.5-flash-lite") == (0.30, 2.50)
    assert cost.price_for(llm.OPENAI, "gpt-6.1-terra") == (1.0, 5.0)
    # Every built-in suggestion has a price, so the estimate never reads "unknown" by default.
    for provider in (llm.OPENAI, llm.ANTHROPIC, llm.GEMINI):
        for model in llm.MODELS[provider]:
            assert cost.price_for(provider, model), model


def test_retired_models_in_saved_settings_move_to_their_successor(tmp_path):
    import json

    from anisub import config

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"provider": "gemini", "models": {
        "gemini": "gemini-2.5-flash", "openai": "gpt-4o-mini", "anthropic": "claude-opus-5-5"}}))
    settings = config.Settings(path)
    assert settings.model("gemini") == "gemini-3.5-flash-lite"
    assert settings.model("openai") == "gpt-6-luna"
    assert settings.model("anthropic") == "claude-opus-5-5"            # still current: untouched
    assert json.loads(path.read_text())["models"]["gemini"] == "gemini-3.5-flash-lite"
    for provider, replacements in llm.REPLACED.items():                # successors are offered
        assert set(replacements.values()) <= set(llm.MODELS[provider])
    # The picker prefers the provider's live list over the built-in suggestions.
    assert settings.model_list("gemini") == llm.MODELS["gemini"]
    settings.set_model_list("gemini", ["gemini-9-test"])
    assert config.Settings(path).model_list("gemini") == ["gemini-9-test"]


def test_version_comparison():
    assert updater.is_newer("v1.2.0", "1.1.9") and updater.is_newer("0.10.0", "0.9.3")
    assert not updater.is_newer("v1.2.0", "1.2.0") and not updater.is_newer("1.2", "1.2.0")
    assert not updater.is_newer("0.0.0+abc1234", "0.1.0")


def test_backoff_honours_rate_limits_then_gives_up():
    class Flaky(llm.Provider):
        def __init__(self, failures):
            super().__init__(llm.LLMConfig("fake", "m"))
            self.failures, self.calls = failures, 0

        def complete(self, system, user, *, json_mode=True):
            self.calls += 1
            if self.calls <= self.failures:
                raise llm.RateLimited("429", retry_after=0.01)
            return "ok"

    logs = []
    assert llm.complete_with_retry(Flaky(2), "s", "u", log=logs.append) == "ok"
    assert len(logs) == 2 and "429" in logs[0]

    class Dead(llm.Provider):
        def complete(self, system, user, *, json_mode=True):
            raise llm.FatalLLMError("bad key")

    try:
        llm.complete_with_retry(Dead(llm.LLMConfig("fake", "m")), "s", "u")
    except llm.FatalLLMError as exc:
        assert "bad key" in str(exc)
    else:
        raise AssertionError("fatal errors must not be retried")


def test_api_key_is_read_from_the_keychain_once_and_only_on_demand(tmp_path, monkeypatch):
    """Every keychain read can raise an OS permission prompt, so reads must be rare."""
    import sys
    import types

    from anisub import config

    reads, store = [], {("AniSub Studio", "gemini"): "g-secret"}
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, name: (reads.append(name), store.get((service, name)))[1]
    fake.set_password = lambda service, name, value: store.__setitem__((service, name), value)
    fake.delete_password = lambda service, name: store.pop((service, name), None)
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.delenv("ANISUB_HOME", raising=False)          # use the (fake) keychain
    monkeypatch.setattr(config, "_key_cache", {})
    monkeypatch.setattr(config, "_secrets_path", lambda: tmp_path / "secrets.json")
    settings = config.Settings(tmp_path / "settings.json")
    settings.set("provider", "gemini")
    settings.set("saved_keys", ["gemini"])

    # Cost estimates, previews and the settings form never touch the keychain.
    for _ in range(25):
        assert settings.llm_config(with_key=False).api_key == ""
        assert config.peek_api_key("gemini", settings) is None
        assert config.has_saved_key("gemini", settings) and not config.has_saved_key("openai", settings)
    assert reads == []

    # Starting a translation reads it once; everything afterwards uses the session copy.
    for _ in range(25):
        assert settings.llm_config().api_key == "g-secret"
        assert settings.llm_config(with_key=False).api_key == "g-secret"
    assert reads == ["gemini"]

    # Saving a new key needs no read at all, and only names (never keys) reach settings.json.
    config.set_api_key("openai", "o-secret", settings)
    assert config.get_api_key("openai", settings) == "o-secret" and reads == ["gemini"]
    saved = (tmp_path / "settings.json").read_text()
    assert '"openai"' in saved and "o-secret" not in saved and "g-secret" not in saved
    config.set_api_key("openai", "", settings)
    assert not config.has_saved_key("openai", settings)


def test_models_use_their_own_key_and_fall_back_to_openrouter(tmp_path, monkeypatch):
    from anisub import config

    monkeypatch.setattr(config, "_key_cache", {})
    monkeypatch.setattr(config, "_secrets_path", lambda: tmp_path / "secrets.json")
    monkeypatch.setattr(cost, "OPENROUTER_PRICES", {})
    settings = config.Settings(tmp_path / "settings.json")
    settings.set("provider", llm.GEMINI)
    settings.set_model(llm.GEMINI, "gemini-3.5-flash-lite")

    # No key at all: stays on the company, with no key (the run will ask for one).
    assert settings.route() == llm.GEMINI and settings.llm_config().api_key == ""

    # Only an OpenRouter key: every company model travels through it.
    config.set_api_key(llm.OPENROUTER, "or-key", settings)
    settings.set_openrouter_catalog({"google/gemini-3.5-flash-lite": (0.30, 2.50),
                                     "anthropic/claude-sonnet-5.5": (2.0, 10.0),
                                     "openai/gpt-6-luna": (0.10, 0.50)})
    cfg = settings.llm_config()
    assert (cfg.provider, cfg.model, cfg.api_key) == (llm.OPENROUTER, "google/gemini-3.5-flash-lite", "or-key")
    assert cfg.cache_id == "gemini:gemini-3.5-flash-lite"
    assert cost.price_for(cfg.provider, cfg.model) == (0.30, 2.50)      # OpenRouter's own price
    settings.set("provider", llm.ANTHROPIC)
    settings.set_model(llm.ANTHROPIC, "claude-sonnet-5-5")
    assert settings.llm_config().model == "anthropic/claude-sonnet-5.5"

    # A company key, once saved, takes over for that company only.
    config.set_api_key(llm.GEMINI, "g-key", settings)
    settings.set("provider", llm.GEMINI)
    direct = settings.llm_config()
    assert (direct.provider, direct.model, direct.api_key) == (llm.GEMINI, "gemini-3.5-flash-lite", "g-key")
    assert direct.cache_id == cfg.cache_id                              # finished work is shared
    settings.set("provider", llm.OPENAI)
    assert settings.route() == llm.OPENROUTER and settings.llm_config().model == "openai/gpt-6-luna"

    # Removing the company key falls back again; OpenRouter-only and local models are untouched.
    config.set_api_key(llm.GEMINI, "", settings)
    settings.set("provider", llm.GEMINI)
    assert settings.route() == llm.OPENROUTER
    settings.set("provider", llm.OPENROUTER)
    settings.set_model(llm.OPENROUTER, "deepseek/deepseek-v4")
    assert settings.llm_config().model == "deepseek/deepseek-v4" and settings.llm_config().alias == ""
    settings.set("provider", llm.CUSTOM)
    assert settings.route() == llm.CUSTOM

    # The catalogue survives a restart (picker entries and prices).
    monkeypatch.setattr(cost, "OPENROUTER_PRICES", {})
    again = config.Settings(tmp_path / "settings.json")
    assert again.model_list(llm.OPENROUTER)[0] == "google/gemini-3.5-flash-lite"
    assert cost.price_for(llm.OPENROUTER, "openai/gpt-6-luna") == (0.10, 0.50)


def test_typed_model_names_are_assigned_to_the_right_company():
    from anisub.ui.provider_panel import guess_vendor

    assert guess_vendor("gpt-6-luna") == llm.OPENAI and guess_vendor("claude-opus-5-5") == llm.ANTHROPIC
    assert guess_vendor("gemini-4-carbon") == llm.GEMINI and guess_vendor("qwen/qwen4-max") == llm.OPENROUTER
    assert guess_vendor("llama3.1:8b") == llm.CUSTOM
