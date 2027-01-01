"""Reading agent's event stream: SSE frames to typed events (PD-25).

agent writes one `event: <type>` line and one `data: <json>` line per frame (agent/api/sse.py).
The parser still follows the SSE rules a little more widely than that, at no cost: a frame's
`data:` lines are joined with newlines, comment lines are skipped, and a frame not closed by a
blank line when the body ends is dropped.

Any frame web can't read raises ValueError, which the client turns into StreamInterrupted: a
half-read answer is shown as incomplete rather than guessed at.
"""

import json
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

from web.agent_client.base import (
    AgentEvent,
    BudgetExceeded,
    ConsentRequired,
    ModelUnavailable,
    NoPermittedModel,
    ProviderConsentRequired,
    RunCompleted,
    RunFailed,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
)


async def frames(lines: AsyncIterable[str]) -> AsyncIterator[tuple[str, str]]:
    """(event type, data) for each complete frame. `lines` has its line endings removed, as
    httpx's aiter_lines gives them."""
    event_type, data = "message", []
    async for line in lines:
        if line == "":
            if data:
                yield event_type, "\n".join(data)
            event_type, data = "message", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event_type = value
        elif field == "data":
            data.append(value)


def _field(body: dict[str, Any], key: str, kind: type) -> Any:
    value = body.get(key)
    # bool is an int subclass: a run id of `true` is a malformed frame, not run 1.
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ValueError(f"{key!r} is not {kind.__name__}: {value!r}")
    return value


def _incomplete(body: dict[str, Any]) -> bool:
    return _field(body, "incomplete", bool) if "incomplete" in body else False


_PARSERS = {
    "run_started": lambda b: RunStarted(run_id=_field(b, "run_id", int)),
    "text_delta": lambda b: TextDelta(text=_field(b, "text", str)),
    "tool_started": lambda b: ToolStarted(
        name=_field(b, "name", str), preloaded=_field(b, "preloaded", bool)
    ),
    "tool_finished": lambda b: ToolFinished(
        name=_field(b, "name", str),
        preloaded=_field(b, "preloaded", bool),
        status=_field(b, "status", str),
    ),
    "run_completed": lambda b: RunCompleted(incomplete=_incomplete(b)),
    "budget_exceeded": lambda b: BudgetExceeded(budget=_field(b, "budget", str)),
    "run_failed": lambda b: RunFailed(reason=_field(b, "reason", str)),
    "consent_required": lambda b: ConsentRequired(),
    "no_permitted_model": lambda b: NoPermittedModel(policy=_field(b, "policy", str)),
    "model_unavailable": lambda b: ModelUnavailable(),
    "provider_consent_required": lambda b: ProviderConsentRequired(),
}


def parse_event(event_type: str, data: str) -> AgentEvent | None:
    """The typed event, or None for a type web doesn't know (action_proposed, or one a later
    agent adds). Raises ValueError for a known type it can't read."""
    parser = _PARSERS.get(event_type)
    if parser is None:
        return None
    body = json.loads(data)  # JSONDecodeError is a ValueError
    if not isinstance(body, dict):
        raise ValueError(f"{event_type} data is not an object")
    return parser(body)
