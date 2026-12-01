"""List prices, USD per million tokens (platform.claude.com pricing page, read 2026-12-01).

The OpenAI-compatibility endpoint does not support prompt caching, and the
lab's agent loops are interactive, so the Batch API does not fit. Standard
input/output rates are the only ones that apply.

Claude Haiku 5.5 rates are for prompts up to 100,000 tokens; every lab
request is far below that (the largest is a few thousand tokens).
"""

PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    # model id: (input, output)
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
}

HAIKU_LONG_PROMPT_THRESHOLD = 100_000


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    if model not in PRICES_PER_MTOK:
        raise KeyError(f"no list price recorded for {model!r}; add it to calib/prices.py first")
    if model == "claude-haiku-5-5" and prompt_tokens > HAIKU_LONG_PROMPT_THRESHOLD:
        raise ValueError("prompt over 100K tokens: Haiku 5.5 long-prompt rates apply; not expected in this lab")
    price_in, price_out = PRICES_PER_MTOK[model]
    return (prompt_tokens * price_in + completion_tokens * price_out) / 1_000_000
