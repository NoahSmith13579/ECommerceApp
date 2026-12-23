"""Approximate token prices, for the cost figures in traces. USD per million tokens.

List prices at the time of writing; check the provider's pricing page before relying on them. Cache
writes are priced at 1.25x input and cache reads at 0.1x input unless the model's row says otherwise.
"""

from dataclasses import dataclass

from .messages import Usage


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float | None = None
    cache_write: float | None = None


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(0.10, 0.50),
    "claude-sonnet-5-6": Price(2.00, 10.00, cache_read=0.10),
    "claude-opus-5-6": Price(4.00, 20.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(2.00, 10.00, cache_read=0.10),
    "claude-opus-5-5": Price(4.00, 20.00, cache_read=0.20),
    "claude-haiku-4-5": Price(1.00, 5.00),
}


def cost_usd(model: str, usage: Usage) -> float | None:
    """The cost of one call, or None for a model without a known price."""
    price = PRICES.get(model)
    if price is None:
        return None
    cache_read = price.cache_read if price.cache_read is not None else price.input * 0.1
    cache_write = (
        price.cache_write if price.cache_write is not None else price.input * 1.25
    )
    total = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_tokens * cache_read
        + usage.cache_write_tokens * cache_write
    )
    return round(total / 1_000_000, 8)
