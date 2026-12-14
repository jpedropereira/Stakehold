"""The conversation service: each public method is one transaction, as one user.

It follows docs/schema.md's writing order. `start_run` saves the user's message and then a
`running` run, in one transaction, before any model call. `finish_run` appends what the run
produced and closes it, whatever the outcome (.claude/rules/conversation-recording.md). Every
write to a conversation's messages locks the conversation row first, so `seq` is allocated without
races. The partial unique index on `runs` still guarantees one running run per conversation if two
requests get past that.

Content is never logged: log lines carry ids, counts and outcomes only.
"""

import logging
from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID

from agent.context.types import StoredPreload
from agent.conversations import repository
from agent.conversations.codec import (
    CONTENT_VERSION,
    ContentError,
    StoredRole,
    decode,
    decode_preloaded,
    encode,
    encode_preloaded,
)
from agent.conversations.domain import (
    PERSONA_MAX,
    Conversation,
    ConversationNotFound,
    History,
    RunAlreadyActive,
    RunNotRunning,
    RunStart,
    RunStatus,
    StartedRun,
    StoredMessage,
    Turn,
    validate_finish,
)
from agent.db.session import user_transaction
from agent.models.types import Message, Role, TextBlock
from psycopg import errors
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_ONE_RUNNING_RUN = "idx_runs_one_running_per_conversation"


class ConversationService:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create_conversation(self, user_id: UUID, *, persona: str) -> Conversation:
        """`persona` is checked against the persona registry by the caller; here only that it
        fits the column."""
        if not persona or len(persona) > PERSONA_MAX:
            raise ValueError(f"persona must be 1 to {PERSONA_MAX} characters")
        async with user_transaction(self._pool, user_id) as conn:
            conversation = await repository.insert_conversation(
                conn, user_id=user_id, persona=persona
            )
        logger.info("conversation_created conversation=%s persona=%s", conversation.id, persona)
        return conversation

    async def get_conversation(self, user_id: UUID, conversation_id: UUID) -> Conversation:
        async with user_transaction(self._pool, user_id) as conn:
            return await _conversation(conn, conversation_id)

    async def list_conversations(self, user_id: UUID, *, limit: int = 50) -> list[Conversation]:
        """Most recently active first."""
        async with user_transaction(self._pool, user_id) as conn:
            return await repository.list_conversations(conn, user_id=user_id, limit=limit)

    async def start_run(
        self,
        user_id: UUID,
        conversation_id: UUID,
        *,
        user_message: str,
        run: RunStart = RunStart(),
    ) -> StartedRun:
        """Save the user's message, then a `running` run answering it.

        Raises `RunAlreadyActive` when the conversation already has a running run, and
        `ValueError` for an empty or whitespace-only message, which the provider would refuse on
        every later replay. Nothing of a refused turn is kept.
        """
        if not user_message.strip():
            raise ValueError("a user message can't be empty")
        role, content = encode(Message(Role.USER, (TextBlock(user_message),)))
        try:
            async with user_transaction(self._pool, user_id) as conn:
                await _conversation(conn, conversation_id, for_update=True)
                seq = await repository.next_seq(conn, conversation_id=conversation_id)
                message_id = await repository.insert_message(
                    conn,
                    conversation_id=conversation_id,
                    seq=seq,
                    role=role.value,
                    content=content,
                    content_version=CONTENT_VERSION,
                    run_id=None,
                    incomplete=False,
                )
                run_id = await repository.insert_run(
                    conn, conversation_id=conversation_id, user_message_id=message_id, run=run
                )
                await repository.touch_conversation(conn, conversation_id=conversation_id)
        except errors.UniqueViolation as exc:
            if exc.diag.constraint_name != _ONE_RUNNING_RUN:
                raise
            logger.info("run_refused conversation=%s reason=run_already_active", conversation_id)
            raise RunAlreadyActive(str(conversation_id)) from None
        logger.info("run_started run=%s conversation=%s seq=%d", run_id, conversation_id, seq)
        return StartedRun(run_id=run_id, user_message_id=message_id, seq=seq)

    async def finish_run(
        self,
        user_id: UUID,
        run_id: int,
        *,
        messages: Sequence[Message],
        status: RunStatus,
        outcome: str,
        incomplete: bool = False,
        trace_id: bytes | None = None,
        preloaded: Sequence[StoredPreload] = (),
    ) -> None:
        """Append what the run produced (assistant messages and tool results, in order) and close
        the run with its status and outcome.

        `preloaded` is what the turn showed with its message (`ContextAssembler.preload_to_show`),
        stored on the run in the same transaction, so a later turn replays it in place. Empty
        when the turn showed none.

        `incomplete` marks the last assistant message as cut off. Raises `RunNotRunning` when the
        run isn't this user's or has already finished, `ValueError` for an undocumented outcome
        or a status that contradicts it, and `ContentError` for a message a run can't store; in
        each case nothing is written.
        """
        status = RunStatus(status)
        validate_finish(status, outcome)
        encoded = [encode(message) for message in messages]
        preloaded_value = encode_preloaded(preloaded)
        if any(role is StoredRole.USER for role, _ in encoded):
            raise ContentError("a run stores assistant and tool messages only")
        last_assistant = max(
            (i for i, (role, _) in enumerate(encoded) if role is StoredRole.ASSISTANT),
            default=None,
        )

        async with user_transaction(self._pool, user_id) as conn:
            conversation_id = await repository.running_run_conversation(conn, run_id=run_id)
            if conversation_id is None:
                raise RunNotRunning(str(run_id))
            await _conversation(conn, conversation_id, for_update=True)
            if not await repository.close_run(
                conn,
                run_id=run_id,
                status=status.value,
                outcome=outcome,
                trace_id=trace_id,
                preloaded=preloaded_value,
            ):
                raise RunNotRunning(str(run_id))
            seq = await repository.next_seq(conn, conversation_id=conversation_id)
            for i, (role, content) in enumerate(encoded):
                await repository.insert_message(
                    conn,
                    conversation_id=conversation_id,
                    seq=seq + i,
                    role=role.value,
                    content=content,
                    content_version=CONTENT_VERSION,
                    run_id=run_id,
                    incomplete=incomplete and i == last_assistant,
                )
            await repository.touch_conversation(conn, conversation_id=conversation_id)
        logger.info(
            "run_recorded run=%s conversation=%s status=%s outcome=%s messages=%d incomplete=%s "
            "preloaded=%d",
            run_id,
            conversation_id,
            status.value,
            outcome,
            len(encoded),
            incomplete,
            len(preloaded),
        )

    async def load_history(self, user_id: UUID, conversation_id: UUID) -> History:
        """The conversation's messages from its cut point on, as the runner's own `Message`s, with
        the reasoning boundary, and the page context and preloaded results each user message was
        sent with."""
        async with user_transaction(self._pool, user_id) as conn:
            conversation = await _conversation(conn, conversation_id)
            cut = conversation.history_cut_seq
            rows = await repository.list_messages(
                conn, conversation_id=conversation_id, from_seq=cut or 0
            )
            page_contexts = await repository.list_page_contexts(
                conn, conversation_id=conversation_id, from_seq=cut or 0
            )
            preloads = await repository.list_preloads(
                conn, conversation_id=conversation_id, from_seq=cut or 0
            )
        messages = tuple(
            StoredMessage(
                id=row["id"],
                seq=row["seq"],
                message=decode(row["role"], row["content"], row["content_version"]),
                run_id=row["run_id"],
                incomplete=row["incomplete"],
            )
            for row in rows
        )
        return History(
            cut_seq=cut,
            messages=messages,
            reasoning_from_seq=conversation.history_reasoning_from_seq,
            page_contexts=page_contexts,
            preloads={seq: decode_preloaded(value) for seq, value in preloads.items()},
        )

    async def load_turns(self, user_id: UUID, conversation_id: UUID) -> list[Turn]:
        """The whole conversation as the user saw it, history cut or not, oldest first."""
        async with user_transaction(self._pool, user_id) as conn:
            await _conversation(conn, conversation_id)
            rows = await repository.list_messages(conn, conversation_id=conversation_id, from_seq=0)
            runs = await repository.list_runs(conn, conversation_id=conversation_id)
        by_message = {run["user_message_id"]: run for run in runs}
        replies: dict[int, list[str]] = {}
        cut_off: set[int] = set()
        turns: list[Turn] = []
        for row in rows:
            message = decode(row["role"], row["content"], row["content_version"])
            if row["role"] == StoredRole.USER.value:
                run = by_message.get(row["id"])
                turns.append(
                    Turn(
                        user_message_id=row["id"],
                        seq=row["seq"],
                        text=_text(message),
                        run_id=None if run is None else run["id"],
                        status=None if run is None else run["status"],
                        outcome=None if run is None else run["outcome"],
                        reply=None,
                        incomplete=False,
                    )
                )
            elif row["role"] == StoredRole.ASSISTANT.value and row["run_id"] is not None:
                text = _text(message)
                if text:
                    replies.setdefault(row["run_id"], []).append(text)
                if row["incomplete"]:
                    cut_off.add(row["run_id"])
        return [
            replace(
                turn,
                reply="\n\n".join(replies[turn.run_id]) if turn.run_id in replies else None,
                incomplete=turn.run_id in cut_off,
            )
            for turn in turns
        ]

    async def set_history_cut(
        self, user_id: UUID, conversation_id: UUID, *, cut_seq: int, reasoning_from_seq: int
    ) -> None:
        """Store a cut the context assembler reported (PD-32, PD-35): where the replayed history
        now starts, and the message below which it's replayed without reasoning. Both only move
        forward: history before the cut is never replayed again, and reasoning once left out
        can't come back.

        Both must land on a message the user typed. A cut on a tool result would replay it
        without the tool call it answers, which the provider refuses, and a cut past the last
        message would empty the history for good. The boundary is the message of the turn that
        cut, so it's at or after the cut. Nothing is written when any check fails.
        """
        if cut_seq < 0:
            raise ValueError("history_cut_seq can't be negative")
        if reasoning_from_seq < cut_seq:
            raise ValueError("the reasoning boundary can't be before the history cut")
        async with user_transaction(self._pool, user_id) as conn:
            conversation = await _conversation(conn, conversation_id, for_update=True)
            if _behind(cut_seq, conversation.history_cut_seq):
                raise ValueError("the history cut only moves forward")
            if _behind(reasoning_from_seq, conversation.history_reasoning_from_seq):
                raise ValueError("the reasoning boundary only moves forward")
            for name, seq in (
                ("the history cut", cut_seq),
                ("the reasoning boundary", reasoning_from_seq),
            ):
                role = await repository.message_role(conn, conversation_id=conversation_id, seq=seq)
                if role != StoredRole.USER.value:
                    raise ValueError(f"{name} must land on a user's message")
            await repository.set_history_cut(
                conn,
                conversation_id=conversation_id,
                cut_seq=cut_seq,
                reasoning_from_seq=reasoning_from_seq,
            )
        logger.info(
            "history_cut conversation=%s seq=%d reasoning_from_seq=%d",
            conversation_id,
            cut_seq,
            reasoning_from_seq,
        )


def _behind(seq: int, stored: int | None) -> bool:
    return stored is not None and seq < stored


def _text(message: Message) -> str:
    return "".join(block.text for block in message.content if isinstance(block, TextBlock))


async def _conversation(conn, conversation_id: UUID, *, for_update: bool = False) -> Conversation:
    conversation = await repository.get_conversation(
        conn, conversation_id=conversation_id, for_update=for_update
    )
    if conversation is None:
        raise ConversationNotFound(str(conversation_id))
    return conversation
