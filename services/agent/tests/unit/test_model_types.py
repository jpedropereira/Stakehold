from decimal import Decimal

import pytest
from agent.models.pricing import (
    Pricing,
    cost_usd,
    estimate_input_tokens,
    estimate_request_cost,
)
from agent.models.types import (
    Message,
    ModelRequest,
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
