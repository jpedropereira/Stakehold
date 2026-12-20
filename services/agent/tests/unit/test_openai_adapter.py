"""Offline Responses conformance using the official SDK and synthetic HTTP exchanges."""

import json
from contextlib import aclosing
from dataclasses import replace

import anyio
import httpx2
import pytest
import yaml
from agent.context.history import AppendOnlyPolicy
from agent.context.labelled import LabelledContextAssembler
from agent.conversations.codec import CONTENT_VERSION, decode, encode
from agent.conversations.transcript import step_messages
from agent.models.adapters import build_chat_model
from agent.models.adapters.openai import estimate_input_tokens as estimate_openai_tokens
from agent.models.catalogue import load_catalogue
from agent.models.port import ModelCallFailed, ProviderUnavailable
from agent.models.pricing import estimate_serialized_tokens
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
from openai import AsyncOpenAI

pytestmark = pytest.mark.anyio
MODEL = "gpt-test"
REQUEST = ModelRequest(
    system=(SystemBlock("Read only."), SystemBlock("Use labelled data.")),
    messages=(Message(Role.USER, (TextBlock("labelled portfolio"),)),),
    tools=(ToolSpec("risk", "Read risk", {"type": "object", "properties": {}}),),
    sampling=Sampling(max_output_tokens=900),
)
REASONING = {
    "type": "reasoning",
    "id": "rs_test",
    "summary": [],
    "encrypted_content": "synthetic-opaque-content",
}


def terminal(kind="completed", *, reason=None, output=(), error=None):
    return event(
        f"response.{kind}",
        response={
            "id": "resp_test",
            "model": MODEL,
            "status": kind,
            "output": list(output),
            "incomplete_details": {"reason": reason} if reason else None,
            "error": error,
            "usage": {
                "input_tokens": 15,
                "input_tokens_details": {"cached_tokens": 10},
                "output_tokens": 9,
                "output_tokens_details": {"reasoning_tokens": 4},
                "total_tokens": 24,
            },
        },
    )


def event(kind, **fields):
    return {"type": kind, "sequence_number": 0, **fields}


def delta(text, index=0):
    return event(
        "response.output_text.delta",
        output_index=index,
        content_index=0,
        item_id=f"msg_{index}",
        delta=text,
    )


def item_done(index, item):
    return event("response.output_item.done", output_index=index, item=item)


def function(call_id, arguments, status="completed"):
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": "risk",
        "arguments": arguments,
        "status": status,
    }


def sse(*events):
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text="".join(f"data: {json.dumps(raw)}\n\n" for raw in events),
    )


@pytest.fixture
async def exchanges(tmp_path, fake_provider_key):
    requests, responses, models, delays = [], [], [], []

    async def transport(request):
        assert request.url.path == "/v1/responses"
        requests.append(json.loads(request.content))
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    async def sleep(delay):
        delays.append(delay)

    def build(model_name=MODEL):
        entry_data = {
            "id": f"openai:{model_name}",
            "adapter": "openai",
            "provider": "openai",
            "model_name": model_name,
            "residency": "cloud",
            "capabilities": {
                "tool_calling": True,
                "parallel_tool_calls": True,
                "streaming": True,
                "context_window": 4096,
                "max_output_tokens": 500,
                "prompt_caching": True,
                "reasoning": True,
            },
            "pricing": {
                "input": "1",
                "output": "1",
                "cache_read": "1",
                "cache_write_5m": "0",
                "cache_write_1h": "0",
            },
            "options": {"effort": "low"},
        }
        path = tmp_path / "models.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "pricing_version": "synthetic",
                    "default": entry_data["id"],
                    "models": [entry_data],
                }
            )
        )
        entry = load_catalogue(path).get(entry_data["id"])
        model = build_chat_model(
            entry,
            client=AsyncOpenAI(
                api_key=fake_provider_key,
                base_url="https://example.invalid/v1",
                max_retries=0,
                http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(transport)),
            ),
            sleep=sleep,
            jitter=lambda: 1.0,
        )
        models.append(model)
        return model

    yield build, requests, responses, delays
    for model in models:
        await model.aclose()
        assert model.client.is_closed()


async def test_plain_answer_and_request(exchanges):
    build, requests, responses, _ = exchanges
    responses.append(sse(delta("First "), delta("answer."), terminal()))
    events = [event async for event in build().stream(REQUEST)]
    assert [event for event in events if isinstance(event, TextDelta)] == [
        TextDelta("First "),
        TextDelta("answer."),
    ]
    assert events[-2:] == [
        Stop(StopReason.END_TURN, "resp_test", MODEL),
        UsageReport(1, AttemptStatus.OK, Usage(5, 9, 10)),
    ]
    sent = requests[0]
    assert sent["stream"] is True and sent["store"] is False
    assert sent["service_tier"] == "default"
    assert "previous_response_id" not in sent
    assert sent["include"] == ["reasoning.encrypted_content"]
    assert sent["instructions"] == "Read only.\n\nUse labelled data."
    assert sent["input"] == [{"role": "user", "content": "labelled portfolio"}]
    assert sent["tools"][0]["strict"] is False
    assert sent["parallel_tool_calls"] is True
    assert sent["max_output_tokens"] == 500
    assert sent["reasoning"] == {"effort": "low"}


async def test_ordered_parallel_calls_and_persisted_replay(exchanges):
    build, requests, responses, _ = exchanges
    first = function("call_first", '{"window":"1Y"}')
    second = function("call_second", '{"window":"3Y"}')
    message = {
        "type": "message",
        "id": "msg_3",
        "role": "assistant",
        "status": "completed",
        "phase": "commentary",
        "content": [{"type": "output_text", "text": "After the calls", "annotations": []}],
    }
    responses.append(
        sse(
            item_done(0, REASONING),
            event(
                "response.function_call_arguments.delta",
                output_index=1,
                item_id=first["id"],
                delta='{"window":',
            ),
            item_done(2, second),
            delta("After the calls", 3),
            item_done(1, first),
            terminal(output=(REASONING, first, second, message)),
        )
    )
    model = build()
    events = [event async for event in model.stream(REQUEST)]
    calls = [
        ToolCall("call_first", "risk", {"window": "1Y"}),
        ToolCall("call_second", "risk", {"window": "3Y"}),
    ]
    assert [e for e in events if isinstance(e, (ToolCall, TextDelta, Stop))] == [
        *calls,
        TextDelta("After the calls"),
        Stop(StopReason.TOOL_USE, "resp_test", MODEL),
    ]
    blocks = tuple(
        (
            ToolCallBlock(e.id, e.name, e.args)
            if isinstance(e, ToolCall)
            else TextBlock(e.text) if isinstance(e, TextDelta) else e
        )
        for e in events
        if isinstance(e, (ToolCall, TextDelta, ReasoningBlock))
    )
    assistant = Message(Role.ASSISTANT, blocks)
    result = Message(
        Role.USER,
        (
            ToolResultBlock(calls[0].id, "labelled result 1"),
            ToolResultBlock(calls[1].id, "labelled result 2"),
            TextBlock("follow-up"),
        ),
    )
    for history, backend in [
        (assistant, model),
        (decode(*encode(assistant), CONTENT_VERSION), model),
        (assistant, build("gpt-other")),
    ]:
        responses.append(sse(delta("Done"), terminal()))
        replay = replace(REQUEST, messages=(*REQUEST.messages, history, result))
        assert [event async for event in backend.stream(replay)]
        wire = requests[-1]
        # The estimate includes the actual input, including same-model reasoning and original
        # tool-call items, once. The switched model sees only the reconstructed items.
        assert estimate_openai_tokens(replay, backend.model_name) == estimate_serialized_tokens(
            {key: wire[key] for key in ("input", "instructions", "tools")}
        )
    continuation, stored, switched = (request["input"] for request in requests[1:])
    assert continuation == stored
    assert continuation[1:5] == [REASONING, first, second, message]
    assert [item.get("call_id") for item in continuation[2:7]] == [
        calls[0].id,
        calls[1].id,
        None,
        calls[0].id,
        calls[1].id,
    ]
    assert continuation[5]["output"] == "labelled result 1"
    assert all(item.get("type") != "reasoning" and "id" not in item for item in switched)
    assert switched[1]["call_id"] == calls[0].id
    assert switched[3] == {"role": "assistant", "content": "After the calls"}


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (sse(event("response.refusal.delta", delta="hidden"), terminal()), StopReason.REFUSAL),
        (sse(terminal("incomplete", reason="content_filter")), StopReason.REFUSAL),
        (
            sse(
                item_done(0, function("call_partial", "{", "incomplete")),
                terminal("incomplete", reason="max_output_tokens"),
            ),
            StopReason.MAX_TOKENS,
        ),
    ],
)
async def test_terminal_without_executable_calls(exchanges, response, reason):
    build, _, responses, _ = exchanges
    responses.append(response)
    events = [event async for event in build().stream(REQUEST)]
    assert [event for event in events if not isinstance(event, UsageReport)] == [
        Stop(reason, "resp_test", MODEL)
    ]


@pytest.mark.parametrize("arguments", ["{", "[]"])
async def test_completed_invalid_arguments_fail_with_usage(exchanges, arguments):
    build, _, responses, delays = exchanges
    call = function("call_bad", arguments)
    responses.append(sse(item_done(0, call), terminal(output=(call,))))
    events = []
    with pytest.raises(ModelCallFailed, match="invalid_tool_arguments"):
        async for event in build().stream(REQUEST):
            events.append(event)
    assert events[-1] == UsageReport(1, AttemptStatus.ERROR, Usage(5, 9, 10))
    assert delays == []


async def test_failed_attempts_and_backoff_are_visible(exchanges):
    build, _, responses, delays = exchanges
    responses.extend(
        [
            httpx2.Response(
                429, headers={"retry-after": "2"}, json={"error": {"message": "private"}}
            ),
            sse(terminal("failed", error={"code": "server_error", "message": "private"})),
            sse(delta("Recovered"), terminal()),
        ]
    )
    events = [event async for event in build().stream(REQUEST)]
    assert [event for event in events if isinstance(event, UsageReport) and event.final] == [
        UsageReport(1, AttemptStatus.ERROR, Usage()),
        UsageReport(2, AttemptStatus.ERROR, Usage(5, 9, 10)),
        UsageReport(3, AttemptStatus.OK, Usage(5, 9, 10)),
    ]
    assert delays == [2.0, 1.0]


@pytest.mark.parametrize("after_text", [False, True])
async def test_eof_retry_boundary(exchanges, after_text):
    build, requests, responses, delays = exchanges
    responses.extend([sse(delta("Partial")) if after_text else sse(), sse(terminal())])
    if after_text:
        with pytest.raises(ProviderUnavailable, match="stream_incomplete"):
            _ = [event async for event in build().stream(REQUEST)]
        assert len(requests) == 1
        assert delays == []
    else:
        _ = [event async for event in build().stream(REQUEST)]
        assert len(requests) == 2
        assert delays == [0.5]


async def test_close_releases_in_progress_http_response(exchanges):
    build, _, responses, _ = exchanges

    class Body(httpx2.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield f"data: {json.dumps(delta('Partial'))}\n\n".encode()

        async def aclose(self):
            self.closed = True

    body = Body()
    responses.append(httpx2.Response(200, stream=body))
    async with aclosing(build().stream(REQUEST)) as stream:
        assert await anext(stream) == UsageReport(1, AttemptStatus.OK, Usage(), final=False)
        assert await anext(stream) == TextDelta("Partial")
        assert not body.closed
    assert body.closed


async def test_runner_replays_step_and_stored_turn_and_applies_history_cut(
    exchanges, harness, fake_tool, spans, caplog
):
    build, requests, responses, _ = exchanges
    model = build()
    tool = fake_tool("risk", content={"label": "synthetic account"}, untrusted_paths=("label",))
    assembler = LabelledContextAssembler(AppendOnlyPolicy(), history_budget_tokens=1024)
    h = harness(model, tools=[tool], assembler=assembler, tracer=spans.tracer)
    call = function("call_risk", "{}")
    responses.extend(
        [
            sse(item_done(0, REASONING), item_done(1, call), terminal(output=(REASONING, call))),
            sse(delta("Done"), terminal()),
        ]
    )
    steps = []
    events = [event async for event in h.runner.run(h.turn, h.ctx, on_step=steps.append)]
    assert len(tool.calls) == 1
    assert len(h.records) == 2
    continuation = requests[1]["input"]
    assert continuation[1] == REASONING
    assert continuation[2]["call_id"] == continuation[3]["call_id"] == "call_risk"
    assert "synthetic account" in continuation[3]["output"]
    assert "untrusted" in continuation[3]["output"]
    assert h.turn.user_message not in requests[0]["instructions"]
    assert h.turn.user_message in continuation[0]["content"]
    exposed = repr(events) + caplog.text + repr([dict(s.attributes) for s in spans.finished()])
    assert REASONING["encrypted_content"] not in exposed

    stored = (
        Message(Role.USER, (TextBlock(h.turn.user_message),)),
        *(
            decode(*encode(message), CONTENT_VERSION)
            for step in steps
            for message in step_messages(step)
        ),
    )
    follow_up = replace(h.turn, user_message="Next question", history=stored)
    cut_turn = replace(
        follow_up,
        history=(
            Message(Role.USER, (TextBlock("older question " * 1024),)),
            Message(Role.ASSISTANT, (TextBlock("Older answer"),)),
            *stored,
        ),
    )
    assert assembler.history_cut(cut_turn) is not None
    for turn in (follow_up, cut_turn):
        responses.append(sse(delta("Follow-up"), terminal()))
        _ = [event async for event in h.runner.run(turn, h.ctx)]
    assert requests[2]["input"][: len(continuation)] == continuation
    assert [
        item for item in requests[3]["input"] if item.get("type") == "function_call_output"
    ] == [continuation[3]]
    assert all(item.get("type") != "reasoning" for item in requests[3]["input"])


async def test_runner_records_cancelled_attempt_before_first_provider_event(exchanges, harness):
    build, _, responses, _ = exchanges
    started, closed = anyio.Event(), anyio.Event()

    class WaitingBody(httpx2.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            await anyio.sleep_forever()
            yield b""

        async def aclose(self):
            await anyio.sleep(0)
            closed.set()

    responses.append(httpx2.Response(200, stream=WaitingBody()))
    h = harness(build())
    with anyio.fail_after(2):
        async with anyio.create_task_group() as group:
            group.start_soon(h.run)
            await started.wait()
            group.cancel_scope.cancel()

    assert closed.is_set()
    assert len(h.records) == 1
    assert h.records[0].status is AttemptStatus.ABORTED
    assert h.records[0].usage == Usage()


@pytest.mark.parametrize(
    ("retry_after", "error"),
    [
        ("9", ProviderUnavailable),
        (None, ModelCallFailed),
    ],
)
async def test_http_failure_preserves_status_and_sanitizes_body(exchanges, retry_after, error):
    build, requests, responses, delays = exchanges
    status = 429 if retry_after else 400
    responses.append(
        httpx2.Response(
            status,
            headers={"retry-after": retry_after} if retry_after else {},
            json={"error": {"message": "provider echoed private content", "code": "private"}},
        )
    )
    with pytest.raises(error) as caught:
        _ = [event async for event in build().stream(REQUEST)]
    assert caught.value.code == f"http_{status}"
    assert caught.value.status == status
    assert "private" not in str(caught.value)
    assert len(requests) == 1
    assert delays == []


@pytest.mark.parametrize("reason", ["max_output_tokens", "content_filter"])
async def test_adverse_stop_does_not_replay_reasoning_for_a_discarded_call(
    exchanges, harness, reason
):
    build, requests, responses, _ = exchanges
    model = build()
    assembler = LabelledContextAssembler(AppendOnlyPolicy(), history_budget_tokens=1024)
    h = harness(model, assembler=assembler)
    call = function("call_cut_off", "{", "incomplete")
    responses.append(
        sse(
            item_done(0, REASONING),
            terminal("incomplete", reason=reason, output=(REASONING, call)),
        )
    )
    steps = []
    _ = [e async for e in h.runner.run(h.turn, h.ctx, on_step=steps.append)]
    history = (
        Message(Role.USER, (TextBlock(h.turn.user_message),)),
        *(
            decode(*encode(message), CONTENT_VERSION)
            for step in steps
            for message in step_messages(step)
        ),
    )
    assert any(REASONING["id"] in repr(message) for message in history)

    responses.append(sse(delta("Follow-up"), terminal()))
    turn = replace(h.turn, history=history, user_message="Next question")
    _ = [e async for e in h.runner.run(turn, h.ctx)]
    assert not any(item.get("type") == "reasoning" for item in requests[1]["input"])


async def test_replay_keeps_reasoning_only_with_its_assistant_output(exchanges):
    build, requests, responses, _ = exchanges
    reasoning = ReasoningBlock("openai", {"model": MODEL, "item": REASONING})
    unfinished = ReasoningBlock(
        "openai",
        {
            "model": MODEL,
            "item": dict(REASONING, id="rs_unfinished", status="incomplete"),
        },
    )
    trailing = ReasoningBlock(
        "openai",
        {
            "model": MODEL,
            "item": dict(REASONING, id="rs_trailing"),
        },
    )
    original = {
        "type": "message",
        "id": "msg_kept",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "Kept", "annotations": []}],
    }
    replay = ReasoningBlock("openai", {"model": MODEL, "item": original})
    messages = (
        *REQUEST.messages,
        Message(Role.ASSISTANT, (unfinished, reasoning, TextBlock("Kept"), replay, trailing)),
        Message(Role.USER, (TextBlock("Next"),)),
    )
    responses.append(sse(terminal()))
    _ = [e async for e in build().stream(replace(REQUEST, messages=messages))]
    assert requests[0]["input"][1:-1] == [REASONING, original]


@pytest.mark.parametrize("arguments", ["", " \t"])
async def test_blank_tool_arguments_mean_empty_object(exchanges, arguments):
    build, _, responses, _ = exchanges
    call = function("call_empty", arguments)
    responses.append(sse(terminal(output=(call,))))
    events = [e async for e in build().stream(REQUEST)]
    assert ToolCall("call_empty", "risk", {}) in events


@pytest.mark.parametrize(
    ("headers", "delay"),
    [
        ({"retry-after-ms": "1750", "retry-after": "4"}, 1.75),
        ({"retry-after-ms": "bad", "retry-after": "2"}, 2.0),
        ({"retry-after-ms": "-100", "retry-after": "2"}, 2.0),
        ({"retry-after-ms": "nan", "retry-after": "2"}, 2.0),
    ],
)
async def test_millisecond_retry_hint_and_fallback(exchanges, headers, delay):
    build, _, responses, delays = exchanges
    responses.extend([httpx2.Response(429, headers=headers), sse(terminal())])
    _ = [e async for e in build().stream(REQUEST)]
    assert delays == [delay]


async def test_unanswered_replayed_call_and_unwrapped_error_are_marked(exchanges, harness):
    build, requests, responses, _ = exchanges
    model = build()
    assembler = LabelledContextAssembler(AppendOnlyPolicy(), history_budget_tokens=1024)
    h = harness(model, assembler=assembler)
    history = (
        Message(Role.USER, (TextBlock("Earlier question"),)),
        Message(Role.ASSISTANT, (ToolCallBlock("call_missing", "risk", {}),)),
    )
    responses.extend([sse(terminal()), sse(terminal())])
    turn = replace(h.turn, history=history)
    _ = [e async for e in h.runner.run(turn, h.ctx)]

    direct = replace(
        REQUEST,
        messages=(
            *REQUEST.messages,
            history[1],
            Message(
                Role.USER,
                (ToolResultBlock("call_missing", "No figures available.", is_error=True),),
            ),
        ),
    )
    _ = [e async for e in model.stream(direct)]
    results = [
        next(item["output"] for item in sent["input"] if item.get("type") == "function_call_output")
        for sent in requests
    ]
    assert results[0].startswith("Tool call failed.\n")
    assert results[1] == "Tool call failed.\nNo figures available."


async def test_cache_write_usage_is_counted_once(exchanges):
    build, _, responses, _ = exchanges
    completed = terminal()
    details = completed["response"]["usage"]["input_tokens_details"]
    details.update(
        cache_write_tokens=4, cache_write_tokens_details={"ttl_30m_tokens": 3, "ttl_12h_tokens": 1}
    )
    responses.append(sse(delta("Answer."), completed))
    events = [event async for event in build().stream(REQUEST)]
    assert events[-1] == UsageReport(1, AttemptStatus.OK, Usage(1, 9, 10, 4, 1))
