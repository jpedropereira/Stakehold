"""What a turn is made of, as the context assembler sees it."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent.models.types import ContentBlock, Message, ToolCall
from agent.tools.base import ToolResult, ToolStatus


@dataclass(frozen=True)
class TurnInput:
    """One user turn, as the driver hands it to the runner.

    Identity isn't here: it's in `ToolContext`, which the assembler never sees.
    """

    run_id: int
    conversation_id: UUID
    user_message: str
    history: tuple[Message, ...] = ()
    page_context: Mapping[str, Any] | None = None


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
