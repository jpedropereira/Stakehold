"""agent's events to the chat panel's stream (chat-ui.md, "Transport"; PD-25).

The browser gets server-rendered HTML fragments, one per SSE event, and its script only puts each
in place: it never builds markup from text, so escaping stays with web's templates.

| Event      | Data                                       | The script                      |
|------------|--------------------------------------------|---------------------------------|
| `answer`   | Pedro's whole message so far (busy)        | replaces the live message       |
| `status`   | the status line's content                  | replaces the status line        |
| `done`     | the final message, with its note or banner | replaces it, restores Send      |
| `announce` | plain text for the screen-reader region    | sets the region's textContent   |

The route sends what comes before these (the user's message, the conversation's id, or why no
answer could start).

Each `answer` re-renders the whole message, not the new text: rendering a fragment of markdown
would show a `**` with no partner yet, or a list cut mid-item. Flushes are throttled to one per
150ms, and `done` always carries the full text, so a held-back delta is never lost. The cost is
bytes growing with the square of the answer's length: a few hundred KB at the 8k output budget.
"""

import time
from collections.abc import AsyncIterator, Callable
from typing import Protocol

from web.agent_client.base import (
    TERMINAL_EVENTS,
    AgentEvent,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
)
from web.agent_client.errors import StreamInterrupted
from web.pedro_view import (
    Ending,
    ending_from_event,
    interrupted,
    tool_failed_label,
    tool_label,
)

FLUSH_INTERVAL_SECONDS = 0.15


class Fragments(Protocol):
    def answer(self, text: str) -> str:
        """Pedro's message while it streams."""
        ...

    def status(self, label: str) -> str:
        """The status line's content; "" clears it."""
        ...

    def done(self, text: str, ending: Ending) -> str:
        """Pedro's finished message, with what its ending adds (a note or a banner)."""
        ...


def announcement(ending: Ending) -> str:
    """What the screen-reader region says when a run ends: the outcome's lead, never the
    answer itself, which the user then reads in the log."""
    if ending.kind == "consent":
        return "Pedro is off."
    if ending.kind == "model_unavailable":
        return "Your chosen model is unavailable."
    if ending.kind == "provider_consent_required":
        return "Confirm AI processing for OpenAI."
    if ending.kind == "provider":
        return "The AI model provider isn't answering."
    if ending.kind == "failed":
        return "Pedro couldn't finish this answer."
    if ending.kind == "budget":
        return "Pedro reached his limit for one answer."
    if ending.incomplete:
        return "Pedro's answer is incomplete."
    return "Pedro answered."


def encode(event: str, data: str) -> str:
    """One SSE frame. Every line of `data` gets its own `data:` line, as SSE requires; CR and
    CRLF are line ends too, so they're normalised first rather than splitting a frame."""
    lines = data.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return f"event: {event}\n" + "".join(f"data: {line}\n" for line in lines) + "\n"


class _ToolStatus:
    """The status line: the most recent unfinished tool's label, else the last failure's, which
    stays until the run ends (Pedro says so in his answer too; this is the live view of it)."""

    def __init__(self) -> None:
        self._running: list[str] = []
        self._failed: str | None = None

    def started(self, name: str) -> str:
        self._running.append(name)
        return self.label()

    def finished(self, name: str, status: str) -> str:
        if name in self._running:
            # The last one started under that name: parallel calls can share a tool.
            del self._running[len(self._running) - 1 - self._running[::-1].index(name)]
        if status != "ok":
            self._failed = tool_failed_label(name)
        return self.label()

    def label(self) -> str:
        if self._running:
            return tool_label(self._running[-1])
        return self._failed or ""


async def answer_events(
    events: AsyncIterator[AgentEvent],
    fragments: Fragments,
    *,
    clock: Callable[[], float] = time.monotonic,
    interval: float = FLUSH_INTERVAL_SECONDS,
) -> AsyncIterator[tuple[str, str]]:
    """(SSE event name, data) pairs for one answer, ending with `done` and `announce`."""
    text = ""
    # A tool ran since the last text, so the next text is a new step's. agent joins a saved
    # reply's steps with a blank line, and the live answer has to read the same.
    new_step = False
    # Set by run_started, which agent sends before any text.
    last_flush = float("-inf")
    tools = _ToolStatus()
    ending = interrupted()
    try:
        async for event in events:
            if isinstance(event, RunStarted):
                last_flush = clock()
                yield "answer", fragments.answer("")
                yield "announce", "Pedro is answering."
            elif isinstance(event, TextDelta):
                if new_step and text and event.text:
                    text += "\n\n"
                new_step = new_step and not event.text
                text += event.text
                now = clock()
                if now - last_flush >= interval:
                    last_flush = now
                    yield "answer", fragments.answer(text)
            elif isinstance(event, ToolStarted) and not event.preloaded:
                new_step = True
                label = tools.started(event.name)
                yield "status", fragments.status(label)
                yield "announce", label
            elif isinstance(event, ToolFinished) and not event.preloaded:
                new_step = True
                yield "status", fragments.status(tools.finished(event.name, event.status))
            elif isinstance(event, TERMINAL_EVENTS):
                ending = ending_from_event(event, has_text=bool(text))
                break
    except StreamInterrupted:
        ending = interrupted()
    yield "status", fragments.status("")
    yield "done", fragments.done(text, ending)
    yield "announce", announcement(ending)
