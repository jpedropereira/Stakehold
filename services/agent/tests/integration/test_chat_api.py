"""The chat API end to end, against the test Postgres (PD-22).

The model is scripted and portfolio is the in-package fake, so nothing here costs money or needs
another service. Responses are read whole through httpx's ASGI transport, which is enough to check
the stream's events in order. The abort path is driven through the turn driver directly, closing
its stream mid-answer the way Starlette does when the client goes away.
"""

import json
import uuid
from dataclasses import replace

import httpx
import pytest
from agent.api import turns
from agent.api.app import create_app
from agent.api.deps import Caller
from agent.clients.fake import FakePortfolioClient
from agent.consent.domain import Policy
from agent.context.labelled import LabelledContextAssembler
from agent.context.types import HistoryCut
from agent.conversations.service import ConversationService
from agent.models.port import ProviderUnavailable
from agent.models.scripted import HANG, ScriptedChatModel, answer, tool_step
from agent.models.types import (
    Message,
    ReasoningBlock,
    Role,
    TextBlock,
    TextDelta,
    ToolCall,
)
from agent.settings import load_settings
from shared.delegated_token import DelegatedTokenVerifier, JwksCache

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

_SECRET = "s3cret"  # pragma: allowlist secret
_CONSENT_TEXT = "consent-v1"


class Models:
    """The model factory create_app takes: each run gets a scripted model of its own, holding the
    scripts of that run's model calls."""

    def __init__(self) -> None:
        self.scripts: list[list] = []
        self.built: list[str] = []
        self.last: ScriptedChatModel | None = None
        self.error: Exception | None = None

    def __call__(self, entry):
        self.built.append(entry.id)
        if self.error is not None:
            raise self.error
        self.last = ScriptedChatModel(self.scripts.pop(0))
        return self.last

    def run(self, *calls) -> None:
        """Script the next run, one script per model call."""
        self.scripts.append(list(calls))


@pytest.fixture
def models():
    return Models()


@pytest.fixture
def portfolio(payloads):
    return FakePortfolioClient(holdings=payloads.holdings(), ex_post=payloads.ex_post())


@pytest.fixture
def trace_exporter(monkeypatch):
    from agent.observability.tracing import trace_provider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = trace_provider("agent", SimpleSpanProcessor(exporter))
    monkeypatch.setattr("agent.api.app.otlp_provider", lambda _project: provider)
    try:
        yield exporter
    finally:
        provider.shutdown()


@pytest.fixture
def app(monkeypatch, pool, fetch, models, portfolio, request):
    if "trace_exporter" in request.fixturenames:
        request.getfixturevalue("trace_exporter")
    monkeypatch.setenv("AGENT_INTERNAL_SECRET", _SECRET)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    if "openai_enabled" in request.fixturenames:
        monkeypatch.setenv("OPENAI_API_KEY", "synthetic-openai-key")
    monkeypatch.setenv("AGENT_AUTH_JWKS_URL", "http://auth-api:8001/.well-known/jwks.json")
    monkeypatch.setenv("AGENT_PORTFOLIO_API_URL", "http://portfolio-api:8002")
    return create_app(
        load_settings(),
        token_verifier=DelegatedTokenVerifier(JwksCache(fetch), audience="agent"),
        pool=pool,
        portfolio_client=portfolio,
        model_factory=models,
    )


@pytest.fixture
async def client(app):
    # No lifespan: the pool fixture is already open, and there's no HTTP client to close.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as c:
        yield c


@pytest.fixture
def headers(signer):
    return {"X-Internal-Secret": _SECRET, "Authorization": f"Bearer {signer.mint()}"}


@pytest.fixture
def write_headers(signer):
    """What web sends to save consent: a token that can do that and nothing else."""
    token = signer.mint(scope="consent:write", aud=["agent"])
    return {"X-Internal-Secret": _SECRET, "Authorization": f"Bearer {token}"}


@pytest.fixture
async def allowed(consent, user_id):
    """The user has opted in to cloud models."""
    return await consent.record_change(user_id, Policy.CLOUD_ALLOWED, text_version=_CONSENT_TEXT)


def events(response: httpx.Response) -> list[tuple[str, dict]]:
    """Parse an SSE body the way web does: blank-line separated frames, `event:` and `data:`."""
    assert response.headers["content-type"].startswith("text/event-stream")
    parsed = []
    for frame in response.text.split("\n\n"):
        if not frame:
            continue
        fields = dict(line.split(": ", 1) for line in frame.split("\n"))
        parsed.append((fields["event"], json.loads(fields["data"])))
    return parsed


async def new_conversation(client, headers) -> str:
    response = await client.post("/conversations", headers=headers)
    assert response.status_code == 201
    return response.json()["id"]


async def send(client, headers, conversation_id, text="How diversified am I?", **body):
    return await client.post(
        f"/conversations/{conversation_id}/messages", headers=headers, json={"text": text, **body}
    )


def run_row(pg_connect, run_id):
    with pg_connect() as conn:
        return conn.execute(
            "SELECT status, outcome, catalogue_model_id, adapter, prompt_hash, consent_change_id, "
            "page_context FROM runs WHERE id = %s",
            (run_id,),
        ).fetchone()


def message_rows(pg_connect, conversation_id):
    with pg_connect() as conn:
        return conn.execute(
            "SELECT role, run_id, incomplete FROM messages WHERE conversation_id = %s "
            "ORDER BY seq",
            (conversation_id,),
        ).fetchall()


def conversation_cut(pg_connect, conversation_id):
    with pg_connect() as conn:
        return conn.execute(
            "SELECT history_cut_seq, history_reasoning_from_seq FROM conversations WHERE id = %s",
            (conversation_id,),
        ).fetchone()


def thought(n: int) -> ReasoningBlock:
    return ReasoningBlock(
        "anthropic", {"type": "thinking", "thinking": f"step {n}", "signature": "sig" * 20}
    )


def has_reasoning(message: Message) -> bool:
    return any(isinstance(block, ReasoningBlock) for block in message.content)


def as_sent(messages) -> list[Message]:
    """Messages without the cache breakpoint, which moves to the last message of the history on
    every request: a hint to the adapter, not content the model sees."""
    return [replace(m, cache_breakpoint=False) for m in messages]


# -- conversations ------------------------------------------------------------------------------


async def test_a_conversation_is_created_listed_and_read_back(client, headers):
    created = (await client.post("/conversations", headers=headers, json={})).json()

    listed = (await client.get("/conversations", headers=headers)).json()
    detail = (await client.get(f"/conversations/{created['id']}", headers=headers)).json()

    assert created["persona"] == "pedro"
    assert [c["id"] for c in listed] == [created["id"]]
    assert detail["id"] == created["id"]
    assert detail["turns"] == []


async def test_another_user_s_conversation_is_not_found(client, headers, signer):
    conversation_id = await new_conversation(client, headers)
    other = {
        "X-Internal-Secret": _SECRET,
        "Authorization": f"Bearer {signer.mint(sub=str(uuid.uuid4()))}",
    }

    assert (await client.get(f"/conversations/{conversation_id}", headers=other)).status_code == 404
    assert (await send(client, other, conversation_id)).status_code == 404
    assert (await client.get("/conversations", headers=other)).json() == []


async def test_a_conversation_that_doesn_t_exist_is_not_found(client, headers):
    response = await send(client, headers, uuid.uuid4())

    assert response.status_code == 404
    assert response.json() == {"detail": "conversation_not_found"}


@pytest.mark.parametrize(
    "drop",
    ["X-Internal-Secret", "Authorization"],
)
async def test_every_chat_route_needs_the_secret_and_the_token(client, headers, drop):
    partial = {k: v for k, v in headers.items() if k != drop}

    assert (await client.post("/conversations", headers=partial)).status_code == 401
    assert (await client.get("/conversations", headers=partial)).status_code == 401
    assert (await client.get("/consent", headers=partial)).status_code == 401
    consent_body = {"policy": "off", "text_version": _CONSENT_TEXT}
    assert (await client.put("/consent", headers=partial, json=consent_body)).status_code == 401


async def test_a_conversation_whose_persona_is_gone_refuses_messages_and_keeps_nothing(
    client, headers, conversations, user_id, pg_connect, models
):
    # A persona this deployment no longer has, as a conversation started before it was retired.
    retired = await conversations.create_conversation(user_id, persona="retired")

    response = await send(client, headers, retired.id)

    assert response.status_code == 409
    assert response.json() == {"detail": "unknown_persona"}
    assert message_rows(pg_connect, retired.id) == []
    assert models.built == []


async def test_an_unknown_persona_is_refused(client, headers):
    response = await client.post("/conversations", headers=headers, json={"persona": "mallory"})

    assert response.status_code == 422


# -- streaming ----------------------------------------------------------------------------------


def _linked_trace(exporter, pg_connect, run_id):
    (root,) = (span for span in exporter.get_finished_spans() if span.parent is None)
    (model,) = (span for span in exporter.get_finished_spans() if span.name.startswith("chat "))
    with pg_connect() as conn:
        trace_id, call_trace_id, span_id = conn.execute(
            "SELECT runs.trace_id, model_calls.trace_id, model_calls.span_id "
            "FROM runs JOIN model_calls ON runs.id = model_calls.run_id WHERE runs.id = %s",
            (run_id,),
        ).fetchone()
    assert trace_id == call_trace_id == root.context.trace_id.to_bytes(16, "big")
    assert span_id == model.context.span_id.to_bytes(8, "big")
    return root, model


async def test_a_message_streams_the_run_and_records_it(
    client, headers, models, portfolio, allowed, pg_connect, signer, trace_exporter
):
    conversation_id = await new_conversation(client, headers)
    models.run(answer("You hold two funds."))

    response = await send(client, headers, conversation_id, page_context={"route": "/risk"})

    assert response.status_code == 200
    got = events(response)
    assert [name for name, _ in got] == [
        "run_started",
        "tool_started",
        "tool_finished",
        "text_delta",
        "run_completed",
    ]
    assert got[0][1]["model"] == "anthropic:claude-haiku-5-5"
    assert got[1][1] == {
        "type": "tool_started",
        "name": "get_holdings",
        "call_id": None,
        "preloaded": True,
    }
    assert got[3][1]["text"] == "You hold two funds."

    # The delegated token reached portfolio, as the user's own.
    assert [(path, token) for path, token, _, _ in portfolio.calls] == [
        ("/holdings", headers["Authorization"].removeprefix("Bearer "))
    ]

    run_id = got[0][1]["run_id"]
    status, outcome, model, adapter, prompt_hash, consent_id, page = run_row(pg_connect, run_id)
    assert (status, outcome) == ("completed", "answered")
    assert (model, adapter) == ("anthropic:claude-haiku-5-5", "anthropic")
    assert len(prompt_hash) == 64
    assert consent_id == allowed.id
    assert page == {"route": "/risk"}

    root, model_span = _linked_trace(trace_exporter, pg_connect, run_id)
    spans = trace_exporter.get_finished_spans()
    assert {span.name.split()[0] for span in spans} == {"invoke_agent", "chat", "execute_tool"}
    assert all(span.parent.span_id == root.context.span_id for span in spans if span is not root)
    assert model_span.context.trace_id == root.context.trace_id
    attributes = str([span.attributes for span in spans])
    for sentinel in ("How diversified am I?", "You hold two funds.", headers["Authorization"]):
        assert sentinel not in attributes
    assert "gen_ai.tool.call.result" not in attributes

    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (turn,) = detail["turns"]
    assert turn["text"] == "How diversified am I?"
    assert turn["reply"] == "You hold two funds."
    assert (turn["status"], turn["outcome"], turn["incomplete"]) == ("completed", "answered", False)


async def test_a_tool_step_is_stored_and_replayed_in_the_next_turn(
    client, headers, models, allowed, pg_connect
):
    conversation_id = await new_conversation(client, headers)
    models.run(
        tool_step(ToolCall("c1", "get_risk", {}), text="Let me check."),
        answer("Volatility is moderate."),
    )
    models.run(answer("As I said, moderate."))

    await send(client, headers, conversation_id, "How risky?")
    await send(client, headers, conversation_id, "Say again?")

    roles = [row[0] for row in message_rows(pg_connect, conversation_id)]
    assert roles == ["user", "assistant", "tool", "assistant", "user", "assistant"]
    # The second turn's model saw the first turn, tool call and result included.
    replayed = models.last.requests[0].messages
    assert any(getattr(block, "call_id", None) == "c1" for m in replayed for block in m.content)
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    assert [t["reply"] for t in detail["turns"]] == [
        "Let me check.\n\nVolatility is moderate.",
        "As I said, moderate.",
    ]


async def test_page_context_on_an_unknown_route_is_kept_as_an_unknown_page(
    client, headers, models, allowed, pg_connect
):
    conversation_id = await new_conversation(client, headers)
    models.run(answer("Hello."))

    got = events(
        await send(
            client, headers, conversation_id, page_context={"route": "/x", "params": {"a": 1}}
        )
    )

    assert run_row(pg_connect, got[0][1]["run_id"])[6] == {"route": "unknown"}


async def test_a_message_over_the_cap_is_refused_and_nothing_is_kept(
    client, headers, models, allowed, pg_connect
):
    conversation_id = await new_conversation(client, headers)

    response = await send(client, headers, conversation_id, "x" * 4001)

    assert response.status_code == 422
    assert message_rows(pg_connect, conversation_id) == []


# -- consent ------------------------------------------------------------------------------------


async def test_without_consent_the_turn_ends_with_consent_required(
    client, headers, models, portfolio, pg_connect
):
    conversation_id = await new_conversation(client, headers)

    response = await send(client, headers, conversation_id)

    assert response.status_code == 200
    assert events(response) == [("consent_required", {"type": "consent_required"})]
    assert models.built == []
    assert portfolio.calls == []
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (turn,) = detail["turns"]
    assert (turn["status"], turn["outcome"], turn["reply"]) == (
        "completed",
        "consent_required",
        None,
    )
    run = run_row(pg_connect, turn["run_id"])
    # No model, adapter, prompt or consent row: the run never got that far.
    assert run[2:6] == (None, None, None, None)


async def test_consent_switched_off_again_refuses_the_turn(
    client, headers, models, consent, user_id
):
    await consent.record_change(user_id, Policy.CLOUD_ALLOWED, text_version=_CONSENT_TEXT)
    await consent.record_change(user_id, Policy.OFF, text_version=_CONSENT_TEXT)
    conversation_id = await new_conversation(client, headers)

    got = events(await send(client, headers, conversation_id))

    assert [name for name, _ in got] == ["consent_required"]
    assert models.built == []


async def test_local_only_with_no_local_model_ends_with_no_permitted_model(
    client, headers, models, consent, user_id, pg_connect
):
    change = await consent.record_change(user_id, Policy.LOCAL_ONLY, text_version=_CONSENT_TEXT)
    conversation_id = await new_conversation(client, headers)

    got = events(await send(client, headers, conversation_id))

    assert got == [("no_permitted_model", {"type": "no_permitted_model", "policy": "local_only"})]
    assert models.built == []
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (turn,) = detail["turns"]
    assert (turn["status"], turn["outcome"]) == ("completed", "no_permitted_model")
    assert run_row(pg_connect, turn["run_id"])[5] == change.id


async def test_a_user_who_never_chose_reads_as_off(client, headers):
    response = await client.get("/consent", headers=headers)

    assert response.status_code == 200
    assert response.json() == {"policy": "off", "text_version": None, "set_at": None}


@pytest.mark.parametrize("policy", ["off", "local_only", "cloud_allowed"])
async def test_a_consent_choice_is_saved_and_read_back(
    client, headers, write_headers, consent, user_id, policy
):
    saved = await client.put(
        "/consent", headers=write_headers, json={"policy": policy, "text_version": _CONSENT_TEXT}
    )
    read = await client.get("/consent", headers=headers)

    assert saved.status_code == 200
    assert saved.json()["policy"] == policy
    assert saved.json()["text_version"] == _CONSENT_TEXT
    assert saved.json()["set_at"] is not None
    assert read.json() == saved.json()
    assert (await consent.current_policy(user_id)) == Policy(policy)


async def test_the_latest_consent_choice_is_the_one_in_force(client, headers, write_headers):
    for policy in ("cloud_allowed", "off"):
        await client.put(
            "/consent",
            headers=write_headers,
            json={"policy": policy, "text_version": _CONSENT_TEXT},
        )

    assert (await client.get("/consent", headers=headers)).json()["policy"] == "off"


async def test_consent_set_through_the_api_lets_a_turn_run(client, headers, write_headers, models):
    await client.put(
        "/consent",
        headers=write_headers,
        json={"policy": "cloud_allowed", "text_version": _CONSENT_TEXT},
    )
    conversation_id = await new_conversation(client, headers)
    models.run(answer("You hold two funds."))

    got = events(await send(client, headers, conversation_id))

    assert got[0][0] == "run_started"
    assert got[-1][0] == "run_completed"


async def test_one_user_s_consent_is_not_another_s(client, headers, write_headers, signer):
    other = {
        "X-Internal-Secret": _SECRET,
        "Authorization": f"Bearer {signer.mint(sub=str(uuid.uuid4()))}",
    }
    await client.put(
        "/consent",
        headers=write_headers,
        json={"policy": "cloud_allowed", "text_version": _CONSENT_TEXT},
    )

    assert (await client.get("/consent", headers=other)).json()["policy"] == "off"


async def test_the_chat_token_cannot_change_consent(client, headers, consent, user_id):
    body = {"policy": "cloud_allowed", "text_version": _CONSENT_TEXT}

    response = await client.put("/consent", headers=headers, json=body)

    assert response.status_code == 401
    assert (await consent.current(user_id)) is None


async def test_the_consent_token_cannot_read_or_chat(client, write_headers):
    assert (await client.get("/consent", headers=write_headers)).status_code == 401
    assert (await client.get("/conversations", headers=write_headers)).status_code == 401
    assert (await client.post("/conversations", headers=write_headers)).status_code == 401


async def test_saving_consent_needs_the_internal_secret_too(client, write_headers):
    partial = {k: v for k, v in write_headers.items() if k != "X-Internal-Secret"}
    body = {"policy": "off", "text_version": _CONSENT_TEXT}

    assert (await client.put("/consent", headers=partial, json=body)).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"policy": "everything", "text_version": _CONSENT_TEXT},
        {"policy": "off", "text_version": ""},
        {"policy": "off"},
        {"policy": "off", "text_version": _CONSENT_TEXT, "user_id": str(uuid.uuid4())},
    ],
)
async def test_a_bad_consent_body_is_refused_and_nothing_is_saved(
    client, write_headers, consent, user_id, body
):
    response = await client.put("/consent", headers=write_headers, json=body)

    assert response.status_code == 422
    assert (await consent.current(user_id)) is None


# -- one run per conversation -------------------------------------------------------------------


async def test_a_second_message_while_a_run_is_going_is_refused(
    client, headers, models, allowed, conversations, user_id, pg_connect
):
    conversation_id = await new_conversation(client, headers)
    # A run still streaming, as another request would have left it.
    await conversations.start_run(user_id, uuid.UUID(conversation_id), user_message="First")

    response = await send(client, headers, conversation_id, "Second")

    assert response.status_code == 409
    assert response.json() == {"detail": "run_active"}
    assert models.built == []
    # Nothing of the refused message is kept.
    assert [row[0] for row in message_rows(pg_connect, conversation_id)] == ["user"]


async def test_other_conversations_aren_t_blocked_by_a_running_run(
    client, headers, models, allowed, conversations, user_id
):
    busy = await new_conversation(client, headers)
    await conversations.start_run(user_id, uuid.UUID(busy), user_message="First")
    free = await new_conversation(client, headers)
    models.run(answer("Hello."))

    response = await send(client, headers, free)

    assert response.status_code == 200
    assert events(response)[-1][0] == "run_completed"


# -- failures -----------------------------------------------------------------------------------


async def test_a_failed_run_leaves_a_visible_record_and_the_conversation_usable(
    client, headers, models, allowed
):
    conversation_id = await new_conversation(client, headers)
    models.run([ProviderUnavailable("overloaded_error", 529)])
    models.run(answer("Back now."))

    got = events(await send(client, headers, conversation_id, "First"))

    assert got[-1] == ("run_failed", {"type": "run_failed", "reason": "provider_unavailable"})
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (turn,) = detail["turns"]
    assert turn["text"] == "First"
    assert (turn["status"], turn["outcome"], turn["reply"]) == (
        "failed",
        "provider_unavailable",
        None,
    )

    # The next message runs normally.
    again = events(await send(client, headers, conversation_id, "Second"))
    assert again[-1][0] == "run_completed"
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    assert [t["status"] for t in detail["turns"]] == ["failed", "completed"]


async def test_text_streamed_before_a_failure_is_kept_as_incomplete(
    client, headers, models, allowed
):
    conversation_id = await new_conversation(client, headers)
    models.run([TextDelta("Your portfolio is"), RuntimeError("boom")])

    got = events(await send(client, headers, conversation_id))

    assert got[-1] == ("run_failed", {"type": "run_failed", "reason": "error:RuntimeError"})
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (turn,) = detail["turns"]
    assert (turn["reply"], turn["incomplete"]) == ("Your portfolio is", True)
    assert (turn["status"], turn["outcome"]) == ("failed", "error:RuntimeError")


async def test_a_model_that_can_t_be_built_ends_the_run_failed_after_run_started(
    client, headers, models, allowed, pg_connect
):
    conversation_id = await new_conversation(client, headers)
    models.error = RuntimeError("misconfigured adapter")

    got = events(await send(client, headers, conversation_id))

    # Every run starts with run_started, even one that fails before the runner exists.
    assert [name for name, _ in got] == ["run_started", "run_failed"]
    assert got[0][1]["model"] == "anthropic:claude-haiku-5-5"
    assert got[1][1]["reason"] == "error:RuntimeError"
    assert run_row(pg_connect, got[0][1]["run_id"])[:2] == ("failed", "error:RuntimeError")


async def test_a_turn_abandoned_before_its_stream_starts_is_closed_as_aborted(
    app, client, headers, models, allowed, user_id, signer, pg_connect
):
    """What the response does when the client goes away before the first frame: the generator
    never ran, so `abandon` closes the run instead."""
    conversation_id = await new_conversation(client, headers)
    caller = Caller(user_id=user_id, token=signer.mint())

    turn = await turns.prepare(
        app.state.chat, caller, uuid.UUID(conversation_id), text="Hello?", page_context=None
    )
    await turn.abandon()
    await turn.abandon()  # closing twice is harmless

    assert run_row(pg_connect, turn.run_id)[:2] == ("failed", "aborted")
    assert models.built == []
    models.run(answer("Here it is."))
    assert events(await send(client, headers, conversation_id))[-1][0] == "run_completed"


async def test_a_client_that_goes_away_leaves_an_aborted_run_with_its_partial_text(
    app, client, headers, models, allowed, user_id, signer, pg_connect, trace_exporter
):
    conversation_id = await new_conversation(client, headers)
    models.run([TextDelta("Half an ans"), HANG])
    caller = Caller(user_id=user_id, token=signer.mint())

    turn = await turns.prepare(
        app.state.chat, caller, uuid.UUID(conversation_id), text="Hello?", page_context=None
    )
    stream = turn.stream()
    async for frame in stream:
        if b"text_delta" in frame:
            break
    await stream.aclose()

    status, outcome, *_ = run_row(pg_connect, turn.run_id)
    assert (status, outcome) == ("failed", "aborted")
    _linked_trace(trace_exporter, pg_connect, turn.run_id)
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (only,) = detail["turns"]
    assert (only["reply"], only["incomplete"]) == ("Half an ans", True)
    # The conversation takes the next message.
    models.run(answer("Here it is."))
    assert events(await send(client, headers, conversation_id))[-1][0] == "run_completed"


# -- history replay (PD-32, PD-35) ---------------------------------------------------------------


async def test_a_cut_is_stored_and_the_next_turn_appends_to_it(
    client, headers, models, allowed, pg_connect, monkeypatch
):
    # A budget a few turns fill, so the history overflows within the loop below.
    monkeypatch.setattr(turns, "HISTORY_BUDGET_TOKENS", 1_000)
    conversation_id = await new_conversation(client, headers)

    requests = []
    for n in range(1, 9):
        models.run([thought(n), *answer(f"Answer {n}. " + "x" * 800)])
        await send(client, headers, conversation_id, f"Question {n}?")
        requests.append(models.last.requests[0].messages)
        if conversation_cut(pg_connect, conversation_id) != (None, None):
            break
    cut_seq, reasoning_from_seq = conversation_cut(pg_connect, conversation_id)
    assert cut_seq is not None, "the history never overflowed: the budget is too large"
    assert n >= 3, "the cut should keep earlier turns, so their reasoning has something to drop"
    # Each turn stores its message and one answer, so turn n's message is at seq 2(n - 1).
    assert reasoning_from_seq == 2 * (n - 1)

    # The turn that cut replayed the turns it kept without their reasoning.
    cutting = requests[-1]
    kept = cutting[:-1]
    assert kept and not any(has_reasoning(m) for m in kept)

    models.run([thought(n + 1), *answer("Next.")])
    await send(client, headers, conversation_id, "And then?")
    following = models.last.requests[0].messages

    # Appended to the stored cut rather than cut again.
    assert conversation_cut(pg_connect, conversation_id) == (cut_seq, reasoning_from_seq)
    # Append-only: the request that cut, then its answer, then this turn's message.
    assert as_sent(following[: len(cutting)]) == as_sent(cutting)
    answer_to_cut = following[len(cutting)]
    assert answer_to_cut.content[0] == thought(n)  # the cutting turn keeps its own reasoning
    assert len(following) == len(cutting) + 2


async def test_a_replayed_message_carries_the_page_context_it_was_sent_with(
    client, headers, models, allowed
):
    conversation_id = await new_conversation(client, headers)
    # Keys in an order jsonb (runs.page_context) doesn't keep: it hands them back shortest first.
    page = {
        "route": "/labs",
        "params": {"window": 252, "as_of": "2026-12-01"},
        "mix": {"VWCE": 0.6, "AGGH": 0.4},
    }
    models.run(answer("A balanced mix."))
    await send(client, headers, conversation_id, "Is this mix sensible?", page_context=page)
    first = models.last.requests[0].messages
    models.run(answer("Yes."))
    await send(client, headers, conversation_id, "Sure?")
    second = models.last.requests[0].messages

    # The first turn's message, page context included, goes back as the model first saw it.
    assert as_sent(second[:1]) == as_sent(first)
    assert '"page_context"' in second[0].content[-2].text


def preloads_shown(messages) -> list[dict]:
    """Each preloaded result envelope the request's user messages carry."""
    found = []
    for message in messages:
        if message.role is not Role.USER:
            continue
        for block in message.content:
            if isinstance(block, TextBlock) and '"preloaded":true' in block.text:
                found.append(json.loads(block.text))
    return found


async def test_holdings_that_change_between_turns_never_change_a_message_before_reasoning(
    client, headers, models, portfolio, payloads, allowed, pg_connect
):
    conversation_id = await new_conversation(client, headers)
    requests = []
    for n in (1, 2):
        models.run([thought(n), *answer(f"Answer {n}.")])
        await send(client, headers, conversation_id, f"Question {n}?")
        requests.append(models.last.requests[0].messages)
    # A trading day later: new prices, so new market values and a new price date.
    moved = payloads.holdings(
        totals={
            "price_date": "2026-11-30",
            "market_value_eur": "1250.00",
            "cost_basis_eur": "1000.00",
            "dividends_received_eur": "12.34",
            "total_return_eur": "262.34",
            "total_return_pct": "0.2623",
        }
    )
    portfolio.set_holdings(moved)
    models.run([thought(3), *answer("Answer 3.")])
    await send(client, headers, conversation_id, "Question 3?")
    requests.append(models.last.requests[0].messages)

    first, second, third = requests
    # Append-only, every message before the reasoning replayed as first sent.
    assert as_sent(second[: len(first)]) == as_sent(first)
    assert as_sent(third[: len(second)]) == as_sent(second)
    assert all(has_reasoning(m) for m in third if m.role is Role.ASSISTANT)
    # Unchanged holdings went once; the changed ones go with the message that came after.
    assert len(preloads_shown(second)) == 1
    old, new = preloads_shown(third)
    assert new["content"]["totals"]["price_date"] == "2026-11-30"
    assert old["content"]["totals"]["price_date"] == "2026-11-27"
    with pg_connect() as conn:
        stored = conn.execute(
            "SELECT preloaded IS NOT NULL FROM runs WHERE conversation_id = %s ORDER BY id",
            (conversation_id,),
        ).fetchall()
    assert [row[0] for row in stored] == [True, False, True]


async def test_a_cut_that_can_t_be_stored_fails_the_turn_before_any_model_call(
    client, headers, models, allowed, pg_connect, monkeypatch
):
    conversation_id = await new_conversation(client, headers)
    models.run(answer("Hello."))
    await send(client, headers, conversation_id, "Hi.")

    async def unavailable(self, *args, **kwargs):
        raise RuntimeError("database gone")

    monkeypatch.setattr(
        LabelledContextAssembler,
        "history_cut",
        lambda self, turn: HistoryCut(cut_seq=0, reasoning_from_seq=2),
    )
    monkeypatch.setattr(ConversationService, "set_history_cut", unavailable)
    models.run(answer("Never sent."))

    got = events(await send(client, headers, conversation_id, "Again?"))

    assert [name for name, _ in got] == ["run_started", "run_failed"]
    assert run_row(pg_connect, got[0][1]["run_id"])[:2] == ("failed", "error:RuntimeError")
    # The run never reached the model: replaying without the stored cut would let the next turn
    # send back reasoning this one dropped.
    assert models.last.requests == []


@pytest.mark.parametrize("endpoint", [None, "http://127.0.0.1:0"])
async def test_usage_survives_without_a_working_trace_backend(
    app, client, headers, models, allowed, pg_connect, monkeypatch, endpoint, capsys
):
    from dataclasses import replace

    import anyio
    from agent.cli import main
    from agent.observability.tracing import otlp_provider
    from opentelemetry.trace import NoOpTracer

    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    if endpoint is None:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    else:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "0.1")
    provider = otlp_provider("agent")
    tracer = NoOpTracer() if provider is None else provider.get_tracer("agent.runtime")
    app.state.chat = replace(app.state.chat, tracer=tracer)
    try:
        conversation_id = await new_conversation(client, headers)
        models.run(answer("Scripted response."))
        response = await send(client, headers, conversation_id)
        started, *_, completed = events(response)
        assert completed[0] == "run_completed"
    finally:
        if provider is not None:
            await anyio.to_thread.run_sync(provider.shutdown)

    run_id = started[1]["run_id"]
    with pg_connect() as conn:
        (trace_id,) = conn.execute("SELECT trace_id FROM runs WHERE id = %s", (run_id,)).fetchone()
    assert (trace_id is None) == (endpoint is None)
    capsys.readouterr()
    assert main(["usage", "--by", "run", "--format", "csv"]) == 0
    assert f"\n{run_id},1,1,0," in capsys.readouterr().out


_PREFERENCE_PATH = "/pedro/model-preference"
_HAIKU = "anthropic:claude-haiku-5-5"
_SONNET = "anthropic:claude-sonnet-5-5"
_OPUS = "anthropic:claude-opus-5-5"


@pytest.fixture
def model_write_headers(signer):
    token = signer.mint(scope="model_preference:write", aud=["agent"])
    return {"X-Internal-Secret": _SECRET, "Authorization": f"Bearer {token}"}


async def test_model_choices_apply_to_the_next_turn_in_the_same_conversation(
    client, headers, model_write_headers, allowed, models, pg_connect, caplog
):
    caplog.set_level("INFO", logger="agent.runtime")
    conversation_id = await new_conversation(client, headers)
    state = (await client.get(_PREFERENCE_PATH, headers=headers)).json()
    assert state["preferred_model_id"] is None
    assert state["default_model_id"] == _HAIKU
    assert [option["id"] for option in state["options"]] == [_HAIKU, _SONNET, _OPUS]

    for preference, expected in [
        (None, _HAIKU),
        (_SONNET, _SONNET),
        (_OPUS, _OPUS),
        (None, _HAIKU),
    ]:
        response = await client.put(
            _PREFERENCE_PATH, headers=model_write_headers, json={"model_id": preference}
        )
        assert response.status_code == 200
        assert response.json()["preferred_model_id"] == preference
        models.run([thought(1), *answer("Pedro answered.")])
        streamed = events(await send(client, headers, conversation_id))
        assert streamed[0][1]["model"] == expected
        assert streamed[-1][0] == "run_completed"
        run_id = streamed[0][1]["run_id"]
        assert run_row(pg_connect, run_id)[2] == expected
        assert any(
            message.startswith(f"run_started run={run_id} ") and f"model={expected} " in message
            for message in caplog.messages
        )
        if preference is not None:
            assert any(has_reasoning(message) for message in models.last.requests[0].messages)
            assert any(
                "Pedro answered." in getattr(block, "text", "")
                for message in models.last.requests[0].messages
                for block in message.content
            )


async def test_preference_has_its_own_scope_and_is_per_user(
    client, headers, write_headers, model_write_headers, signer
):
    for rejected_headers in (headers, write_headers, {}):
        response = await client.put(
            _PREFERENCE_PATH, headers=rejected_headers, json={"model_id": _OPUS}
        )
        assert response.status_code == 401
    consent = {"policy": "cloud_allowed", "text_version": _CONSENT_TEXT}
    assert (
        await client.put("/consent", headers=model_write_headers, json=consent)
    ).status_code == 401
    for invalid in ({}, {"model_id": "anthropic:retired"}, {"model_id": None, "user_id": "x"}):
        assert (
            await client.put(_PREFERENCE_PATH, headers=model_write_headers, json=invalid)
        ).status_code == 422
    saved = await client.put(
        _PREFERENCE_PATH, headers=model_write_headers, json={"model_id": _OPUS}
    )
    assert saved.status_code == 200
    other = {**headers, "Authorization": f"Bearer {signer.mint(sub=str(uuid.uuid4()))}"}
    assert (await client.get(_PREFERENCE_PATH, headers=other)).json()["preferred_model_id"] is None
    assert (await client.get("/consent", headers=headers)).json()["policy"] == "off"
    assert (await client.put("/consent", headers=write_headers, json=consent)).status_code == 200
    consent["policy"] = "off"
    assert (await client.put("/consent", headers=write_headers, json=consent)).status_code == 200
    conversation_id = await new_conversation(client, headers)
    assert events(await send(client, headers, conversation_id))[0][0] == "consent_required"
    assert (await client.get(_PREFERENCE_PATH, headers=headers)).json()[
        "preferred_model_id"
    ] == _OPUS


async def test_reply_language_is_scoped_and_changes_the_next_run(
    client, headers, write_headers, signer, models, allowed, pg_connect
):
    path = "/settings/reply-language"
    portuguese = {"reply_language": "pt"}
    english = {"reply_language": "en"}
    token = signer.mint(scope="preferences:write", aud=["agent"])
    preferences_headers = {**headers, "Authorization": f"Bearer {token}"}
    assert (await client.get(path, headers=headers)).json() == english
    assert (await client.put(path, headers=headers, json=portuguese)).status_code == 401
    assert (await client.put(path, headers=write_headers, json=portuguese)).status_code == 401
    assert (await client.get("/consent", headers=preferences_headers)).status_code == 401
    assert (
        await client.put(path, headers=preferences_headers, json={"reply_language": "fr"})
    ).status_code == 422

    conversation_id = await new_conversation(client, headers)
    models.run(answer("English answer."))
    assert (await send(client, headers, conversation_id)).status_code == 200
    assert models.last.requests[0].system[1].text == "Reply language: English."

    assert (
        await client.put(path, headers=preferences_headers, json=portuguese)
    ).json() == portuguese
    assert (await client.get(path, headers=headers)).json() == portuguese
    other_token = signer.mint(sub=str(uuid.uuid4()))
    other_headers = {**headers, "Authorization": f"Bearer {other_token}"}
    assert (await client.get(path, headers=other_headers)).json() == english

    models.run(tool_step(ToolCall("risk", "get_risk", {})), answer("Resposta em português."))
    assert (
        await send(client, headers, conversation_id, text="What is my risk?")
    ).status_code == 200
    assert len(models.last.requests) == 2
    for request in models.last.requests:
        assert request.system[1].text.startswith("Reply language: Portuguese")
    with pg_connect() as conn:
        assert conn.execute(
            "SELECT reply_language FROM runs WHERE conversation_id = %s ORDER BY id",
            (conversation_id,),
        ).fetchall() == [("en",), ("pt",)]


@pytest.fixture
def openai_enabled():
    return True


_OPENAI_MODELS = ("openai:gpt-6-luna", "openai:gpt-6.1-terra", "openai:gpt-6.2-sol")


async def test_implicit_model_tracks_consent_on_each_turn(
    client, headers, write_headers, models, openai_enabled
):
    conversation_id = await new_conversation(client, headers)
    luna = _OPENAI_MODELS[0]
    for version, expected in (("consent-v1", _HAIKU), ("consent-v2", luna), ("consent-v1", _HAIKU)):
        await client.put(
            "/consent",
            headers=write_headers,
            json={"policy": "cloud_allowed", "text_version": version},
        )
        state = (await client.get(_PREFERENCE_PATH, headers=headers)).json()
        assert state["preferred_model_id"] is None
        assert state["default_model_id"] == expected
        models.run(answer("Pedro answered."))
        assert events(await send(client, headers, conversation_id))[0][1]["model"] == expected
    assert models.built == [_HAIKU, luna, _HAIKU]


async def test_openai_choices_require_new_consent_and_route_next_turn(
    client, headers, model_write_headers, write_headers, allowed, models, openai_enabled, pg_connect
):
    state = (await client.get(_PREFERENCE_PATH, headers=headers)).json()
    assert [option["id"] for option in state["options"]] == [
        _HAIKU,
        _SONNET,
        _OPUS,
        *_OPENAI_MODELS,
    ]
    conversation_id = await new_conversation(client, headers)
    response = await client.put(
        _PREFERENCE_PATH, headers=model_write_headers, json={"model_id": _OPENAI_MODELS[0]}
    )
    assert response.status_code == 200
    assert events(await send(client, headers, conversation_id))[0][0] == "provider_consent_required"
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    assert detail["turns"][-1]["outcome"] == "provider_consent_required"
    assert models.built == []
    await client.put(
        "/consent",
        headers=write_headers,
        json={"policy": "cloud_allowed", "text_version": "consent-v2"},
    )
    luna = _OPENAI_MODELS[0]
    state = (await client.get(_PREFERENCE_PATH, headers=headers)).json()
    assert state["default_model_id"] == luna
    for choice in (*_OPENAI_MODELS, _SONNET, _HAIKU, None):
        response = await client.put(
            _PREFERENCE_PATH, headers=model_write_headers, json={"model_id": choice}
        )
        assert response.status_code == 200
        assert response.json()["default_model_id"] == luna
        assert response.json()["preferred_model_id"] == choice
        models.run(answer("Pedro answered."))
        streamed = events(await send(client, headers, conversation_id))
        assert streamed[0][1]["model"] == (choice or luna)
        assert streamed[-1][0] == "run_completed"
        assert run_row(pg_connect, streamed[0][1]["run_id"])[2] == (choice or luna)
    assert models.built == [*_OPENAI_MODELS, _SONNET, _HAIKU, luna]
    await client.put(
        _PREFERENCE_PATH, headers=model_write_headers, json={"model_id": _OPENAI_MODELS[0]}
    )
    for policy, outcome in (("off", "consent_required"), ("local_only", "no_permitted_model")):
        await client.put(
            "/consent", headers=write_headers, json={"policy": policy, "text_version": "consent-v2"}
        )
        assert events(await send(client, headers, conversation_id))[0][0] == outcome
        assert models.built == [*_OPENAI_MODELS, _SONNET, _HAIKU, luna]


@pytest.mark.parametrize(
    ("policy", "outcome"),
    [
        ("off", "consent_required"),
        ("local_only", "no_permitted_model"),
        ("cloud_allowed", "model_unavailable"),
    ],
)
async def test_saved_openai_model_without_key_does_not_run(
    client,
    app,
    headers,
    model_write_headers,
    write_headers,
    models,
    user_id,
    policy,
    outcome,
):
    model_id = _OPENAI_MODELS[0]
    await app.state.chat.model_preferences.save(user_id, model_id)
    state = (await client.get(_PREFERENCE_PATH, headers=headers)).json()
    assert state["preferred_model_id"] == model_id
    assert model_id not in {option["id"] for option in state["options"]}
    response = await client.put(
        _PREFERENCE_PATH, headers=model_write_headers, json={"model_id": model_id}
    )
    assert response.status_code == 422
    await client.put(
        "/consent", headers=write_headers, json={"policy": policy, "text_version": "consent-v2"}
    )
    conversation_id = await new_conversation(client, headers)
    assert events(await send(client, headers, conversation_id))[0][0] == outcome
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    assert detail["turns"][-1]["outcome"] == outcome
    assert models.built == []


@pytest.mark.parametrize("next_model", ["openai:gpt-6-luna", "openai:gpt-6.1-terra", _HAIKU])
async def test_openai_original_items_do_not_cause_a_premature_history_cut(
    client,
    headers,
    model_write_headers,
    write_headers,
    models,
    openai_enabled,
    pg_connect,
    next_model,
):
    model_id = "openai:gpt-6-luna"
    await client.put(
        "/consent",
        headers=write_headers,
        json={"policy": "cloud_allowed", "text_version": "consent-v2"},
    )
    await client.put(_PREFERENCE_PATH, headers=model_write_headers, json={"model_id": model_id})
    conversation_id = await new_conversation(client, headers)
    text = "Portfolio commentary. " * 2400
    original = ReasoningBlock(
        "openai",
        {
            "model": "gpt-6-luna",
            "item": {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            },
        },
    )
    # The adapter's completed output item follows its normalized text.
    scripted = answer(text)
    models.run([scripted[0], original, *scripted[1:]])
    assert (
        events(await send(client, headers, conversation_id, "Keep this context."))[-1][0]
        == "run_completed"
    )
    await client.put(_PREFERENCE_PATH, headers=model_write_headers, json={"model_id": next_model})
    models.run(answer("Follow-up."))
    assert (
        events(await send(client, headers, conversation_id, "What did you say?"))[-1][0]
        == "run_completed"
    )
    assert conversation_cut(pg_connect, conversation_id) == (None, None)
    assert any(
        block == TextBlock(text)
        for message in models.last.requests[0].messages
        for block in message.content
    )
