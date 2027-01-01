"""Pedro's chat panel and /pedro page (chat-ui.md; PD-25).

Its own minimal fakes, like test_glossary_page.py: only what these routes touch. The agent fake
records every call and replays scripted events, so the routes' behaviour is checked against
agent's contract without a running agent.
"""

import re
import threading
import time
from contextlib import asynccontextmanager

import anyio
import pytest
from fastapi.testclient import TestClient
from web import settings as settings_module
from web.agent_client.base import (
    BudgetExceeded,
    ConsentRequired,
    ConsentState,
    Conversation,
    ConversationDetail,
    RunCompleted,
    RunFailed,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
    Turn,
)
from web.agent_client.errors import (
    AgentUnavailable,
    ConversationNotFound,
    RunActive,
    StreamInterrupted,
)
from web.api import pedro
from web.api.app import create_app
from web.api.deps import get_agent_client, get_auth_client, get_portfolio_client
from web.auth_client.base import AuthResult, AuthUser
from web.auth_client.errors import AuthUnavailable, SessionInvalid
from web.portfolio_client.errors import PortfolioUnavailable
from web.settings import Settings

SESSION_COOKIE = "stakehold_session=tok; Path=/; HttpOnly; SameSite=lax"
CONV = "6f1c1d1e-0000-4000-8000-000000000001"
NEW_CONV = "6f1c1d1e-0000-4000-8000-000000000002"
SSE = {"Accept": "text/event-stream"}


class FakeAuthClient:
    def __init__(self):
        self.validate_result: AuthResult | None = None
        self.delegate_error: Exception | None = None
        self.delegated_with: list[str] = []

    async def validate_session(self, *, cookie_header):
        if self.validate_result is None:
            raise SessionInvalid("no session")
        return self.validate_result

    async def delegate_token(self, *, cookie_header):
        self.delegated_with.append(cookie_header)
        if self.delegate_error is not None:
            raise self.delegate_error
        return "jwt-abc"


class FakePortfolioClient:
    def __init__(self):
        self.tickers_error: Exception | None = None

    async def list_tickers(self):
        if self.tickers_error is not None:
            raise self.tickers_error
        return ["VWCE.DE", "AAPL"]


class FakeAgentClient:
    """Scripted: `events` is what a message streams, `turns` what the latest conversation
    holds. Each `*_error` is raised by that call; `stream_errors` are raised by successive
    stream_message calls, one per call, before any event."""

    def __init__(self):
        self.conversations: list[Conversation] = []
        self.turns: list[Turn] = []
        self.events: list = [RunStarted(1), TextDelta("Hello"), RunCompleted()]
        self.interrupt_after_events = False
        self.list_error: Exception | None = None
        self.get_error: Exception | None = None
        self.create_error: Exception | None = None
        self.policy = "cloud_allowed"
        self.consent_error: Exception | None = None
        self.stream_errors: list[Exception] = []
        self.gate: threading.Event | None = None
        self.calls: list[tuple] = []
        self.stream_closed = False

    async def list_conversations(self, *, token):
        self.calls.append(("list", token))
        if self.list_error is not None:
            raise self.list_error
        return list(self.conversations)

    async def get_conversation(self, *, token, conversation_id):
        self.calls.append(("get", conversation_id))
        if self.get_error is not None:
            raise self.get_error
        return ConversationDetail(id=conversation_id, turns=tuple(self.turns))

    async def create_conversation(self, *, token):
        self.calls.append(("create", token))
        if self.create_error is not None:
            raise self.create_error
        conversation = Conversation(id=NEW_CONV)
        self.conversations.insert(0, conversation)
        return conversation

    async def get_consent(self, *, token):
        self.calls.append(("consent", token))
        if self.consent_error is not None:
            raise self.consent_error
        return ConsentState(policy=self.policy, text_version=None, set_at=None)

    @asynccontextmanager
    async def stream_message(self, *, token, conversation_id, text, page_context):
        self.calls.append(("stream", token, conversation_id, text, page_context))
        if self.stream_errors:
            raise self.stream_errors.pop(0)

        async def events():
            for index, event in enumerate(self.events):
                if index == 1 and self.gate is not None:
                    # Hold the rest until the test has read the first event.
                    while not self.gate.is_set():
                        await anyio.sleep(0.01)
                yield event
            if self.interrupt_after_events:
                raise StreamInterrupted("dropped")

        try:
            yield events()
        finally:
            self.stream_closed = True


class UnusableAgentClient:
    def __getattr__(self, name):
        raise AssertionError(f"a page view called agent ({name})")


def _settings() -> Settings:
    return Settings(
        auth_api_url="http://auth.internal",
        internal_secret="test-secret",  # pragma: allowlist secret
        portfolio_api_url="http://portfolio.internal",
        portfolio_internal_secret="test-portfolio-secret",  # pragma: allowlist secret
        brand_dir=settings_module._DEFAULT_BRAND_DIR,
        cookie_secure=False,
        api_host="127.0.0.1",
        api_port=8000,
        http_timeout_seconds=5.0,
    )


@pytest.fixture
def fakes():
    return FakeAuthClient(), FakeAgentClient(), FakePortfolioClient()


@pytest.fixture
def client(fakes):
    auth, agent, portfolio = fakes
    app = create_app(_settings())
    app.dependency_overrides[get_auth_client] = lambda: auth
    app.dependency_overrides[get_agent_client] = lambda: agent
    app.dependency_overrides[get_portfolio_client] = lambda: portfolio
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def logged_in(client, fakes):
    auth, _, _ = fakes
    user = AuthUser(user_id="u1", email="ann@example.com", display_name="Ann")
    auth.validate_result = AuthResult(user=user, set_cookie=SESSION_COOKIE)
    client.cookies.set("stakehold_session", "tok")
    return client


def _csrf(test_client) -> str:
    test_client.get("/pedro")
    return test_client.cookies["stakehold_csrf"]


def _post(test_client, headers=None, **form):
    data = {"csrf_token": _csrf(test_client), "from": "/risk", "page": "/risk", **form}
    return test_client.post(
        "/pedro/messages", data=data, headers=headers or {}, follow_redirects=False
    )


def _sse(text: str) -> list[tuple[str, str]]:
    """(event, data) for each frame of an SSE body, data lines joined."""
    frames = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        lines = block.split("\n")
        event = lines[0].removeprefix("event: ")
        data = "\n".join(line.removeprefix("data: ") for line in lines[1:])
        frames.append((event, data))
    return frames


def _names(frames) -> list[str]:
    return [name for name, _ in frames]


def _data(frames, name) -> list[str]:
    return [data for event, data in frames if event == name]


def _turn(text="How has my portfolio done?", reply="Up **4.1%**.", **kw) -> Turn:
    values = {"status": "completed", "outcome": "answered", "incomplete": False}
    values.update(kw)
    return Turn(text=text, reply=reply, **values)


# --- the app shell ---------------------------------------------------------------------------


def test_a_logged_in_page_has_the_ask_pedro_link_and_a_closed_panel(logged_in):
    html = logged_in.get("/glossary?x=1").text

    link = re.search(r"<a [^>]*data-pedro-toggle[^>]*>", html).group(0)
    assert 'href="/pedro?from=/glossary%3Fx%3D1"' in link
    assert 'aria-controls="pedro-panel"' in link and 'aria-expanded="false"' in link
    aside = re.search(r'<aside id="pedro-panel"[^>]*>', html).group(0)
    assert " hidden" in aside
    assert 'aria-label="Pedro"' in aside
    assert 'hx-get="/pedro/panel?page=/glossary%3Fx%3D1"' in aside
    assert 'hx-trigger="pedro-open"' in aside  # not "once": reopening retries a failed load
    assert "<body>" in html


def test_the_panel_can_be_closed_and_retried_before_its_body_has_loaded(logged_in):
    """The body's own close button comes with the load, so a load that fails or hangs needs
    one that's already there: on a phone the panel covers the page."""
    html = logged_in.get("/glossary").text
    aside = html[html.index('<aside id="pedro-panel"') : html.index("</aside>")]

    assert 'aria-label="Close Pedro"' in aside
    failed = aside[aside.index("data-pedro-load-failed") :]
    assert "Couldn't load Pedro." in failed and "data-pedro-reload" in failed
    assert re.search(r"<template data-pedro-load-failed>", aside)


def test_the_open_cookie_renders_the_panel_open_and_loading(logged_in):
    logged_in.cookies.set("stakehold_pedro", "open")

    html = logged_in.get("/glossary").text

    aside = re.search(r'<aside id="pedro-panel"[^>]*>', html).group(0)
    assert " hidden" not in aside
    assert 'hx-trigger="load, pedro-open"' in aside
    # The docked layout hangs off this class, so it has to be in the first paint too.
    assert '<body class="pedro-open">' in html
    assert 'aria-expanded="true"' in re.search(r"<a [^>]*data-pedro-toggle[^>]*>", html).group(0)


def test_the_open_cookie_leaves_pages_without_a_panel_alone(client, logged_in, fakes):
    auth, _, _ = fakes
    logged_in.cookies.set("stakehold_pedro", "open")

    assert "<body>" in logged_in.get("/pedro").text
    auth.validate_result = None
    assert "<body>" in client.get("/login").text


def test_a_page_view_never_calls_agent(client, fakes):
    """The panel's body loads lazily (GET /pedro/panel), so agent being slow or down costs a
    page nothing (agent's contract)."""
    auth, _, _ = fakes
    client.app.dependency_overrides[get_agent_client] = UnusableAgentClient
    auth.validate_result = AuthResult(
        user=AuthUser(user_id="u1", email="a@example.com", display_name="Ann"),
        set_cookie=SESSION_COOKIE,
    )
    client.cookies.set("stakehold_session", "tok")
    client.cookies.set("stakehold_pedro", "open")

    assert client.get("/glossary").status_code == 200


def test_logged_out_pages_have_no_panel(client):
    html = client.get("/login").text

    assert "pedro-panel" not in html and "data-pedro-toggle" not in html


def test_the_panel_script_is_loaded_for_a_logged_in_user(logged_in):
    assert re.search(
        r'<script src="/static/pedro_panel\.js\?v=\w+" defer></script>',
        logged_in.get("/glossary").text,
    )


# --- GET /pedro/panel ------------------------------------------------------------------------


def test_the_panel_needs_a_login(client):
    response = client.get("/pedro/panel", follow_redirects=False)

    assert response.status_code == 303


def test_an_empty_panel_greets_and_suggests_for_the_page(logged_in, fakes):
    html = logged_in.get("/pedro/panel?page=/risk").text

    assert "Ask about your portfolio's holdings, performance or risk." in html
    for question in ("What does my volatility figure mean?", "How risky is my portfolio?"):
        assert f'name="suggestion" value="{question}"' in html
    assert 'name="conversation_id" value=""' in html
    assert 'maxlength="4000"' in html
    assert "He doesn't give financial advice, and the decisions are yours." in html


def test_the_panel_shows_the_latest_conversation(logged_in, fakes):
    auth, agent, _ = fakes
    agent.conversations = [Conversation(id=CONV), Conversation(id="older")]
    agent.turns = [_turn(text="<b>hi</b>", reply="Up **4.1%** in VWCE.DE.")]

    html = logged_in.get("/pedro/panel?page=/").text

    assert ("get", CONV) in agent.calls
    assert auth.delegated_with == ["stakehold_session=tok"]
    assert f'name="conversation_id" value="{CONV}"' in html
    assert "You said:" in html and "Pedro said:" in html
    assert "&lt;b&gt;hi&lt;/b&gt;" in html and "<b>hi</b>" not in html
    assert '<strong><span class="mono">4.1%</span></strong>' in html
    assert '<span class="mono">VWCE.DE</span>' in html
    assert 'name="suggestion"' not in html


def test_the_panel_renders_without_the_ticker_list(logged_in, fakes):
    _, agent, portfolio = fakes
    portfolio.tickers_error = PortfolioUnavailable("down")
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [_turn(reply="VWCE.DE is up.")]

    html = logged_in.get("/pedro/panel").text

    assert "VWCE.DE is up." in html


@pytest.mark.parametrize(
    "turn, shown",
    [
        (_turn(incomplete=True), "This answer is incomplete."),
        (_turn(status="failed", outcome="aborted", incomplete=True), "This answer is incomplete."),
        (
            _turn(outcome="budget_exceeded:steps"),
            "Pedro reached his limit for one answer. A narrower question can go further.",
        ),
        (
            _turn(status="failed", outcome="error:Boom", reply=None),
            "Pedro couldn't finish this answer.",
        ),
        (
            _turn(status="failed", outcome="provider_unavailable", reply=None),
            "The AI model provider isn't answering.",
        ),
        (_turn(outcome="consent_required", reply=None), "Pedro is off."),
        (_turn(outcome="no_permitted_model", reply=None), "Choose in settings"),
        (_turn(status="running", outcome=None, reply="So far"), "still answering"),
    ],
)
def test_each_recorded_ending_shows_its_note(logged_in, fakes, turn, shown):
    _, agent, _ = fakes
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [turn]

    assert shown in logged_in.get("/pedro/panel").text


@pytest.mark.parametrize(
    "fail",
    [
        lambda auth, agent: setattr(agent, "list_error", AgentUnavailable("down")),
        lambda auth, agent: setattr(agent, "get_error", AgentUnavailable("down")),
        lambda auth, agent: setattr(auth, "delegate_error", AuthUnavailable("down")),
    ],
)
def test_an_unreachable_agent_shows_unavailable_with_retry(logged_in, fakes, fail):
    auth, agent, _ = fakes
    agent.conversations = [Conversation(id=CONV)]
    fail(auth, agent)

    response = logged_in.get("/pedro/panel?page=/risk")

    assert response.status_code == 200
    assert "Pedro is unavailable right now." in response.text
    assert "Your pages work as usual." in response.text
    assert 'hx-get="/pedro/panel?page=/risk"' in response.text
    assert "<textarea" not in response.text


def test_the_unconfigured_agent_shows_unavailable(logged_in):
    logged_in.app.dependency_overrides.pop(get_agent_client)

    assert "Pedro is unavailable right now." in logged_in.get("/pedro/panel").text


def test_the_panel_has_a_close_button_and_the_page_does_not(logged_in):
    assert 'aria-label="Close Pedro"' in logged_in.get("/pedro/panel").text
    assert 'aria-label="Close Pedro"' not in logged_in.get("/pedro?from=/risk").text


# --- GET /pedro ------------------------------------------------------------------------------


def test_the_pedro_page_links_back_and_suggests_for_where_the_user_came_from(logged_in):
    html = logged_in.get("/pedro?from=/risk/ex-ante").text

    assert re.search(r'<a href="/risk/ex-ante"[^>]*>Back to Risk</a>', html)
    assert 'value="How risky is my portfolio?"' in html
    assert 'name="from" value="/risk/ex-ante"' in html
    assert '<aside id="pedro-panel"' not in html


@pytest.mark.parametrize("bad", ["https://evil.com", "//evil.com", "/\\evil.com", "risk"])
def test_an_unsafe_from_becomes_overview(logged_in, bad):
    html = logged_in.get("/pedro", params={"from": bad}).text

    assert re.search(r'<a href="/"[^>]*>Back to Overview</a>', html)
    assert 'name="from" value="/"' in html
    assert not re.search(r'href="[^"]*evil', html)


def test_the_pedro_page_shows_unavailable_with_a_retry_link(logged_in, fakes):
    _, agent, _ = fakes
    agent.list_error = AgentUnavailable("down")

    html = logged_in.get("/pedro?from=/risk").text

    assert "Pedro is unavailable right now." in html
    assert re.search(r'<a href="/pedro\?from=/risk"[^>]*>Try again</a>', html)


# --- POST /pedro/messages, streamed ----------------------------------------------------------


def test_a_message_without_the_csrf_token_is_refused(logged_in, fakes):
    _, agent, _ = fakes
    _csrf(logged_in)

    response = logged_in.post(
        "/pedro/messages", data={"message": "hi", "csrf_token": "wrong"}, headers=SSE
    )

    assert response.status_code == 403
    assert not any(call[0] == "stream" for call in agent.calls)


def test_a_streamed_message_sends_the_conversation_the_users_message_and_the_answer(
    logged_in, fakes
):
    _, agent, _ = fakes
    agent.events = [
        RunStarted(1),
        ToolStarted("get_risk", preloaded=False),
        ToolFinished("get_risk", preloaded=False, status="ok"),
        TextDelta("Volatility is **14.2%**."),
        RunCompleted(),
    ]

    response = _post(logged_in, SSE, message="<script>x</script> risk?", conversation_id=CONV)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    frames = _sse(response.text)
    assert _names(frames)[:3] == ["conversation", "user", "answer"]
    assert _data(frames, "conversation") == [CONV]
    user = _data(frames, "user")[0]
    assert "&lt;script&gt;x&lt;/script&gt; risk?" in user and "<script>" not in user
    assert "Reading your risk figures…" in _data(frames, "status")
    done = _data(frames, "done")[0]
    assert '<strong><span class="mono">14.2%</span></strong>' in done
    assert 'id="pedro-live"' not in done and 'aria-busy="true"' not in done
    assert _data(frames, "announce")[-1] == "Pedro answered."
    stream = next(call for call in agent.calls if call[0] == "stream")
    assert stream[1:4] == ("jwt-abc", CONV, "<script>x</script> risk?")
    assert stream[4] == {"route": "/risk"}


def test_the_live_answer_is_busy_until_done(logged_in, fakes):
    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=CONV).text)

    first = _data(frames, "answer")[0]
    assert 'id="pedro-live"' in first and 'aria-busy="true"' in first


def test_a_suggestion_is_sent_as_the_message(logged_in, fakes):
    _, agent, _ = fakes

    _post(logged_in, SSE, suggestion="How risky is my portfolio?", message="", conversation_id=CONV)

    assert next(c for c in agent.calls if c[0] == "stream")[3] == "How risky is my portfolio?"


def test_the_page_field_sets_the_page_context(logged_in, fakes):
    _, agent, _ = fakes

    _post(logged_in, SSE, message="hi", conversation_id=CONV, page="/portfolio?account=ISA")

    assert next(c for c in agent.calls if c[0] == "stream")[4] == {
        "route": "/portfolio",
        "account": "ISA",
    }


_EDIT = "/labs?ticker=NOPE&weight=60&last_ticker=AAPL&last_weight=100"


def test_an_untracked_labs_edit_sends_the_mix_the_page_still_shows(logged_in, fakes):
    _, agent, _ = fakes

    _post(logged_in, SSE, message="hi", conversation_id=CONV, page=_EDIT)

    assert next(c for c in agent.calls if c[0] == "stream")[4]["mix"] == {"AAPL": 100.0}


def test_a_labs_edit_is_sent_unchecked_when_the_ticker_list_is_unavailable(logged_in, fakes):
    """As Labs does: without the list, it backtests the edit and portfolio reports the ticker."""
    _, agent, portfolio = fakes
    portfolio.tickers_error = PortfolioUnavailable("down")

    _post(logged_in, SSE, message="hi", conversation_id=CONV, page=_EDIT)

    assert next(c for c in agent.calls if c[0] == "stream")[4]["mix"] == {"NOPE": 60.0}


@pytest.mark.parametrize("conversation_id", ["", "not-a-uuid", "../../admin"])
def test_without_a_valid_conversation_one_is_created(logged_in, fakes, conversation_id):
    _, agent, _ = fakes

    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=conversation_id).text)

    assert ("create", "jwt-abc") in agent.calls
    assert next(c for c in agent.calls if c[0] == "stream")[2] == NEW_CONV
    assert _data(frames, "conversation") == [NEW_CONV]


def test_a_conversation_gone_from_agent_is_replaced_by_a_new_one(logged_in, fakes):
    _, agent, _ = fakes
    agent.stream_errors = [ConversationNotFound()]

    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=CONV).text)

    streams = [c for c in agent.calls if c[0] == "stream"]
    assert [c[2] for c in streams] == [CONV, NEW_CONV]
    assert _data(frames, "conversation") == [NEW_CONV]


@pytest.mark.parametrize(
    "fail",
    [
        lambda auth, agent: setattr(auth, "delegate_error", AuthUnavailable("down")),
        lambda auth, agent: setattr(agent, "create_error", AgentUnavailable("down")),
        lambda auth, agent: setattr(agent, "stream_errors", [AgentUnavailable("down")]),
    ],
)
def test_an_unreachable_agent_sends_a_notice_and_no_user_message(logged_in, fakes, fail):
    """Nothing started, so the textarea keeps the text and Try again re-sends it."""
    auth, agent, _ = fakes
    fail(auth, agent)

    frames = _sse(_post(logged_in, SSE, message="hi").text)

    assert _names(frames) == ["notice", "announce"]
    notice = _data(frames, "notice")[0]
    assert "Pedro is unavailable right now." in notice
    assert 'form="pedro-composer"' in notice and "Try again" in notice


def test_a_run_already_streaming_elsewhere_sends_a_busy_notice(logged_in, fakes):
    _, agent, _ = fakes
    agent.stream_errors = [RunActive()]

    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=CONV).text)

    assert _names(frames) == ["notice", "announce"]
    assert "still answering" in _data(frames, "notice")[0]


@pytest.mark.parametrize(
    "message, shown", [("x" * 4001, "4,000 characters"), ("   ", "Type a question")]
)
def test_a_message_agent_would_refuse_is_stopped_here(logged_in, fakes, message, shown):
    _, agent, _ = fakes

    frames = _sse(_post(logged_in, SSE, message=message, conversation_id=CONV).text)

    assert _names(frames) == ["notice", "announce"]
    assert shown in _data(frames, "notice")[0]
    assert not any(c[0] == "stream" for c in agent.calls)


@pytest.mark.parametrize(
    "terminal, shown",
    [
        (BudgetExceeded("steps"), "Pedro reached his limit for one answer."),
        (RunFailed("error:Boom"), "Pedro couldn't finish this answer."),
        (RunFailed("provider_unavailable"), "The AI model provider isn't answering."),
        (RunCompleted(incomplete=True), "This answer is incomplete."),
    ],
)
def test_each_ending_arrives_in_done(logged_in, fakes, terminal, shown):
    _, agent, _ = fakes
    agent.events = [RunStarted(1), TextDelta("Partial"), terminal]

    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=CONV).text)

    assert shown in _data(frames, "done")[0]


def test_consent_refused_on_a_turn_renders_the_consent_block(logged_in, fakes):
    _, agent, _ = fakes
    agent.events = [ConsentRequired()]

    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=CONV).text)

    done = _data(frames, "done")[0]
    assert "Pedro is off." in done and "Choose in settings" in done


def test_a_dropped_stream_keeps_the_text_marked_incomplete(logged_in, fakes):
    _, agent, _ = fakes
    agent.events = [RunStarted(1), TextDelta("Volatility is")]
    agent.interrupt_after_events = True

    frames = _sse(_post(logged_in, SSE, message="hi", conversation_id=CONV).text)

    done = _data(frames, "done")[0]
    assert "Volatility is" in done and "This answer is incomplete." in done


def _drive(test_client, fakes, *, disconnect_after_user: bool):
    """POSTs a streamed message straight to the ASGI app, on the TestClient's own event loop,
    recording each message the app sends as it sends it. TestClient (and httpx's ASGI
    transport) only hand back a body once the app has finished, so they can't show whether
    the first event left before the answer ended.

    Returns (the response start message, the body sent before the user event was seen, the
    whole body)."""
    _, agent, _ = fakes
    agent.gate = threading.Event()
    token = _csrf(test_client)
    form = f"csrf_token={token}&message=hi&conversation_id={CONV}".encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/pedro/messages",
        "raw_path": b"/pedro/messages",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"accept", b"text/event-stream"),
            (b"content-type", b"application/x-www-form-urlencoded"),
            (b"content-length", str(len(form)).encode()),
            (b"cookie", f"stakehold_session=tok; stakehold_csrf={token}".encode()),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }

    async def run():
        sent: list[dict] = []
        user_seen = anyio.Event()
        disconnect = anyio.Event()
        requested = False

        async def receive():
            nonlocal requested
            if not requested:
                requested = True
                return {"type": "http.request", "body": form, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if b"event: user" in _body(sent):
                user_seen.set()

        async with anyio.create_task_group() as group:
            group.start_soon(test_client.app, scope, receive, send)
            with anyio.fail_after(5):
                await user_seen.wait()
            early = _body(sent)
            if disconnect_after_user:
                disconnect.set()
            else:
                agent.gate.set()
            with anyio.fail_after(5):
                while not agent.stream_closed:
                    await anyio.sleep(0.01)
            disconnect.set()
        return sent[0], early, _body(sent)

    return test_client.portal.call(run)


def _body(sent) -> bytes:
    return b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def test_the_stream_reaches_the_browser_before_the_answer_ends(logged_in, fakes):
    """SecurityHeadersMiddleware must pass a stream through as it streams, not buffer it."""
    start, early, whole = _drive(logged_in, fakes, disconnect_after_user=False)

    headers = dict(start["headers"])
    assert headers[b"content-security-policy"].startswith(b"default-src 'self'")
    assert b"event: user" in early and b"event: done" not in early
    assert b"event: done" in whole


def test_a_browser_leaving_mid_answer_closes_agents_stream(logged_in, fakes):
    """Stop aborts the fetch: web must close its stream to agent, which then records the run
    as aborted and keeps its partial text (agent's turns.py)."""
    _, agent, _ = fakes

    _, _, whole = _drive(logged_in, fakes, disconnect_after_user=True)

    assert agent.stream_closed
    assert b"event: done" not in whole


# --- POST /pedro/messages, without JS --------------------------------------------------------


def test_a_plain_post_waits_for_the_answer_then_redirects_to_the_page(logged_in, fakes):
    _, agent, _ = fakes

    response = _post(logged_in, message="hi", conversation_id=CONV, **{"from": "/labs"})

    assert response.status_code == 303
    assert response.headers["location"] == "/pedro?from=/labs"
    assert agent.stream_closed


def test_a_plain_post_with_agent_down_shows_the_page_with_the_text_kept(logged_in, fakes):
    _, agent, _ = fakes
    agent.stream_errors = [AgentUnavailable("down")]
    agent.conversations = [Conversation(id=CONV)]

    response = _post(logged_in, message="keep <me>", conversation_id=CONV)

    assert response.status_code == 503
    assert "Pedro is unavailable right now." in response.text
    assert re.search(r"<textarea[^>]*>keep &lt;me&gt;</textarea>", response.text)


def test_a_plain_post_without_the_csrf_token_changes_nothing(logged_in, fakes):
    _, agent, _ = fakes
    _csrf(logged_in)

    response = logged_in.post(
        "/pedro/messages", data={"message": "hi", "csrf_token": "x"}, follow_redirects=False
    )

    assert response.status_code == 403
    assert not any(c[0] in ("stream", "create") for c in agent.calls)


def test_a_plain_post_without_the_csrf_token_keeps_the_text_and_can_be_sent_again(logged_in, fakes):
    _, agent, _ = fakes
    agent.conversations = [Conversation(id=CONV)]
    logged_in.cookies.delete("stakehold_csrf")

    response = logged_in.post(
        "/pedro/messages",
        data={"message": "keep <me>", "csrf_token": "stale", "from": "/risk"},
        follow_redirects=False,
    )

    assert response.status_code == 403
    assert "The page was open too long. Send it again." in response.text
    assert re.search(r"<textarea[^>]*>keep &lt;me&gt;</textarea>", response.text)
    assert "Back to Risk" in response.text
    fresh = logged_in.cookies["stakehold_csrf"]
    assert f'name="csrf_token" value="{fresh}"' in response.text


def test_the_text_survives_a_failed_csrf_check_with_agent_down(logged_in, fakes):
    _, agent, _ = fakes
    agent.list_error = AgentUnavailable("down")

    response = _post(logged_in, message="keep me", conversation_id=CONV, csrf_token="x")

    assert response.status_code == 403
    assert "keep me</textarea>" in response.text
    assert f'name="conversation_id" value="{CONV}"' in response.text


@pytest.mark.parametrize("submitted, kept", [(CONV, CONV), ("../admin", "")])
def test_a_retry_after_an_outage_continues_the_same_conversation(logged_in, fakes, submitted, kept):
    """Both the message and the reload fail, so only the form still knows the conversation."""
    _, agent, _ = fakes
    agent.stream_errors = [AgentUnavailable("down")]
    agent.create_error = AgentUnavailable("down")
    agent.list_error = AgentUnavailable("down")

    response = _post(logged_in, message="hi", conversation_id=submitted)

    assert response.status_code == 503
    assert f'name="conversation_id" value="{kept}"' in response.text


# --- POST /pedro/conversations ---------------------------------------------------------------


def test_new_chat_without_js_creates_a_conversation_and_returns_to_the_page(logged_in, fakes):
    _, agent, _ = fakes

    response = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": _csrf(logged_in), "from": "/risk"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/pedro?from=/risk"
    assert ("create", "jwt-abc") in agent.calls


def test_new_chat_with_htmx_returns_the_empty_panel(logged_in, fakes):
    response = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": _csrf(logged_in), "from": "/risk", "page": "/risk"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    assert f'name="conversation_id" value="{NEW_CONV}"' in response.text
    assert 'value="How risky is my portfolio?"' in response.text


def test_new_chat_with_agent_down_shows_unavailable(logged_in, fakes):
    _, agent, _ = fakes
    agent.create_error = AgentUnavailable("down")

    response = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": _csrf(logged_in), "from": "/risk"},
        headers={"HX-Request": "true"},
    )

    assert "Pedro is unavailable right now." in response.text


def test_new_chat_without_the_csrf_token_creates_nothing(logged_in, fakes):
    _, agent, _ = fakes
    _csrf(logged_in)

    response = logged_in.post("/pedro/conversations", data={"csrf_token": "x"})

    assert response.status_code == 403
    assert not any(c[0] == "create" for c in agent.calls)
    assert "Couldn't start a new chat." in response.text
    assert "<html" in response.text


def test_new_chat_with_htmx_without_the_csrf_token_says_so_in_the_panel(logged_in, fakes):
    _, agent, _ = fakes
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [_turn()]
    csrf = _csrf(logged_in)

    response = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": "x", "in_panel": "1", "page": "/risk"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 403
    # What makes htmx swap a 4xx in (htmx-error-swap.js).
    assert response.headers["X-Form-Error"] == "true"
    assert "Couldn't start a new chat." in response.text
    assert "<html" not in response.text
    assert f'name="conversation_id" value="{CONV}"' in response.text
    assert f'name="csrf_token" value="{csrf}"' in response.text
    assert 'aria-label="Close Pedro"' in response.text
    assert not any(c[0] == "create" for c in agent.calls)


# --- the page's own query survives the trip ---------------------------------------------------

_MIX = "/labs?ticker=VWCE.DE&weight=70"
_MIX_ENCODED = "/labs%3Fticker%3DVWCE.DE%26weight%3D70"


def test_redirects_keep_every_parameter_of_the_page_they_return_to(logged_in):
    """Unescaped, the page's own "&" would end `from` and drop the rest of the Labs mix."""
    sent = _post(logged_in, message="hi", conversation_id=CONV, **{"from": _MIX})
    new = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": _csrf(logged_in), "from": _MIX},
        follow_redirects=False,
    )

    assert sent.headers["location"] == f"/pedro?from={_MIX_ENCODED}"
    assert new.headers["location"] == f"/pedro?from={_MIX_ENCODED}"


def test_try_again_keeps_every_parameter_of_the_page(logged_in, fakes):
    _, agent, _ = fakes
    agent.list_error = AgentUnavailable("down")

    panel = logged_in.get("/pedro/panel", params={"page": _MIX}).text
    page = logged_in.get("/pedro", params={"from": _MIX}).text

    assert f'hx-get="/pedro/panel?page={_MIX_ENCODED}"' in panel
    assert f'href="/pedro?from={_MIX_ENCODED}"' in page


# --- consent on load (PD-26) -----------------------------------------------------------------

PANEL_AND_PAGE = pytest.mark.parametrize("url", ["/pedro/panel?page=/risk", "/pedro?from=/risk"])


def _has_composer(html) -> bool:
    return "data-pedro-form" in html


@PANEL_AND_PAGE
def test_with_consent_off_the_block_replaces_the_composer(logged_in, fakes, url):
    _, agent, _ = fakes
    agent.policy = "off"

    html = logged_in.get(url).text

    assert html.count("Pedro is off.") == 1
    assert '<a href="/settings/pedro">Choose in settings</a>' in html
    assert not _has_composer(html)
    assert "pedro-suggestions" not in html
    assert "pedro-greeting" not in html
    assert "New chat" not in html


@PANEL_AND_PAGE
@pytest.mark.parametrize("policy", ["cloud_allowed", "local_only"])
def test_with_any_other_choice_the_composer_shows(logged_in, fakes, url, policy):
    _, agent, _ = fakes
    agent.policy = policy

    html = logged_in.get(url).text

    assert _has_composer(html)
    assert "Pedro is off." not in html


@PANEL_AND_PAGE
def test_when_consent_cannot_be_read_the_composer_shows(logged_in, fakes, url):
    _, agent, _ = fakes
    agent.consent_error = AgentUnavailable("down")

    html = logged_in.get(url).text

    assert _has_composer(html)
    assert "Pedro is off." not in html
    assert "Pedro is unavailable" not in html


def test_consent_is_read_with_the_panels_own_token(logged_in, fakes):
    auth, agent, _ = fakes

    logged_in.get("/pedro/panel?page=/risk")

    assert ("consent", "jwt-abc") in agent.calls
    assert len(auth.delegated_with) == 1


def test_with_consent_off_earlier_messages_stay(logged_in, fakes):
    _, agent, _ = fakes
    agent.policy = "off"
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [_turn()]

    html = logged_in.get("/pedro/panel?page=/risk").text

    assert "How has my portfolio done?" in html
    assert "Pedro is off." in html
    assert not _has_composer(html)


def test_the_block_is_not_shown_twice_after_a_refused_message(logged_in, fakes):
    _, agent, _ = fakes
    agent.policy = "off"
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [_turn(outcome="consent_required", reply=None)]

    html = logged_in.get("/pedro/panel?page=/risk").text

    assert html.count("Pedro is off.") == 1
    assert not _has_composer(html)


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_a_new_chat_with_consent_off_creates_nothing(logged_in, fakes, headers):
    _, agent, _ = fakes
    agent.policy = "off"
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [_turn()]

    response = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": _csrf(logged_in), "page": "/risk", "in_panel": "1"},
        headers=headers,
    )

    assert "create" not in [call[0] for call in agent.calls]
    assert "Pedro is off." in response.text
    assert "How has my portfolio done?" in response.text
    assert "data-pedro-form" not in response.text


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_a_new_chat_creates_nothing_when_consent_cannot_be_read(logged_in, fakes, headers):
    """Pedro may be off, and an empty conversation would hide the earlier messages."""
    _, agent, _ = fakes
    agent.consent_error = AgentUnavailable("down")
    agent.conversations = [Conversation(id=CONV)]
    agent.turns = [_turn()]

    response = logged_in.post(
        "/pedro/conversations",
        data={"csrf_token": _csrf(logged_in), "page": "/risk", "in_panel": "1"},
        headers=headers,
    )

    assert response.status_code == 503
    assert "create" not in [call[0] for call in agent.calls]
    assert "Couldn't start a new chat." in response.text
    assert "Try again in a moment." in response.text
    assert "How has my portfolio done?" in response.text
    assert f'name="conversation_id" value="{CONV}"' in response.text
    # htmx swaps an error response only with this header.
    assert response.headers.get("X-Form-Error") == ("true" if headers else None)


def test_a_new_chat_waits_longer_for_consent_than_the_panel_does(logged_in, fakes, monkeypatch):
    _, agent, _ = fakes
    agent.policy = "off"
    token = _csrf(logged_in)
    monkeypatch.setattr(pedro, "CONSENT_READ_SECONDS", 0.01)
    read = agent.get_consent

    async def slow(*, token):
        await anyio.sleep(0.2)
        return await read(token=token)

    agent.get_consent = slow

    logged_in.post(
        "/pedro/conversations", data={"csrf_token": token}, headers={"HX-Request": "true"}
    )

    assert "create" not in [call[0] for call in agent.calls]


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_a_new_chat_with_all_of_agent_down_shows_unavailable(logged_in, fakes, headers):
    """Not an empty composer: sending from it would start the conversation refused here."""
    _, agent, _ = fakes
    token = _csrf(logged_in)
    agent.consent_error = agent.list_error = AgentUnavailable("down")

    response = logged_in.post("/pedro/conversations", data={"csrf_token": token}, headers=headers)

    assert "Pedro is unavailable right now." in response.text
    assert not _has_composer(response.text)


def test_a_hanging_consent_read_does_not_hold_up_the_panel(logged_in, fakes, monkeypatch):
    _, agent, _ = fakes
    monkeypatch.setattr(pedro, "CONSENT_READ_SECONDS", 0.05)

    async def hang(*, token):
        await anyio.sleep(30)

    agent.get_consent = hang
    started = time.monotonic()

    html = logged_in.get("/pedro/panel").text

    assert time.monotonic() - started < 10
    assert "data-pedro-form" in html


def test_consent_is_read_alongside_the_conversation(logged_in, fakes):
    """The conversation's answer waits for the consent read to start, so reading them one after
    the other would time out."""
    _, agent, _ = fakes
    started = []

    async def get_consent(*, token):
        started.append(token)
        return ConsentState(policy="off", text_version=None, set_at=None)

    async def list_conversations(*, token):
        with anyio.fail_after(5):
            while not started:
                await anyio.sleep(0.01)
        return []

    agent.get_consent = get_consent
    agent.list_conversations = list_conversations

    assert "Pedro is off." in logged_in.get("/pedro/panel").text


def test_the_pedro_page_links_back_to_settings(logged_in):
    assert "Back to Settings" in logged_in.get("/pedro?from=/settings/pedro").text


def test_a_failed_send_keeps_the_users_text_even_with_consent_off(logged_in, fakes):
    _, agent, _ = fakes
    agent.policy = "off"
    agent.stream_errors = [AgentUnavailable("down")]

    html = _post(logged_in, message="my question", conversation_id=CONV).text

    assert _has_composer(html)
    assert "my question" in html
