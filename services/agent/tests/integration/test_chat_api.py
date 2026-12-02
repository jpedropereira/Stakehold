"""The chat API end to end, against the test Postgres (PD-22).

The model is scripted and portfolio is the in-package fake, so nothing here costs money or needs
another service. Responses are read whole through httpx's ASGI transport, which is enough to check
the stream's events in order. The abort path is driven through the turn driver directly, closing
its stream mid-answer the way Starlette does when the client goes away.
"""

import json
import uuid

import httpx
import pytest
from agent.api import turns
from agent.api.app import create_app
from agent.api.deps import Caller
from agent.clients.fake import FakePortfolioClient
from agent.consent.domain import Policy
from agent.models.port import ProviderUnavailable
from agent.models.scripted import HANG, ScriptedChatModel, answer, tool_step
from agent.models.types import TextDelta, ToolCall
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
def app(monkeypatch, pool, fetch, models, portfolio):
    monkeypatch.setenv("AGENT_INTERNAL_SECRET", _SECRET)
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


async def test_a_message_streams_the_run_and_records_it(
    client, headers, models, portfolio, allowed, pg_connect, signer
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
    assert got[0][1]["model"] == "anthropic:claude-sonnet-5-5"
    assert got[1][1] == {
        "type": "tool_started",
        "name": "get_holdings",
        "call_id": None,
        "preloaded": True,
    }
    assert got[3][1]["text"] == "You hold two funds."

    # The delegated token reached portfolio, as the user's own.
    assert [(path, token) for path, token, _ in portfolio.calls] == [
        ("/holdings", headers["Authorization"].removeprefix("Bearer "))
    ]

    run_id = got[0][1]["run_id"]
    status, outcome, model, adapter, prompt_hash, consent_id, page = run_row(pg_connect, run_id)
    assert (status, outcome) == ("completed", "answered")
    assert (model, adapter) == ("anthropic:claude-sonnet-5-5", "anthropic")
    assert len(prompt_hash) == 64
    assert consent_id == allowed.id
    assert page == {"route": "/risk"}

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
    assert got[0][1]["model"] == "anthropic:claude-sonnet-5-5"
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
    app, client, headers, models, allowed, user_id, signer, pg_connect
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
    detail = (await client.get(f"/conversations/{conversation_id}", headers=headers)).json()
    (only,) = detail["turns"]
    assert (only["reply"], only["incomplete"]) == ("Half an ans", True)
    # The conversation takes the next message.
    models.run(answer("Here it is."))
    assert events(await send(client, headers, conversation_id))[-1][0] == "run_completed"
