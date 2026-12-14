"""What a turn is made of, as the context assembler sees it."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from agent.models.types import ContentBlock, Message, ToolCall
from agent.preferences.language import ReplyLanguage
from agent.tools.base import ToolResult, ToolStatus


@dataclass(frozen=True)
class TurnInput:
    """One user turn, as the driver hands it to the runner.

    Identity isn't here: it's in `ToolContext`, which the assembler never sees.

    `history` is the conversation's messages from its stored cut (`conversations.history_cut_seq`)
    on, in `seq` order and without gaps, so a message's seq is `history_first_seq` plus its index,
    and the current message's is `history_first_seq + len(history)`. `reasoning_from_seq` is the
    stored `history_reasoning_from_seq`: replayed messages below it go without their reasoning.
    `history_page_contexts` holds the page context each earlier user message was sent with, by its
    seq, so it's replayed where the model first saw it. `history_preloads` holds, by the same seq,
    the preloaded results each earlier turn showed with its message. A turn shows them only when
    they differ from the newest copy the history replays. docs/architecture.md, "History replay"
    and "A changed preload".
    """

    run_id: int
    conversation_id: UUID
    user_message: str
    history: tuple[Message, ...] = ()
    page_context: Mapping[str, Any] | None = None
    history_first_seq: int = 0
    reasoning_from_seq: int | None = None
    history_page_contexts: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    reply_language: ReplyLanguage = ReplyLanguage.ENGLISH
    history_preloads: Mapping[int, tuple[StoredPreload, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class StoredPreload:
    """A preloaded tool result as a turn showed it and `runs.preloaded` stores it: the tool's own
    content serialized as JSON, never the envelope, so replay labels its untrusted paths again
    exactly as the turn that showed it did (docs/schema.md, "The `preloaded` value")."""

    name: str
    content: str
    untrusted_paths: tuple[str, ...] = ()
    is_error: bool = False
    truncated: bool = False


@dataclass(frozen=True)
class HistoryCut:
    """Where history replay starts after a cut, for the driver to store on the conversation.

    `cut_seq` is the seq of the first message still replayed (`history_cut_seq`), and
    `reasoning_from_seq` the seq of the message that made the cut (`history_reasoning_from_seq`):
    the kept messages before it are replayed without their reasoning from then on.
    """

    cut_seq: int
    reasoning_from_seq: int


@dataclass(frozen=True)
class ToolOutcome:
    """A tool call and what came of it. `call_id` is None for a preloaded call."""

    name: str
    call_id: str | None
    status: ToolStatus
    result: ToolResult
    preloaded: bool = False


@dataclass(frozen=True)
class Step:
    """One model call in this turn: what the model said, the calls it made and their outcomes,
    in the order it made them.

    `assistant_content` is the assistant's message as the model produced it: its reasoning, text
    and tool calls, in order. The assembler replays it as is, because a provider can require its
    reasoning blocks back unchanged and in place. `text` and `tool_calls` are the same content,
    flattened.
    """

    text: str
    tool_calls: tuple[ToolCall, ...]
    outcomes: tuple[ToolOutcome, ...]
    assistant_content: tuple[ContentBlock, ...] = ()
