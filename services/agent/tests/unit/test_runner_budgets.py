import time
from decimal import Decimal

import pytest
from agent.models.scripted import HANG, ScriptedChatModel, answer, tool_step
from agent.models.types import AttemptStatus, TextDelta, ToolCall, Usage, UsageReport
from agent.personas.spec import AgentSpec, LoopPolicy
from agent.runtime.events import Budget, BudgetExceeded, RunCompleted, ToolFinished
from agent.tools.base import ToolStatus

pytestmark = pytest.mark.anyio


def spec(**policy) -> AgentSpec:
    return AgentSpec(name="pedro", offered_tools=("get_risk",), loop_policy=LoopPolicy(**policy))


def risk_call(n=1):
    return ToolCall(f"c{n}", "get_risk", {})


async def test_the_last_allowed_model_call_is_offered_no_tools(harness, fake_tool):
    model = ScriptedChatModel([tool_step(risk_call()), answer("From what I have, ...")])
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec(max_model_calls=2))

    events = await h.run()

    assert [t.name for t in model.requests[0].tools] == ["get_risk"]
    assert model.requests[1].tools == ()
    assert events[-1].__class__ is BudgetExceeded
    assert events[-1].budget is Budget.STEPS
    assert [e.text for e in events if hasattr(e, "text")] == ["From what I have, ..."]


async def test_tool_calls_on_the_last_call_are_not_run(harness, fake_tool):
    tool = fake_tool("get_risk")
    model = ScriptedChatModel([tool_step(risk_call(1)), tool_step(risk_call(2))])
    h = harness(model, tools=[tool], spec=spec(max_model_calls=2))

    events = await h.run()

    assert events[-1].budget is Budget.STEPS
    assert len(tool.calls) == 1


async def test_an_answer_before_the_last_call_completes_normally(harness, fake_tool):
    model = ScriptedChatModel([tool_step(risk_call()), answer("Done.")])

    events = await harness(model, tools=[fake_tool("get_risk")], spec=spec(max_model_calls=3)).run()

    assert isinstance(events[-1], RunCompleted)


async def test_spent_input_tokens_stop_the_next_model_call(harness, fake_tool):
    usage = Usage(input_tokens=60, cache_read_tokens=40)
    model = ScriptedChatModel([tool_step(risk_call(), usage=usage)])
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec(max_input_tokens=100))

    events = await h.run()

    assert events[-1] == BudgetExceeded(
        budget=Budget.INPUT_TOKENS, usage=usage, cost_usd=Decimal("0.000192")
    )
    assert len(model.requests) == 1


async def test_spent_output_tokens_stop_the_next_model_call(harness, fake_tool):
    model = ScriptedChatModel([tool_step(risk_call(), usage=Usage(output_tokens=50))])

    events = await harness(
        model, tools=[fake_tool("get_risk")], spec=spec(max_output_tokens=50)
    ).run()

    assert events[-1].budget is Budget.OUTPUT_TOKENS


async def test_spent_cost_stops_the_next_model_call(harness, fake_tool):
    # 100 output tokens at $15 per million is $0.0015.
    model = ScriptedChatModel([tool_step(risk_call(), usage=Usage(output_tokens=100))])
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec(max_cost_usd=Decimal("0.001")))

    events = await h.run()

    assert events[-1].budget is Budget.COST
    assert events[-1].cost_usd == Decimal("0.0015")


async def test_a_call_whose_estimated_cost_would_overspend_is_never_made(harness, fake_tool):
    model = ScriptedChatModel([answer("never sent")])
    h = harness(model, tools=[fake_tool("get_risk")], spec=spec(max_cost_usd=Decimal("0.0000001")))

    events = await h.run()

    assert events[-1].budget is Budget.COST
    assert model.requests == []
    assert h.records == []


async def test_wall_clock_spent_between_steps_stops_the_next_call(harness, fake_tool, fake_clock):
    async def slow_tool():
        fake_clock.advance(121)

    model = ScriptedChatModel([tool_step(risk_call()), answer("too late")])
    h = harness(
        model, tools=[fake_tool("get_risk", on_run=slow_tool)], spec=spec(), clock=fake_clock
    )

    events = await h.run()

    assert events[-1].budget is Budget.WALL_CLOCK
    assert len(model.requests) == 1


async def test_a_stream_that_stops_sending_ends_on_the_wall_clock(harness, fake_tool):
    seen = UsageReport(attempt=1, status=AttemptStatus.OK, usage=Usage(input_tokens=7), final=False)
    model = ScriptedChatModel([[seen, TextDelta("Your portf"), HANG]])
    h = harness(
        model,
        tools=[fake_tool("get_risk")],
        spec=spec(wall_clock_seconds=0.05),
        clock=time.monotonic,
    )

    events = await h.run()

    assert events[-1].budget is Budget.WALL_CLOCK
    (record,) = h.records
    assert record.status is AttemptStatus.ABORTED
    assert record.usage == Usage(input_tokens=7)


async def test_calls_past_the_tool_budget_are_refused(harness, fake_tool, window_model):
    tool = fake_tool("get_risk", input_model=window_model)
    calls = [ToolCall(f"c{n}", "get_risk", {"window": f"{n}Y"}) for n in range(3)]
    model = ScriptedChatModel([tool_step(*calls), answer("Done.")])
    h = harness(model, tools=[tool], spec=spec(max_tool_calls=2))

    await h.run()

    assert [e.status for e in h.of(ToolFinished)] == [
        ToolStatus.OK,
        ToolStatus.OK,
        ToolStatus.REFUSED,
    ]
    refused = h.assembler.calls[1]["steps"][0].outcomes[2]
    assert refused.result.content["refused"] == "tool_budget"
    assert len(tool.calls) == 2
