"""Pedro's chat: the panel, the /pedro page, and sending a message (chat-ui.md; PD-25).

`web` sits between the browser and agent: the browser posts to `web` with CSRF, `web` asks auth
for a delegated token for that one request, calls agent with it and its internal secret, and
turns agent's typed events into HTML fragments. agent never sends HTML, and the browser's
script never builds any (pedro_stream.py).

Availability: no page view calls agent. The panel's body loads after the page (GET
/pedro/panel), and every agent failure is a notice inside the panel, so a slow or down agent
costs the rest of the page nothing.

Routes:
- GET /pedro: the panel's body as a page, the no-JS path and a deep link.
- GET /pedro/panel: the panel's body, loaded by htmx when the panel opens.
- POST /pedro/messages: streams the answer as SSE to the script (`Accept: text/event-stream`,
  which only the script sends); a plain form post waits for the whole answer, then 303s to
  /pedro (post, redirect, get, as the other forms do).
- POST /pedro/conversations: New chat.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import HTMLResponse, StreamingResponse
from markupsafe import Markup, escape
from web.agent_client.base import AgentClient, ConversationDetail, Turn
from web.agent_client.errors import AgentClientError, ConversationNotFound, RunActive
from web.api.csrf import CsrfInvalid, ensure_csrf_cookie, verify_csrf
from web.api.deps import (
    get_agent_client,
    get_auth_client,
    get_portfolio_client,
    get_settings,
    get_templates,
    require_user,
)
from web.api.htmx import is_htmx
from web.api.routes import _finish, _redirect, _render
from web.api.theme import safe_next
from web.auth_client.base import AuthClient, AuthUser
from web.auth_client.errors import AuthClientError
from web.pedro_context import page_context
from web.pedro_markdown import render_markdown
from web.pedro_stream import answer_events, encode
from web.pedro_view import Ending, ending_from_turn, suggestions_for
from web.portfolio_client.base import PortfolioClient
from web.portfolio_client.errors import PortfolioClientError
from web.settings import Settings

logger = logging.getLogger(__name__)

router = APIRouter()

# agent's own cap on a message (agent.api.schemas.MESSAGE_MAX). Checked here too, so an
# over-long message gets a notice instead of agent's 422 reading as "unavailable".
MESSAGE_MAX = 4000

# How long a body waits for consent. Short, because a failed read only shows the composer.
CONSENT_READ_SECONDS = 2.0

# What the screen-reader region says for each notice: its lead.
_NOTICE_LEADS = {
    "unavailable": "Pedro is unavailable right now.",
    "busy": "Pedro is still answering in another tab.",
    "too_long": "That message is too long.",
    "empty": "Type a question first.",
    "expired": "Couldn't send.",
    "expired_new_chat": "Couldn't start a new chat.",
    "new_chat_unavailable": "Couldn't start a new chat.",
}
# The status each notice gets on a plain post's re-rendered page.
_NOTICE_STATUS = {
    "unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    "busy": status.HTTP_409_CONFLICT,
    "too_long": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "empty": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "expired": status.HTTP_403_FORBIDDEN,
    "expired_new_chat": status.HTTP_403_FORBIDDEN,
    "new_chat_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
}

# "Back to <page>" on /pedro, by the from path's first segment.
_PAGE_NAMES = {
    "": "Overview",
    "portfolio": "Portfolio",
    "labs": "Labs",
    "risk": "Risk",
    "accounts": "Accounts",
    "transactions": "Accounts",
    "tickers": "Tickers",
    "glossary": "Glossary",
    "settings": "Settings",
    "admin": "Admin",
}

_MACROS = "partials/_pedro.html"


@dataclass(frozen=True)
class TurnView:
    user_text: str
    html: Markup
    ending: Ending


def _page_name(path: str) -> str:
    return _PAGE_NAMES.get(path.split("?", 1)[0].strip("/").split("/", 1)[0], "the page")


def _route(path: str) -> str:
    return path.split("?", 1)[0]


def _conversation_id(raw: str) -> str | None:
    """A conversation id from the form, only if it's a UUID: it becomes a path segment of
    agent's URL, so anything else (a `../`) is never sent."""
    try:
        return str(uuid.UUID(raw))
    except ValueError, AttributeError:
        return None


async def _known_tickers(portfolio_client: PortfolioClient) -> frozenset[str] | None:
    """The tracked tickers: the renderer puts them in mono, and a Labs edit is checked against
    them. None when they can't be loaded: figures are still mono, and any ticker passes."""
    try:
        return frozenset(await portfolio_client.list_tickers())
    except PortfolioClientError as exc:
        logger.warning("pedro: ticker list unavailable, going on without it: %s", exc)
        return None


def _turn_views(turns: tuple[Turn, ...], tickers: frozenset[str]) -> list[TurnView]:
    return [
        TurnView(
            user_text=turn.text,
            html=render_markdown(turn.reply or "", known_tickers=tickers),
            ending=ending_from_turn(turn),
        )
        for turn in turns
    ]


async def _token(request: Request, auth_client: AuthClient) -> str:
    """A delegated token for this one request (PD-7). Raises AuthClientError if auth won't give
    one, which the caller shows as Pedro unavailable."""
    return await auth_client.delegate_token(cookie_header=request.headers.get("cookie", ""))


async def _consent_off(agent_client: AgentClient, token: str) -> bool:
    """Whether the user has Pedro off. A failed or slow read counts as no: agent checks consent
    before every run, so showing the composer sends nothing, and the turn says if it's refused."""
    try:
        async with asyncio.timeout(CONSENT_READ_SECONDS):
            return (await agent_client.get_consent(token=token)).policy == "off"
    except (AgentClientError, TimeoutError) as exc:
        logger.warning("pedro: couldn't read consent, counting it as not off: %r", exc)
        return False


async def _latest(agent_client: AgentClient, token: str) -> ConversationDetail | None:
    """The user's latest conversation, or None if they have none. Raises on any failure."""
    conversations = await agent_client.list_conversations(token=token)
    if not conversations:
        return None
    return await agent_client.get_conversation(token=token, conversation_id=conversations[0].id)


def _body_context(
    *,
    csrf_token: str,
    from_path: str,
    page_path: str,
    in_panel: bool,
    detail: ConversationDetail | None = None,
    conversation_id: str | None = None,
    turns: list[TurnView] | None = None,
    load_failed: bool = False,
    consent_off: bool = False,
    notice: str | None = None,
    draft: str = "",
) -> dict[str, Any]:
    """`conversation_id` is the one the form posted, kept when there's no `detail` to say, so a
    retry continues that conversation rather than starting another."""
    return {
        "csrf_token": csrf_token,
        "from_path": from_path,
        "page_path": page_path,
        "in_panel": in_panel,
        "conversation_id": detail.id if detail else conversation_id,
        "turns": turns or [],
        "suggestions": suggestions_for(_route(page_path)),
        "load_failed": load_failed,
        "consent_off": consent_off,
        "notice": notice,
        "draft": draft,
        "retry_url": (
            f"/pedro/panel?page={quote(page_path)}"
            if in_panel
            else f"/pedro?from={quote(from_path)}"
        ),
    }


async def _loaded_body(
    request: Request,
    auth_client: AuthClient,
    agent_client: AgentClient,
    portfolio_client: PortfolioClient,
    **context: Any,
) -> dict[str, Any]:
    """The body's context with the latest conversation, or the unavailable state. With a
    notice to show, the composer always shows, so the user's text is kept. Except after a New
    chat that couldn't read consent: with no conversation to show, a message sent from the
    composer would start the one just refused."""
    consent_read = None
    try:
        token = await _token(request, auth_client)
        if context.get("notice") is None:
            # Alongside the conversation's reads, so it adds no wait of its own.
            consent_read = asyncio.create_task(_consent_off(agent_client, token))
        detail = await _latest(agent_client, token)
        consent_off = consent_read is not None and await consent_read
    except (AuthClientError, AgentClientError) as exc:
        logger.warning("pedro: couldn't load the conversation: %s", exc)
        load_failed = context.get("notice") in (None, "new_chat_unavailable")
        return _body_context(load_failed=load_failed, **context)
    finally:
        if consent_read is not None:
            consent_read.cancel()  # Does nothing once it's finished.
    tickers = await _known_tickers(portfolio_client) if detail and detail.turns else None
    turns = _turn_views(detail.turns, tickers or frozenset()) if detail else []
    return _body_context(detail=detail, turns=turns, consent_off=consent_off, **context)


async def _notice_page(
    request: Request,
    response: Response,
    settings: Settings,
    templates,
    auth_client: AuthClient,
    agent_client: AgentClient,
    portfolio_client: PortfolioClient,
    *,
    user: AuthUser,
    notice: str,
    from_path: str,
    page_path: str,
    conversation_id: str | None = None,
    draft: str = "",
) -> Response:
    """/pedro re-rendered for a plain post that failed: the notice, the user's text, and a
    current CSRF token, so sending it again works."""
    context = await _loaded_body(
        request,
        auth_client,
        agent_client,
        portfolio_client,
        csrf_token=ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure),
        from_path=from_path,
        page_path=page_path,
        in_panel=False,
        conversation_id=conversation_id,
        notice=notice,
        draft=draft,
    )
    return _render(
        request,
        response,
        templates,
        "pedro.html",
        {"user": user, "pedro_page": True, "from_label": _page_name(from_path), **context},
        status_code=_NOTICE_STATUS[notice],
    )


@router.get("/pedro")
async def pedro_page(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    from_path = safe_next(request.query_params.get("from", "/"))
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    context = await _loaded_body(
        request,
        auth_client,
        agent_client,
        portfolio_client,
        csrf_token=csrf_token,
        from_path=from_path,
        page_path=from_path,
        in_panel=False,
    )
    return _render(
        request,
        response,
        templates,
        "pedro.html",
        {
            "user": user,
            "pedro_page": True,
            "from_label": _page_name(from_path),
            **context,
        },
    )


@router.get("/pedro/panel")
async def pedro_panel(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    page_path = safe_next(request.query_params.get("page", "/"))
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    context = await _loaded_body(
        request,
        auth_client,
        agent_client,
        portfolio_client,
        csrf_token=csrf_token,
        from_path=page_path,
        page_path=page_path,
        in_panel=True,
    )
    return _render(request, response, templates, "partials/_pedro_body.html", context)


async def _turn(
    request: Request,
    auth_client: AuthClient,
    agent_client: AgentClient,
    portfolio_client: PortfolioClient,
    macros,
    *,
    conversation_id: str | None,
    text: str,
    page_path: str,
) -> AsyncIterator[tuple[str, str]]:
    """One message's (event, data) pairs: ("notice", kind) when no answer could start, else
    the conversation's id, the user's message, then the answer (pedro_stream.answer_events).

    The user's message is sent only once agent has accepted it, so a failure before that leaves
    the text in the textarea for Try again."""
    if not text:
        yield "notice", "empty"
        return
    if len(text) > MESSAGE_MAX:
        yield "notice", "too_long"
        return
    try:
        token = await _token(request, auth_client)
    except AuthClientError as exc:
        logger.warning("pedro: no delegated token: %s", exc)
        yield "notice", "unavailable"
        return
    tickers = await _known_tickers(portfolio_client)
    fragments = _Fragments(macros, tickers or frozenset())
    context = page_context(page_path, tickers)
    logger.info("pedro: sending a message (%d characters).", len(text))
    try:
        # A second attempt only when agent no longer has the conversation the page held.
        for attempt in range(2):
            if conversation_id is None:
                conversation_id = (await agent_client.create_conversation(token=token)).id
            try:
                async with agent_client.stream_message(
                    token=token, conversation_id=conversation_id, text=text, page_context=context
                ) as events:
                    yield "conversation", conversation_id
                    yield "user", str(macros.user_message(text))
                    async for pair in answer_events(events, fragments):
                        yield pair
                return
            except ConversationNotFound:
                if attempt:
                    raise
                conversation_id = None
    except RunActive:
        yield "notice", "busy"
    except AgentClientError as exc:
        logger.warning("pedro: agent unavailable for a message: %s", exc)
        yield "notice", "unavailable"


class _Fragments:
    """pedro_stream's Fragments, from the same macros the panel renders history with."""

    def __init__(self, macros, tickers: frozenset[str]):
        self._macros = macros
        self._tickers = tickers

    def _html(self, text: str) -> Markup:
        return render_markdown(text, known_tickers=self._tickers)

    def answer(self, text: str) -> str:
        return str(self._macros.answer(self._html(text), live=True))

    def status(self, label: str) -> str:
        return str(escape(label))

    def done(self, text: str, ending: Ending) -> str:
        return str(self._macros.answer(self._html(text), ending=ending))


@router.post("/pedro/messages")
async def pedro_message(
    request: Request,
    response: Response,
    message: str = Form(default=""),
    suggestion: str = Form(default=""),
    conversation_id: str = Form(default=""),
    page: str = Form(default=""),
    from_: str = Form(default="/", alias="from"),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    streamed = "text/event-stream" in request.headers.get("accept", "")
    from_path = safe_next(from_)
    page_path = safe_next(page) if page else from_path
    text = (suggestion or message).strip()
    known_conversation = _conversation_id(conversation_id)

    async def notice_page(notice: str) -> Response:
        return await _notice_page(
            request,
            response,
            settings,
            templates,
            auth_client,
            agent_client,
            portfolio_client,
            user=user,
            notice=notice,
            from_path=from_path,
            page_path=page_path,
            conversation_id=known_conversation,
            draft=text,
        )

    try:
        verify_csrf(request, form_token=csrf_token, cookie_secure=settings.cookie_secure)
    except CsrfInvalid:
        logger.warning("pedro: refused a message: CSRF check failed.")
        if streamed:
            # The script shows its own "something went wrong" banner for any refusal.
            return _finish(response, HTMLResponse("", status_code=status.HTTP_403_FORBIDDEN))
        return await notice_page("expired")

    macros = templates.env.get_template(_MACROS).module
    turn = _turn(
        request,
        auth_client,
        agent_client,
        portfolio_client,
        macros,
        conversation_id=known_conversation,
        text=text,
        page_path=page_path,
    )

    if streamed:

        async def sse() -> AsyncIterator[str]:
            async for name, data in turn:
                if name == "notice":
                    yield encode("notice", str(macros.notice(data, retry="composer")))
                    yield encode("announce", _NOTICE_LEADS[data])
                else:
                    yield encode(name, data)

        return _finish(
            response,
            StreamingResponse(
                sse(),
                media_type="text/event-stream",
                # No cache and no proxy buffering, or the answer arrives all at once.
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            ),
        )

    # No JS: read the whole answer, then show the conversation with it (chat-ui.md, "Without
    # JS"). The user sees a loading tab for as long as the turn takes.
    notice = None
    async for name, data in turn:
        if name == "notice":
            notice = data
    if notice is None:
        return _redirect(request, response, f"/pedro?from={quote(from_path)}")
    return await notice_page(notice)


@router.post("/pedro/conversations")
async def pedro_new_chat(
    request: Request,
    response: Response,
    from_: str = Form(default="/", alias="from"),
    page: str = Form(default=""),
    in_panel: str = Form(default=""),
    csrf_token: str = Form(default=""),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    auth_client: AuthClient = Depends(get_auth_client),
    agent_client: AgentClient = Depends(get_agent_client),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    """Starts a new conversation. agent keeps the old ones; v1 has no list of them.

    With Pedro off it creates nothing: an empty conversation would become the latest and hide the
    user's earlier messages, so the latest one is shown instead. The same when consent can't be
    read, with a notice: only a user known not to be off gets a new conversation."""
    from_path = safe_next(from_)
    page_path = safe_next(page) if page else from_path

    async def refuse(notice: str) -> Response:
        if not is_htmx(request):
            return await _notice_page(
                request,
                response,
                settings,
                templates,
                auth_client,
                agent_client,
                portfolio_client,
                user=user,
                notice=notice,
                from_path=from_path,
                page_path=page_path,
            )
        context = await _loaded_body(
            request,
            auth_client,
            agent_client,
            portfolio_client,
            csrf_token=ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure),
            from_path=from_path,
            page_path=page_path,
            in_panel=bool(in_panel),
            notice=notice,
        )
        refused = _render(
            request,
            response,
            templates,
            "partials/_pedro_body.html",
            context,
            status_code=_NOTICE_STATUS[notice],
        )
        # A refusal the app rendered itself, so htmx swaps it in (htmx-error-swap.js).
        refused.headers["X-Form-Error"] = "true"
        return refused

    try:
        verify_csrf(request, form_token=csrf_token, cookie_secure=settings.cookie_secure)
    except CsrfInvalid:
        logger.warning("pedro: refused a new conversation: CSRF check failed.")
        return await refuse("expired_new_chat")

    detail = None
    consent_off = False
    try:
        token = await _token(request, auth_client)
        try:
            # Not _consent_off: here a failed read can't count as "not off".
            consent_off = (await agent_client.get_consent(token=token)).policy == "off"
        except AgentClientError as exc:
            logger.warning("pedro: no new conversation, couldn't read consent: %s", exc)
            return await refuse("new_chat_unavailable")
        if consent_off:
            logger.info("pedro: Pedro is off, no new conversation started.")
        else:
            conversation = await agent_client.create_conversation(token=token)
            detail = ConversationDetail(id=conversation.id, turns=())
            logger.info("pedro: started a new conversation.")
    except (AuthClientError, AgentClientError) as exc:
        logger.warning("pedro: couldn't start a new conversation: %s", exc)

    if not is_htmx(request):
        return _redirect(request, response, f"/pedro?from={quote(from_path)}")
    shared = {
        "csrf_token": ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure),
        "from_path": from_path,
        "page_path": page_path,
        "in_panel": bool(in_panel),
    }
    if consent_off:
        context = await _loaded_body(request, auth_client, agent_client, portfolio_client, **shared)
    else:
        context = _body_context(detail=detail, load_failed=detail is None, **shared)
    return _render(request, response, templates, "partials/_pedro_body.html", context)
