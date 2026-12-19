"""Language tables shared by the UI, the prompt builder and the muxer."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Lang:
    key: str            # two-letter key used in settings and sidecar names (".ar.ass")
    english: str        # name used in prompts and track titles
    native: str         # name shown in the UI
    iso3: str           # ISO 639-2/B code written into the MKV track
    aliases: tuple[str, ...] = ()   # other tags that identify this language in a container
    rtl: bool = False

    @property
    def label(self) -> str:
        if self.native and self.native != self.english:
            return f"{self.english} ({self.native})"
        return self.english

    def matches(self, tag: str) -> bool:
        tag = (tag or "").strip().lower()
        return bool(tag) and (tag == self.key or tag == self.iso3 or tag in self.aliases)


AUTO = "auto"

_LANGS = [
    Lang("ar", "Arabic", "العربية", "ara", ("arb",), rtl=True),
    Lang("en", "English", "English", "eng"),
    Lang("ja", "Japanese", "日本語", "jpn", ("jp",)),
    Lang("es", "Spanish", "Español", "spa", ("es-419", "es-es")),
    Lang("fr", "French", "Français", "fre", ("fra",)),
    Lang("de", "German", "Deutsch", "ger", ("deu",)),
    Lang("pt", "Portuguese", "Português", "por", ("pt-br", "pt-pt", "pob")),
    Lang("ru", "Russian", "Русский", "rus"),
    Lang("zh", "Chinese", "中文", "chi", ("zho", "cmn", "zh-hans", "zh-hant")),
    Lang("ko", "Korean", "한국어", "kor"),
    Lang("it", "Italian", "Italiano", "ita"),
    Lang("tr", "Turkish", "Türkçe", "tur"),
    Lang("id", "Indonesian", "Bahasa Indonesia", "ind"),
]

LANGS: dict[str, Lang] = {lang.key: lang for lang in _LANGS}

SOURCE_LANGS = [AUTO, "en", "ja", "es", "fr", "de", "pt", "ru", "zh", "ko", "it"]
TARGET_LANGS = ["ar", "en", "es", "fr", "de", "pt", "tr", "id"]


def get(key: str) -> Lang:
    return LANGS[key]


def identify(tag: str) -> Lang | None:
    """Map a container language tag ("eng", "ja", "pt-BR") to a known language."""
    tag = (tag or "").strip().lower()
    if not tag or tag == "und":
        return None
    for lang in _LANGS:
        if lang.matches(tag) or lang.matches(tag.split("-")[0]):
            return lang
    return None
