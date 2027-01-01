"""List prices of the models we call, in USD per million tokens.

Checked on 28 December 2026:
https://platform.claude.com/docs/en/about-claude/pricing
https://developers.openai.com/api/docs/pricing

These are what we pay, not what customers are charged.
"""

from dataclasses import dataclass
from decimal import Decimal

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    input: Decimal
    cached: Decimal
    output: Decimal
    # Claude charges more to store a prompt; OpenAI doesn't.
    cache_write: Decimal


def _claude(input_: str, cached: str, output: str) -> Price:
    price = Decimal(input_)
    return Price(price, Decimal(cached), Decimal(output), price * Decimal("1.25"))


def _openai(input_: str, cached: str, output: str) -> Price:
    price = Decimal(input_)
    return Price(price, Decimal(cached), Decimal(output), price)


PRICES = {
    "claude-sonnet-4-6": _claude("3", "0.30", "15"),
    "claude-sonnet-5-5": _claude("2", "0.10", "10"),
    "claude-sonnet-5-6": _claude("2", "0.10", "10"),
    # For prompts up to 100,000 tokens; ours are far shorter.
    "claude-haiku-5-5": _claude("0.10", "0.01", "0.50"),
    "claude-opus-5-5": _claude("4", "0.20", "20"),
    "claude-opus-5-6": _claude("4", "0.20", "20"),
    "gpt-6-sol": _openai("2", "0.20", "10"),
    "gpt-6-luna": _openai("0.10", "0.01", "0.50"),
    "gpt-6.2-sol": _openai("2", "0.10", "10"),
    "gpt-6.2-astra": _openai("8", "0.40", "40"),
}


def price_of(model: str) -> Price | None:
    """The price of ``model``, written with or without its provider or date."""

    name = model.replace("/", ":").rpartition(":")[2]
    known = [key for key in PRICES if name == key or name.startswith(f"{key}-20")]
    return PRICES[known[0]] if known else None


def cost_usd(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> Decimal | None:
    """What a call cost, or None when the model's price isn't known.

    ``input_tokens`` is every input token, cached ones included.
    """

    price = price_of(model)
    if price is None:
        return None

    full_price = max(0, input_tokens - cached_tokens - cache_write_tokens)
    total = (
        full_price * price.input
        + cached_tokens * price.cached
        + cache_write_tokens * price.cache_write
        + output_tokens * price.output
    )

    return (total / MILLION).quantize(Decimal("0.000001"))
