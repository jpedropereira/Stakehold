"""The adapter conformance suite (docs/providers.md).

Every adapter runs these cases against its own recorded provider responses, and must produce the
same normalized output: the same events in the same order, the same usage contract and the same
typed errors. A provider isn't supported until it passes. The recordings and each adapter's table
of them are in `conftest.py` (`CONFORMANCE_CASES`). Nothing here reaches the network or needs a key.
"""

from dataclasses import dataclass, field

import pytest
from agent.models.port import ModelCallFailed, ModelError, ProviderUnavailable
from agent.models.types import (
    AttemptStatus,
    Message,
    ModelRequest,
    ReasoningBlock,
    Role,
    Stop,
    StopReason,
    SystemBlock,
    TextBlock,
    TextDelta,
    ToolCall,
    ToolSpec,
    UsageReport,
)

pytestmark = pytest.mark.anyio

ADAPTERS = ["anthropic", "openai"]

OK, ERROR = AttemptStatus.OK, AttemptStatus.ERROR


@dataclass(frozen=True)
class Expected:
    """What a case must normalize to, whichever provider recorded it."""

    attempts: tuple[AttemptStatus, ...]
    text: bool = False
    calls: tuple[tuple[str, dict], ...] = ()
    reasoning: int = 0
    stop: StopReason | None = None
    raises: type[ModelError] | None = None
    sleeps: tuple[float, ...] = ()
    # Whether the failed attempt had reported usage before it failed.
    usage_before_failure: bool = False


RISK = ("get_risk", {"window": "3Y"})
RETURN = ("get_return", {"window": "1Y"})

CASES = {
    "plain_answer": Expected((OK,), text=True, stop=StopReason.END_TURN),
    "one_tool_call": Expected((OK,), text=True, calls=(RISK,), stop=StopReason.TOOL_USE),
    "parallel_tool_calls": Expected((OK,), calls=(RISK, RETURN), stop=StopReason.TOOL_USE),
    "fragmented_tool_arguments": Expected((OK,), calls=(RISK,), stop=StopReason.TOOL_USE),
    "stop_by_length": Expected((OK,), text=True, stop=StopReason.MAX_TOKENS),
    "refusal": Expected((OK,), stop=StopReason.REFUSAL),
    "reasoning": Expected((OK,), text=True, reasoning=1, stop=StopReason.END_TURN),
    # The provider's retry-after wins over the shorter backoff.
    "rate_limited_then_answers": Expected(
        (ERROR, OK), text=True, stop=StopReason.END_TURN, sleeps=(2.0,)
    ),
    "server_error_then_answers": Expected(
        (ERROR, OK), text=True, stop=StopReason.END_TURN, sleeps=(0.5,)
    ),
    "overloaded_then_answers": Expected(
        (ERROR, OK), text=True, stop=StopReason.END_TURN, sleeps=(0.5,)
    ),
    "connection_error_then_answers": Expected(
        (ERROR, OK), text=True, stop=StopReason.END_TURN, sleeps=(0.5,)
    ),
    "timeout_then_answers": Expected(
        (ERROR, OK), text=True, stop=StopReason.END_TURN, sleeps=(0.5,)
    ),
    "overloaded_mid_stream_then_answers": Expected(
        (ERROR, OK),
        text=True,
        stop=StopReason.END_TURN,
        sleeps=(0.5,),
        usage_before_failure=True,
    ),
    "retries_exhausted": Expected(
        (ERROR, ERROR, ERROR), raises=ProviderUnavailable, sleeps=(0.5, 1.0)
    ),
    # Text already reached the user, so a retry would repeat it: the call fails instead.
    "dropped_after_text": Expected(
        (ERROR,), text=True, raises=ProviderUnavailable, usage_before_failure=True
    ),
    "bad_request": Expected((ERROR,), raises=ModelCallFailed),
}

REQUEST = ModelRequest(
    system=(SystemBlock("You are a test persona.", cache_breakpoint=True),),
    messages=(Message(Role.USER, (TextBlock("How risky is my portfolio?"),)),),
    tools=(
        ToolSpec("get_risk", "Risk figures.", {"type": "object", "properties": {}}),
        ToolSpec("get_return", "Return figures.", {"type": "object", "properties": {}}),
    ),
)


@dataclass
class Outcome:
    events: list = field(default_factory=list)
    error: ModelError | None = None


async def collect(model) -> Outcome:
    outcome = Outcome()
    try:
        async for event in model.stream(REQUEST):
            outcome.events.append(event)
    except ModelError as exc:
        outcome.error = exc
    return outcome


def attempts_of(events):
    """The events split per attempt, each ending at its final usage report."""
    attempts, current = [], []
    for event in events:
        current.append(event)
        if isinstance(event, UsageReport) and event.final:
            attempts.append(current)
            current = []
    assert current == [], "events after the last attempt's final usage report"
    return attempts


def test_every_adapter_has_a_recording_for_every_case(conformance_cases):
    for adapter in ADAPTERS:
        assert set(conformance_cases[adapter]) == set(CASES)


@pytest.mark.parametrize("case", sorted(CASES))
@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_conformance(adapter, case, replay):
    expected = CASES[case]
    r = replay(adapter, case)

    outcome = await collect(r.model)

    attempts = attempts_of(outcome.events)
    finals = [a[-1] for a in attempts]
    # One final report per attempt, numbered from 1, carrying the attempt's status.
    assert tuple(f.status for f in finals) == expected.attempts
    assert [f.attempt for f in finals] == list(range(1, len(finals) + 1))
    assert len(r.transport.requests) == len(expected.attempts)
    assert tuple(r.sleeps) == expected.sleeps

    for events, final in zip(attempts, finals):
        reports = [e for e in events if isinstance(e, UsageReport)]
        assert all(rep.attempt == final.attempt for rep in reports)
        # Non-final reports are cumulative: no count ever goes down.
        for before, after in zip(reports, reports[1:]):
            assert after.usage.input_tokens >= before.usage.input_tokens
            assert after.usage.output_tokens >= before.usage.output_tokens
        stops = [e for e in events if isinstance(e, Stop)]
        if final.status is OK:
            # A successful attempt sends its Stop just before its final report.
            assert len(stops) == 1 and events[-2] is stops[0]
            assert final.usage.input_tokens > 0 and final.usage.output_tokens > 0
        else:
            assert stops == []

    failed = [f for f in finals if f.status is ERROR]
    if failed:
        reported = failed[0].usage.total_input_tokens > 0
        assert reported is expected.usage_before_failure

    content = [e for e in outcome.events if not isinstance(e, (UsageReport, Stop))]
    text = "".join(e.text for e in content if isinstance(e, TextDelta))
    assert bool(text) is expected.text
    calls = [(e.name, dict(e.args)) for e in content if isinstance(e, ToolCall)]
    assert tuple(calls) == expected.calls
    assert len({e.id for e in content if isinstance(e, ToolCall)}) == len(calls)
    reasoning = [
        e
        for e in content
        if isinstance(e, ReasoningBlock)
        and (adapter != "openai" or e.payload["item"]["type"] == "reasoning")
    ]
    assert len(reasoning) == expected.reasoning
    assert all(block.provider == adapter for block in reasoning)

    stops = [e for e in outcome.events if isinstance(e, Stop)]
    assert [s.reason for s in stops] == ([expected.stop] if expected.stop else [])
    if stops:
        assert stops[0].response_id and stops[0].response_model

    if expected.raises is None:
        assert outcome.error is None
    else:
        assert type(outcome.error) is expected.raises
        assert outcome.error.code


@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_a_failed_attempt_sends_no_content_before_a_retry(adapter, replay):
    r = replay(adapter, "overloaded_mid_stream_then_answers")

    outcome = await collect(r.model)

    first, _ = attempts_of(outcome.events)
    assert all(isinstance(e, UsageReport) for e in first)


@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_a_reasoning_block_is_sent_back_unchanged(adapter, replay, exchange):
    first = await collect(replay(adapter, "reasoning").model)
    block = next(e for e in first.events if isinstance(e, ReasoningBlock))
    replay_blocks = (block, TextBlock("Two funds."))
    if adapter == "openai":
        text = next(e for e in first.events if isinstance(e, TextDelta))
        item = next(
            e
            for e in first.events
            if isinstance(e, ReasoningBlock) and e.payload["item"]["type"] == "message"
        )
        replay_blocks = (block, TextBlock(text.text), item)
    follow_up = ModelRequest(
        system=REQUEST.system,
        messages=(
            *REQUEST.messages,
            Message(Role.ASSISTANT, replay_blocks),
            Message(Role.USER, (TextBlock("Which is riskier?"),)),
        ),
    )
    r = replay(adapter, exchanges=[exchange.sse("plain_answer.sse")])

    [event async for event in r.model.stream(follow_up)]

    sent = r.transport.requests[0]
    if adapter == "openai":
        assert sent["input"][1:3] == [block.payload["item"], item.payload["item"]]
    else:
        assert dict(block.payload) in sent["messages"][1]["content"]
