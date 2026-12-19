"""Pre-flight token and cost estimate, shown next to the Translate button.

No tokenizer is bundled: counts are approximated from character classes, which is accurate
enough for a "~$0.04" style estimate.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from . import llm
from .tokens import estimate_tokens  # noqa: F401  (re-exported)
from .translator import TrackStats

# USD per million tokens (input, output), standard tier, from each vendor's price list in
# December 2026. Matched by prefix, longest first; unknown models show "unknown".
PRICING: dict[str, dict[str, tuple[float, float]]] = {
    llm.OPENAI: {
        "gpt-6.3-astra": (8.00, 40.00),
        "gpt-6.2-astra": (8.00, 40.00),
        "gpt-6-astra": (10.00, 50.00),
        "gpt-6.2-sol": (2.00, 10.00),
        "gpt-6.1-sol": (2.00, 10.00),
        "gpt-6-sol": (2.00, 10.00),
        "gpt-6.1-terra": (1.00, 5.00),
        "gpt-6-luna": (0.10, 0.50),
        "gpt-5.6-sol": (5.00, 30.00),
        "gpt-5.6-terra": (2.00, 12.00),
        "gpt-5.6-luna": (0.20, 1.20),
        "gpt-5.5": (5.00, 30.00),
        "gpt-5.4-mini": (0.75, 4.50),
        "gpt-5.4-nano": (0.20, 1.25),
        "gpt-5.4": (2.50, 15.00),
        "gpt-4.1-mini": (0.40, 1.60),
        "gpt-4.1": (2.00, 8.00),
        "gpt-4o-mini": (0.15, 0.60),
        "gpt-4o": (2.50, 10.00),
    },
    llm.ANTHROPIC: {
        "claude-opus-5-5": (4.00, 20.00),
        "claude-sonnet-5-5": (2.00, 10.00),
        "claude-haiku-5-5": (0.10, 0.50),
        "claude-fable-5-2": (8.00, 40.00),
        "claude-opus-5": (5.00, 25.00),
        "claude-sonnet-5": (2.00, 10.00),
        "claude-sonnet-4-6": (3.00, 15.00),
        "claude-haiku-4-5": (1.00, 5.00),
    },
    llm.GEMINI: {
        "gemini-4-carbon": (4.00, 20.00),
        "gemini-4-neon": (3.00, 15.00),
        "gemini-4-hydrogen": (1.50, 7.50),
        "gemini-helium": (1.50, 7.50),
        "gemini-3.8-flash": (1.50, 7.50),      # list price from January 2027
        "gemini-3.6-flash": (1.50, 7.50),
        "gemini-3.5-flash-lite": (0.30, 2.50),
        "gemini-3.1-flash-lite": (0.25, 1.50),
        "gemini-3.1-pro": (2.00, 12.00),
        "gemini-3-flash": (0.50, 3.00),
        "gemini-2.5-flash-lite": (0.10, 0.40),
    },
}

# How much longer (in tokens) the translation tends to be than the source text.
_EXPANSION = {"ar": 2.0, "tr": 1.4, "id": 1.2, "de": 1.3, "fr": 1.3, "es": 1.25, "pt": 1.25, "en": 1.0}
_JSON_OVERHEAD_IN = 12     # {"id": 12, "text": ""}, per line
_JSON_OVERHEAD_OUT = 11    # {"id": 12, "translated": ""}, per line

@dataclass
class Estimate:
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float | None = 0.0      # None when the model's price is unknown
    episodes: int = 0

    def __add__(self, other: "Estimate") -> "Estimate":
        cost = None if self.cost is None or other.cost is None else self.cost + other.cost
        return Estimate(self.input_tokens + other.input_tokens,
                        self.output_tokens + other.output_tokens,
                        cost, self.episodes + other.episodes)


# Prices from OpenRouter's own catalogue (id -> per-million input / output), filled in when
# the catalogue is loaded. They are exact, unlike the hand-kept table above.
OPENROUTER_PRICES: dict[str, tuple[float, float]] = {}


def price_for(provider: str, model: str) -> tuple[float, float] | None:
    if provider == llm.CUSTOM:
        return None
    if provider == llm.OPENROUTER:
        price = OPENROUTER_PRICES.get(model.strip())
        return tuple(price) if price else None      # type: ignore[return-value]
    table = PRICING.get(provider, {})
    model = model.strip().lower()
    for name in sorted(table, key=len, reverse=True):
        if model.startswith(name):
            return table[name]
    return None


def estimate_episode(stats: TrackStats, *, system_tokens: int, target_lang: str,
                     provider: str, model: str, batch_size: int, context_lines: int,
                     ) -> Estimate:
    if stats.units == 0:
        return Estimate(episodes=1)
    source_tokens = stats.tokens or math.ceil(stats.chars / 3.8)
    avg_line = source_tokens / stats.units
    batches = math.ceil(stats.units / max(1, batch_size))
    expansion = _EXPANSION.get(target_lang, 1.3)

    context_tokens = context_lines * (avg_line * (1 + expansion) + 14)
    input_tokens = (
        batches * (system_tokens + 40)
        + max(0, batches - 1) * context_tokens
        + source_tokens + stats.units * _JSON_OVERHEAD_IN
    )
    output_tokens = source_tokens * expansion + stats.units * _JSON_OVERHEAD_OUT

    price = price_for(provider, model)
    cost = None if price is None else (input_tokens * price[0] + output_tokens * price[1]) / 1e6
    return Estimate(math.ceil(input_tokens), math.ceil(output_tokens), cost, 1)


def format_cost(estimate: Estimate, provider: str) -> str:
    if estimate.episodes == 0:
        return "—"
    if estimate.cost is None:
        return "Free (local)" if provider == llm.CUSTOM else "unknown"
    if estimate.cost < 0.005:
        return "< $0.01"
    if estimate.cost < 10:
        return f"~${estimate.cost:.2f}"
    return f"~${estimate.cost:.0f}"
