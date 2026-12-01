"""The `anthropic` adapter: Claude models through the official async SDK.

This is the only module of the `agent` package that imports `anthropic`
(tests/unit/test_import_boundary.py), so no vendor type crosses the `ChatModel` port
(docs/providers.md). It translates both ways: a `ModelRequest` out to a
Messages API request, and the raw event stream back into `ModelEvent`s.

Retries are ours, not the SDK's (`max_retries=0` on the client), because every attempt must be
reported on the port so it can be recorded and billed (.claude/rules/consumption.md). Once any
content has been sent up the port, an attempt is never retried: the user has already seen it.
"""

import json
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal

import anthropic
import anyio
import httpx2
from agent.models.port import ModelCallFailed, ProviderUnavailable
from agent.models.types import (
    AttemptStatus,
    ContentBlock,
    Message,
    ModelCapabilities,
    ModelEvent,
    ModelRequest,
    ReasoningBlock,
    Stop,
    StopReason,
    TextBlock,
    TextDelta,
    ToolCall,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
    UsageReport,
)
from pydantic import BaseModel, ConfigDict

logger = logging.getLogger("agent.models.anthropic")

PROVIDER = "anthropic"

Effort = Literal["low", "medium", "high", "xhigh", "max"]

_EPHEMERAL = {"type": "ephemeral"}

_STOP_REASONS = {
    "end_turn": StopReason.END_TURN,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
}

# HTTP statuses worth another attempt: timeout, conflict, rate limit, and every 5xx (529 included).
_TRANSIENT_STATUSES = {408, 409, 429}
# Error types an `error` event in a 200 stream can carry, worth another attempt.
_TRANSIENT_TYPES = {"overloaded_error", "api_error", "rate_limit_error", "timeout_error"}


class AnthropicOptions(BaseModel):
    """A catalogue entry's options for this adapter.

    `effort` is sent as `output_config.effort` only when set, otherwise the model's own default
    applies. There's no thinking budget: these models think adaptively, and `budget_tokens` is
    refused.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    effort: Effort | None = None


@dataclass(frozen=True)
class RetryPolicy:
    """Attempts per call, counting the first, and the exponential backoff between them.

    A failure's `retry-after` wins over a shorter backoff. Every delay is capped at `max_delay`,
    because the turn's wall clock (120 s by default) is short. A `retry-after` longer than
    `max_delay` isn't retried at all: an attempt before it has passed would be refused again, and
    each attempt is recorded and may be billed.
    """

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")


# -- the request ---------------------------------------------------------------------------------


def to_anthropic_params(
    request: ModelRequest,
    *,
    model_name: str,
    options: AnthropicOptions,
    max_output_tokens: int,
    model_max: int | None = None,
) -> dict[str, Any]:
    """The Messages API request for `request`.

    Sampling parameters other than the output limit are never sent: the current Claude models
    refuse non-default values. `reasoning_budget_tokens` is ignored for the same reason; they think
    adaptively, and `effort` is the control.
    """
    limit = request.sampling.max_output_tokens or max_output_tokens
    if model_max is not None:
        limit = min(limit, model_max)
    params: dict[str, Any] = {
        "model": model_name,
        "max_tokens": limit,
        "messages": _messages(request.messages),
    }
    if request.system:
        params["system"] = [_system_block(b.text, b.cache_breakpoint) for b in request.system]
    if request.tools:
        params["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": dict(t.input_schema)}
            for t in request.tools
        ]
    if options.effort is not None:
        params["output_config"] = {"effort": options.effort}
    return params


def _system_block(text: str, breakpoint: bool) -> dict[str, Any]:
    block: dict[str, Any] = {"type": "text", "text": text}
    if breakpoint:
        block["cache_control"] = _EPHEMERAL
    return block


def _messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """The messages, less any left with no block (another provider's reasoning only), which the
    API refuses.

    A thinking block can't carry a cache breakpoint, so a message's breakpoint goes on its last
    block that can. A message with no such block moves it to the closest earlier one: a shorter
    cached prefix still hits, where a lost breakpoint misses every turn."""
    sent: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        content = [b for b in (_content_block(block) for block in message.content) if b is not None]
        if message.cache_breakpoint and not _mark_breakpoint(content):
            if not any(_mark_breakpoint(earlier["content"]) for earlier in reversed(sent)):
                logger.warning("cache_breakpoint_dropped message=%d", index)
        if content:
            sent.append({"role": str(message.role), "content": content})
    return sent


def _mark_breakpoint(content: list[dict[str, Any]]) -> bool:
    for block in reversed(content):
        if block["type"] not in ("thinking", "redacted_thinking"):
            block["cache_control"] = _EPHEMERAL
            return True
    return False


def _content_block(block: ContentBlock) -> dict[str, Any] | None:
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text}
    if isinstance(block, ToolCallBlock):
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": dict(block.args)}
    if isinstance(block, ToolResultBlock):
        result: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": block.call_id,
            "content": block.content,
        }
        if block.is_error:
            result["is_error"] = True
        return result
    if isinstance(block, ReasoningBlock):
        # Sent back exactly as received: Anthropic checks the signature. Another provider's
        # reasoning means nothing here.
        return dict(block.payload) if block.provider == PROVIDER else None
    raise TypeError(f"unsupported content block {type(block).__name__}")


# -- the stream ----------------------------------------------------------------------------------


class _Failure(Exception):
    """Why an attempt failed: a code and status we can show, never the provider's message."""

    def __init__(
        self, code: str, status: int | None, transient: bool, retry_after: float | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.transient = transient
        self.retry_after = retry_after


@dataclass
class _Block:
    kind: str
    tool_id: str = ""
    tool_name: str = ""
    parts: list[str] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Attempt:
    number: int
    usage: Usage = field(default_factory=Usage)
    content_sent: bool = False
    blocks: dict[int, _Block] = field(default_factory=dict)
    response_id: str | None = None
    response_model: str | None = None
    stop_reason: str | None = None
    # A tool call whose arguments didn't parse. Fine if the output limit cut it off, which only
    # the stop reason, still to come, can tell.
    unparsed_call: bool = False


class AnthropicChatModel:
    def __init__(
        self,
        *,
        model_name: str,
        capabilities: ModelCapabilities,
        options: AnthropicOptions,
        default_max_output_tokens: int | None,
        client: anthropic.AsyncAnthropic,
        retry: RetryPolicy = RetryPolicy(),
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.model_name = model_name
        self.client = client
        self._capabilities = capabilities
        self._options = options
        self._max_output_tokens = default_max_output_tokens or capabilities.max_output_tokens
        self._retry = retry
        self._sleep = sleep
        self._jitter = jitter

    async def aclose(self) -> None:
        """Close the provider client and its connection pool, at the driver's shutdown."""
        await self.client.close()

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        params = to_anthropic_params(
            request,
            model_name=self.model_name,
            options=self._options,
            max_output_tokens=self._max_output_tokens,
            model_max=self._capabilities.max_output_tokens,
        )
        number = 0
        while True:
            number += 1
            attempt = _Attempt(number)
            try:
                # Closed with the call, so an abandoned call closes its response at once.
                async with aclosing(self._attempt(params, attempt)) as events:
                    async for event in events:
                        yield event
                return
            except Exception as exc:  # cancellation is a BaseException and passes through
                failure = _classify(exc)
            # Whatever the provider had reported, since a failed attempt can still be billed.
            yield UsageReport(number, AttemptStatus.ERROR, attempt.usage)
            if not failure.transient:
                raise ModelCallFailed(failure.code, failure.status) from None
            too_long = (failure.retry_after or 0.0) > self._retry.max_delay
            if attempt.content_sent or too_long or number >= self._retry.max_attempts:
                raise ProviderUnavailable(failure.code, failure.status) from None
            delay = self._delay(number, failure.retry_after)
            logger.warning(
                "model_retry model=%s attempt=%d error=%s status=%s delay_ms=%d",
                self.model_name,
                number,
                failure.code,
                failure.status if failure.status is not None else "none",
                round(delay * 1000),
            )
            await self._sleep(delay)

    def _delay(self, attempt: int, retry_after: float | None) -> float:
        backoff = self._retry.base_delay * 2 ** (attempt - 1)
        backoff *= 0.5 + 0.5 * self._jitter()
        if retry_after is not None:
            backoff = max(backoff, retry_after)
        return min(backoff, self._retry.max_delay)

    async def _attempt(
        self, params: dict[str, Any], attempt: _Attempt
    ) -> AsyncIterator[ModelEvent]:
        stream = await self.client.messages.create(**params, stream=True)
        try:
            async for raw in stream:
                for event in self._on_event(raw, attempt):
                    if not isinstance(event, UsageReport):
                        attempt.content_sent = True
                    yield event
                if raw.type == "message_stop":
                    if attempt.unparsed_call and attempt.stop_reason != "max_tokens":
                        raise _Failure("invalid_tool_arguments", None, transient=False)
                    reason = _STOP_REASONS.get(attempt.stop_reason or "", StopReason.OTHER)
                    yield Stop(reason, attempt.response_id, attempt.response_model)
                    yield UsageReport(attempt.number, AttemptStatus.OK, attempt.usage)
                    return
        finally:
            await stream.close()
        raise _Failure("stream_incomplete", None, transient=True)

    def _on_event(self, raw: Any, attempt: _Attempt) -> Sequence[ModelEvent]:
        kind = raw.type
        if kind == "message_start":
            attempt.response_id = raw.message.id
            attempt.response_model = raw.message.model
            attempt.usage = _usage(raw.message.usage, attempt.usage)
            return [UsageReport(attempt.number, AttemptStatus.OK, attempt.usage, final=False)]
        if kind == "message_delta":
            attempt.stop_reason = raw.delta.stop_reason
            attempt.usage = _usage(raw.usage, attempt.usage)
            return [UsageReport(attempt.number, AttemptStatus.OK, attempt.usage, final=False)]
        if kind == "content_block_start":
            block = raw.content_block
            if block.type == "tool_use":
                attempt.blocks[raw.index] = _Block("tool_use", block.id, block.name)
            elif block.type in ("thinking", "redacted_thinking"):
                attempt.blocks[raw.index] = _Block("reasoning", payload=block.model_dump())
            elif block.type == "text":
                attempt.blocks[raw.index] = _Block("text")
                if block.text:
                    return [TextDelta(block.text)]
            return []
        if kind == "content_block_delta":
            return self._on_delta(raw, attempt)
        if kind == "content_block_stop":
            return self._on_block_stop(attempt.blocks.pop(raw.index, None), attempt)
        return []

    def _on_delta(self, raw: Any, attempt: _Attempt) -> Sequence[ModelEvent]:
        block = attempt.blocks.get(raw.index)
        delta = raw.delta
        if block is None:
            return []
        if delta.type == "text_delta":
            return [TextDelta(delta.text)] if delta.text else []
        if delta.type == "input_json_delta":
            block.parts.append(delta.partial_json)
        elif delta.type == "thinking_delta":
            block.payload["thinking"] = block.payload.get("thinking", "") + delta.thinking
        elif delta.type == "signature_delta":
            block.payload["signature"] = block.payload.get("signature", "") + delta.signature
        return []

    def _on_block_stop(self, block: _Block | None, attempt: _Attempt) -> Sequence[ModelEvent]:
        if block is None:
            return []
        if block.kind == "tool_use":
            args = _tool_args(block.parts)
            if args is None:
                # Dropped: a call cut off by the output limit is never run (the run ends
                # incomplete). Any other stop fails the attempt at `message_stop`.
                attempt.unparsed_call = True
                return []
            return [ToolCall(block.tool_id, block.tool_name, args)]
        if block.kind == "reasoning":
            return [ReasoningBlock(PROVIDER, _reasoning_payload(block.payload))]
        return []


def _tool_args(parts: Sequence[str]) -> Mapping[str, Any] | None:
    """The arguments, or None if they aren't JSON, which may be a call cut off part way."""
    raw = "".join(parts)
    if not raw.strip():
        return {}
    try:
        args = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(args, dict):
        raise _Failure("invalid_tool_arguments", None, transient=False)
    return args


def _reasoning_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Only the fields the API takes back: the SDK's model may add optional ones as None."""
    if payload.get("type") == "redacted_thinking":
        return {"type": "redacted_thinking", "data": payload.get("data", "")}
    return {
        "type": "thinking",
        "thinking": payload.get("thinking", ""),
        "signature": payload.get("signature", ""),
    }


def _usage(reported: Any, previous: Usage) -> Usage:
    """Anthropic's counts are cumulative: a count it restates replaces the previous one."""

    def count(name: str, before: int) -> int:
        value = getattr(reported, name, None)
        return before if value is None else value

    cache_write = count("cache_creation_input_tokens", previous.cache_write_tokens)
    breakdown = getattr(reported, "cache_creation", None)
    write_1h = previous.cache_write_1h_tokens
    if breakdown is not None and breakdown.ephemeral_1h_input_tokens is not None:
        write_1h = breakdown.ephemeral_1h_input_tokens
    return Usage(
        input_tokens=count("input_tokens", previous.input_tokens),
        output_tokens=count("output_tokens", previous.output_tokens),
        cache_read_tokens=count("cache_read_input_tokens", previous.cache_read_tokens),
        cache_write_tokens=cache_write,
        cache_write_1h_tokens=min(write_1h, cache_write),
    )


def _classify(exc: Exception) -> _Failure:
    """A code and status only. The SDK's exceptions carry the provider's message, which can echo
    the request, so nothing else is kept."""
    if isinstance(exc, _Failure):
        return exc
    if isinstance(exc, anthropic.APIStatusError):
        code = exc.type or f"http_{exc.status_code}"
        if exc.status_code == 200:
            # An `error` event inside a stream: classified by its type, and it has no status.
            return _Failure(code, None, transient=code in _TRANSIENT_TYPES)
        transient = exc.status_code in _TRANSIENT_STATUSES or exc.status_code >= 500
        return _Failure(code, exc.status_code, transient, _retry_after(exc))
    if isinstance(exc, anthropic.APITimeoutError):
        return _Failure("timeout", None, transient=True)
    if isinstance(exc, anthropic.APIConnectionError | httpx2.TransportError):
        # The SDK wraps a failure to connect; a connection lost mid-stream comes as httpx2's own.
        return _Failure("connection_error", None, transient=True)
    return _Failure(f"unexpected_{type(exc).__name__}", None, transient=False)


def _retry_after(exc: anthropic.APIStatusError) -> float | None:
    value = exc.response.headers.get("retry-after")
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None
