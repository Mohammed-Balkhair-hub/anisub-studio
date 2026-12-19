"""LLM providers behind one tiny interface: ``complete(system, user) -> str``.

* OpenAI and any OpenAI-compatible endpoint (Ollama, OpenRouter, DeepSeek…) speak the
  Chat Completions REST API.
* Anthropic goes through the official ``anthropic`` SDK.
* Google Gemini speaks the ``generateContent`` REST API.

:func:`complete_with_retry` adds exponential backoff for 429 / transient failures on top.
"""

from __future__ import annotations

import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

import httpx

OPENAI, ANTHROPIC, GEMINI, CUSTOM = "openai", "anthropic", "gemini", "custom"
OPENROUTER = "openrouter"

PROVIDER_LABELS = {
    OPENAI: "OpenAI",
    ANTHROPIC: "Anthropic",
    GEMINI: "Google Gemini",
    OPENROUTER: "OpenRouter",
    CUSTOM: "Custom (OpenAI-compatible)",
}

# The companies whose models can be reached two ways: with the company's own key, or through
# OpenRouter under "<prefix><model>" when only an OpenRouter key is available.
VENDOR_PREFIX = {OPENAI: "openai/", ANTHROPIC: "anthropic/", GEMINI: "google/"}

# Built-in suggestions for the model picker, cheapest first (checked against each vendor's
# documentation in December 2026). They are only a starting point: list_models() asks the
# provider which models the user's own key can really call, and the field stays editable.
MODELS = {
    OPENAI: ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"],
    ANTHROPIC: ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"],
    GEMINI: ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen", "gemini-4-carbon"],
    OPENROUTER: [],  # filled from OpenRouter's public catalogue ("vendor/model" ids)
    CUSTOM: [],      # whatever the endpoint serves (for Ollama: the models you have pulled)
}

# Model ids that vendors have retired or closed to new users -> their documented successor.
# Saved settings that still point at one of these are moved over automatically.
REPLACED = {
    OPENAI: {"gpt-4o": "gpt-6-luna", "gpt-4o-mini": "gpt-6-luna",
             "gpt-4.1": "gpt-6-luna", "gpt-4.1-mini": "gpt-6-luna"},
    GEMINI: {"gemini-2.5-flash": "gemini-3.5-flash-lite", "gemini-2.5-pro": "gemini-3.8-flash",
             "gemini-2.0-flash": "gemini-3.5-flash-lite"},
    ANTHROPIC: {"claude-3-7-sonnet-latest": "claude-sonnet-5-5",
                "claude-3-5-haiku-latest": "claude-haiku-5-5"},
}

DEFAULT_BASE_URLS = {
    OPENAI: "https://api.openai.com/v1",
    OPENROUTER: "https://openrouter.ai/api/v1",
    GEMINI: "https://generativelanguage.googleapis.com/v1beta",
    CUSTOM: "http://localhost:11434/v1",   # Ollama
}

MAX_OUTPUT_TOKENS = 16000


class LLMError(Exception):
    """A request failed in a way that may succeed if tried again."""


class FatalLLMError(LLMError):
    """Retrying will not help: bad key, unknown model, no credit…"""


class RateLimited(LLMError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class Truncated(LLMError):
    """The model ran out of output tokens; the caller should send a smaller batch."""


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    api_key: str = ""
    base_url: str = ""
    alias: str = ""     # "vendor:model" when the request is routed through OpenRouter

    @property
    def cache_id(self) -> str:
        """Identity of the model for the translation cache and the track stamp. The same
        model keeps the same id whether it is called directly or through OpenRouter, so
        switching keys never throws away finished work."""
        return self.alias or f"{self.provider}:{self.model}"


def _retry_after(headers) -> float | None:
    value = headers.get("retry-after") if headers is not None else None
    try:
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return resp.text.strip()[:300] or resp.reason_phrase
    if isinstance(data, list) and data:
        data = data[0]
    err = data.get("error", data) if isinstance(data, dict) else data
    if isinstance(err, dict):
        return str(err.get("message") or err)[:300]
    return str(err)[:300]


def _raise_for_status(resp: httpx.Response, who: str) -> None:
    if resp.status_code < 400:
        return
    detail = _error_text(resp)
    code = resp.status_code
    if code in (401, 403):
        hint = ""
        if "user not found" in detail.lower():
            hint = " The key has the right form but does not belong to an account: it was probably deleted or mistyped."
        raise FatalLLMError(f"{who} rejected the API key ({code}): {detail}.{hint}")
    if code == 404:
        raise FatalLLMError(f"{who}: model or endpoint not found (404): {detail}")
    if code == 429:
        if any(word in detail.lower() for word in ("quota", "billing", "credit balance")):
            raise FatalLLMError(f"{who}: out of quota / credit: {detail}")
        raise RateLimited(f"{who} rate limit: {detail}", _retry_after(resp.headers))
    if code in (408, 409) or code >= 500:
        raise LLMError(f"{who} is temporarily unavailable ({code}): {detail}")
    raise FatalLLMError(f"{who} refused the request ({code}): {detail}")


def clean_key(text: str) -> str:
    """Tidy a pasted key: no surrounding quotes or spaces, no "Bearer " prefix, no line breaks."""
    key = "".join(text.split())
    key = key.strip("\"'`")
    if key.lower().startswith("bearer"):
        key = key[6:].lstrip(":=")
    return key.strip("\"'`")


def key_owner(key: str) -> str | None:
    """Which service a key belongs to, judged by its well-known prefix (None if unclear)."""
    if key.startswith("sk-or-"):
        return OPENROUTER
    if key.startswith("sk-ant-"):
        return ANTHROPIC
    if key.startswith("AIza"):
        return GEMINI
    if key.startswith("sk-"):
        return OPENAI
    return None


def key_problem(provider: str, key: str) -> str | None:
    """A plain-language reason why ``key`` cannot be right for ``provider`` (None if it may be)."""
    if not key or provider == CUSTOM:
        return None
    owner = key_owner(key)
    wanted = PROVIDER_LABELS.get(provider, provider)
    if owner and owner != provider:
        return (f"The key saved under {wanted} appears to be from {PROVIDER_LABELS[owner]}. "
                f"Open Settings → API keys and paste it into the {PROVIDER_LABELS[owner]} field instead.")
    if provider == OPENROUTER and owner != OPENROUTER:
        return ("The key saved for OpenRouter is not an OpenRouter key (they start with \"sk-or-\"). "
                "Open Settings → API keys and paste the key from openrouter.ai/keys again.")
    return None


class Provider:
    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg

    def complete(self, system: str, user: str, *, json_mode: bool = True) -> str:
        raise NotImplementedError

    def test(self) -> str:
        """Round-trip a tiny prompt; returns the model's reply or raises."""
        reply = self.complete(
            "You are a connection test. Reply with the single word OK.", "Say OK.",
            json_mode=False,
        )
        return reply.strip() or "OK"

    def close(self) -> None:
        pass


# --------------------------------------------------------------------- OpenAI / compatible


class OpenAICompatProvider(Provider):
    def __init__(self, cfg: LLMConfig):
        super().__init__(cfg)
        base = (cfg.base_url or DEFAULT_BASE_URLS.get(cfg.provider, "")).rstrip("/")
        if not base:
            raise FatalLLMError("No endpoint URL is set for the custom provider.")
        self._url = base + "/chat/completions"
        self._who = PROVIDER_LABELS.get(cfg.provider) if cfg.provider in (OPENAI, OPENROUTER) \
            else "The custom endpoint"
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        if cfg.provider == OPENROUTER:
            headers["X-Title"] = "AniSub Studio"      # shows the app name in OpenRouter's activity log
        self._client = httpx.Client(headers=headers, timeout=httpx.Timeout(300.0, connect=20.0))
        # Current OpenAI models run at their default sampling settings; a lower temperature
        # still helps the local / third-party models behind a custom endpoint.
        self._send_temperature = cfg.provider == CUSTOM

    def complete(self, system: str, user: str, *, json_mode: bool = True) -> str:
        body: dict = {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if self._send_temperature:
            body["temperature"] = 0.3
        try:
            resp = self._client.post(self._url, json=body)
            if (resp.status_code == 400 and self._send_temperature
                    and "temperature" in resp.text.lower()):
                # Reasoning models only accept the default temperature.
                self._send_temperature = False
                body.pop("temperature", None)
                resp = self._client.post(self._url, json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"Could not reach {self._url}: {exc}") from exc
        _raise_for_status(resp, self._who)
        try:
            choice = resp.json()["choices"][0]
            text = choice["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError(f"{self._who} returned an unexpected response.") from exc
        if choice.get("finish_reason") == "length":
            raise Truncated("The reply was cut off at the output limit.")
        if choice.get("finish_reason") == "content_filter":
            raise LLMError("The provider's content filter blocked this batch.")
        return text

    def close(self) -> None:
        self._client.close()


# -------------------------------------------------------------------------------- Anthropic

# Models that take output_config.effort, and those with server-side refusal fallbacks.
_EFFORT_RE = re.compile(r"claude-(fable|mythos|opus-5|opus-4-[5-8]|sonnet-5|sonnet-4-6|haiku-5)")
_FALLBACK_RE = re.compile(r"claude-(fable-5|opus-5|sonnet-5-5)")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider(Provider):
    def __init__(self, cfg: LLMConfig):
        super().__init__(cfg)
        import anthropic

        self._sdk = anthropic
        # With no key typed in, the SDK falls back to ANTHROPIC_API_KEY or an
        # `ant auth login` profile on this machine.
        try:
            self._client = anthropic.Anthropic(api_key=cfg.api_key or None, timeout=600.0)
        except anthropic.AnthropicError as exc:
            raise FatalLLMError("Add your Anthropic API key in Settings.") from exc
        self._plain = False   # set once the model rejects the optional parameters

    def _create(self, system: str, user: str, plain: bool):
        model = self.cfg.model
        kwargs: dict = {
            "model": model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            # The system prompt (rules + glossary) repeats on every batch: cache it.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
        }
        if not plain and _EFFORT_RE.match(model):
            # Subtitle lines are short and high-volume; low effort keeps thinking cheap.
            kwargs["output_config"] = {"effort": "low"}
        if not plain and _FALLBACK_RE.match(model):
            # If a safety classifier declines a batch, let the API re-run it on a fallback
            # model inside the same call instead of failing the episode.
            return self._client.beta.messages.create(
                betas=[_FALLBACK_BETA], fallbacks="default", **kwargs
            )
        return self._client.messages.create(**kwargs)

    def complete(self, system: str, user: str, *, json_mode: bool = True) -> str:
        sdk = self._sdk
        try:
            try:
                message = self._create(system, user, self._plain)
            except sdk.BadRequestError:
                if self._plain:
                    raise
                # Older / unlisted models: retry once without effort and fallbacks.
                self._plain = True
                message = self._create(system, user, True)
        except sdk.AuthenticationError as exc:
            raise FatalLLMError(f"Anthropic rejected the API key: {exc.message}") from exc
        except sdk.PermissionDeniedError as exc:
            raise FatalLLMError(f"Anthropic denied access: {exc.message}") from exc
        except sdk.NotFoundError as exc:
            raise FatalLLMError(f"Anthropic: model '{self.cfg.model}' not found.") from exc
        except sdk.BadRequestError as exc:
            raise FatalLLMError(f"Anthropic refused the request: {exc.message}") from exc
        except sdk.RateLimitError as exc:
            headers = getattr(getattr(exc, "response", None), "headers", None)
            raise RateLimited(f"Anthropic rate limit: {exc.message}", _retry_after(headers)) from exc
        except sdk.APIStatusError as exc:
            if exc.status_code >= 500:
                raise LLMError(f"Anthropic is temporarily unavailable ({exc.status_code}).") from exc
            raise FatalLLMError(f"Anthropic error ({exc.status_code}): {exc.message}") from exc
        except sdk.APIConnectionError as exc:
            raise LLMError(f"Could not reach Anthropic: {exc}") from exc
        except sdk.AnthropicError as exc:   # e.g. no credentials found at all
            raise FatalLLMError(f"Anthropic: {exc}") from exc

        if message.stop_reason == "refusal":
            raise LLMError("Claude declined to translate this batch.")
        text = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "max_tokens":
            raise Truncated("The reply was cut off at the output limit.")
        return text

    def close(self) -> None:
        self._client.close()


# ---------------------------------------------------------------------------------- Gemini


_GEMINI_NO_THINKING: set[str] = set()   # models found not to accept thinkingConfig


class GeminiProvider(Provider):
    _SAFETY = [
        {"category": category, "threshold": "BLOCK_ONLY_HIGH"}
        for category in (
            "HARM_CATEGORY_HARASSMENT",
            "HARM_CATEGORY_HATE_SPEECH",
            "HARM_CATEGORY_SEXUALLY_EXPLICIT",
            "HARM_CATEGORY_DANGEROUS_CONTENT",
        )
    ]

    def __init__(self, cfg: LLMConfig):
        super().__init__(cfg)
        base = (cfg.base_url or DEFAULT_BASE_URLS[GEMINI]).rstrip("/")
        model = cfg.model if cfg.model.startswith("models/") else f"models/{cfg.model}"
        self._url = f"{base}/{model}:generateContent"
        self._client = httpx.Client(
            headers={"x-goog-api-key": cfg.api_key, "Content-Type": "application/json"},
            timeout=httpx.Timeout(300.0, connect=20.0),
        )

    def _body(self, system: str, user: str, json_mode: bool, low_thinking: bool) -> dict:
        # No temperature / topP: Gemini 3.6 and newer ignore them.
        config: dict = {}
        if json_mode:
            config["responseMimeType"] = "application/json"
        if low_thinking:
            # Subtitle lines are short and high-volume: keep (billed) thinking tokens low.
            config["thinkingConfig"] = {"thinkingLevel": "LOW"}
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": config,
            "safetySettings": self._SAFETY,
        }

    def complete(self, system: str, user: str, *, json_mode: bool = True) -> str:
        model = self.cfg.model
        low_thinking = model not in _GEMINI_NO_THINKING
        try:
            resp = self._client.post(self._url, json=self._body(system, user, json_mode, low_thinking))
            if resp.status_code == 400 and low_thinking and "api key" not in resp.text.lower():
                # Models without a thinking mode reject thinkingConfig: retry without it and
                # remember the answer for the rest of the session.
                retry = self._client.post(self._url, json=self._body(system, user, json_mode, False))
                if retry.status_code < 400:
                    _GEMINI_NO_THINKING.add(model)
                    resp = retry
        except httpx.HTTPError as exc:
            raise LLMError(f"Could not reach Gemini: {exc}") from exc
        if resp.status_code == 400 and "api key" in resp.text.lower():
            raise FatalLLMError("Gemini rejected the API key.")
        _raise_for_status(resp, "Gemini")
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError("Gemini returned an unexpected response.") from exc
        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise LLMError(f"Gemini returned no translation ({reason}).")
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        finish = candidate.get("finishReason", "")
        if finish == "MAX_TOKENS":
            raise Truncated("The reply was cut off at the output limit.")
        if finish in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION") and not text:
            raise LLMError(f"Gemini blocked this batch ({finish}).")
        return text

    def close(self) -> None:
        self._client.close()


# --------------------------------------------------------------------------------- helpers


def make_provider(cfg: LLMConfig) -> Provider:
    if not cfg.model.strip():
        raise FatalLLMError("Choose a model first.")
    problem = key_problem(cfg.provider, cfg.api_key)
    if problem:
        raise FatalLLMError(problem)       # caught here: the service's own error is cryptic
    if cfg.provider == ANTHROPIC:
        return AnthropicProvider(cfg)
    if cfg.provider == GEMINI:
        if not cfg.api_key:
            raise FatalLLMError("Add your Google Gemini API key (or an OpenRouter key) in Settings.")
        return GeminiProvider(cfg)
    if cfg.provider == OPENAI and not cfg.api_key:
        raise FatalLLMError("Add your OpenAI API key (or an OpenRouter key) in Settings.")
    if cfg.provider == OPENROUTER and not cfg.api_key:
        raise FatalLLMError("Add your OpenRouter API key in Settings.")
    if cfg.provider in (OPENAI, OPENROUTER, CUSTOM):
        return OpenAICompatProvider(cfg)
    raise FatalLLMError(f"Unknown provider: {cfg.provider}")


# ----------------------------------------------------------------------- live model lists

_NOT_CHAT = ("audio", "realtime", "image", "tts", "transcribe", "embedding", "moderation",
             "search", "instruct", "whisper", "dall-e", "sora", "live", "computer-use",
             "robotics", "codex", "translate", "veo", "imagen", "aqa", "customtools")


def _is_chat_model(model_id: str, prefixes: tuple[str, ...]) -> bool:
    lowered = model_id.lower()
    return lowered.startswith(prefixes) and not any(word in lowered for word in _NOT_CHAT)


def _recommended_first(provider: str, ids: list[str]) -> list[str]:
    seen: set[str] = set()
    unique = [m for m in ids if not (m in seen or seen.add(m))]
    preferred = [m for m in MODELS.get(provider, []) if m in seen]
    return preferred + [m for m in unique if m not in preferred]


def _normalized(model_id: str) -> str:
    return model_id.strip().lower().replace(".", "-")


def openrouter_id(vendor: str, model: str, catalog: "list[str] | set[str] | dict | None" = None) -> str | None:
    """OpenRouter's name for a company's model ("claude-sonnet-5-5" -> "anthropic/claude-sonnet-5.5").

    Looked up in OpenRouter's catalogue when it is known; otherwise built from the usual
    naming pattern. Returns None when the catalogue is known and has no such model.
    """
    prefix = VENDOR_PREFIX.get(vendor)
    if not prefix or not model.strip():
        return None
    wanted = _normalized(prefix + model)
    if catalog:
        for candidate in catalog:
            if _normalized(candidate) == wanted:
                return candidate
        return None
    # No catalogue yet: OpenRouter writes version numbers with a dot ("5-5" -> "5.5").
    return prefix + re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", model.strip())


def openrouter_catalog(api_key: str = "", base_url: str = "") -> dict[str, tuple[float, float]]:
    """Every text model on OpenRouter with its price: id -> (USD per 1M input, per 1M output).

    The catalogue is public, so this works before a key has been entered.
    """
    base = (base_url or DEFAULT_BASE_URLS[OPENROUTER]).rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        resp = httpx.get(f"{base}/models", headers=headers, timeout=httpx.Timeout(25.0, connect=8.0))
        _raise_for_status(resp, "OpenRouter")
        entries = resp.json().get("data") or []
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise LLMError(f"Could not reach OpenRouter: {exc}") from exc
    catalog: dict[str, tuple[float, float]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        model_id = str(entry["id"])
        outputs = (entry.get("architecture") or {}).get("output_modalities")
        if model_id.endswith(":batch") or (outputs is not None and list(outputs) != ["text"]):
            continue                                  # batch-only variants, image / audio models
        pricing = entry.get("pricing") or {}
        try:
            price = (float(pricing.get("prompt") or 0) * 1e6, float(pricing.get("completion") or 0) * 1e6)
        except (TypeError, ValueError):
            price = (0.0, 0.0)
        catalog[model_id] = price
    return catalog


def list_models(cfg: LLMConfig) -> list[str]:
    """Ask the provider which text models this key / endpoint can call right now.

    Suggestions baked into an app go stale as vendors retire models; this is the source of
    truth. Raises LLMError (or FatalLLMError for a bad key) when the list cannot be read.
    """
    provider = cfg.provider
    timeout = httpx.Timeout(20.0, connect=8.0)

    if provider == ANTHROPIC:
        import anthropic

        try:
            with anthropic.Anthropic(api_key=cfg.api_key or None, timeout=20.0) as client:
                ids = [model.id for model in client.models.list(limit=200)]
        except anthropic.AuthenticationError as exc:
            raise FatalLLMError(f"Anthropic rejected the API key: {exc.message}") from exc
        except anthropic.AnthropicError as exc:
            raise LLMError(f"Anthropic: {exc}") from exc
        return _recommended_first(provider, [m for m in ids if m.startswith("claude-")])

    if provider == GEMINI:
        if not cfg.api_key:
            raise FatalLLMError("Add your Google Gemini API key first.")
        base = (cfg.base_url or DEFAULT_BASE_URLS[GEMINI]).rstrip("/")
        ids: list[str] = []
        page = ""
        try:
            with httpx.Client(headers={"x-goog-api-key": cfg.api_key}, timeout=timeout) as client:
                for _ in range(10):
                    params = {"pageSize": 1000, **({"pageToken": page} if page else {})}
                    resp = client.get(f"{base}/models", params=params)
                    if resp.status_code == 400 and "api key" in resp.text.lower():
                        raise FatalLLMError("Gemini rejected the API key.")
                    _raise_for_status(resp, "Gemini")
                    data = resp.json()
                    for model in data.get("models") or []:
                        methods = model.get("supportedGenerationMethods")
                        if methods is not None and "generateContent" not in methods:
                            continue
                        ids.append(str(model.get("name", "")).removeprefix("models/"))
                    page = data.get("nextPageToken") or ""
                    if not page:
                        break
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMError(f"Could not reach Gemini: {exc}") from exc
        ids = [m for m in ids if _is_chat_model(m, ("gemini-",))]
        return _recommended_first(provider, sorted(ids, reverse=True))

    if provider == OPENROUTER:
        return list(openrouter_catalog(cfg.api_key, cfg.base_url))

    if provider in (OPENAI, CUSTOM):
        if provider == OPENAI and not cfg.api_key:
            raise FatalLLMError("Add your OpenAI API key first.")
        base = (cfg.base_url or DEFAULT_BASE_URLS.get(provider, "")).rstrip("/")
        who = PROVIDER_LABELS[OPENAI] if provider == OPENAI else "The custom endpoint"
        headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
        try:
            resp = httpx.get(f"{base}/models", headers=headers, timeout=timeout)
            _raise_for_status(resp, who)
            entries = resp.json().get("data") or []
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            raise LLMError(f"Could not reach {base}: {exc}") from exc
        entries = [e for e in entries if isinstance(e, dict) and e.get("id")]
        entries.sort(key=lambda e: e.get("created") or 0, reverse=True)     # newest first
        ids = [str(e["id"]) for e in entries]
        if provider == OPENAI:
            ids = [m for m in ids if _is_chat_model(m, ("gpt-", "chatgpt-", "o1", "o3", "o4"))]
        return _recommended_first(provider, ids)

    raise FatalLLMError(f"Unknown provider: {provider}")


def interruptible_sleep(seconds: float, cancel: threading.Event | None) -> None:
    if cancel is None:
        time.sleep(seconds)
    elif cancel.wait(seconds):
        raise Cancelled()


def complete_with_retry(
    provider: Provider,
    system: str,
    user: str,
    *,
    cancel: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    max_rate_retries: int = 7,
    max_error_retries: int = 3,
    json_mode: bool = True,
) -> str:
    """Call the provider, backing off on 429s (honouring Retry-After) and transient errors."""
    rate_tries = error_tries = 0
    while True:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        try:
            return provider.complete(system, user, json_mode=json_mode)
        except (FatalLLMError, Truncated):
            raise
        except RateLimited as exc:
            rate_tries += 1
            if rate_tries > max_rate_retries:
                raise LLMError(f"Still rate limited after {max_rate_retries} retries.") from exc
            delay = exc.retry_after or min(90.0, 2.0 ** rate_tries)
            delay = min(120.0, delay) + random.uniform(0, 1.5)
            if log:
                log(f"Rate limited (429) — waiting {delay:.0f}s before retry {rate_tries}…")
            interruptible_sleep(delay, cancel)
        except LLMError as exc:
            error_tries += 1
            if error_tries > max_error_retries:
                raise
            delay = 2.0 ** error_tries + random.uniform(0, 1.0)
            if log:
                log(f"{exc} — retrying in {delay:.0f}s…")
            interruptible_sleep(delay, cancel)
