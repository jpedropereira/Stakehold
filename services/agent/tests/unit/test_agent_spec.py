from decimal import Decimal

import pytest
from agent.models.types import Sampling
from agent.personas.spec import AgentSpec, LoopPolicy, ModelPolicy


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


def test_a_spec_declares_no_prompt_hash_or_models_unless_given():
    spec = AgentSpec(name="bare", offered_tools=())

    assert spec.prompt_hash is None
    assert spec.model_policy == ModelPolicy(models=(), sampling=Sampling())


def test_a_model_policy_cannot_list_a_model_twice():
    with pytest.raises(ValueError, match="anthropic:a"):
        ModelPolicy(models=("anthropic:a", "anthropic:b", "anthropic:a"))


@pytest.mark.parametrize("bad", ["", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65])
def test_a_prompt_hash_must_be_a_sha256_hex_digest(bad):
    with pytest.raises(ValueError, match="prompt_hash"):
        AgentSpec(name="pedro", offered_tools=(), prompt_hash=bad)


def test_a_valid_prompt_hash_is_kept():
    spec = AgentSpec(name="pedro", offered_tools=(), prompt_hash="0a" * 32)

    assert spec.prompt_hash == "0a" * 32


def test_one_calls_output_limit_cannot_exceed_the_turns_output_budget():
    with pytest.raises(ValueError, match="max_output_tokens"):
        AgentSpec(
            name="pedro",
            offered_tools=(),
            loop_policy=LoopPolicy(max_output_tokens=8_000),
            model_policy=ModelPolicy(sampling=Sampling(max_output_tokens=8_001)),
        )


def test_an_output_limit_up_to_the_turns_budget_is_accepted():
    spec = AgentSpec(
        name="pedro",
        offered_tools=(),
        loop_policy=LoopPolicy(max_output_tokens=8_000),
        model_policy=ModelPolicy(sampling=Sampling(max_output_tokens=8_000)),
    )

    assert spec.model_policy.sampling.max_output_tokens == 8_000
