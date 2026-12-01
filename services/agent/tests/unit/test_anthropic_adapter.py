"""What's specific to the `anthropic` adapter: the request it sends, how Anthropic's usage and
stream map onto the port, its retry log line, and that nothing secret leaks. The behaviour every
adapter shares is in test_adapter_conformance.py."""

import json
import logging

import anyio
import pytest
from agent.models.adapters import build_chat_model
from agent.models.adapters.anthropic import AnthropicOptions, to_anthropic_params
from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, load_catalogue
from agent.models.port import ModelCallFailed, ProviderUnavailable
from agent.models.types import (
    AttemptStatus,
    Message,
    ModelRequest,
    ReasoningBlock,
    Role,
    Sampling,
    Stop,
    StopReason,
    SystemBlock,
    TextBlock,
    TextDelta,
    ToolCall,
    ToolCallBlock,
    ToolResultBlock,
    ToolSpec,
    Usage,
    UsageReport,
)

pytestmark = pytest.mark.anyio

SCHEMA = {"type": "object", "properties": {"window": {"enum": ["1Y", "3Y"]}}}
THOUGHT = ReasoningBlock("anthropic", {"type": "thinking", "thinking": "", "signature": "sig-1"})


def params(request, **kwargs):
    defaults = {
        "model_name": "claude-haiku-5-5",
        "options": AnthropicOptions(),
        "max_output_tokens": 8_000,
    }
    return to_anthropic_params(request, **(defaults | kwargs))


def a_request(**kwargs):
    defaults = {
        "system": (SystemBlock("You are Pedro.", cache_breakpoint=True), SystemBlock("Today.")),
        "messages": (Message(Role.USER, (TextBlock("How risky?"),)),),
    }
    return ModelRequest(**(defaults | kwargs))


# -- the request ---------------------------------------------------------------------------------


def test_the_request_names_the_model_and_its_output_limit():
    sent = params(a_request())

    assert sent["model"] == "claude-haiku-5-5"
    assert sent["max_tokens"] == 8_000


def test_a_system_breakpoint_marks_its_block_for_the_prompt_cache():
    sent = params(a_request())

    assert sent["system"] == [
        {"type": "text", "text": "You are Pedro.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "Today."},
    ]


def test_a_message_breakpoint_marks_its_last_block():
    request = a_request(
        messages=(Message(Role.USER, (TextBlock("one"), TextBlock("two")), cache_breakpoint=True),)
    )

    content = params(request)["messages"][0]["content"]

    assert content == [
        {"type": "text", "text": "one"},
        {"type": "text", "text": "two", "cache_control": {"type": "ephemeral"}},
    ]


def test_a_message_breakpoint_skips_a_trailing_reasoning_block_which_cant_carry_one():
    request = a_request(
        messages=(
            Message(Role.USER, (TextBlock("hi"),)),
            Message(Role.ASSISTANT, (TextBlock("hello"), THOUGHT), cache_breakpoint=True),
        )
    )

    content = params(request)["messages"][1]["content"]

    assert content[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in content[1]


def test_a_message_left_with_no_blocks_is_not_sent():
    other = ReasoningBlock("openai", {"type": "reasoning", "id": "rs_1"})
    request = a_request(
        messages=(
            Message(Role.USER, (TextBlock("hi"),)),
            Message(Role.ASSISTANT, (other,)),
            Message(Role.USER, (TextBlock("again"),)),
        )
    )

    sent = params(request)["messages"]

    assert [m["role"] for m in sent] == ["user", "user"]


def test_a_breakpoint_on_a_message_with_no_block_that_can_carry_it_moves_to_an_earlier_block():
    other = ReasoningBlock("openai", {"type": "reasoning", "id": "rs_1"})
    request = a_request(
        messages=(
            Message(Role.USER, (TextBlock("one"), TextBlock("two"))),
            Message(Role.ASSISTANT, (THOUGHT,), cache_breakpoint=True),
            Message(Role.USER, (TextBlock("three"),)),
            Message(Role.ASSISTANT, (other,), cache_breakpoint=True),
        )
    )

    sent = params(request)["messages"]

    assert sent[0]["content"][1]["cache_control"] == {"type": "ephemeral"}
    assert sent[2]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in sent[0]["content"][0]
    assert "cache_control" not in sent[1]["content"][0]
    assert len(sent) == 3


def test_a_breakpoint_with_no_block_to_go_on_is_dropped_with_a_warning(caplog):
    request = a_request(messages=(Message(Role.ASSISTANT, (THOUGHT,), cache_breakpoint=True),))

    with caplog.at_level(logging.WARNING, logger="agent.models.anthropic"):
        sent = params(request)["messages"]

    assert "cache_control" not in sent[0]["content"][0]
    assert [r.getMessage() for r in caplog.records] == ["cache_breakpoint_dropped message=0"]


def test_tools_calls_and_results_use_anthropics_blocks():
    request = a_request(
        messages=(
            Message(Role.USER, (TextBlock("How risky?"),)),
            Message(Role.ASSISTANT, (ToolCallBlock("toolu_1", "get_risk", {"window": "3Y"}),)),
            Message(
                Role.USER,
                (
                    ToolResultBlock("toolu_1", '{"vol": 0.12}'),
                    ToolResultBlock("toolu_2", "failed", is_error=True),
                ),
            ),
        ),
        tools=(ToolSpec("get_risk", "Risk figures.", SCHEMA),),
    )

    sent = params(request)

    assert sent["tools"] == [
        {"name": "get_risk", "description": "Risk figures.", "input_schema": SCHEMA}
    ]
    assert sent["messages"][1] == {
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "get_risk", "input": {"window": "3Y"}}
        ],
    }
    assert sent["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": '{"vol": 0.12}'},
        {"type": "tool_result", "tool_use_id": "toolu_2", "content": "failed", "is_error": True},
    ]


def test_no_tools_key_is_sent_when_none_are_offered():
    assert "tools" not in params(a_request())


def test_reasoning_is_replayed_as_is_and_another_providers_is_dropped():
    other = ReasoningBlock("openai", {"type": "reasoning", "id": "rs_1"})
    request = a_request(
        messages=(
            Message(Role.USER, (TextBlock("hi"),)),
            Message(Role.ASSISTANT, (THOUGHT, other, TextBlock("hello"))),
        )
    )

    content = params(request)["messages"][1]["content"]

    assert content == [dict(THOUGHT.payload), {"type": "text", "text": "hello"}]


def test_sampling_temperature_and_the_reasoning_budget_are_never_sent():
    request = a_request(sampling=Sampling(temperature=0.2), reasoning_budget_tokens=2_000)

    sent = params(request)

    for key in ("temperature", "top_p", "top_k", "thinking"):
        assert key not in sent


def test_effort_is_sent_only_when_the_catalogue_sets_it():
    assert "output_config" not in params(a_request())
    sent = params(a_request(), options=AnthropicOptions(effort="low"))

    assert sent["output_config"] == {"effort": "low"}


def test_a_requests_own_output_limit_wins_but_never_exceeds_the_models():
    assert params(a_request(sampling=Sampling(max_output_tokens=500)))["max_tokens"] == 500
    huge = a_request(sampling=Sampling(max_output_tokens=10_000_000))
    assert params(huge, max_output_tokens=8_000, model_max=128_000)["max_tokens"] == 128_000


# -- the stream ----------------------------------------------------------------------------------


def stream_file(tmp_path, *events):
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    path = tmp_path / "case.sse"
    path.write_text(body)
    return path


def message_start(**usage):
    counts = {"input_tokens": 10, "output_tokens": 1} | usage
    return {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": counts,
        },
    }


def message_end(reason="end_turn", **usage):
    return [
        {
            "type": "message_delta",
            "delta": {"stop_reason": reason, "stop_sequence": None},
            "usage": {"output_tokens": 7} | usage,
        },
        {"type": "message_stop"},
    ]


def text(index, value):
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "text_delta", "text": value},
        },
        {"type": "content_block_stop", "index": index},
    ]


def tool_use(index, *parts):
    return [
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "tool_use", "id": "toolu_1", "name": "get_risk", "input": {}},
        },
        *[
            {
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "input_json_delta", "partial_json": p},
            }
            for p in parts
        ],
        {"type": "content_block_stop", "index": index},
    ]


@pytest.fixture
def run_events(replay, exchange, tmp_path):
    """Stream a request against one response made of `events`; return the events and the replay."""

    async def run(*events):
        # An absolute path: the replay transport reads it as is.
        r = replay("anthropic", exchanges=[exchange.sse(str(stream_file(tmp_path, *events)))])
        return [event async for event in r.model.stream(a_request())], r

    return run


async def test_usage_maps_every_anthropic_count_including_the_1h_cache_part(run_events):
    start = message_start(
        input_tokens=40,
        cache_read_input_tokens=5_000,
        cache_creation_input_tokens=1_200,
        cache_creation={"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 1_000},
    )
    events, _ = await run_events(start, *text(0, "Hi."), *message_end())

    final = events[-1]
    assert final == UsageReport(
        attempt=1,
        status=AttemptStatus.OK,
        usage=Usage(
            input_tokens=40,
            output_tokens=7,
            cache_read_tokens=5_000,
            cache_write_tokens=1_200,
            cache_write_1h_tokens=1_000,
        ),
        final=True,
    )


async def test_message_start_and_delta_usage_are_reported_as_they_arrive(run_events):
    events, _ = await run_events(message_start(), *text(0, "Hi."), *message_end(output_tokens=9))

    reports = [e for e in events if isinstance(e, UsageReport)]
    assert [(r.final, r.usage.output_tokens) for r in reports] == [
        (False, 1),
        (False, 9),
        (True, 9),
    ]


async def test_a_delta_that_restates_input_counts_replaces_them(run_events):
    events, _ = await run_events(
        message_start(), *message_end(input_tokens=12, cache_read_input_tokens=3)
    )

    assert events[-1].usage.input_tokens == 12
    assert events[-1].usage.cache_read_tokens == 3


async def test_the_stop_carries_the_response_id_and_model(run_events):
    events, _ = await run_events(message_start(), *message_end())

    assert Stop(StopReason.END_TURN, "msg_1", "claude-haiku-5-5") in events


@pytest.mark.parametrize(
    ("anthropic_reason", "reason"),
    [
        ("end_turn", StopReason.END_TURN),
        ("tool_use", StopReason.TOOL_USE),
        ("max_tokens", StopReason.MAX_TOKENS),
        ("refusal", StopReason.REFUSAL),
        ("stop_sequence", StopReason.OTHER),
        ("pause_turn", StopReason.OTHER),
        ("model_context_window_exceeded", StopReason.OTHER),
    ],
)
async def test_stop_reasons_map_onto_the_port(run_events, anthropic_reason, reason):
    events, _ = await run_events(message_start(), *message_end(anthropic_reason))

    assert next(e for e in events if isinstance(e, Stop)).reason is reason


async def test_a_tool_call_with_no_argument_fragments_has_empty_args(run_events):
    events, _ = await run_events(message_start(), *tool_use(0), *message_end())

    assert ToolCall("toolu_1", "get_risk", {}) in events


async def test_tool_arguments_that_arent_a_json_object_fail_the_call(run_events):
    with pytest.raises(ModelCallFailed) as raised:
        await run_events(message_start(), *tool_use(0, '["3Y"]'), *message_end())

    assert raised.value.code == "invalid_tool_arguments"


async def test_tool_arguments_that_arent_json_fail_the_call_and_report_the_attempt(
    replay, exchange, tmp_path
):
    path = stream_file(tmp_path, message_start(), *tool_use(0, '{"window": '), *message_end())
    r = replay("anthropic", exchanges=[exchange.sse(str(path))])
    seen = []

    with pytest.raises(ModelCallFailed):
        async for event in r.model.stream(a_request()):
            seen.append(event)

    assert seen[-1].final and seen[-1].status is AttemptStatus.ERROR
    assert len(r.transport.requests) == 1


async def test_output_limit_reached_inside_tool_arguments_stops_by_length(run_events):
    events, r = await run_events(
        message_start(),
        *text(0, "Let me check."),
        *tool_use(1, '{"window": ', '"3'),
        *message_end("max_tokens"),
    )

    assert not [e for e in events if isinstance(e, ToolCall)]
    assert Stop(StopReason.MAX_TOKENS, "msg_1", "claude-haiku-5-5") in events
    assert events[-1].final and events[-1].status is AttemptStatus.OK
    assert len(r.transport.requests) == 1


async def test_redacted_thinking_is_kept_whole(run_events):
    block = {"type": "redacted_thinking", "data": "opaque-1"}
    events, _ = await run_events(
        message_start(),
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_stop", "index": 0},
        *message_end(),
    )

    assert ReasoningBlock("anthropic", block) in events


async def test_thinking_text_and_signature_are_assembled_from_their_deltas(run_events):
    def delta(kind, value):
        return {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": f"{kind}_delta", kind: value},
        }

    events, _ = await run_events(
        message_start(),
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        delta("thinking", "First, "),
        delta("thinking", "then."),
        delta("signature", "sig-part-1"),
        {"type": "content_block_stop", "index": 0},
        *message_end(),
    )

    assert (
        ReasoningBlock(
            "anthropic", {"type": "thinking", "thinking": "First, then.", "signature": "sig-part-1"}
        )
        in events
    )


async def test_a_stream_that_ends_without_message_stop_is_retried(replay, tmp_path, exchange):
    path = stream_file(tmp_path, message_start())
    r = replay("anthropic", exchanges=[exchange.sse(str(path)), exchange.sse("plain_answer.sse")])

    events = [e async for e in r.model.stream(a_request())]

    finals = [e for e in events if isinstance(e, UsageReport) and e.final]
    assert [f.status for f in finals] == [AttemptStatus.ERROR, AttemptStatus.OK]


async def test_an_unsupported_block_type_is_ignored(run_events):
    events, _ = await run_events(
        message_start(),
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "container_upload", "file_id": "file_1"},
        },
        {"type": "content_block_stop", "index": 0},
        *text(1, "Hi."),
        *message_end(),
    )

    assert [type(e).__name__ for e in events if not isinstance(e, UsageReport)] == [
        "TextDelta",
        "Stop",
    ]


# -- retries, errors and secrecy -----------------------------------------------------------------


async def test_a_retry_after_longer_than_the_max_delay_fails_at_once(replay, exchange):
    r = replay(
        "anthropic",
        exchanges=[
            exchange.http(429, "rate_limit_error.json", **{"retry-after": "30"}),
            exchange.sse("plain_answer.sse"),
        ],
    )

    with pytest.raises(ProviderUnavailable) as raised:
        [e async for e in r.model.stream(a_request())]

    assert (raised.value.code, raised.value.status) == ("rate_limit_error", 429)
    assert r.sleeps == []
    assert len(r.transport.requests) == 1


async def test_a_retry_after_up_to_the_max_delay_is_waited_out(replay, exchange):
    r = replay(
        "anthropic",
        exchanges=[
            exchange.http(429, "rate_limit_error.json", **{"retry-after": "8"}),
            exchange.sse("plain_answer.sse"),
        ],
    )

    [e async for e in r.model.stream(a_request())]

    assert r.sleeps == [8.0]


async def test_backoff_is_jittered_between_half_and_all_of_its_delay(replay, exchange):
    def run(jitter):
        return replay(
            "anthropic",
            exchanges=[exchange.http(500, "api_error.json"), exchange.sse("plain_answer.sse")],
            jitter=lambda: jitter,
        )

    low, high = run(0.0), run(1.0)
    for r in (low, high):
        [e async for e in r.model.stream(a_request())]

    assert (low.sleeps, high.sleeps) == ([0.25], [0.5])


async def test_errors_carry_the_providers_error_type_and_status(replay, exchange):
    r = replay("anthropic", exchanges=[exchange.http(400, "invalid_request_error.json")])

    with pytest.raises(ModelCallFailed) as raised:
        [e async for e in r.model.stream(a_request())]

    assert (raised.value.code, raised.value.status) == ("invalid_request_error", 400)


async def test_exhausted_retries_carry_the_last_failure(replay):
    r = replay("anthropic", "retries_exhausted")

    with pytest.raises(ProviderUnavailable) as raised:
        [e async for e in r.model.stream(a_request())]

    assert (raised.value.code, raised.value.status) == ("overloaded_error", 529)


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("connection_error_then_answers", "connection_error"),
        ("timeout_then_answers", "timeout"),
        ("overloaded_mid_stream_then_answers", "overloaded_error"),
    ],
)
async def test_each_retry_logs_one_line_with_its_cause(replay, caplog, case, code):
    caplog.set_level(logging.DEBUG)
    r = replay("anthropic", case)

    [e async for e in r.model.stream(a_request())]

    lines = [
        rec.getMessage() for rec in caplog.records if rec.getMessage().startswith("model_retry")
    ]
    assert len(lines) == 1
    assert lines[0].startswith(f"model_retry model=claude-haiku-5-5 attempt=1 error={code} ")
    assert "delay_ms=500" in lines[0]


async def test_no_provider_message_or_key_reaches_errors_or_logs(
    replay, caplog, exchange, fake_provider_key
):
    caplog.set_level(logging.DEBUG)
    r = replay(
        "anthropic",
        exchanges=[
            exchange.http(500, "api_error.json"),
            exchange.http(400, "invalid_request_error.json"),
        ],
    )

    with pytest.raises(ModelCallFailed) as raised:
        [e async for e in r.model.stream(a_request())]

    shown = caplog.text + str(raised.value) + repr(raised.value)
    for secret in ("Internal server error", "messages: field required", fake_provider_key):
        assert secret not in shown
    assert raised.value.__cause__ is None


async def test_a_call_cancelled_during_its_backoff_makes_no_further_attempt(replay, exchange):
    async def hang(seconds):
        await anyio.sleep_forever()

    r = replay(
        "anthropic",
        exchanges=[exchange.http(500, "api_error.json"), exchange.sse("plain_answer.sse")],
        sleep=hang,
    )

    with anyio.move_on_after(0.05) as scope:
        [e async for e in r.model.stream(a_request())]

    assert scope.cancelled_caught
    assert len(r.transport.requests) == 1


async def test_a_call_cancelled_mid_stream_closes_its_response(replay, exchange):
    r = replay("anthropic", exchanges=[exchange.hang("partial_text.sse")])

    with anyio.move_on_after(0.1) as scope:
        [e async for e in r.model.stream(a_request())]

    assert scope.cancelled_caught
    assert r.transport.closed == [True]


async def test_a_call_closed_by_its_caller_mid_stream_closes_its_response(replay, exchange):
    r = replay("anthropic", exchanges=[exchange.hang("partial_text.sse")])
    stream = r.model.stream(a_request())

    async for event in stream:
        if isinstance(event, TextDelta):
            break
    await stream.aclose()

    assert r.transport.closed == [True]


# -- built from the catalogue --------------------------------------------------------------------


def test_a_chat_model_is_built_from_a_catalogue_entry(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")  # pragma: allowlist secret
    entry = load_catalogue(DEFAULT_CATALOGUE_PATH).get("anthropic:claude-opus-5-5")

    model = build_chat_model(entry)

    assert model.capabilities == entry.capabilities
    assert model.model_name == "claude-opus-5-5"
    # The adapter reports every attempt, so the SDK's own retries are off.
    assert model.client.max_retries == 0


def test_an_injected_client_is_used_as_given(replay):
    r = replay("anthropic", "plain_answer")
    entry = load_catalogue(DEFAULT_CATALOGUE_PATH).default

    model = build_chat_model(entry, client=r.model.client)

    assert model.client is r.model.client
    assert model.capabilities == entry.capabilities


@pytest.mark.anyio
async def test_closing_the_model_closes_its_provider_client():
    class FakeClient:
        closed = False

        async def close(self):
            self.closed = True

    entry = load_catalogue(DEFAULT_CATALOGUE_PATH).default
    client = FakeClient()
    model = build_chat_model(entry, client=client)

    await model.aclose()

    assert client.closed is True
