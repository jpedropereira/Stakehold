"""SSE framing of `AgentEvent`s: what web parses (docs/architecture.md, "Chat UX contract")."""

import json
from decimal import Decimal
from uuid import UUID

import pytest
from agent.api.sse import encode
from agent.models.types import Usage
from agent.runtime import events as ev
from agent.tools.base import ToolStatus

CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")


def parse(frame: bytes) -> tuple[str, dict]:
    text = frame.decode("utf-8")
    assert text.endswith("\n\n")
    lines = text[:-2].split("\n")
    assert lines[0].startswith("event: ")
    assert len(lines) == 2 and lines[1].startswith("data: ")
    return lines[0][len("event: ") :], json.loads(lines[1][len("data: ") :])


@pytest.mark.parametrize(
    ("event", "data"),
    [
        (
            ev.RunStarted(run_id=7, conversation_id=CONVERSATION, persona="pedro", model="m"),
            {"run_id": 7, "conversation_id": str(CONVERSATION), "persona": "pedro", "model": "m"},
        ),
        (ev.TextDelta(text="Two funds."), {"text": "Two funds."}),
        (
            ev.ToolStarted(name="get_holdings", call_id=None, preloaded=True),
            {"name": "get_holdings", "call_id": None, "preloaded": True},
        ),
        (
            ev.ToolFinished(name="get_risk", call_id="c1", preloaded=False, status=ToolStatus.OK),
            {"name": "get_risk", "call_id": "c1", "preloaded": False, "status": "ok"},
        ),
        (
            ev.RunCompleted(usage=Usage(10, 2, 3, 4), cost_usd=Decimal("0.000123")),
            {
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cache_read_tokens": 3,
                    "cache_write_tokens": 4,
                    "cache_write_1h_tokens": 0,
                },
                "cost_usd": "0.000123",
                "incomplete": False,
            },
        ),
        (ev.RunFailed(reason="provider_unavailable"), {"reason": "provider_unavailable"}),
        (ev.ConsentRequired(), {}),
        (ev.NoPermittedModel(policy="local_only"), {"policy": "local_only"}),
    ],
)
def test_each_event_is_one_frame_named_after_its_type(event, data):
    name, payload = parse(encode(event))

    assert name == event.type
    assert payload == {"type": event.type, **data}


def test_budget_exceeded_names_the_budget():
    _, payload = parse(encode(ev.BudgetExceeded(ev.Budget.STEPS, Usage(), Decimal("0"))))

    assert payload["budget"] == "steps"
    assert payload["cost_usd"] == "0"


def test_text_with_newlines_stays_on_one_data_line():
    name, payload = parse(encode(ev.TextDelta(text="line one\n\nline two\r\n")))

    assert payload["text"] == "line one\n\nline two\r\n"


def test_non_ascii_text_is_utf8():
    frame = encode(ev.TextDelta(text="Ações €"))

    assert parse(frame)[1]["text"] == "Ações €"


@pytest.mark.anyio
async def test_a_client_disconnect_closes_the_stream_even_while_it_is_sending():
    """Starlette cancels the response on disconnect. With the generator suspended at a `yield`
    (the response was blocked sending), only the response can close it, so the turn's `finally`
    runs at once rather than at garbage collection."""
    import anyio
    from agent.api.sse import EventStreamResponse

    closed = anyio.Event()

    async def body():
        try:
            yield b"first"
            yield b"second"
        finally:
            closed.set()

    sent = anyio.Event()

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            sent.set()
            await anyio.sleep_forever()  # the client stopped reading

    async def receive():
        await sent.wait()
        return {"type": "http.disconnect"}

    scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
    with anyio.fail_after(2):
        await EventStreamResponse(body())(scope, receive, send)
        await closed.wait()
