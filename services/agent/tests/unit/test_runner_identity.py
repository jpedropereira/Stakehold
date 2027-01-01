import logging

import pytest
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import ToolCall
from agent.personas.spec import AgentSpec
from agent.tools.base import ToolStatus

pytestmark = pytest.mark.anyio


def pedro():
    return AgentSpec(name="pedro", offered_tools=("get_risk",), preloaded_tools=("get_holdings",))


async def test_tools_get_the_drivers_identity(harness, fake_tool, sentinels):
    holdings, risk = fake_tool("get_holdings"), fake_tool("get_risk")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("ok")])

    await harness(model, tools=[holdings, risk], spec=pedro()).run()

    for tool in (holdings, risk):
        ((ctx, _),) = tool.calls
        assert ctx.user_id == sentinels["user_id"]
        assert ctx.token.get_secret_value() == sentinels["token"]


async def test_a_model_argument_naming_a_user_is_refused_and_never_reaches_the_tool(
    harness, fake_tool
):
    risk = fake_tool("get_risk")
    call = ToolCall("c1", "get_risk", {"user_id": "00000000-0000-4000-8000-0000000000ff"})
    h = harness(
        ScriptedChatModel([tool_step(call), answer("ok")]),
        tools=[fake_tool("get_holdings"), risk],
        spec=pedro(),
    )

    await h.run()

    assert risk.calls == []
    (outcome,) = h.assembler.calls[1]["steps"][0].outcomes
    assert outcome.status is ToolStatus.REFUSED
    assert outcome.result.content["refused"] == "invalid_arguments"


async def test_the_token_reaches_no_request_event_record_log_or_span(
    harness, fake_tool, sentinels, spans, caplog
):
    caplog.set_level(logging.DEBUG)
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("ok")])
    h = harness(
        model,
        tools=[fake_tool("get_holdings"), fake_tool("get_risk")],
        spec=pedro(),
        tracer=spans.tracer,
    )

    events = await h.run()

    token = sentinels["token"]
    assert token not in repr(model.requests)
    assert token not in repr(h.assembler.calls)
    assert token not in repr(events)
    assert token not in repr(h.records)
    assert token not in caplog.text
    for span in spans.finished():
        assert token not in repr(dict(span.attributes))
