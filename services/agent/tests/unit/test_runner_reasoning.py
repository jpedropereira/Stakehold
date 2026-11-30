"""The model's reasoning blocks: kept in order on the step, so the assembler can send them back
unchanged, and never shown to anyone (docs/architecture.md, "Provider abstraction")."""

import logging

import pytest
from agent.models.scripted import ScriptedChatModel, answer, tool_step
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

pytestmark = pytest.mark.anyio

REASONING_TEXT = "SENTINEL-REASONING-TEXT"
SIGNATURE = "SENTINEL-REASONING-SIGNATURE"


def thought(n: int = 1) -> ReasoningBlock:
    return ReasoningBlock(
        provider="anthropic",
        payload={"type": "thinking", "thinking": f"{REASONING_TEXT}-{n}", "signature": SIGNATURE},
    )


def step_of(script):
    return [*script, Stop(StopReason.TOOL_USE), UsageReport(1, AttemptStatus.OK, Usage())]


async def run_one_step(harness, fake_tool, script, **kwargs):
    model = ScriptedChatModel([step_of(script), answer("Done.")])
    h = harness(model, tools=[fake_tool("get_risk"), fake_tool("get_return")], **kwargs)
    await h.run()
    return h, h.assembler.calls[1]["steps"][0]


async def test_a_step_keeps_reasoning_text_and_calls_in_the_order_the_model_made_them(
    harness, fake_tool
):
    _, step = await run_one_step(
        harness,
        fake_tool,
        [thought(), TextDelta("Let me "), TextDelta("check."), ToolCall("c1", "get_risk", {})],
    )

    assert step.assistant_content == (
        thought(),
        TextBlock("Let me check."),
        ToolCallBlock("c1", "get_risk", {}),
    )


async def test_interleaved_reasoning_stays_between_the_calls_it_came_between(harness, fake_tool):
    _, step = await run_one_step(
        harness,
        fake_tool,
        [
            thought(1),
            ToolCall("c1", "get_risk", {}),
            thought(2),
            ToolCall("c2", "get_return", {}),
        ],
    )

    assert step.assistant_content == (
        thought(1),
        ToolCallBlock("c1", "get_risk", {}),
        thought(2),
        ToolCallBlock("c2", "get_return", {}),
    )


async def test_text_after_a_call_is_a_new_text_block(harness, fake_tool):
    _, step = await run_one_step(
        harness,
        fake_tool,
        [TextDelta("First."), ToolCall("c1", "get_risk", {}), TextDelta("Then.")],
    )

    assert step.assistant_content == (
        TextBlock("First."),
        ToolCallBlock("c1", "get_risk", {}),
        TextBlock("Then."),
    )


async def test_the_step_text_and_calls_are_unchanged_by_reasoning(harness, fake_tool):
    _, step = await run_one_step(
        harness, fake_tool, [thought(), TextDelta("Checking."), ToolCall("c1", "get_risk", {})]
    )

    assert step.text == "Checking."
    assert step.tool_calls == (ToolCall("c1", "get_risk", {}),)


async def test_a_step_without_reasoning_still_has_its_content(harness, fake_tool):
    model = ScriptedChatModel(
        [tool_step(ToolCall("c1", "get_risk", {}), text="Looking."), answer("Done.")]
    )
    h = harness(model, tools=[fake_tool("get_risk")])

    await h.run()

    assert h.assembler.calls[1]["steps"][0].assistant_content == (
        TextBlock("Looking."),
        ToolCallBlock("c1", "get_risk", {}),
    )


async def test_scripted_tool_step_can_lead_with_reasoning(harness, fake_tool):
    model = ScriptedChatModel(
        [tool_step(ToolCall("c1", "get_risk", {}), reasoning=(thought(),)), answer("Done.")]
    )
    h = harness(model, tools=[fake_tool("get_risk")])

    await h.run()

    assert h.assembler.calls[1]["steps"][0].assistant_content == (
        thought(),
        ToolCallBlock("c1", "get_risk", {}),
    )


async def test_reasoning_never_reaches_events_logs_or_spans(harness, fake_tool, spans, caplog):
    caplog.set_level(logging.DEBUG)
    h, _ = await run_one_step(
        harness,
        fake_tool,
        [thought(), ToolCall("c1", "get_risk", {})],
        tracer=spans.tracer,
    )

    shown = repr(h.events) + caplog.text + repr([dict(s.attributes) for s in spans.finished()])
    assert REASONING_TEXT not in shown
    assert SIGNATURE not in shown
