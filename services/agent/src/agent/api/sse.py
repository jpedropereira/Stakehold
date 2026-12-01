"""`AgentEvent`s as Server-Sent Events, the stream `web` reads (docs/architecture.md, "Chat UX
contract with web").

One frame per event: `event: <type>` and one `data:` line holding the event as JSON, with its
`type` repeated so a consumer can read the data alone. JSON escapes newlines, so text never splits
a frame. Money is a decimal string, never a float. `agent` never sends HTML: `web` renders.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from decimal import Decimal
from typing import Any
from uuid import UUID

import anyio
from agent.runtime.events import AgentEvent
from starlette.responses import StreamingResponse

logger = logging.getLogger(__name__)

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
    """A `StreamingResponse` that always closes its stream, and then calls `on_close`.

    Starlette cancels the response when the client disconnects, and two cases would otherwise
    skip the turn's `finally`, which records the run:

    - the generator is suspended at a `yield` (the response was blocked sending). Nothing else
      closes it, so its `finally` would wait for garbage collection. It's closed here.
    - the generator never started (the client went away while the response was starting).
      Closing a generator that never ran doesn't run its body, `finally` included. `on_close`
      covers that: the turn's `abandon`, which closes the run unless the stream already did.

    Both run shielded, after the response, however it ended. A failure closing the stream is
    logged, not raised, so it can't skip `on_close`.
    """

    def __init__(
        self,
        content,
        *,
        on_close: Callable[[], Awaitable[None]] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(content, media_type=MEDIA_TYPE, headers=HEADERS, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                aclose = getattr(self.body_iterator, "aclose", None)
                if aclose is not None:
                    try:
                        await aclose()
                    except Exception as exc:
                        logger.error("stream_close_failed error=%s", type(exc).__name__)
                if self._on_close is not None:
                    await self._on_close()
