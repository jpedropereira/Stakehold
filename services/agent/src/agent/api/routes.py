"""agent's routes.

`health_router` is open, for the container healthcheck. `consent_write_router` saves consent, under
a scope of its own. `preferences_write_router` saves settings under a separate scope.
`router` carries `authenticate` on every
route, so a route added to it can't forget the check. Its routes are the chat API web calls
(docs/architecture.md, "The HTTP API"), and the user's AI-processing consent, which web's
settings screen reads and sets. Each user sees only their own conversations: the user is
the token's `sub`, and row-level security hides every other user's rows, so another user's
conversation is a 404, the same as one that doesn't exist.
"""

import logging
from uuid import UUID

from agent.api import turns
from agent.api.deps import (
    Caller,
    authenticate,
    authenticate_consent_write,
    authenticate_preferences_write,
)
from agent.api.schemas import (
    ConsentOut,
    ConversationDetail,
    ConversationOut,
    CreateConversation,
    PostMessage,
    ReplyLanguageSetting,
    SetConsent,
    TurnOut,
)
from agent.api.sse import EventStreamResponse
from agent.consent.domain import ConsentChange, Policy
from agent.conversations.domain import (
    Conversation,
    ConversationNotFound,
    RunAlreadyActive,
)
from agent.db import TABLES
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status

logger = logging.getLogger(__name__)

health_router = APIRouter()
router = APIRouter(dependencies=[Depends(authenticate)])
# Its own router: `router`'s check wants the read scope, which the consent token doesn't carry.
consent_write_router = APIRouter(dependencies=[Depends(authenticate_consent_write)])
preferences_write_router = APIRouter(dependencies=[Depends(authenticate_preferences_write)])

# The schema the connecting role resolves first, then each table, as portfolio's /health does.
# `agent db init` names the schema after the role in AGENT_DATABASE_URL (`agent` in every
# deployment), so the first column must be that name. It's NULL when no schema on the search_path
# exists, and a different name (e.g. 'public') when the role's own schema doesn't. to_regclass is
# NULL for a table that doesn't resolve. Any of these means `agent db init` hasn't run, or failed
# partway. Catalogue lookups only, cheap enough for every healthcheck tick.
_SCHEMA_PROBE = "SELECT current_schema(), " + ", ".join(
    f"to_regclass('{table}')::text" for table in TABLES
)


@health_router.get("/health")
async def health(request: Request, response: Response) -> dict[str, str]:
    """Unhealthy unless the database is reachable *and* agent's schema and tables exist. A
    liveness-only check would report ready before `agent db init` had run."""
    pool = request.app.state.pool
    expected_schema = request.app.state.schema
    try:
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(_SCHEMA_PROBE)
                row = await cur.fetchone()
    except Exception:
        logger.exception("health: database unreachable.")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "database_unreachable"}

    if row is None or row[0] != expected_schema or any(table is None for table in row[1:]):
        logger.error(
            "health: schema %r or its tables not found -- run `agent db init`.", expected_schema
        )
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "schema_missing"}

    return {"status": "ok"}


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, detail="conversation_not_found")


def _out(conversation: Conversation) -> ConversationOut:
    return ConversationOut(
        id=conversation.id,
        persona=conversation.persona,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
    )


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    request: Request,
    body: CreateConversation = Body(default_factory=CreateConversation),
    caller: Caller = Depends(authenticate),
) -> ConversationOut:
    chat: turns.Chat = request.app.state.chat
    conversation = await chat.conversations.create_conversation(
        caller.user_id, persona=body.persona
    )
    return _out(conversation)


@router.get("/conversations")
async def list_conversations(
    request: Request, caller: Caller = Depends(authenticate)
) -> list[ConversationOut]:
    chat: turns.Chat = request.app.state.chat
    return [_out(c) for c in await chat.conversations.list_conversations(caller.user_id)]


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: UUID, request: Request, caller: Caller = Depends(authenticate)
) -> ConversationDetail:
    chat: turns.Chat = request.app.state.chat
    try:
        conversation = await chat.conversations.get_conversation(caller.user_id, conversation_id)
        stored = await chat.conversations.load_turns(caller.user_id, conversation_id)
    except ConversationNotFound:
        raise _not_found() from None
    return ConversationDetail(
        **_out(conversation).model_dump(),
        turns=[
            TurnOut(
                user_message_id=t.user_message_id,
                text=t.text,
                run_id=t.run_id,
                status=t.status,
                outcome=t.outcome,
                reply=t.reply,
                incomplete=t.incomplete,
            )
            for t in stored
        ],
    )


@router.post("/conversations/{conversation_id}/messages")
async def post_message(
    conversation_id: UUID,
    body: PostMessage,
    request: Request,
    caller: Caller = Depends(authenticate),
) -> EventStreamResponse:
    """Streams `text/event-stream` of `AgentEvent`s. Refusals that come before the stream are
    plain statuses: 404 for no such conversation, 409 `run_active` while another message's run
    is streaming (one run per conversation), 409 `unknown_persona` for a conversation pinned to a
    persona this deployment no longer has. Nothing of a refused message is kept."""
    chat: turns.Chat = request.app.state.chat
    page_context = None if body.page_context is None else body.page_context.as_context()
    try:
        turn = await turns.prepare(
            chat, caller, conversation_id, text=body.text, page_context=page_context
        )
    except ConversationNotFound:
        raise _not_found() from None
    except RunAlreadyActive:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="run_active") from None
    except turns.UnknownPersona:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="unknown_persona") from None
    return EventStreamResponse(turn.stream(), on_close=turn.abandon)


def _consent_out(change: ConsentChange | None) -> ConsentOut:
    if change is None:
        return ConsentOut(policy=Policy.OFF, text_version=None, set_at=None)
    return ConsentOut(policy=change.policy, text_version=change.text_version, set_at=change.set_at)


@router.get("/consent")
async def get_consent(request: Request, caller: Caller = Depends(authenticate)) -> ConsentOut:
    """The choice in force. A user who never chose is `off` (docs/architecture.md, "Consent and
    model routing")."""
    chat: turns.Chat = request.app.state.chat
    return _consent_out(await chat.consent.current(caller.user_id))


@consent_write_router.put("/consent")
async def set_consent(
    body: SetConsent, request: Request, caller: Caller = Depends(authenticate_consent_write)
) -> ConsentOut:
    """Record a new choice. The log is append-only, so this adds a row rather than changing one,
    and the next run resolves against it."""
    chat: turns.Chat = request.app.state.chat
    change = await chat.consent.record_change(
        caller.user_id, body.policy, text_version=body.text_version
    )
    return _consent_out(change)


@router.get("/settings/reply-language")
async def get_reply_language(
    request: Request, caller: Caller = Depends(authenticate)
) -> ReplyLanguageSetting:
    chat: turns.Chat = request.app.state.chat
    return ReplyLanguageSetting(reply_language=await chat.preferences.get(caller.user_id))


@preferences_write_router.put("/settings/reply-language")
async def set_reply_language(
    body: ReplyLanguageSetting,
    request: Request,
    caller: Caller = Depends(authenticate_preferences_write),
) -> ReplyLanguageSetting:
    chat: turns.Chat = request.app.state.chat
    await chat.preferences.save(caller.user_id, body.reply_language)
    return body
