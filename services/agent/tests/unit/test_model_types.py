from dataclasses import replace
from decimal import Decimal

import pytest
from agent.models.pricing import (
    LongContextTier,
    Pricing,
    cost_usd,
    estimate_input_tokens,
    estimate_request_cost,
)
from agent.models.types import (
    Message,
    ModelRequest,
    ReasoningBlock,
    Role,
    SystemBlock,
    TextBlock,
    ToolSpec,
    Usage,
)

PRICING = Pricing(
    pricing_version="test-1",
    input=Decimal("3"),
    output=Decimal("15"),
    cache_read=Decimal("0.30"),
    cache_write_5m=Decimal("3.75"),
    cache_write_1h=Decimal("6"),
)


def test_usage_rejects_a_1h_write_count_above_all_writes():
    with pytest.raises(ValueError):
        Usage(cache_write_tokens=10, cache_write_1h_tokens=11)


def test_usage_rejects_negative_counts():
    with pytest.raises(ValueError):
        Usage(input_tokens=-1)


def test_usage_adds_every_count():
    total = Usage(1, 2, 3, 4, 1) + Usage(10, 20, 30, 40, 10)

    assert total == Usage(11, 22, 33, 44, 11)


def test_total_input_counts_uncached_cache_read_and_cache_write():
    assert (
        Usage(input_tokens=5, cache_read_tokens=7, cache_write_tokens=11).total_input_tokens == 23
    )


def test_cost_prices_each_count_and_splits_cache_writes_by_ttl():
    usage = Usage(
        input_tokens=1000,
        output_tokens=500,
        cache_read_tokens=10_000,
        cache_write_tokens=2000,
        cache_write_1h_tokens=500,
    )

    # 1000*3 + 500*15 + 10000*0.30 + 1500*3.75 + 500*6 = 22125, per million tokens.
    assert cost_usd(usage, PRICING) == Decimal("0.022125")


def test_cost_is_exact_decimal_arithmetic():
    cost = cost_usd(Usage(input_tokens=1), PRICING)

    assert isinstance(cost, Decimal)
    assert cost == Decimal("0.000003")


def test_cost_applies_the_residency_multiplier():
    pricing = Pricing(
        pricing_version="test-geo",
        input=Decimal("3"),
        output=Decimal("15"),
        cache_read=Decimal("0.30"),
        cache_write_5m=Decimal("3.75"),
        cache_write_1h=Decimal("6"),
        residency_multiplier=Decimal("1.1"),
    )

    assert cost_usd(Usage(input_tokens=1_000_000), pricing) == Decimal("3.3")


def test_cost_of_no_usage_is_zero():
    assert cost_usd(Usage(), PRICING) == 0


def _request(text: str, tools=()) -> ModelRequest:
    return ModelRequest(
        system=(SystemBlock("system prompt"),),
        messages=(Message(Role.USER, (TextBlock(text),)),),
        tools=tools,
    )


def test_input_estimate_grows_with_the_request():
    small = estimate_input_tokens(_request("hi"))
    large = estimate_input_tokens(_request("x" * 4000))

    assert large >= small + 1000


def test_input_estimate_counts_tool_schemas():
    spec = ToolSpec("get_risk", "How risky is it?", {"type": "object", "properties": {}})

    assert estimate_input_tokens(_request("hi", tools=(spec,))) > estimate_input_tokens(
        _request("hi")
    )


def test_request_cost_estimate_prices_the_estimated_input():
    request = _request("x" * 4000)

    expected = Decimal(estimate_input_tokens(request)) * PRICING.input / Decimal(1_000_000)
    assert estimate_request_cost(request, PRICING) == expected


TIERED = Pricing(
    pricing_version="test-tiered",
    input=Decimal("1"),
    output=Decimal("5"),
    cache_read=Decimal("0.1"),
    cache_write_5m=Decimal("1.25"),
    cache_write_1h=Decimal("2"),
    long_context=LongContextTier(
        above_input_tokens=100_000,
        input=Decimal("5"),
        output=Decimal("25"),
        cache_read=Decimal("0.5"),
        cache_write_5m=Decimal("6.25"),
        cache_write_1h=Decimal("10"),
    ),
)


def test_a_prompt_at_the_tier_threshold_is_priced_at_the_base_rates():
    usage = Usage(input_tokens=100_000, output_tokens=1_000)

    # 100000*1 + 1000*5 = 105000, per million tokens.
    assert cost_usd(usage, TIERED) == Decimal("0.105")


def test_a_prompt_over_the_threshold_prices_every_token_at_the_long_context_rates():
    usage = Usage(
        input_tokens=100_001,
        output_tokens=1_000,
        cache_read_tokens=0,
    )

    # 100001*5 + 1000*25 = 525005, per million tokens.
    assert cost_usd(usage, TIERED) == Decimal("0.525005")


def test_cached_input_counts_toward_the_tier_threshold():
    usage = Usage(
        input_tokens=1_000,
        cache_read_tokens=90_000,
        cache_write_tokens=10_000,
        cache_write_1h_tokens=4_000,
    )

    # 101000 total input, so long context: 1000*5 + 90000*0.5 + 6000*6.25 + 4000*10 = 127500.
    assert cost_usd(usage, TIERED) == Decimal("0.1275")


def test_the_long_context_tier_still_applies_the_residency_multiplier():
    pricing = replace(TIERED, residency_multiplier=Decimal("2"))

    assert cost_usd(Usage(input_tokens=200_000), pricing) == Decimal("2")


def test_the_request_estimate_uses_the_long_context_tier_when_it_is_over():
    request = _request("x" * 500_000)
    tokens = estimate_input_tokens(request)

    assert tokens > 100_000
    assert estimate_request_cost(request, TIERED) == Decimal(tokens) * 5 / Decimal(1_000_000)


def test_a_long_context_tier_rejects_a_negative_threshold():
    with pytest.raises(ValueError):
        replace(TIERED.long_context, above_input_tokens=-1)


def test_reasoning_block_is_an_opaque_provider_scoped_content_block():
    block = ReasoningBlock(provider="anthropic", payload={"type": "thinking", "signature": "s"})
    message = Message(Role.ASSISTANT, (block, TextBlock("Hi.")))

    assert message.content[0].provider == "anthropic"
    assert message.content[0].payload["signature"] == "s"
