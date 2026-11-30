"""A `ChatModel` that replays scripted events, so loop behaviour is deterministic and free.

It lives in the package, not in tests, so the eval harness's free smoke run can use it too.
"""

from collections.abc import AsyncIterator, Sequence
from typing import Final

import anyio
from agent.models.types import (
    AttemptStatus,
    ModelCapabilities,
    ModelEvent,
    ModelRequest,
    ReasoningBlock,
    Stop,
    StopReason,
    TextDelta,
    ToolCall,
    Usage,
    UsageReport,
)


class _Hang:
    def __repr__(self) -> str:
        return "HANG"


class Pause:
    """Sleep this long before the next scripted item."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds


HANG: Final = _Hang()
"""Block until cancelled, like a stream that stopped sending."""

ScriptItem = ModelEvent | BaseException | _Hang | Pause

DEFAULT_CAPABILITIES = ModelCapabilities(
    tool_calling=True,
    parallel_tool_calls=True,
    streaming=True,
    context_window=200_000,
    max_output_tokens=8_000,
    prompt_caching=True,
    reasoning=False,
)


class ScriptedChatModel:
    """Each `stream` call replays the next script and records the request it was given."""

    def __init__(
        self,
        scripts: Sequence[Sequence[ScriptItem]],
        capabilities: ModelCapabilities = DEFAULT_CAPABILITIES,
    ) -> None:
        self._scripts = list(scripts)
        self._capabilities = capabilities
        self.requests: list[ModelRequest] = []

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        self.requests.append(request)
        if not self._scripts:
            raise AssertionError(f"no script left for model call {len(self.requests)}")
        for item in self._scripts.pop(0):
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, _Hang):
                await anyio.sleep_forever()
            elif isinstance(item, Pause):
                await anyio.sleep(item.seconds)
            else:
                yield item


def answer(
    text: str,
    usage: Usage = Usage(),
    stop: StopReason = StopReason.END_TURN,
) -> list[ScriptItem]:
    """A one-attempt call that answers with `text`."""
    return [
        TextDelta(text),
        Stop(stop),
        UsageReport(attempt=1, status=AttemptStatus.OK, usage=usage),
    ]


def tool_step(
    *calls: ToolCall,
    usage: Usage = Usage(),
    text: str = "",
    reasoning: Sequence[ReasoningBlock] = (),
) -> list[ScriptItem]:
    """A one-attempt call that asks for `calls`, after its `reasoning` and `text`."""
    items: list[ScriptItem] = [*reasoning]
    if text:
        items.append(TextDelta(text))
    return [
        *items,
        *calls,
        Stop(StopReason.TOOL_USE),
        UsageReport(attempt=1, status=AttemptStatus.OK, usage=usage),
    ]
