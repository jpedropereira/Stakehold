"""Per-token pricing and the one function that turns usage into cost.

The prices themselves live in the model catalogue (PD-13), never in code. Three callers use
`cost_usd`: the runner's per-turn cost budget, `observability/`'s `model_calls` rows and the eval
harness's cost ceiling, so the three can't disagree (docs/observability.md, "Cost").
"""

import json
import math
from dataclasses import asdict, dataclass
from decimal import Decimal

from agent.models.types import ModelRequest, Usage

_PER_MILLION = Decimal(1_000_000)

# Characters per token for the pre-call estimate. Rough on purpose: the estimate only stops a call
# that would plainly overspend, and the real usage is checked after every call.
_CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class Pricing:
    """USD per million tokens, as the catalogue states them, with the version each row records."""

    pricing_version: str
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    residency_multiplier: Decimal = Decimal(1)


def cost_usd(usage: Usage, pricing: Pricing) -> Decimal:
    cache_write_5m_tokens = usage.cache_write_tokens - usage.cache_write_1h_tokens
    per_million = (
        usage.input_tokens * pricing.input
        + usage.output_tokens * pricing.output
        + usage.cache_read_tokens * pricing.cache_read
        + cache_write_5m_tokens * pricing.cache_write_5m
        + usage.cache_write_1h_tokens * pricing.cache_write_1h
    )
    return per_million / _PER_MILLION * pricing.residency_multiplier


def estimate_input_tokens(request: ModelRequest) -> int:
    serialized = json.dumps(
        [asdict(block) for block in request.system]
        + [asdict(message) for message in request.messages]
        + [asdict(tool) for tool in request.tools],
        default=str,
        ensure_ascii=False,
    )
    return math.ceil(len(serialized) / _CHARS_PER_TOKEN)


def estimate_request_cost(request: ModelRequest, pricing: Pricing) -> Decimal:
    """The input's cost if none of it were cached: an upper bound for the input side."""
    return cost_usd(Usage(input_tokens=estimate_input_tokens(request)), pricing)
