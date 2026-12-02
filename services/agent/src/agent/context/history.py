"""`HistoryPolicy`: where in a conversation's history the request starts.

History is append-only: every earlier message is replayed exactly as it was sent, because Claude's
signed reasoning is invalidated by any edit, move or drop of a message before it, and the prompt
cache with it. A policy can only cut, and only rarely: docs/architecture.md, "History replay".
Summarising what a cut drops is an open question; it's a Protocol so a summarising policy can
replace this one without touching the assembler.
"""

from collections.abc import Sequence
from typing import Protocol

from agent.models.pricing import estimate_input_tokens
from agent.models.types import Message, ModelRequest, Role, TextBlock


class HistoryPolicy(Protocol):
    def select(self, history: Sequence[Message], budget_tokens: int) -> int:
        """The index of the first message to replay. `first_turn(history)` keeps everything (less
        any messages before the first turn), and anything above it is a cut. What it keeps is
        estimated at no more than `budget_tokens`."""
        ...


def first_turn(history: Sequence[Message]) -> int:
    """The index of the first user message with text, where the first whole turn starts, or
    `len(history)` when there is none. Messages before it are an orphan prefix (a history loaded
    from mid-turn): dropping them isn't a cut, since it changes nothing the budget asked for."""
    return next((i for i, m in enumerate(history) if _starts_turn(m)), len(history))


class AppendOnlyPolicy:
    """Everything while it fits, then one deep cut to the newest whole turns within half the budget,
    or to the newest turn alone when it's over half the budget but fits the whole.

    A window that slid every turn would drop a message every turn, and with it the reasoning and
    the cache of every turn kept. Cutting to half the budget leaves room for many turns to append
    before the next cut.

    A turn starts at a user message with text and runs to the next one, so a tool call and its
    result are always kept or dropped together. Kept turns are contiguous: once one doesn't fit,
    nothing older is kept either, so the model never sees a gap it can't know is there. A history
    that opens before its first user text (mid-turn) starts at it, so a request never opens on an
    orphan tool result. Leaving out that orphan prefix isn't a cut (`first_turn`).
    """

    def select(self, history: Sequence[Message], budget_tokens: int) -> int:
        first = first_turn(history)
        # Measured from the first turn: an orphan prefix is never replayed, so it can't overflow.
        if _estimate(tuple(history[first:])) <= budget_tokens:
            return first
        turns = _turns(history)
        start = len(history)
        used = 0
        for turn_start, turn in reversed(turns):
            size = _estimate(turn)
            if used + size > budget_tokens // 2:
                break
            start = turn_start
            used += size
        if start == len(history) and turns and _estimate(turns[-1][1]) <= budget_tokens:
            # The newest turn alone is over half the budget (a large tool result) but fits the
            # whole: it's kept, since it's the turn the next question most likely follows on.
            # The next turn appended will likely overflow and cut again.
            start = turns[-1][0]
        return start


def _starts_turn(message: Message) -> bool:
    return message.role is Role.USER and any(isinstance(b, TextBlock) for b in message.content)


def _turns(history: Sequence[Message]) -> list[tuple[int, tuple[Message, ...]]]:
    """Each turn with the index of its first message. Messages before the first user text belong
    to no turn."""
    turns: list[tuple[int, list[Message]]] = []
    for i, message in enumerate(history):
        if _starts_turn(message):
            turns.append((i, [message]))
        elif turns:
            turns[-1][1].append(message)
    return [(start, tuple(turn)) for start, turn in turns]


def _estimate(messages: tuple[Message, ...]) -> int:
    # The same estimate the runner budgets with. The assembler passes the messages with each
    # replayed page context in place, but otherwise raw: a little under their labelled size, and
    # the budget should leave headroom for that.
    return estimate_input_tokens(ModelRequest(system=(), messages=messages))
