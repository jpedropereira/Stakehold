from datetime import date

import pytest
from agent.models.port import ProviderUnavailable
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import ToolCall, Usage
from agent.observability import semconv as sc
from agent.personas.spec import AgentSpec, LoopPolicy
from opentelemetry.trace import SpanKind, StatusCode

pytestmark = pytest.mark.anyio

MODEL_TEXT = "SENTINEL-MODEL-TEXT"
TOOL_FIGURE = "SENTINEL-TOOL-FIGURE"
CONTENT_KEYS = (
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "gen_ai.system_instructions",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
)


def pedro(**policy):
    return AgentSpec(
        name="pedro",
        offered_tools=("get_risk",),
        preloaded_tools=("get_holdings",),
        loop_policy=LoopPolicy(**policy),
    )


async def run(harness, fake_tool, spans, model=None, tools=None, spec=None):
    model = model or ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {}), usage=Usage(10, 5, 100, 20, 0)),
            answer(MODEL_TEXT, Usage(30, 7, 100, 0)),
        ]
    )
    tools = tools or [fake_tool("get_holdings", content={"v": TOOL_FIGURE}), fake_tool("get_risk")]
    h = harness(model, tools=tools, spec=spec or pedro(), tracer=spans.tracer)
    await h.run()
    return h


async def test_a_run_is_one_trace_rooted_at_invoke_agent(harness, fake_tool, spans):
    await run(harness, fake_tool, spans)

    finished = spans.finished()
    (root,) = spans.named("invoke_agent pedro")
    assert root.parent is None
    assert root.kind is SpanKind.INTERNAL
    children = sorted((s for s in finished if s is not root), key=lambda s: s.start_time)
    assert [s.name for s in children] == [
        "execute_tool get_holdings",
        "chat test-model",
        "execute_tool get_risk",
        "chat test-model",
    ]
    assert all(s.parent.span_id == root.context.span_id for s in children)
    assert {s.context.trace_id for s in finished} == {root.context.trace_id}


async def test_the_root_span_names_the_run_and_its_outcome(harness, fake_tool, spans, sentinels):
    await run(harness, fake_tool, spans)

    attrs = spans.named("invoke_agent pedro")[0].attributes
    assert attrs[sc.GEN_AI_OPERATION_NAME] == "invoke_agent"
    assert attrs[sc.GEN_AI_AGENT_NAME] == "pedro"
    assert attrs[sc.GEN_AI_CONVERSATION_ID] == "00000000-0000-4000-8000-0000000000c1"
    assert attrs[sc.STAKEHOLD_RUN_ID] == 42
    assert attrs[sc.STAKEHOLD_CATALOGUE_MODEL_ID] == "anthropic:test-model"
    assert attrs[sc.STAKEHOLD_OUTCOME] == "answered"
    assert sc.STAKEHOLD_PROMPT_HASH not in attrs


async def test_the_root_span_names_the_prompt_that_ran(harness, fake_tool, spans):
    spec = AgentSpec(
        name="pedro",
        offered_tools=("get_risk",),
        preloaded_tools=("get_holdings",),
        prompt_hash="ab" * 32,
    )

    await run(harness, fake_tool, spans, spec=spec)

    attrs = spans.named("invoke_agent pedro")[0].attributes
    assert attrs[sc.STAKEHOLD_PROMPT_HASH] == "ab" * 32


async def test_a_chat_span_carries_usage_cost_and_the_stop(harness, fake_tool, spans):
    await run(harness, fake_tool, spans)

    first = sorted(spans.named("chat test-model"), key=lambda s: s.start_time)[0]
    attrs = first.attributes
    assert first.kind is SpanKind.CLIENT
    assert attrs[sc.GEN_AI_OPERATION_NAME] == "chat"
    assert attrs[sc.GEN_AI_PROVIDER_NAME] == "anthropic"
    assert attrs[sc.GEN_AI_REQUEST_MODEL] == "test-model"
    assert attrs[sc.STAKEHOLD_STEP] == 1
    # All input: 10 uncached + 100 read + 20 written.
    assert attrs[sc.GEN_AI_USAGE_INPUT_TOKENS] == 130
    assert attrs[sc.GEN_AI_USAGE_OUTPUT_TOKENS] == 5
    assert attrs[sc.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS] == 100
    assert attrs[sc.GEN_AI_USAGE_CACHE_WRITE_INPUT_TOKENS] == 20
    assert attrs[sc.STAKEHOLD_ATTEMPTS] == 1
    assert attrs[sc.STAKEHOLD_PRICING_VERSION] == "test-1"
    # 10*3 + 5*15 + 100*0.30 + 20*3.75 = 210, per million tokens.
    assert attrs[sc.STAKEHOLD_COST_USD] == "0.00021"
    assert tuple(attrs[sc.GEN_AI_RESPONSE_FINISH_REASONS]) == ("tool_use",)


async def test_tool_spans_name_the_tool_and_whether_it_was_preloaded(harness, fake_tool, spans):
    await run(harness, fake_tool, spans)

    preload = spans.named("execute_tool get_holdings")[0].attributes
    called = spans.named("execute_tool get_risk")[0].attributes
    assert preload[sc.GEN_AI_TOOL_NAME] == "get_holdings"
    assert preload[sc.STAKEHOLD_TOOL_PRELOADED] is True
    assert preload[sc.STAKEHOLD_STEP] == 0
    assert sc.GEN_AI_TOOL_CALL_ID not in preload
    assert called[sc.GEN_AI_TOOL_CALL_ID] == "c1"
    assert called[sc.STAKEHOLD_TOOL_PRELOADED] is False
    assert called[sc.GEN_AI_TOOL_TYPE] == "function"


async def test_a_failed_tool_fails_its_span_but_not_the_run(harness, fake_tool, spans):
    tools = [fake_tool("get_holdings"), fake_tool("get_risk", raises=RuntimeError("boom"))]

    await run(harness, fake_tool, spans, tools=tools)

    tool_span = spans.named("execute_tool get_risk")[0]
    assert tool_span.status.status_code is StatusCode.ERROR
    assert tool_span.attributes[sc.ERROR_TYPE] == "tool_error"
    assert spans.named("invoke_agent pedro")[0].status.status_code is StatusCode.UNSET


async def test_a_budget_trip_is_an_outcome_not_an_error(harness, fake_tool, spans):
    await run(harness, fake_tool, spans, spec=pedro(max_model_calls=2))

    root = spans.named("invoke_agent pedro")[0]
    assert root.status.status_code is StatusCode.UNSET
    assert root.attributes[sc.STAKEHOLD_OUTCOME] == "budget_exceeded:steps"


async def test_a_provider_failure_fails_the_chat_and_run_spans(harness, fake_tool, spans):
    model = ScriptedChatModel([[ProviderUnavailable("overloaded")]])

    await run(harness, fake_tool, spans, model=model)

    for name in ("chat test-model", "invoke_agent pedro"):
        span = spans.named(name)[0]
        assert span.status.status_code is StatusCode.ERROR
        assert span.attributes[sc.ERROR_TYPE] == "provider_unavailable"


async def test_no_span_carries_content(harness, fake_tool, spans, sentinels):
    await run(harness, fake_tool, spans)

    for span in spans.finished():
        attrs = dict(span.attributes)
        assert not any(key in attrs for key in CONTENT_KEYS)
        flat = repr(attrs)
        for sentinel in (MODEL_TEXT, TOOL_FIGURE, sentinels["user_message"], sentinels["token"]):
            assert sentinel not in flat


async def test_usage_records_carry_their_chat_spans_ids(harness, fake_tool, spans):
    h = await run(harness, fake_tool, spans)

    chats = sorted(spans.named("chat test-model"), key=lambda s: s.start_time)
    for record, span in zip(h.records, chats, strict=True):
        assert record.trace_id == span.context.trace_id.to_bytes(16, "big")
        assert record.span_id == span.context.span_id.to_bytes(8, "big")


async def test_synthetic_trace_opt_in_captures_content_without_the_token(
    harness, spans, fake_tool, sentinels, caplog
):
    model = ScriptedChatModel([answer(MODEL_TEXT, Usage(10, 5))])
    tool = fake_tool("get_holdings", content={"v": TOOL_FIGURE})
    h = harness(
        model,
        tools=[tool, fake_tool("get_risk")],
        spec=pedro(),
        tracer=spans.tracer,
        record_content=True,
    )
    await h.run()
    (chat,) = spans.named("chat test-model")
    (preload,) = spans.named("execute_tool get_holdings")
    assert h.turn.user_message in chat.attributes["gen_ai.input.messages"]
    assert MODEL_TEXT in chat.attributes["gen_ai.output.messages"]
    assert TOOL_FIGURE in preload.attributes["gen_ai.tool.call.result"]
    token = h.ctx.token.get_secret_value()
    assert all(token not in str(span.attributes) for span in spans.finished())
    assert token not in caplog.text


async def test_content_recording_never_fails_a_run_on_arguments_json_cannot_encode(
    harness, spans, fake_tool
):
    # Content recording is best-effort: a scripted model's arguments may hold a date.
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {"as_of": date(2026, 11, 30)})),
            answer(MODEL_TEXT),
        ]
    )
    h = harness(
        model,
        tools=[fake_tool("get_holdings"), fake_tool("get_risk")],
        spec=pedro(),
        tracer=spans.tracer,
        record_content=True,
    )
    await h.run()

    first, second = spans.named("chat test-model")
    assert "2026-11-30" in first.attributes["gen_ai.output.messages"]
    assert "2026-11-30" in second.attributes["gen_ai.input.messages"]
    assert MODEL_TEXT in second.attributes["gen_ai.output.messages"]
