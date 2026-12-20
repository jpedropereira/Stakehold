"""HttpAgentClient: web's side of agent's chat API (PD-22, PD-25).

The wire format these tests feed it is agent's own (agent/api/sse.py, agent/runtime/events.py):
one `event: <type>` line and one `data: <json>` line per frame, the JSON repeating the type.
"""

import json

import httpx
import pytest
from web.agent_client.base import (
    BudgetExceeded,
    ConsentRequired,
    ModelUnavailable,
    NoPermittedModel,
    ProviderConsentRequired,
    RunCompleted,
    RunFailed,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
)
from web.agent_client.errors import (
    AgentUnavailable,
    ConversationNotFound,
    RunActive,
    StreamInterrupted,
)
from web.agent_client.http_client import HttpAgentClient
from web.agent_client.unconfigured import UnconfiguredAgentClient

pytestmark = pytest.mark.anyio

INTERNAL_SECRET = "agent-secret"  # pragma: allowlist secret
TOKEN = "jwt-abc"
CONV = "6f1c1d1e-0000-4000-8000-000000000001"


def _client(handler) -> HttpAgentClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(base_url="http://agent.internal", transport=transport)
    return HttpAgentClient(http_client, INTERNAL_SECRET, stream_timeout_seconds=150.0)


def _frame(event_type: str, **fields) -> str:
    payload = json.dumps({"type": event_type, **fields}, separators=(",", ":"))
    return f"event: {event_type}\ndata: {payload}\n\n"


def _sse(*frames: str, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status,
        content="".join(frames).encode(),
        headers={"content-type": "text/event-stream"},
    )


def _conversation(**overrides) -> dict:
    body = {
        "id": CONV,
        "persona": "pedro",
        "title": None,
        "created_at": "2026-12-01T10:00:00Z",
        "updated_at": "2026-12-01T10:05:00Z",
    }
    body.update(overrides)
    return body


async def _collect(client: HttpAgentClient, **kwargs) -> list:
    events = []
    async with client.stream_message(
        token=TOKEN, conversation_id=CONV, text="How risky?", page_context=None, **kwargs
    ) as stream:
        async for event in stream:
            events.append(event)
    return events


# --- headers ---------------------------------------------------------------------------------


async def test_every_call_sends_the_secret_and_the_bearer_token_and_no_cookie():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        if request.url.path == "/conversations" and request.method == "GET":
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path == "/conversations":
            return httpx.Response(201, json=_conversation())
        if request.url.path.endswith("/messages"):
            return _sse(_frame("consent_required"))
        return httpx.Response(200, json={**_conversation(), "turns": []})

    client = _client(handler)
    await client.list_conversations(token=TOKEN)
    await client.create_conversation(token=TOKEN)
    await client.get_conversation(token=TOKEN, conversation_id=CONV)
    await _collect(client)

    assert len(seen) == 4
    for headers in seen:
        assert headers["x-internal-secret"] == INTERNAL_SECRET
        assert headers["authorization"] == f"Bearer {TOKEN}"
        assert headers["cookie"] == ""


# --- conversations ---------------------------------------------------------------------------


async def test_list_conversations_keeps_agents_order():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[_conversation(id="b"), _conversation(id="a")])

    conversations = await _client(handler).list_conversations(token=TOKEN)

    assert [c.id for c in conversations] == ["b", "a"]


async def test_create_conversation_posts_and_returns_the_new_id():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        return httpx.Response(201, json=_conversation())

    conversation = await _client(handler).create_conversation(token=TOKEN)

    assert (captured["method"], captured["path"]) == ("POST", "/conversations")
    assert conversation.id == CONV


async def test_get_conversation_parses_its_turns_oldest_first():
    turns = [
        {
            "user_message_id": 1,
            "text": "How has my portfolio done?",
            "run_id": 10,
            "status": "completed",
            "outcome": "answered",
            "reply": "Up **4.1%** this year.",
            "incomplete": False,
        },
        {
            "user_message_id": 2,
            "text": "And risk?",
            "run_id": 11,
            "status": "failed",
            "outcome": "aborted",
            "reply": "Volatility is",
            "incomplete": True,
        },
        {
            "user_message_id": 3,
            "text": "Hello?",
            "run_id": None,
            "status": None,
            "outcome": None,
            "reply": None,
            "incomplete": False,
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/conversations/{CONV}"
        return httpx.Response(200, json={**_conversation(), "turns": turns})

    detail = await _client(handler).get_conversation(token=TOKEN, conversation_id=CONV)

    assert detail.id == CONV
    assert [t.text for t in detail.turns] == ["How has my portfolio done?", "And risk?", "Hello?"]
    assert detail.turns[0].reply == "Up **4.1%** this year."
    assert detail.turns[1].status == "failed" and detail.turns[1].incomplete is True
    assert detail.turns[1].outcome == "aborted"
    assert detail.turns[2].reply is None and detail.turns[2].status is None


async def test_get_conversation_404_raises_conversation_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "conversation_not_found"})

    with pytest.raises(ConversationNotFound):
        await _client(handler).get_conversation(token=TOKEN, conversation_id=CONV)


@pytest.mark.parametrize("status", [401, 422, 500, 503])
async def test_unexpected_status_raises_agent_unavailable(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "nope"})

    with pytest.raises(AgentUnavailable):
        await _client(handler).list_conversations(token=TOKEN)


async def test_transport_error_raises_agent_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(AgentUnavailable):
        await _client(handler).list_conversations(token=TOKEN)


@pytest.mark.parametrize("body", ["not json", '{"id": "x"}', '[{"title": "no id"}]'])
async def test_malformed_body_raises_agent_unavailable(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode())

    with pytest.raises(AgentUnavailable):
        await _client(handler).list_conversations(token=TOKEN)


# --- the message stream ----------------------------------------------------------------------


async def test_stream_message_posts_the_text_and_page_context():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["accept"] = request.headers.get("accept")
        captured["body"] = json.loads(request.read())
        return _sse(_frame("consent_required"))

    context = {"route": "/risk", "params": {"window": "3Y"}}
    async with _client(handler).stream_message(
        token=TOKEN, conversation_id=CONV, text="How risky?", page_context=context
    ) as stream:
        [event async for event in stream]

    assert captured["path"] == f"/conversations/{CONV}/messages"
    assert captured["accept"] == "text/event-stream"
    assert captured["body"] == {"text": "How risky?", "page_context": context}


async def test_stream_message_omits_a_missing_page_context():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.read())
        return _sse(_frame("consent_required"))

    await _collect(_client(handler))

    assert captured["body"] == {"text": "How risky?"}


async def test_stream_parses_every_event_agent_sends():
    def handler(request: httpx.Request) -> httpx.Response:
        return _sse(
            _frame("run_started", run_id=7, conversation_id=CONV, persona="pedro", model="m"),
            _frame("tool_started", name="get_holdings", call_id=None, preloaded=True),
            _frame("tool_finished", name="get_holdings", call_id=None, preloaded=True, status="ok"),
            _frame("tool_started", name="get_risk", call_id="c1", preloaded=False),
            _frame("tool_finished", name="get_risk", call_id="c1", preloaded=False, status="error"),
            _frame("text_delta", text="Volatility "),
            _frame("text_delta", text="is 14.2%."),
            _frame("run_completed", usage={}, cost_usd="0.01", incomplete=True),
        )

    events = await _collect(_client(handler))

    assert events == [
        RunStarted(run_id=7),
        ToolStarted(name="get_holdings", preloaded=True),
        ToolFinished(name="get_holdings", preloaded=True, status="ok"),
        ToolStarted(name="get_risk", preloaded=False),
        ToolFinished(name="get_risk", preloaded=False, status="error"),
        TextDelta(text="Volatility "),
        TextDelta(text="is 14.2%."),
        RunCompleted(incomplete=True),
    ]


@pytest.mark.parametrize(
    "frame, expected",
    [
        (
            _frame("budget_exceeded", budget="steps", usage={}, cost_usd="0"),
            BudgetExceeded("steps"),
        ),
        (_frame("run_failed", reason="provider_unavailable"), RunFailed("provider_unavailable")),
        (_frame("consent_required"), ConsentRequired()),
        (_frame("no_permitted_model", policy="local_only"), NoPermittedModel("local_only")),
        (_frame("model_unavailable"), ModelUnavailable()),
        (_frame("provider_consent_required"), ProviderConsentRequired()),
        (_frame("run_completed", usage={}, cost_usd="0"), RunCompleted(incomplete=False)),
    ],
)
async def test_stream_parses_each_terminal_event(frame, expected):
    events = await _collect(_client(lambda request: _sse(frame)))

    assert events == [expected]


async def test_stream_skips_unknown_events_and_comments():
    """action_proposed is stage 2 and a later agent may add types; neither should break v1."""
    body = (
        ": a comment line\n\n"
        + _frame("action_proposed", proposal={"kind": "labs.set_mix"})
        + _frame("something_new", x=1)
        + _frame("text_delta", text="ok")
        + _frame("run_completed", usage={}, cost_usd="0")
    )

    events = await _collect(_client(lambda request: _sse(body)))

    assert events == [TextDelta(text="ok"), RunCompleted(incomplete=False)]


async def test_stream_joins_multi_line_data_and_accepts_crlf():
    body = 'event: text_delta\r\ndata: {"type":"text_delta",\r\ndata: "text":"a"}\r\n\r\n'
    body += _frame("run_completed", usage={}, cost_usd="0")

    events = await _collect(_client(lambda request: _sse(body)))

    assert events == [TextDelta(text="a"), RunCompleted(incomplete=False)]


async def test_stream_409_run_active_raises_before_any_event():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "run_active"})

    with pytest.raises(RunActive):
        await _collect(_client(handler))


async def test_stream_404_raises_conversation_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "conversation_not_found"})

    with pytest.raises(ConversationNotFound):
        await _collect(_client(handler))


@pytest.mark.parametrize("status", [401, 409, 422, 500, 503])
async def test_stream_other_refusals_raise_agent_unavailable(status):
    """A 409 that isn't run_active (unknown_persona) is a deployment fault, not a busy chat."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "unknown_persona"})

    with pytest.raises(AgentUnavailable):
        await _collect(_client(handler))


async def test_stream_connect_error_raises_agent_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(AgentUnavailable):
        await _collect(_client(handler))


async def test_stream_that_ends_without_a_terminal_event_is_interrupted():
    """A dropped connection mid-answer: the events so far arrive, then the stream says so."""
    body = _frame("run_started", run_id=1, conversation_id=CONV, persona="p", model="m")
    body += _frame("text_delta", text="Partial")
    events = []

    with pytest.raises(StreamInterrupted):
        async with _client(lambda request: _sse(body)).stream_message(
            token=TOKEN, conversation_id=CONV, text="q", page_context=None
        ) as stream:
            async for event in stream:
                events.append(event)

    assert events == [RunStarted(run_id=1), TextDelta(text="Partial")]


async def test_stream_with_a_malformed_frame_is_interrupted():
    body = _frame("text_delta", text="ok") + "event: text_delta\ndata: {not json\n\n"

    with pytest.raises(StreamInterrupted):
        await _collect(_client(lambda request: _sse(body)))


async def test_stream_with_a_bad_field_is_interrupted():
    with pytest.raises(StreamInterrupted):
        await _collect(_client(lambda request: _sse(_frame("text_delta", text=5))))


async def test_stream_read_error_mid_answer_is_interrupted():
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _frame("text_delta", text="Partial").encode()
            raise httpx.ReadError("connection reset")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Broken(), headers={"content-type": "text/event-stream"})

    with pytest.raises(StreamInterrupted):
        await _collect(_client(handler))


async def test_a_read_error_after_the_terminal_event_keeps_the_answer_complete():
    """agent finished the answer; the connection dropping before the body's end changes nothing."""

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _frame("run_completed", usage={}, cost_usd="0").encode()
            raise httpx.RemoteProtocolError("peer closed before the last chunk")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Broken(), headers={"content-type": "text/event-stream"})

    assert await _collect(_client(handler)) == [RunCompleted(incomplete=False)]


async def test_stream_refusal_whose_body_cannot_be_read_raises_agent_unavailable():
    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ReadTimeout("stalled")
            yield b""  # pragma: no cover

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, stream=Stalled())

    with pytest.raises(AgentUnavailable):
        await _collect(_client(handler))


@pytest.mark.parametrize("conversation_id", ["abc", "", "../conversations", "../../health"])
async def test_a_conversation_id_that_is_not_a_uuid_is_not_found_and_never_sent(
    conversation_id,
):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"sent {request.url}")

    client = _client(handler)
    with pytest.raises(ConversationNotFound):
        await client.get_conversation(token=TOKEN, conversation_id=conversation_id)
    with pytest.raises(ConversationNotFound):
        async with client.stream_message(
            token=TOKEN, conversation_id=conversation_id, text="q", page_context=None
        ):
            pass


async def test_a_conversation_id_is_sent_in_its_canonical_form():
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={**_conversation(), "turns": []})
        return _sse(_frame("run_completed", usage={}, cost_usd="0"))

    client = _client(handler)
    await client.get_conversation(token=TOKEN, conversation_id=CONV.upper())
    async with client.stream_message(
        token=TOKEN, conversation_id="{" + CONV.upper() + "}", text="q", page_context=None
    ) as stream:
        async for _ in stream:
            pass

    assert paths == [f"/conversations/{CONV}", f"/conversations/{CONV}/messages"]


# --- not configured --------------------------------------------------------------------------


async def test_an_unconfigured_client_is_always_unavailable():
    """WEB_AGENT_API_URL unset: the panel says Pedro is unavailable and nothing else changes."""
    client = UnconfiguredAgentClient()

    with pytest.raises(AgentUnavailable):
        await client.list_conversations(token=TOKEN)
    with pytest.raises(AgentUnavailable):
        await client.create_conversation(token=TOKEN)
    with pytest.raises(AgentUnavailable):
        await client.get_conversation(token=TOKEN, conversation_id=CONV)
    with pytest.raises(AgentUnavailable):
        async with client.stream_message(
            token=TOKEN, conversation_id=CONV, text="q", page_context=None
        ):
            pass


async def test_model_preference_wire_format():
    from decimal import Decimal

    model = "anthropic:claude-haiku-5-5"
    calls = []

    def handler(request):
        assert request.url.path == "/pedro/model-preference"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert request.headers["x-internal-secret"] == INTERNAL_SECRET
        calls.append(request.method)
        if request.method == "PUT":
            assert json.loads(request.content) == {"model_id": None}
        return httpx.Response(
            200,
            json={
                "preferred_model_id": model if request.method == "GET" else None,
                "default_model_id": model,
                "options": [
                    {"id": model, "input_usd_per_million": "0.10", "output_usd_per_million": "0.50"}
                ],
            },
        )

    client = _client(handler)
    state = await client.get_model_preference(token=TOKEN)
    assert state.preferred_model_id == state.default_model_id == model
    assert state.options[0].input_usd_per_million == Decimal("0.10")
    assert (
        await client.set_model_preference(token=TOKEN, model_id=None)
    ).preferred_model_id is None
    assert calls == ["GET", "PUT"]
