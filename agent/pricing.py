"""USD prices per 1M tokens.

Source: Anthropic's model table as cached on 2026-11-03 (claude-api skill).
Cache writes are 1.25x input (5-minute TTL). Cache reads: 0.05x input on
Sonnet 5.5 and Opus 5.5 (as published), 0.1x elsewhere (assumed from the
general rule). Re-check the pricing page before publishing any cost number.
"""

from __future__ import annotations

PRICES_CHECKED = "2026-11-03"

# model: (input, output, cache_read)
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
}
CACHE_WRITE_MULTIPLIER = 1.25


def _get(usage, name: str) -> int:
    value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
    return int(value or 0)


def usage_dict(usage) -> dict:
    return {k: _get(usage, k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                        "cache_creation_input_tokens")}


def cost_usd(model: str, usage) -> float | None:
    """Cost of one response, or None for an unknown model (e.g. the scripted LLM)."""
    key = next((m for m in sorted(PRICES, key=len, reverse=True) if model and model.startswith(m)), None)
    if key is None:
        return None
    price_in, price_out, price_read = PRICES[key]
    u = usage_dict(usage)
    total = (u["input_tokens"] * price_in + u["output_tokens"] * price_out
             + u["cache_read_input_tokens"] * price_read
             + u["cache_creation_input_tokens"] * price_in * CACHE_WRITE_MULTIPLIER)
    return total / 1_000_000
