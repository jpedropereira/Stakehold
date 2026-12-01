"""The runner hands its driver each finished step, so the driver can save the turn's transcript
(docs/architecture.md, "Persistence")."""

import pytest
from agent.models.scripted import HANG, ScriptedChatModel, answer, tool_step
from agent.models.types import (
    AttemptStatus,
    ReasoningBlock,
    Stop,
    StopReason,
    TextBlock,
    TextDelta,
    ToolCall,
    ToolCallBlock,
    Usage,
    UsageReport,
)
from agent.personas.spec import AgentSpec, LoopPolicy
from agent.runtime import events as ev

pytestmark = pytest.mark.anyio


def spec(**policy) -> AgentSpec:
    return AgentSpec(name="pedro", offered_tools=("get_risk",), loop_policy=LoopPolicy(**policy))


async def run_collecting(h):
    steps = []
    events = [event async for event in h.runner.run(h.turn, h.ctx, on_step=steps.append)]
    return events, steps


async def test_a_plain_answer_is_handed_over_as_one_final_step(harness):
    h = harness(ScriptedChatModel([answer("Two funds.")]))

    _, steps = await run_collecting(h)

    (final,) = steps
    assert final.text == "Two funds."
    assert final.tool_calls == ()
    assert final.outcomes == ()
    assert final.assistant_content == (TextBlock("Two funds."),)


async def test_tool_steps_come_before_the_final_answer_in_order(harness, fake_tool):
    reasoning = ReasoningBlock(provider="anthropic", payload={"type": "thinking", "signature": "s"})
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {}), text="Let me look.", reasoning=[reasoning]),
            answer("Done."),
        ]
    )
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec())

    _, steps = await run_collecting(h)

    tool, final = steps
    assert tool.tool_calls == (ToolCall("c1", "get_risk", {}),)
    assert [o.call_id for o in tool.outcomes] == ["c1"]
    assert tool.assistant_content == (
        reasoning,
        TextBlock("Let me look."),
        ToolCallBlock("c1", "get_risk", {}),
    )
    assert final.assistant_content == (TextBlock("Done."),)


async def test_the_answer_on_the_last_allowed_call_is_handed_over(harness, fake_tool):
    model = ScriptedChatModel(
        [tool_step(ToolCall("c1", "get_risk", {})), answer("From what I have")]
    )
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec(max_model_calls=2))

    events, steps = await run_collecting(h)

    assert isinstance(events[-1], ev.BudgetExceeded)
    assert [s.text for s in steps] == ["", "From what I have"]


async def test_a_cut_off_answer_is_handed_over_without_its_unfinished_tool_calls(
    harness, fake_tool
):
    model = ScriptedChatModel(
        [
            [
                TextDelta("Partly"),
                ToolCall("c1", "get_risk", {}),
                Stop(StopReason.MAX_TOKENS),
                UsageReport(attempt=1, status=AttemptStatus.OK, usage=Usage()),
            ]
        ]
    )
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec())

    events, steps = await run_collecting(h)

    assert isinstance(events[-1], ev.RunCompleted) and events[-1].incomplete
    (final,) = steps
    assert final.tool_calls == ()
    assert final.assistant_content == (TextBlock("Partly"),)


async def test_a_failed_call_hands_over_no_final_step(harness):
    h = harness(ScriptedChatModel([[TextDelta("Half"), RuntimeError("boom")]]))

    events, steps = await run_collecting(h)

    assert isinstance(events[-1], ev.RunFailed)
    assert steps == []


async def test_an_aborted_run_hands_over_no_final_step(harness):
    h = harness(ScriptedChatModel([[TextDelta("Half"), HANG]]))
    steps = []

    stream = h.runner.run(h.turn, h.ctx, on_step=steps.append)
    async for event in stream:
        if isinstance(event, ev.TextDelta):
            break
    await stream.aclose()

    assert steps == []


async def test_without_a_sink_the_run_is_unchanged(harness):
    h = harness(ScriptedChatModel([answer("Two funds.")]))

    events = await h.run()

    assert isinstance(events[-1], ev.RunCompleted)
