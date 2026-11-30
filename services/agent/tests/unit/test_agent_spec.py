from decimal import Decimal

import pytest
from agent.personas.spec import AgentSpec, LoopPolicy


def test_loop_policy_defaults_are_pd4s():
    policy = LoopPolicy()

    assert policy.max_model_calls == 8
    assert policy.max_tool_calls == 12
    assert policy.max_parallel_tool_calls == 4
    assert policy.max_input_tokens == 150_000
    assert policy.max_output_tokens == 8_000
    assert policy.wall_clock_seconds == 120
    assert policy.tool_timeout_seconds == 20
    assert policy.max_cost_usd == Decimal("0.25")


def test_a_tool_cannot_be_both_offered_and_preloaded():
    with pytest.raises(ValueError, match="get_holdings"):
        AgentSpec(
            name="pedro",
            offered_tools=("get_holdings", "get_risk"),
            preloaded_tools=("get_holdings",),
        )


def test_a_loop_policy_needs_at_least_one_model_call():
    with pytest.raises(ValueError):
        LoopPolicy(max_model_calls=0)
