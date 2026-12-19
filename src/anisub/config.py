"""User settings (JSON in the config folder) and API-key storage (OS keychain first)."""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

from anisub import APP_NAME
from anisub.core import languages, llm, paths, pipeline, translator

KEYRING_SERVICE = APP_NAME

DEFAULTS: dict = {
    "ui_lang": "en",
    "theme": "dark",                   # "dark" | "light"
    "source_lang": languages.AUTO,
    "target_lang": "ar",
    "provider": llm.OPENAI,
    "models": {
        llm.OPENAI: "gpt-6-luna",
        llm.ANTHROPIC: "claude-sonnet-5-5",
        llm.GEMINI: "gemini-3.5-flash-lite",
        llm.OPENROUTER: "",
        llm.CUSTOM: "",
    },
    "openrouter_prices": {},           # OpenRouter model id -> [input, output] USD per 1M tokens
    "model_lists": {},                 # provider -> models last reported by its API
    "custom_base_url": llm.DEFAULT_BASE_URLS[llm.CUSTOM],
    "output_mode": pipeline.EMBED,
    "parallel": 2,
    "scan_subfolders": False,
    "batch_size": translator.DEFAULT_BATCH_SIZE,
    "context_lines": translator.DEFAULT_CONTEXT_LINES,
    "arabic_font": "auto",
    "make_default": True,
    "check_updates": True,
    "dismissed_update": "",
    "key_storage": "keyring",          # "keyring" | "file"
    "saved_keys": [],                  # providers with a stored key (names only, never the key)
    "glossary_title": "",
    "last_dir": "",
}


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or paths.config_dir() / "settings.json"
        self._lock = threading.Lock()
        self._data: dict = json.loads(json.dumps(DEFAULTS))
        self._load()

    def _load(self) -> None:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(stored, dict):
            return
        for key, value in stored.items():
            if key == "models" and isinstance(value, dict):
                self._data["models"].update({k: str(v) for k, v in value.items()})
            elif key in DEFAULTS and isinstance(value, type(DEFAULTS[key])):
                self._data[key] = value
        self._migrate_retired_models()
        from anisub.core import cost

        cost.OPENROUTER_PRICES.update({
            str(k): (float(v[0]), float(v[1])) for k, v in self._data["openrouter_prices"].items()
            if isinstance(v, (list, tuple)) and len(v) == 2})

    def _migrate_retired_models(self) -> None:
        """Move a saved model the vendor has since retired to its documented successor."""
        changed = False
        for provider, replacements in llm.REPLACED.items():
            current = self._data["models"].get(provider, "")
            if current in replacements:
                self._data["models"][provider] = replacements[current]
                changed = True
        if changed:
            try:
                self.save()
            except OSError:
                pass

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def get(self, key: str):
        return self._data[key]

    def set(self, key: str, value) -> None:
        if self._data.get(key) != value:
            self._data[key] = value
            self.save()

    # -------------------------------------------------------------- convenience

    def model(self, provider: str | None = None) -> str:
        return self._data["models"].get(provider or self._data["provider"], "")

    def model_list(self, provider: str) -> list[str]:
        """Models for the picker: the provider's own list when we have it, else the built-ins."""
        live = self._data["model_lists"].get(provider)
        if isinstance(live, list) and live:
            return [str(m) for m in live]
        return list(llm.MODELS.get(provider, []))

    def set_model_list(self, provider: str, models: list[str]) -> None:
        lists = dict(self._data["model_lists"])
        lists[provider] = list(models)
        self.set("model_lists", lists)

    def set_model(self, provider: str, model: str) -> None:
        if self._data["models"].get(provider) != model:
            self._data["models"][provider] = model
            self.save()

    def route(self) -> str:
        """Which key the selected model will use: its company's own, or OpenRouter.

        Returns the provider that will be called. A company model uses that company's key
        when one is saved; otherwise it goes through OpenRouter if an OpenRouter key is
        saved. With neither, it stays on the company (and the run asks for a key).
        Never reads the keychain.
        """
        vendor = self._data["provider"]
        if vendor in (llm.CUSTOM, llm.OPENROUTER) or vendor not in llm.VENDOR_PREFIX:
            return vendor
        if has_saved_key(vendor, self):
            return vendor
        if has_saved_key(llm.OPENROUTER, self):
            return llm.OPENROUTER
        return vendor

    def llm_config(self, with_key: bool = True) -> llm.LLMConfig:
        """The selected model, resolved to the provider and key that will serve it.

        ``with_key=False`` is for everything that does not call the API (cost estimate,
        cache lookups, previews): it never touches the keychain.
        """
        vendor = self._data["provider"]
        model = self.model(vendor).strip()
        provider = self.route()

        def key(name: str) -> str:
            return get_api_key(name, self) if with_key else (peek_api_key(name, self) or "")

        if provider == llm.OPENROUTER and vendor != llm.OPENROUTER:
            catalog = self._data["openrouter_prices"] or None
            routed = llm.openrouter_id(vendor, model, catalog) or llm.openrouter_id(vendor, model)
            return llm.LLMConfig(llm.OPENROUTER, routed or model, key(llm.OPENROUTER),
                                 alias=f"{vendor}:{model}")
        return llm.LLMConfig(
            provider=provider,
            model=model,
            api_key=key(provider),
            base_url=self._data["custom_base_url"].strip() if provider == llm.CUSTOM else "",
        )

    def set_openrouter_catalog(self, catalog: dict[str, tuple[float, float]]) -> None:
        """Remember OpenRouter's models and prices (ids for the picker, prices for estimates)."""
        from anisub.core import cost

        cost.OPENROUTER_PRICES.clear()
        cost.OPENROUTER_PRICES.update({k: (float(v[0]), float(v[1])) for k, v in catalog.items()})
        self.set("openrouter_prices", {k: [round(float(v[0]), 6), round(float(v[1]), 6)]
                                       for k, v in catalog.items()})
        self.set_model_list(llm.OPENROUTER, list(catalog))


# ------------------------------------------------------------------------------- API keys


def _secrets_path() -> Path:
    return paths.config_dir() / "secrets.json"


def _read_secrets() -> dict:
    try:
        data = json.loads(_secrets_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_secrets(data: dict) -> None:
    path = _secrets_path()
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)   # owner read/write only
    except OSError:
        pass


def _use_keyring(settings: Settings | None) -> bool:
    if os.environ.get("ANISUB_HOME"):
        return False   # portable / test mode keeps everything inside that folder
    return settings is None or settings.get("key_storage") == "keyring"


# The OS keychain may ask the user for permission on every single read (macOS does so for
# apps that are not signed with a Developer ID, and again after each update). So a key is
# read at most once per session, and only at the moment something really needs it; cost
# estimates, previews and the settings form work from this cache instead.
_key_cache: dict[tuple[str, str], str] = {}


def _storage(settings: Settings | None) -> str:
    return "keyring" if _use_keyring(settings) else "file"


def peek_api_key(provider: str, settings: Settings | None = None) -> str | None:
    """The key if it is already known this session, without touching the keychain.

    Returns None when it has not been loaded yet (file storage is always "known").
    """
    storage = _storage(settings)
    if (storage, provider) in _key_cache:
        return _key_cache[(storage, provider)]
    if storage == "file":
        return str(_read_secrets().get(provider, ""))
    return None


def has_saved_key(provider: str, settings: Settings | None = None) -> bool:
    """Whether a key is believed to be stored for this provider (no keychain access)."""
    known = peek_api_key(provider, settings)
    if known is not None:
        return bool(known)
    return settings is not None and provider in settings.get("saved_keys")


def _remember(provider: str, key: str, settings: Settings | None) -> None:
    _key_cache[(_storage(settings), provider)] = key
    if settings is not None:
        saved = [p for p in settings.get("saved_keys") if p != provider]
        if key:
            saved.append(provider)
        settings.set("saved_keys", sorted(saved))


def get_api_key(provider: str, settings: Settings | None = None) -> str:
    """The stored key. The first call per provider may make the OS ask for permission."""
    known = peek_api_key(provider, settings)
    if known is not None:
        return known
    value = ""
    try:
        import keyring

        value = keyring.get_password(KEYRING_SERVICE, provider) or ""
    except Exception:
        value = ""   # no keychain backend, or access was refused
    if not value:
        value = str(_read_secrets().get(provider, ""))   # key saved while the keychain was unavailable
    _remember(provider, value, settings)
    return value


def set_api_key(provider: str, key: str, settings: Settings | None = None) -> str:
    """Store (or clear) a key. Returns where it went: "keyring" or "file"."""
    key = llm.clean_key(key)
    if _use_keyring(settings):
        try:
            import keyring

            if key:
                keyring.set_password(KEYRING_SERVICE, provider, key)
            else:
                try:
                    keyring.delete_password(KEYRING_SERVICE, provider)
                except Exception:
                    pass
            secrets = _read_secrets()
            if secrets.pop(provider, None) is not None:
                _write_secrets(secrets)   # do not leave a stale plain-text copy behind
            _remember(provider, key, settings)
            return "keyring"
        except Exception:
            pass
    secrets = _read_secrets()
    if key:
        secrets[provider] = key
    else:
        secrets.pop(provider, None)
    _write_secrets(secrets)
    _key_cache[("file", provider)] = key
    _remember(provider, key, settings)
    return "file"
