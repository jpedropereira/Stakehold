from dataclasses import replace
from decimal import Decimal

import anyio
import pytest
from agent.models import types as models
from agent.models.port import ModelCallFailed, ProviderUnavailable
from agent.models.scripted import (
    DEFAULT_CAPABILITIES,
    ScriptedChatModel,
    answer,
    tool_step,
)
from agent.models.types import Stop, StopReason, ToolCall, Usage
from agent.personas.spec import AgentSpec, ModelPolicy
from agent.runtime.events import (
    BudgetExceeded,
    RunCompleted,
    RunFailed,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
)
from agent.tools.base import ToolStatus

pytestmark = pytest.mark.anyio

TERMINAL = (RunCompleted, BudgetExceeded, RunFailed)


def types(events):
    return [type(e) for e in events]


async def test_a_plain_answer_streams_text_then_completes(harness):
    usage = Usage(input_tokens=100, output_tokens=20)
    h = harness(ScriptedChatModel([answer("Your portfolio holds two funds.", usage)]))

    events = await h.run()

    assert types(events) == [RunStarted, TextDelta, RunCompleted]
    assert events[0] == RunStarted(
        run_id=42,
        conversation_id=h.turn.conversation_id,
        persona="pedro",
        model="anthropic:test-model",
    )
    assert events[1].text == "Your portfolio holds two funds."
    # 100 * 3 + 20 * 15 = 600, per million tokens.
    assert events[2] == RunCompleted(usage=usage, cost_usd=Decimal("0.0006"), incomplete=False)


async def test_one_tool_step_runs_the_tool_and_shows_its_result_to_the_model(harness, fake_tool):
    tool = fake_tool("get_risk")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("Done.")])
    h = harness(model, tools=[tool])

    events = await h.run()

    assert types(events) == [RunStarted, ToolStarted, ToolFinished, TextDelta, RunCompleted]
    assert events[1] == ToolStarted(name="get_risk", call_id="c1", preloaded=False)
    assert events[2] == ToolFinished(
        name="get_risk", call_id="c1", preloaded=False, status=ToolStatus.OK
    )
    (step,) = h.assembler.calls[1]["steps"]
    assert step.tool_calls == (ToolCall("c1", "get_risk", {}),)
    assert step.outcomes[0].result.content == tool.content
    assert len(model.requests) == 2


async def test_text_before_a_tool_call_streams_and_is_kept_in_the_step(harness, fake_tool):
    model = ScriptedChatModel(
        [tool_step(ToolCall("c1", "get_risk", {}), text="Let me look."), answer("Done.")]
    )
    h = harness(model, tools=[fake_tool("get_risk")])

    events = await h.run()

    assert [e.text for e in h.of(TextDelta)] == ["Let me look.", "Done."]
    assert types(events)[:3] == [RunStarted, TextDelta, ToolStarted]
    assert h.assembler.calls[1]["steps"][0].text == "Let me look."


async def test_parallel_calls_run_concurrently_and_report_in_call_order(harness, fake_tool):
    a_started, b_started = anyio.Event(), anyio.Event()

    async def a_waits_for_b():
        a_started.set()
        with anyio.fail_after(1):
            await b_started.wait()

    async def b_waits_for_a():
        b_started.set()
        with anyio.fail_after(1):
            await a_started.wait()

    a = fake_tool("get_a", on_run=a_waits_for_b)
    b = fake_tool("get_b", on_run=b_waits_for_a)
    model = ScriptedChatModel(
        [tool_step(ToolCall("c1", "get_a", {}), ToolCall("c2", "get_b", {})), answer("Done.")]
    )
    h = harness(model, tools=[a, b])

    events = await h.run()

    assert types(events) == [
        RunStarted,
        ToolStarted,
        ToolStarted,
        ToolFinished,
        ToolFinished,
        TextDelta,
        RunCompleted,
    ]
    assert [e.call_id for e in h.of(ToolFinished)] == ["c1", "c2"]
    assert all(e.status is ToolStatus.OK for e in h.of(ToolFinished))


async def test_a_model_without_parallel_calls_runs_tools_one_at_a_time(harness, fake_tool):
    running = 0
    peak = 0

    async def track():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await anyio.sleep(0.01)
        running -= 1

    tools = [fake_tool(f"get_{n}", on_run=track) for n in "abc"]
    capabilities = replace(DEFAULT_CAPABILITIES, parallel_tool_calls=False)
    calls = [ToolCall(f"c{n}", f"get_{n}", {}) for n in "abc"]
    model = ScriptedChatModel([tool_step(*calls), answer("Done.")], capabilities=capabilities)

    await harness(model, tools=tools).run()

    assert peak == 1


async def test_at_most_four_calls_run_at_once(harness, fake_tool):
    running = 0
    peak = 0

    async def track():
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await anyio.sleep(0.02)
        running -= 1

    tools = [fake_tool(f"get_{n}", on_run=track) for n in "abcdef"]
    calls = [ToolCall(f"c{n}", f"get_{n}", {}) for n in "abcdef"]
    model = ScriptedChatModel([tool_step(*calls), answer("Done.")])
    h = harness(model, tools=tools)

    await h.run()

    assert peak == 4
    assert [e.call_id for e in h.of(ToolFinished)] == [f"c{n}" for n in "abcdef"]


async def test_every_turn_ends_with_exactly_one_terminal_event(harness, fake_tool):
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("Done.")])

    events = await harness(model, tools=[fake_tool("get_risk")]).run()

    assert [isinstance(e, TERMINAL) for e in events].count(True) == 1
    assert isinstance(events[-1], TERMINAL)


async def test_a_stop_on_the_output_limit_completes_marked_incomplete(harness):
    model = ScriptedChatModel([answer("Your portfolio is", stop=StopReason.MAX_TOKENS)])

    events = await harness(model).run()

    assert isinstance(events[-1], RunCompleted)
    assert events[-1].incomplete is True


async def test_tool_calls_with_an_output_limit_stop_are_not_run(harness, fake_tool):
    tool = fake_tool("get_risk")
    script = tool_step(ToolCall("c1", "get_risk", {}))
    script[-2] = Stop(StopReason.MAX_TOKENS)
    h = harness(ScriptedChatModel([script]), tools=[tool])

    events = await h.run()

    assert events[-1].incomplete is True
    assert tool.calls == []


async def test_a_provider_outage_fails_the_run_with_a_typed_reason(harness):
    h = harness(ScriptedChatModel([[ProviderUnavailable("overloaded", status=529)]]))

    events = await h.run()

    assert types(events) == [RunStarted, RunFailed]
    assert events[-1] == RunFailed(reason="provider_unavailable")


async def test_a_refused_request_fails_the_run_with_the_error_code(harness):
    events = await harness(ScriptedChatModel([[ModelCallFailed("invalid_request", 400)]])).run()

    assert events[-1] == RunFailed(reason="error:invalid_request")


async def test_partial_text_before_a_provider_failure_is_still_streamed(harness):
    model = ScriptedChatModel([[models.TextDelta("Your port"), ProviderUnavailable("dropped")]])

    events = await harness(model).run()

    assert types(events) == [RunStarted, TextDelta, RunFailed]


async def test_an_assembler_error_fails_the_run_with_its_type_and_no_model_call(harness):
    model = ScriptedChatModel([])
    h = harness(model)
    h.assembler.raises = RuntimeError("bad history")

    events = await h.run()

    assert events[-1] == RunFailed(reason="error:RuntimeError")
    assert model.requests == []


async def test_a_spec_naming_an_unregistered_tool_fails_when_the_runner_is_built(harness):
    with pytest.raises(KeyError, match="get_risk"):
        harness(ScriptedChatModel([]), spec=AgentSpec(name="pedro", offered_tools=("get_risk",)))


async def test_a_model_the_spec_does_not_list_fails_when_the_runner_is_built(harness):
    spec = AgentSpec(
        name="pedro", offered_tools=(), model_policy=ModelPolicy(models=("anthropic:other",))
    )

    with pytest.raises(ValueError, match="anthropic:test-model"):
        harness(ScriptedChatModel([]), spec=spec)


async def test_a_model_the_spec_lists_is_accepted(harness):
    spec = AgentSpec(
        name="pedro",
        offered_tools=(),
        model_policy=ModelPolicy(models=("anthropic:other", "anthropic:test-model")),
    )

    harness(ScriptedChatModel([]), spec=spec)
