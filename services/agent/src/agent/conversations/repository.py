"""SQL for conversations, messages and runs. Nothing here commits or opens a transaction: the
service owns the unit of work (`db.session.user_transaction`), as in auth and portfolio.

Every query runs as the `agent` role under row-level security, so a row another user owns is
simply not there. The explicit `user_id` filters are for the index, not for isolation.
"""

from typing import Any
from uuid import UUID

from agent.conversations.domain import Conversation, RunStart
from psycopg import AsyncConnection
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb

_CONVERSATION_COLUMNS = (
    "id, user_id, persona, title, history_cut_seq, created_at, updated_at, "
    "history_reasoning_from_seq"
)


async def insert_conversation(
    conn: AsyncConnection, *, user_id: UUID, persona: str
) -> Conversation:
    async with conn.cursor(row_factory=class_row(Conversation)) as cur:
        await cur.execute(
            f"INSERT INTO conversations (user_id, persona) VALUES (%s, %s) "
            f"RETURNING {_CONVERSATION_COLUMNS}",
            (user_id, persona),
        )
        return await cur.fetchone()


async def get_conversation(
    conn: AsyncConnection, *, conversation_id: UUID, for_update: bool = False
) -> Conversation | None:
    """`for_update` locks the row for the rest of the transaction. Every write to a conversation's
    messages takes it first, so two writers can't both read the same next `seq`."""
    lock = " FOR UPDATE" if for_update else ""
    async with conn.cursor(row_factory=class_row(Conversation)) as cur:
        await cur.execute(
            f"SELECT {_CONVERSATION_COLUMNS} FROM conversations WHERE id = %s{lock}",
            (conversation_id,),
        )
        return await cur.fetchone()


async def list_conversations(
    conn: AsyncConnection, *, user_id: UUID, limit: int
) -> list[Conversation]:
    async with conn.cursor(row_factory=class_row(Conversation)) as cur:
        await cur.execute(
            f"SELECT {_CONVERSATION_COLUMNS} FROM conversations WHERE user_id = %s "
            "ORDER BY updated_at DESC, id LIMIT %s",
            (user_id, limit),
        )
        return await cur.fetchall()


async def touch_conversation(conn: AsyncConnection, *, conversation_id: UUID) -> None:
    await conn.execute(
        "UPDATE conversations SET updated_at = now() WHERE id = %s", (conversation_id,)
    )


async def set_history_cut(
    conn: AsyncConnection, *, conversation_id: UUID, cut_seq: int, reasoning_from_seq: int
) -> None:
    await conn.execute(
        "UPDATE conversations SET history_cut_seq = %s, history_reasoning_from_seq = %s "
        "WHERE id = %s",
        (cut_seq, reasoning_from_seq, conversation_id),
    )


async def next_seq(conn: AsyncConnection, *, conversation_id: UUID) -> int:
    cur = await conn.execute(
        "SELECT COALESCE(MAX(seq) + 1, 0) FROM messages WHERE conversation_id = %s",
        (conversation_id,),
    )
    return (await cur.fetchone())[0]


async def message_role(conn: AsyncConnection, *, conversation_id: UUID, seq: int) -> str | None:
    """The role of the conversation's message at `seq`, or None when there's none."""
    cur = await conn.execute(
        "SELECT role FROM messages WHERE conversation_id = %s AND seq = %s",
        (conversation_id, seq),
    )
    row = await cur.fetchone()
    return None if row is None else row[0]


async def insert_message(
    conn: AsyncConnection,
    *,
    conversation_id: UUID,
    seq: int,
    role: str,
    content: list[dict[str, Any]],
    content_version: int,
    run_id: int | None,
    incomplete: bool,
) -> int:
    cur = await conn.execute(
        "INSERT INTO messages "
        "(conversation_id, seq, role, content, content_version, run_id, incomplete) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (conversation_id, seq, role, Jsonb(content), content_version, run_id, incomplete),
    )
    return (await cur.fetchone())[0]


async def list_messages(
    conn: AsyncConnection, *, conversation_id: UUID, from_seq: int
) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, seq, role, content, content_version, run_id, incomplete FROM messages "
            "WHERE conversation_id = %s AND seq >= %s ORDER BY seq",
            (conversation_id, from_seq),
        )
        return await cur.fetchall()


async def list_page_contexts(
    conn: AsyncConnection, *, conversation_id: UUID, from_seq: int
) -> dict[int, dict[str, Any]]:
    """The page context each user message from `from_seq` on was sent with, by the message's seq.
    Messages sent without one are left out."""
    cur = await conn.execute(
        "SELECT m.seq, r.page_context FROM runs r JOIN messages m ON m.id = r.user_message_id "
        "WHERE r.conversation_id = %s AND m.seq >= %s AND r.page_context IS NOT NULL",
        (conversation_id, from_seq),
    )
    return {seq: page_context for seq, page_context in await cur.fetchall()}


async def list_preloads(
    conn: AsyncConnection, *, conversation_id: UUID, from_seq: int
) -> dict[int, Any]:
    """The stored `preloaded` value of each user message from `from_seq` on whose turn showed
    one, by the message's seq. Decoding is the codec's job."""
    cur = await conn.execute(
        "SELECT m.seq, r.preloaded FROM runs r JOIN messages m ON m.id = r.user_message_id "
        "WHERE r.conversation_id = %s AND m.seq >= %s AND r.preloaded IS NOT NULL",
        (conversation_id, from_seq),
    )
    return {seq: preloaded for seq, preloaded in await cur.fetchall()}


async def insert_run(
    conn: AsyncConnection, *, conversation_id: UUID, user_message_id: int, run: RunStart
) -> int:
    cur = await conn.execute(
        "INSERT INTO runs (conversation_id, user_message_id, consent_change_id, "
        "catalogue_model_id, adapter, prompt_hash, page_context, trace_id, reply_language) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            conversation_id,
            user_message_id,
            run.consent_change_id,
            run.catalogue_model_id,
            run.adapter,
            run.prompt_hash,
            None if run.page_context is None else Jsonb(dict(run.page_context)),
            run.trace_id,
            run.reply_language,
        ),
    )
    return (await cur.fetchone())[0]


async def running_run_conversation(conn: AsyncConnection, *, run_id: int) -> UUID | None:
    """The conversation of a run that is still running, or None."""
    cur = await conn.execute(
        "SELECT conversation_id FROM runs WHERE id = %s AND status = 'running'", (run_id,)
    )
    row = await cur.fetchone()
    return None if row is None else row[0]


async def close_run(
    conn: AsyncConnection,
    *,
    run_id: int,
    status: str,
    outcome: str,
    trace_id: bytes | None = None,
    preloaded: list[dict[str, Any]] | None = None,
) -> bool:
    """Close a running run. False when it wasn't running (anymore)."""
    cur = await conn.execute(
        "UPDATE runs SET status = %s, outcome = %s, finished_at = now(), "
        "trace_id = coalesce(%s, trace_id), preloaded = %s "
        "WHERE id = %s AND status = 'running'",
        (status, outcome, trace_id, None if preloaded is None else Jsonb(preloaded), run_id),
    )
    return cur.rowcount == 1


async def list_runs(conn: AsyncConnection, *, conversation_id: UUID) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, user_message_id, status, outcome FROM runs WHERE conversation_id = %s",
            (conversation_id,),
        )
        return await cur.fetchall()
