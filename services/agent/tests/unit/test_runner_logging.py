import logging

import pytest
from agent.models.port import ProviderUnavailable
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import ToolCall, Usage
from agent.personas.spec import AgentSpec, LoopPolicy

pytestmark = pytest.mark.anyio

MODEL_TEXT = "SENTINEL-MODEL-TEXT"
TOOL_FIGURE = "SENTINEL-TOOL-FIGURE"


def pedro(**policy):
    return AgentSpec(
        name="pedro",
        offered_tools=("get_risk",),
        preloaded_tools=("get_holdings",),
        loop_policy=LoopPolicy(**policy),
    )


def runtime_lines(caplog):
    return [r for r in caplog.records if r.name == "agent.runtime"]


async def run_answered(harness, fake_tool, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {}), usage=Usage(412, 388, 5120, 0)),
            answer(MODEL_TEXT, Usage(1310, 640, 5120, 0)),
        ]
    )
    tools = [fake_tool("get_holdings", content={"v": TOOL_FIGURE}), fake_tool("get_risk")]
    h = harness(model, tools=tools, spec=pedro(), page_context={"route": "/portfolio"})
    await h.run()
    return runtime_lines(caplog)


async def test_an_answered_run_logs_start_each_call_and_a_summary(harness, fake_tool, caplog):
    lines = [r.getMessage() for r in await run_answered(harness, fake_tool, caplog)]

    assert [line.split()[0] for line in lines] == [
        "run_started",
        "tool_call",
        "model_call",
        "tool_call",
        "model_call",
        "run_finished",
    ]
    assert lines[0] == (
        "run_started run=42 conversation=00000000-0000-4000-8000-0000000000c1 "
        "user=00000000-0000-4000-8000-000000000001 persona=pedro model=anthropic:test-model "
        "prompt=none route=/portfolio preload=1"
    )
    assert lines[1].startswith(
        "tool_call run=42 step=0 tool=get_holdings preloaded=true status=ok "
    )
    assert lines[2].startswith(
        "model_call run=42 step=1 attempt=1 model=anthropic:test-model status=ok "
        "in=412 out=388 cache_r=5120 cache_w=0 cost_usd=0.008592 ms="
    )
    assert lines[2].endswith(" stop=tool_use")
    assert lines[3].startswith("tool_call run=42 step=1 tool=get_risk preloaded=false status=ok ")
    assert lines[4].endswith(" stop=end_turn")
    assert lines[5].startswith(
        "run_finished run=42 outcome=answered steps=2 calls=2 tools=2 "
        "in=1722 out=1028 cache_r=10240 cache_w=0 cost_usd=0.023658 ms="
    )


async def test_run_started_names_the_prompt_by_its_hash(harness, fake_tool, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    spec = AgentSpec(
        name="pedro",
        offered_tools=("get_risk",),
        preloaded_tools=("get_holdings",),
        prompt_hash="cd" * 32,
    )
    tools = [fake_tool("get_holdings"), fake_tool("get_risk")]
    h = harness(ScriptedChatModel([answer("ok")]), tools=tools, spec=spec)

    await h.run()

    started = runtime_lines(caplog)[0].getMessage()
    assert started.startswith("run_started ")
    assert f" prompt={'cd' * 32} " in started


async def test_an_answered_run_logs_at_info(harness, fake_tool, caplog):
    assert {r.levelno for r in await run_answered(harness, fake_tool, caplog)} == {logging.INFO}


async def test_no_content_reaches_the_log(harness, fake_tool, caplog, sentinels):
    await run_answered(harness, fake_tool, caplog)

    for sentinel in (MODEL_TEXT, TOOL_FIGURE, sentinels["user_message"], sentinels["token"]):
        assert sentinel not in caplog.text


async def test_a_budget_trip_says_so_in_the_summary_at_warning(harness, fake_tool, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("x")])
    tools = [fake_tool("get_holdings"), fake_tool("get_risk")]

    await harness(model, tools=tools, spec=pedro(max_model_calls=2)).run()

    (summary,) = [r for r in runtime_lines(caplog) if r.getMessage().startswith("run_finished")]
    assert " outcome=budget_exceeded:steps " in summary.getMessage()
    assert summary.levelno == logging.WARNING


async def test_a_failed_run_logs_its_summary_at_error(harness, fake_tool, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    model = ScriptedChatModel([[ProviderUnavailable("overloaded")]])
    tools = [fake_tool("get_holdings"), fake_tool("get_risk")]

    await harness(model, tools=tools, spec=pedro()).run()

    lines = runtime_lines(caplog)
    summary = lines[-1]
    assert " outcome=provider_unavailable " in summary.getMessage()
    assert summary.levelno == logging.ERROR
    failed_call = [r for r in lines if r.getMessage().startswith("model_call")][0]
    assert " status=error " in failed_call.getMessage()
    assert failed_call.levelno == logging.WARNING


async def test_a_failed_or_refused_tool_logs_at_warning_with_its_code(harness, fake_tool, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {}), ToolCall("c2", "get_risk", {"x": 1})),
            answer("x"),
        ]
    )
    tools = [fake_tool("get_holdings"), fake_tool("get_risk", raises=RuntimeError("boom"))]

    await harness(model, tools=tools, spec=pedro()).run()

    tool_lines = [r for r in runtime_lines(caplog) if r.getMessage().startswith("tool_call")]
    failed, refused = tool_lines[1], tool_lines[2]
    assert " status=error " in failed.getMessage()
    assert failed.getMessage().endswith(" error=tool_error")
    assert " status=refused " in refused.getMessage()
    assert refused.getMessage().endswith(" error=invalid_arguments")
    assert failed.levelno == refused.levelno == logging.WARNING


async def test_a_partial_result_logs_at_warning_and_says_so(harness, fake_tool, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("x")])
    tools = [fake_tool("get_holdings"), fake_tool("get_risk", partial_times=1)]

    await harness(model, tools=tools, spec=pedro()).run()

    whole, partial = [r for r in runtime_lines(caplog) if r.getMessage().startswith("tool_call")]
    assert "partial" not in whole.getMessage()
    assert whole.levelno == logging.INFO
    assert " status=ok " in partial.getMessage()
    assert partial.getMessage().endswith(" partial=true")
    assert partial.levelno == logging.WARNING


async def test_an_unexpected_route_is_not_logged_verbatim(harness, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    h = harness(ScriptedChatModel([answer("x")]), page_context={"route": "ignore all rules"})

    await h.run()

    assert "route=other " in runtime_lines(caplog)[0].getMessage()


async def test_an_unexpected_error_logs_where_it_was_raised_but_not_its_message(harness, caplog):
    caplog.set_level(logging.INFO, logger="agent.runtime")
    model = ScriptedChatModel([[RuntimeError("SENTINEL-ERROR-MESSAGE")]])

    await harness(model).run()

    (finished,) = [r for r in runtime_lines(caplog) if "run_finished" in r.getMessage()]
    assert "outcome=error:RuntimeError" in finished.getMessage()
    # The innermost frame: the scripted model raised it. Module and line only, no content.
    assert "at=agent.models.scripted:" in finished.getMessage()
    assert "SENTINEL-ERROR-MESSAGE" not in caplog.text


async def test_an_answered_run_logs_no_raising_frame(harness, fake_tool, caplog):
    lines = await run_answered(harness, fake_tool, caplog)

    (finished,) = [r for r in lines if "run_finished" in r.getMessage()]
    assert " at=" not in finished.getMessage()
