"""Shared fixtures for agent-evals' unit tests. Nothing here calls a real model or a service."""

from decimal import Decimal

import pytest
from agent.models.binding import ModelRef
from agent.models.pricing import Pricing
from agent.personas.spec import AgentSpec, LoopPolicy

FREE = Pricing(
    pricing_version="eval-test-free",
    input=Decimal(0),
    output=Decimal(0),
    cache_read=Decimal(0),
    cache_write_5m=Decimal(0),
    cache_write_1h=Decimal(0),
)

# Priced like a mid-range cloud model, so the cost estimate and guard have something to add up.
PRICED = Pricing(
    pricing_version="eval-test-priced",
    input=Decimal(2),
    output=Decimal(10),
    cache_read=Decimal("0.10"),
    cache_write_5m=Decimal("2.50"),
    cache_write_1h=Decimal(4),
)


@pytest.fixture
def spec() -> AgentSpec:
    """A stand-in for Pedro's spec (PD-15): the PD-14 tools, the holdings preloaded."""
    return AgentSpec(
        name="stand-in",
        offered_tools=("get_performance", "get_risk"),
        preloaded_tools=("get_holdings",),
        loop_policy=LoopPolicy(),
        system_prompt="You evaluate a portfolio from the figures your tools return.",
    )


@pytest.fixture
def free_model_ref() -> ModelRef:
    return ModelRef("scripted:free", "scripted", "scripted-model", FREE)


@pytest.fixture
def priced_model_ref() -> ModelRef:
    return ModelRef("scripted:priced", "scripted", "scripted-model", PRICED)
