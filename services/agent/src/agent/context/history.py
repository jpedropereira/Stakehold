"""`HistoryPolicy`: which earlier messages of a conversation go in the request.

v1 keeps whole recent turns (docs/architecture.md, "Context assembly"). Summarising the turns it
drops is an open question; it's a Protocol so a summarising policy can replace this one without
touching the assembler.
"""

from collections.abc import Sequence
from typing import Protocol

from agent.models.pricing import estimate_input_tokens
from agent.models.types import Message, ModelRequest, Role, TextBlock


class HistoryPolicy(Protocol):
    def select(self, history: Sequence[Message], budget_tokens: int) -> tuple[Message, ...]:
        """The messages to replay, in order, estimated at no more than `budget_tokens`."""
        ...


class RecentTurnsPolicy:
    """Whole turns, newest first, until the next one wouldn't fit.

    A turn starts at a user message with text and runs to the next one, so a tool call and its
    result are always in the same turn and are kept or dropped together. Turns are contiguous: once
    one doesn't fit, nothing older is kept either, so the model never sees a gap it can't know is
    there. Messages before the first user text (a history cut mid-turn) are dropped, so the
    selection never opens on an orphan tool result.
    """

    def select(self, history: Sequence[Message], budget_tokens: int) -> tuple[Message, ...]:
        kept: list[tuple[Message, ...]] = []
        used = 0
        for turn in reversed(_turns(history)):
            size = _estimate(turn)
            if used + size > budget_tokens:
                break
            kept.append(turn)
            used += size
        return tuple(message for turn in reversed(kept) for message in turn)


def _starts_turn(message: Message) -> bool:
    return message.role is Role.USER and any(isinstance(b, TextBlock) for b in message.content)


def _turns(history: Sequence[Message]) -> list[tuple[Message, ...]]:
    turns: list[list[Message]] = []
    for message in history:
        if _starts_turn(message):
            turns.append([message])
        elif turns:
            turns[-1].append(message)
    return [tuple(turn) for turn in turns]


def _estimate(messages: tuple[Message, ...]) -> int:
    # The same estimate the runner budgets with. It's measured on the raw messages, a little under
    # their labelled size: the budget should leave headroom for that.
    return estimate_input_tokens(ModelRequest(system=(), messages=messages))
