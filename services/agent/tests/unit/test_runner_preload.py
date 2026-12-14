import pytest
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import ToolCall
from agent.personas.spec import AgentSpec, LoopPolicy
from agent.runtime.events import (
    RunCompleted,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
)
from agent.tools.base import ToolStatus

pytestmark = pytest.mark.anyio


def pedro(max_tool_calls=12):
    return AgentSpec(
        name="pedro",
        offered_tools=("get_risk",),
        preloaded_tools=("get_holdings",),
        loop_policy=LoopPolicy(max_tool_calls=max_tool_calls),
    )


async def test_the_preload_runs_before_the_first_model_call(harness, fake_tool):
    holdings = fake_tool("get_holdings")
    h = harness(
        ScriptedChatModel([answer("You hold two funds.")]),
        tools=[holdings, fake_tool("get_risk")],
        spec=pedro(),
    )

    events = await h.run()

    assert [type(e) for e in events] == [
        RunStarted,
        ToolStarted,
        ToolFinished,
        TextDelta,
        RunCompleted,
    ]
    assert events[1] == ToolStarted(name="get_holdings", call_id=None, preloaded=True)
    assert events[2].status is ToolStatus.OK
    (preloaded,) = h.assembler.calls[0]["preloaded"]
    assert preloaded.name == "get_holdings"
    assert preloaded.preloaded is True
    assert preloaded.call_id is None
    assert preloaded.result.content == holdings.content


async def test_the_preloaded_tool_is_not_offered_to_the_model(harness, fake_tool):
    model = ScriptedChatModel([answer("ok")])
    h = harness(model, tools=[fake_tool("get_holdings"), fake_tool("get_risk")], spec=pedro())

    await h.run()

    assert [t.name for t in model.requests[0].tools] == ["get_risk"]


async def test_a_models_call_to_the_preloaded_tool_is_refused(harness, fake_tool):
    holdings = fake_tool("get_holdings")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_holdings", {})), answer("ok")])
    h = harness(model, tools=[holdings, fake_tool("get_risk")], spec=pedro())

    await h.run()

    model_call = [e for e in h.of(ToolFinished) if not e.preloaded]
    assert model_call[0].status is ToolStatus.REFUSED
    assert len(holdings.calls) == 1  # the preload only


async def test_a_failed_preload_does_not_fail_the_turn(harness, fake_tool):
    holdings = fake_tool("get_holdings", raises=ConnectionError("portfolio down"))
    h = harness(
        ScriptedChatModel([answer("I couldn't load your holdings.")]),
        tools=[holdings, fake_tool("get_risk")],
        spec=pedro(),
    )

    events = await h.run()

    assert isinstance(events[-1], RunCompleted)
    assert events[2].status is ToolStatus.ERROR
    (preloaded,) = h.assembler.calls[0]["preloaded"]
    assert preloaded.result.error == "tool_error"


async def test_the_preload_does_not_count_toward_the_tool_budget(harness, fake_tool):
    risk = fake_tool("get_risk")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("ok")])
    h = harness(model, tools=[fake_tool("get_holdings"), risk], spec=pedro(max_tool_calls=1))

    await h.run()

    assert len(risk.calls) == 1
    assert all(e.status is ToolStatus.OK for e in h.of(ToolFinished))


async def test_the_preload_runs_once_and_every_model_call_sees_it(harness, fake_tool):
    holdings = fake_tool("get_holdings")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("ok")])
    h = harness(model, tools=[holdings, fake_tool("get_risk")], spec=pedro())

    await h.run()

    assert len(holdings.calls) == 1
    assert h.assembler.calls[0]["preloaded"] == h.assembler.calls[1]["preloaded"]


async def test_a_preloaded_result_over_the_size_cap_is_replaced_too(harness, fake_tool):
    holdings = fake_tool("get_holdings", content={"rows": ["x" * 100] * 200})
    h = harness(
        ScriptedChatModel([answer("ok")]), tools=[holdings, fake_tool("get_risk")], spec=pedro()
    )

    await h.run()

    assert h.assembler.calls[0]["preloaded"][0].result.error == "result_too_large"


async def test_the_driver_is_handed_the_preloaded_outcomes_the_model_is_shown(harness, fake_tool):
    holdings = fake_tool("get_holdings")
    h = harness(
        ScriptedChatModel([answer("ok")]), tools=[holdings, fake_tool("get_risk")], spec=pedro()
    )
    handed = []

    [_ async for _ in h.runner.run(h.turn, h.ctx, on_preload=handed.append)]

    assert handed == [h.assembler.calls[0]["preloaded"]]


async def test_a_failed_preload_is_handed_over_too(harness, fake_tool):
    holdings = fake_tool("get_holdings", raises=ConnectionError("portfolio down"))
    h = harness(
        ScriptedChatModel([answer("ok")]), tools=[holdings, fake_tool("get_risk")], spec=pedro()
    )
    handed = []

    [_ async for _ in h.runner.run(h.turn, h.ctx, on_preload=handed.append)]

    ((outcome,),) = handed
    assert outcome.status is ToolStatus.ERROR


async def test_a_persona_without_preloads_hands_over_nothing(harness, fake_tool):
    spec = AgentSpec(name="bare", offered_tools=("get_risk",))
    h = harness(ScriptedChatModel([answer("ok")]), tools=[fake_tool("get_risk")], spec=spec)
    handed = []

    [_ async for _ in h.runner.run(h.turn, h.ctx, on_preload=handed.append)]

    assert handed == []
