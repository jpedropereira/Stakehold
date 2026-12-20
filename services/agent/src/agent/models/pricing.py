"""Per-token pricing and the one function that turns usage into cost.

The prices themselves live in the model catalogue (PD-13), never in code. Three callers use
`cost_usd`: the runner's per-turn cost budget, `observability/`'s `model_calls` rows and the eval
harness's cost ceiling, so the three can't disagree (docs/observability.md, "Cost").
"""

import json
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from agent.models.types import ModelRequest, Usage

_PER_MILLION = Decimal(1_000_000)

# Characters per token for the pre-call estimate. Rough on purpose: the estimate only stops a call
# that would plainly overspend, and the real usage is checked after every call.
CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class LongContextTier:
    """Rates for a call whose total input, cached or not, is over `above_input_tokens`.

    Some models charge more for a long prompt (Claude Haiku 5.5 above 100K tokens). The higher
    rates then apply to every token of that call, not only to the part over the threshold.
    """

    above_input_tokens: int
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal

    def __post_init__(self) -> None:
        if self.above_input_tokens < 0:
            raise ValueError("above_input_tokens must not be negative")


@dataclass(frozen=True)
class Pricing:
    """USD per million tokens, with the version each row records. The cache-write slots
    use provider-specific short and long retention rates (5m/1h for Anthropic, 30m/12h for OpenAI).
    """

    pricing_version: str
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    residency_multiplier: Decimal = Decimal(1)
    long_context: LongContextTier | None = None


def cost_usd(usage: Usage, pricing: Pricing) -> Decimal:
    tier = pricing.long_context
    rates: Pricing | LongContextTier = pricing
    if tier is not None and usage.total_input_tokens > tier.above_input_tokens:
        rates = tier
    short_cache_writes = usage.cache_write_tokens - usage.cache_write_1h_tokens
    per_million = (
        usage.input_tokens * rates.input
        + usage.output_tokens * rates.output
        + usage.cache_read_tokens * rates.cache_read
        + short_cache_writes * rates.cache_write_5m
        + usage.cache_write_1h_tokens * rates.cache_write_1h
    )
    return per_million / _PER_MILLION * pricing.residency_multiplier


def estimate_serialized_tokens(content: Any) -> int:
    """Approximate tokens in serialized model input without tokenizing or contacting a provider."""
    serialized = json.dumps(content, default=str, ensure_ascii=False)
    return math.ceil(len(serialized) / CHARS_PER_TOKEN)


def estimate_input_tokens(request: ModelRequest) -> int:
    """Generic estimate for models without an adapter-specific serializer (e.g. scripted)."""
    return estimate_serialized_tokens(
        [asdict(block) for block in request.system]
        + [asdict(message) for message in request.messages]
        + [asdict(tool) for tool in request.tools]
    )


def estimate_request_cost(
    request: ModelRequest,
    pricing: Pricing,
    *,
    estimate_tokens: Callable[[ModelRequest], int] = estimate_input_tokens,
) -> Decimal:
    """The estimated input cost at ordinary uncached rates. A long
    estimate is priced at the long-context rates, as `cost_usd` would price the call."""
    return cost_usd(Usage(input_tokens=estimate_tokens(request)), pricing)
