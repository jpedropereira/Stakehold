"""`AgentEvent`s as Server-Sent Events, the stream `web` reads (docs/architecture.md, "Chat UX
contract with web").

One frame per event: `event: <type>` and one `data:` line holding the event as JSON, with its
`type` repeated so a consumer can read the data alone. JSON escapes newlines, so text never splits
a frame. Money is a decimal string, never a float. `agent` never sends HTML: `web` renders.
"""

import json
from dataclasses import asdict
from decimal import Decimal
from typing import Any
from uuid import UUID

import anyio
from agent.runtime.events import AgentEvent
from starlette.responses import StreamingResponse

MEDIA_TYPE = "text/event-stream"

# No caching, and no buffering by a proxy in front (nginx honours X-Accel-Buffering), so each
# event reaches web as it's produced.
HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(f"{type(value).__name__} isn't JSON-encodable")


def encode(event: AgentEvent) -> bytes:
    data = {"type": event.type, **asdict(event)}
    body = json.dumps(data, default=_default, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event.type}\ndata: {body}\n\n".encode("utf-8")


class EventStreamResponse(StreamingResponse):
    """A `StreamingResponse` that always closes its body iterator.

    Starlette cancels the response when the client disconnects. If that happens while the
    generator is suspended at a `yield` (the response was sending), nothing else closes it, and its
    `finally`, which records the run, would wait for garbage collection. Closing it here, shielded,
    makes the abort path run at once.
    """

    def __init__(self, content, **kwargs) -> None:
        super().__init__(content, media_type=MEDIA_TYPE, headers=HEADERS, **kwargs)

    async def stream_response(self, send) -> None:
        try:
            await super().stream_response(send)
        finally:
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                with anyio.CancelScope(shield=True):
                    await aclose()
