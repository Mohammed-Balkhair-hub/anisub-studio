"""Exercise the real provider clients against a local stand-in for each vendor API."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from anisub.core import llm


class _Api(BaseHTTPRequestHandler):
    script: list = []          # queued (status, headers, body) replies; the last one repeats
    seen: list = []            # (path, headers, json body) of every request

    def log_message(self, *args):   # keep test output quiet
        pass

    def do_POST(self):   # noqa: N802 (http.server naming)
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        type(self).seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        status, headers, payload = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def api():
    _Api.script, _Api.seen = [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield _Api, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _openai_reply(text, finish="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": finish}]}


def test_openai_compatible_endpoint(api):
    handler, url = api
    handler.script = [(200, {}, _openai_reply('[{"id": 1, "translated": "مرحبا"}]'))]
    provider = llm.make_provider(llm.LLMConfig(llm.CUSTOM, "llama3.1", "", url + "/v1"))
    assert provider.complete("system rules", "user payload").startswith("[")
    path, headers, body = handler.seen[0]
    assert path == "/v1/chat/completions" and "authorization" not in headers   # key is optional
    assert body["model"] == "llama3.1"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert provider.test()
    provider.close()


def test_openai_errors_map_to_the_right_behaviour(api):
    handler, url = api
    cfg = llm.LLMConfig(llm.CUSTOM, "m", "sk-test", url + "/v1")

    handler.script = [(401, {}, {"error": {"message": "Incorrect API key"}})]
    with pytest.raises(llm.FatalLLMError, match="API key"):
        llm.make_provider(cfg).complete("s", "u")
    assert handler.seen[-1][1]["authorization"] == "Bearer sk-test"

    handler.script = [(429, {"retry-after": "0.01"}, {"error": {"message": "slow down"}}),
                      (429, {"retry-after": "0.01"}, {"error": {"message": "slow down"}}),
                      (200, {}, _openai_reply("ok"))]
    logs = []
    assert llm.complete_with_retry(llm.make_provider(cfg), "s", "u", log=logs.append) == "ok"
    assert len(logs) == 2                                    # two automatic back-offs

    handler.script = [(429, {}, {"error": {"message": "You exceeded your current quota"}})]
    with pytest.raises(llm.FatalLLMError, match="quota"):
        llm.complete_with_retry(llm.make_provider(cfg), "s", "u")

    handler.script = [(200, {}, _openai_reply("cut off", finish="length"))]
    with pytest.raises(llm.Truncated):
        llm.make_provider(cfg).complete("s", "u")

    # Models that reject a custom temperature are retried without it, once.
    handler.script = [(400, {}, {"error": {"message": "Unsupported value: 'temperature'"}}),
                      (200, {}, _openai_reply("fine"))]
    provider = llm.make_provider(cfg)
    assert provider.complete("s", "u") == "fine"
    assert "temperature" not in handler.seen[-1][2]


def test_gemini_request_and_response_shapes(api):
    handler, url = api
    handler.script = [(200, {}, {"candidates": [{
        "content": {"parts": [{"text": "thinking…", "thought": True}, {"text": '[{"id": 1}]'}]},
        "finishReason": "STOP"}]})]
    provider = llm.GeminiProvider(llm.LLMConfig(llm.GEMINI, "gemini-3.5-flash-lite", "g-key", url + "/v1beta"))
    assert provider.complete("rules", "payload") == '[{"id": 1}]'      # thought parts are dropped
    path, headers, body = handler.seen[0]
    assert path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert headers["x-goog-api-key"] == "g-key"
    assert body["systemInstruction"]["parts"][0]["text"] == "rules"
    assert body["generationConfig"] == {"responseMimeType": "application/json",
                                        "thinkingConfig": {"thinkingLevel": "LOW"}}   # no temperature

    handler.script = [(200, {}, {"candidates": [], "promptFeedback": {"blockReason": "SAFETY"}})]
    with pytest.raises(llm.LLMError, match="SAFETY"):
        provider.complete("rules", "payload")
    handler.script = [(200, {}, {"candidates": [{"content": {"parts": [{"text": "x"}]},
                                                 "finishReason": "MAX_TOKENS"}]})]
    with pytest.raises(llm.Truncated):
        provider.complete("rules", "payload")


def _claude_reply(text, stop_reason="end_turn", model="claude-sonnet-5-5"):
    return {"id": "msg_test", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "thinking", "thinking": "", "signature": "sig"},
                        {"type": "text", "text": text}],
            "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5}}


def test_anthropic_goes_through_the_official_sdk(api, monkeypatch):
    handler, url = api
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    handler.script = [(200, {}, _claude_reply('[{"id": 1, "translated": "أهلًا"}]'))]

    provider = llm.make_provider(llm.LLMConfig(llm.ANTHROPIC, "claude-sonnet-5-5", "sk-ant-test"))
    assert provider.complete("rules", "payload") == '[{"id": 1, "translated": "أهلًا"}]'
    path, headers, body = handler.seen[0]
    assert path.startswith("/v1/messages")
    # The SDK decides how the key travels (x-api-key or a bearer token, by API version).
    assert "sk-ant-test" in headers.get("x-api-key", "") + headers.get("authorization", "")
    assert body["model"] == "claude-sonnet-5-5" and body["max_tokens"] == llm.MAX_OUTPUT_TOKENS
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}     # prompt caching
    assert body["output_config"] == {"effort": "low"}
    assert body["fallbacks"] == "default" and "server-side-fallback" in headers["anthropic-beta"]
    assert "temperature" not in body and "thinking" not in body

    # Haiku has no server-side fallback: a plain Messages call, still with low effort.
    haiku = llm.make_provider(llm.LLMConfig(llm.ANTHROPIC, "claude-haiku-5-5", "sk-ant-test"))
    haiku.complete("rules", "payload")
    path, headers, body = handler.seen[-1]
    assert "fallbacks" not in body and "anthropic-beta" not in headers
    assert body["output_config"] == {"effort": "low"}

    handler.script = [(200, {}, _claude_reply("", stop_reason="refusal"))]
    with pytest.raises(llm.LLMError, match="declined"):
        provider.complete("rules", "payload")
    handler.script = [(200, {}, _claude_reply("[", stop_reason="max_tokens"))]
    with pytest.raises(llm.Truncated):
        provider.complete("rules", "payload")
    handler.script = [(401, {}, {"type": "error", "error": {"type": "authentication_error",
                                                             "message": "invalid x-api-key"}})]
    with pytest.raises(llm.FatalLLMError, match="API key"):
        provider.complete("rules", "payload")

    # An older model that rejects the optional parameters is retried in plain form.
    handler.script = [(400, {}, {"type": "error", "error": {"type": "invalid_request_error",
                                                             "message": "output_config: unsupported"}}),
                      (200, {}, _claude_reply("ok", model="claude-opus-4-6"))]
    older = llm.make_provider(llm.LLMConfig(llm.ANTHROPIC, "claude-opus-4-6", "sk-ant-test"))
    assert older.complete("rules", "payload") == "ok"
    assert "output_config" not in handler.seen[-1][2]


def test_missing_keys_are_reported_before_any_request():
    for provider in (llm.OPENAI, llm.GEMINI):
        with pytest.raises(llm.FatalLLMError, match="API key"):
            llm.make_provider(llm.LLMConfig(provider, "some-model", ""))
    with pytest.raises(llm.FatalLLMError, match="model"):
        llm.make_provider(llm.LLMConfig(llm.OPENAI, " ", "k"))


def test_gemini_falls_back_when_a_model_has_no_thinking_mode(api):
    handler, url = api
    ok = {"candidates": [{"content": {"parts": [{"text": "fine"}]}, "finishReason": "STOP"}]}
    handler.script = [(400, {}, {"error": {"message": "thinkingConfig is not supported"}}), (200, {}, ok)]
    provider = llm.GeminiProvider(llm.LLMConfig(llm.GEMINI, "gemini-no-think", "g-key", url + "/v1beta"))
    assert provider.complete("rules", "payload", json_mode=False) == "fine"
    assert "thinkingConfig" not in handler.seen[-1][2]["generationConfig"]
    provider.complete("rules", "payload", json_mode=False)          # remembered: one request only
    assert len(handler.seen) == 3 and "thinkingConfig" not in handler.seen[-1][2]["generationConfig"]


class _ListApi(_Api):
    def do_GET(self):   # noqa: N802
        type(self).seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        status, headers, payload = self.script[0]
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def list_api():
    _ListApi.script, _ListApi.seen = [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ListApi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield _ListApi, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_live_model_lists_are_filtered_and_ordered(list_api, monkeypatch):
    handler, url = list_api

    # OpenAI: keep chat models only, recommended ones first, then newest first.
    handler.script = [(200, {}, {"object": "list", "data": [
        {"id": "gpt-5.4", "created": 10}, {"id": "text-embedding-3-large", "created": 99},
        {"id": "gpt-6.3-astra", "created": 30}, {"id": "gpt-audio-1.5", "created": 40},
        {"id": "gpt-6-luna", "created": 20}, {"id": "gpt-image-2", "created": 50}]})]
    monkeypatch.setitem(llm.DEFAULT_BASE_URLS, llm.OPENAI, url + "/v1")
    assert llm.list_models(llm.LLMConfig(llm.OPENAI, "x", "sk-test")) == ["gpt-6-luna", "gpt-6.3-astra", "gpt-5.4"]
    assert handler.seen[-1][0] == "/v1/models" and handler.seen[-1][1]["authorization"] == "Bearer sk-test"

    # Custom endpoint (Ollama style): everything it serves, no key needed.
    handler.script = [(200, {}, {"data": [{"id": "qwen3:14b"}, {"id": "llama4"}]})]
    assert llm.list_models(llm.LLMConfig(llm.CUSTOM, "", "", url + "/v1")) == ["qwen3:14b", "llama4"]
    assert "authorization" not in handler.seen[-1][1]

    # Gemini: only generateContent-capable text models; the key travels in a header, not the URL.
    handler.script = [(200, {}, {"models": [
        {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/gemini-embedding-2", "supportedGenerationMethods": ["embedContent"]},
        {"name": "models/gemini-4-live", "supportedGenerationMethods": ["bidiGenerateContent"]},
        {"name": "models/gemini-3.5-transcribe", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/imagen-5", "supportedGenerationMethods": ["predict"]}]})]
    cfg = llm.LLMConfig(llm.GEMINI, "x", "g-key", url + "/v1beta")
    assert llm.list_models(cfg) == ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
    path, headers, _ = handler.seen[-1]
    assert path.startswith("/v1beta/models?") and "g-key" not in path and headers["x-goog-api-key"] == "g-key"

    # Anthropic: through the SDK's Models API.
    handler.script = [(200, {}, {"data": [
        {"type": "model", "id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "created_at": "2026-09-01T00:00:00Z"},
        {"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5", "created_at": "2026-09-01T00:00:00Z"}],
        "has_more": False, "first_id": "claude-opus-5-5", "last_id": "claude-haiku-5-5"})]
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    assert llm.list_models(llm.LLMConfig(llm.ANTHROPIC, "x", "sk-ant-test")) == ["claude-haiku-5-5", "claude-opus-5-5"]
    assert handler.seen[-1][0].startswith("/v1/models")

    handler.script = [(401, {}, {"error": {"message": "bad key"}})]
    with pytest.raises(llm.FatalLLMError):
        llm.list_models(llm.LLMConfig(llm.OPENAI, "x", "sk-test"))
    with pytest.raises(llm.FatalLLMError, match="API key"):
        llm.list_models(llm.LLMConfig(llm.GEMINI, "x", ""))


# ------------------------------------------------------------------------------ OpenRouter


def test_openrouter_names_for_company_models():
    catalog = ["openai/gpt-6-luna", "openai/gpt-6.1-terra", "anthropic/claude-sonnet-5.5",
               "google/gemini-3.5-flash-lite", "deepseek/deepseek-v4"]
    assert llm.openrouter_id(llm.OPENAI, "gpt-6.1-terra", catalog) == "openai/gpt-6.1-terra"
    assert llm.openrouter_id(llm.ANTHROPIC, "claude-sonnet-5-5", catalog) == "anthropic/claude-sonnet-5.5"
    assert llm.openrouter_id(llm.GEMINI, "gemini-3.5-flash-lite", catalog) == "google/gemini-3.5-flash-lite"
    assert llm.openrouter_id(llm.GEMINI, "gemini-9-unknown", catalog) is None        # not offered there
    # Without a catalogue the usual naming pattern is used.
    assert llm.openrouter_id(llm.ANTHROPIC, "claude-haiku-5-5") == "anthropic/claude-haiku-5.5"
    assert llm.openrouter_id(llm.OPENAI, "gpt-6-luna") == "openai/gpt-6-luna"
    assert llm.openrouter_id(llm.CUSTOM, "llama") is None


def test_openrouter_catalogue_and_requests(api, list_api, monkeypatch):
    lister, list_url = list_api
    lister.script = [(200, {}, {"data": [
        {"id": "google/gemini-3.5-flash-lite", "pricing": {"prompt": "0.0000003", "completion": "0.0000025"},
         "architecture": {"output_modalities": ["text"]}},
        {"id": "google/gemini-3.5-flash-lite:batch", "pricing": {"prompt": "0.00000015", "completion": "0.00000125"},
         "architecture": {"output_modalities": ["text"]}},
        {"id": "openai/gpt-image-2", "pricing": {"prompt": "0.000005", "completion": "0.00004"},
         "architecture": {"output_modalities": ["image", "text"]}},
        {"id": "meta/llama-free", "pricing": {"prompt": "0", "completion": "0"},
         "architecture": {"output_modalities": ["text"]}},
    ]})]
    catalog = llm.openrouter_catalog("", list_url + "/api/v1")          # public: no key needed
    assert list(catalog) == ["google/gemini-3.5-flash-lite", "meta/llama-free"]
    assert catalog["google/gemini-3.5-flash-lite"] == pytest.approx((0.30, 2.50))
    assert "authorization" not in lister.seen[-1][1]
    assert llm.list_models(llm.LLMConfig(llm.OPENROUTER, "", "sk-or-v1-test", list_url + "/api/v1")) == list(catalog)

    handler, url = api
    handler.script = [(200, {}, _openai_reply("ok"))]
    cfg = llm.LLMConfig(llm.OPENROUTER, "google/gemini-3.5-flash-lite", "sk-or-v1-test", url + "/api/v1",
                        alias="gemini:gemini-3.5-flash-lite")
    provider = llm.make_provider(cfg)
    assert provider.complete("rules", "payload") == "ok"
    path, headers, body = handler.seen[0]
    assert path == "/api/v1/chat/completions" and headers["authorization"] == "Bearer sk-or-v1-test"
    assert headers["x-title"] == "AniSub Studio" and body["model"] == "google/gemini-3.5-flash-lite"
    assert "temperature" not in body
    assert cfg.cache_id == "gemini:gemini-3.5-flash-lite"              # same cache as the direct route
    with pytest.raises(llm.FatalLLMError, match="OpenRouter"):
        llm.make_provider(llm.LLMConfig(llm.OPENROUTER, "x/y", ""))


def test_pasted_keys_are_cleaned_and_checked_before_any_request():
    assert llm.clean_key('  "sk-or-v1-abc"\n') == "sk-or-v1-abc"
    assert llm.clean_key("Bearer sk-or-v1-abc") == "sk-or-v1-abc"
    assert llm.clean_key("sk-or-v1-ab\n  cd") == "sk-or-v1-abcd"
    assert [llm.key_owner(k) for k in ("sk-or-v1-x", "sk-ant-api03-x", "AIzaSyX", "sk-proj-x", "whatever")] == [
        llm.OPENROUTER, llm.ANTHROPIC, llm.GEMINI, llm.OPENAI, None]

    assert llm.key_problem(llm.OPENROUTER, "sk-or-v1-x") is None
    assert "from Google Gemini" in llm.key_problem(llm.OPENROUTER, "AIzaSyX")      # wrong field
    assert "sk-or-" in llm.key_problem(llm.OPENROUTER, "abc123")                  # not a key at all
    assert "from OpenRouter" in llm.key_problem(llm.GEMINI, "sk-or-v1-x")
    assert llm.key_problem(llm.GEMINI, "some-new-google-format") is None           # unknown: let it try
    assert llm.key_problem(llm.CUSTOM, "anything") is None

    # The mistake is reported in plain words, without sending anything.
    with pytest.raises(llm.FatalLLMError, match="not an OpenRouter key"):
        llm.make_provider(llm.LLMConfig(llm.OPENROUTER, "openai/gpt-6-luna", "abc123"))
    with pytest.raises(llm.FatalLLMError, match="appears to be from Google Gemini"):
        llm.make_provider(llm.LLMConfig(llm.OPENROUTER, "openai/gpt-6-luna", "AIzaSyX"))
