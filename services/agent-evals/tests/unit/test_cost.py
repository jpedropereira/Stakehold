"""The run-wide cost ceiling: an estimate before starting, and a guard on actual spend."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import anyio
import pytest
from agent.models.pricing import cost_usd
from agent.models.types import AttemptStatus, StopReason, Usage
from agent.observability.usage import UsageRecord
from agent_evals.cost import (
    DEFAULT_MAX_COST_USD,
    EXPECTED_MODEL_CALLS,
    EXPECTED_OUTPUT_TOKENS_PER_CALL,
    CeilingReached,
    CostGuard,
    estimate_cost,
)
from agent_evals.types import CaseInputs

ONE = [CaseInputs(world="concentrated_tech", messages=("How am I doing?",))]


def estimate(cases, spec, model_ref, repeats=1):
    return anyio.run(lambda: estimate_cost(cases, repeats=repeats, spec=spec, model_ref=model_ref))


def test_the_default_ceiling_is_one_dollar():
    assert DEFAULT_MAX_COST_USD == Decimal("1.00")


def test_a_free_model_is_estimated_at_nothing(spec, free_model_ref):
    assert estimate(ONE, spec, free_model_ref) == 0


def test_a_priced_model_has_a_positive_estimate(spec, priced_model_ref):
    assert estimate(ONE, spec, priced_model_ref) > 0


def test_the_estimate_scales_with_repeats(spec, priced_model_ref):
    once = estimate(ONE, spec, priced_model_ref)

    assert estimate(ONE, spec, priced_model_ref, repeats=3) == once * 3


def test_each_turn_of_a_case_is_estimated(spec, priced_model_ref):
    two_turns = [CaseInputs(world="concentrated_tech", messages=("How am I doing?", "And risk?"))]

    assert estimate(two_turns, spec, priced_model_ref) > estimate(ONE, spec, priced_model_ref)


def test_the_estimate_counts_the_world_s_preloaded_holdings(spec, priced_model_ref):
    # The holdings are sent with every model call, so a fuller world costs more.
    empty = [CaseInputs(world="empty_account", messages=("How am I doing?",))]

    assert estimate(ONE, spec, priced_model_ref) > estimate(empty, spec, priced_model_ref)


def record(cost: str) -> UsageRecord:
    now = datetime(2026, 11, 30, tzinfo=UTC)
    return UsageRecord(
        run_id=1,
        user_id=uuid4(),
        step=1,
        attempt=1,
        catalogue_model_id="m",
        provider_model="m",
        usage=Usage(),
        cost_usd=Decimal(cost),
        pricing_version="v",
        status=AttemptStatus.OK,
        stop_reason=StopReason.END_TURN,
        latency_ms=1,
        started_at=now,
        finished_at=now,
        trace_id=None,
        span_id=None,
    )


def test_the_guard_sums_spend_and_stops_only_at_the_ceiling():
    guard = CostGuard(Decimal("0.10"))
    anyio.run(guard.record, record("0.06"))
    guard.check()

    anyio.run(guard.record, record("0.04"))

    assert guard.spent == Decimal("0.10")
    with pytest.raises(CeilingReached, match="0.10"):
        guard.check()


def test_a_later_turn_is_estimated_with_the_earlier_answers_in_its_history(spec, priced_model_ref):
    # The run replays each answer, so the estimate counts one in its place, or it would cut and
    # size later turns differently from the run it guards.
    two_turns = [
        CaseInputs(world="concentrated_tech", messages=("How am I doing?", "How am I doing?"))
    ]
    answer = cost_usd(Usage(input_tokens=EXPECTED_OUTPUT_TOKENS_PER_CALL), priced_model_ref.pricing)

    second = estimate(two_turns, spec, priced_model_ref) - estimate(ONE, spec, priced_model_ref)
    first = estimate(ONE, spec, priced_model_ref)

    assert second - first >= answer * EXPECTED_MODEL_CALLS


def test_a_world_change_is_priced_with_the_holdings_copy_it_sends(spec, priced_model_ref):
    messages = ("What is it worth?", "And now?")
    same = CaseInputs(world="concentrated_tech", messages=messages)
    changed = CaseInputs(
        world="concentrated_tech",
        messages=messages,
        world_changes={2: "concentrated_tech_repriced"},
    )

    assert estimate([changed], spec, priced_model_ref) > estimate([same], spec, priced_model_ref)
