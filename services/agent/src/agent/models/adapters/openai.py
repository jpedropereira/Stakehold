"""Translate the model port to stateless OpenAI Responses requests."""

import json
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import isfinite
from typing import Any

import anyio
import httpx2
from agent.models.adapters.retry import RetryPolicy
from agent.models.port import ModelCallFailed, ProviderUnavailable
from agent.models.pricing import estimate_serialized_tokens
from agent.models.types import (
    AttemptStatus,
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
from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai.types import responses
from openai.types.shared import ReasoningEffort
from pydantic import BaseModel, ConfigDict

logger = logging.getLogger("agent.models.openai")
_PROVIDER = "openai"
_TRANSIENT_CODES = {
    "server_error",
    "rate_limit_exceeded",
    "timeout",
    "overloaded",
    "vector_store_timeout",
}


class OpenAIOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    effort: ReasoningEffort = None


def _stored_item(block: object, model_name: str) -> Mapping[str, Any]:
    if isinstance(block, ReasoningBlock) and block.provider == _PROVIDER:
        item = block.payload.get("item")
        if block.payload.get("model") == model_name and isinstance(item, Mapping):
            return item
    return {}


def _input_items(request: ModelRequest, model_name: str) -> Iterator[dict[str, Any]]:
    for message in request.messages:
        pending_reasoning: list[dict[str, Any]] = []
        for index, block in enumerate(message.content):
            if isinstance(block, (TextBlock, ToolCallBlock)):
                if isinstance(block, TextBlock):
                    if not block.text:
                        continue
                    fallback = {"role": message.role.value, "content": block.text}
                else:
                    fallback = {
                        "type": "function_call",
                        "call_id": block.id,
                        "name": block.name,
                        "arguments": json.dumps(dict(block.args)),
                    }
                following = message.content[index + 1] if index + 1 < len(message.content) else None
                original = _stored_item(following, model_name)
                if _matches_output(block, original):
                    yield from pending_reasoning
                    yield dict(original)
                else:
                    # Older history, model switches, and history cuts can lack provider items.
                    # Never attach reasoning to a reconstructed output item.
                    yield fallback
                pending_reasoning.clear()
            elif isinstance(block, ToolResultBlock):
                yield {
                    "type": "function_call_output",
                    "call_id": block.call_id,
                    "output": (
                        f"Tool call failed.\n{block.content}" if block.is_error else block.content
                    ),
                }
            elif isinstance(block, ReasoningBlock):
                item = _stored_item(block, model_name)
                if (
                    item.get("type") == "reasoning"
                    and item.get("encrypted_content")
                    and item.get("status") in {None, "completed"}
                ):
                    pending_reasoning.append(dict(item))


def _matches_output(block: TextBlock | ToolCallBlock, item: Mapping[str, Any]) -> bool:
    if isinstance(block, ToolCallBlock):
        return (
            item.get("type") == "function_call"
            and bool(item.get("id"))
            and item.get("call_id") == block.id
            and item.get("name") == block.name
        )
    return (
        item.get("type") == "message"
        and bool(item.get("id"))
        and block.text
        == "".join(part["text"] for part in item["content"] if part["type"] == "output_text")
    )


def _input_params(request: ModelRequest, model_name: str) -> dict[str, Any]:
    params: dict[str, Any] = {"input": list(_input_items(request, model_name))}
    if request.system:
        params["instructions"] = "\n\n".join(block.text for block in request.system)
    if request.tools:
        params["tools"] = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.input_schema),
                "strict": False,
            }
            for tool in request.tools
        ]
    return params


def estimate_input_tokens(request: ModelRequest, model_name: str) -> int:
    return estimate_serialized_tokens(_input_params(request, model_name))


class OpenAIChatModel:
    def __init__(
        self,
        *,
        model_name: str,
        client: AsyncOpenAI,
        capabilities: ModelCapabilities,
        options: OpenAIOptions,
        default_max_output_tokens: int | None,
        retry: RetryPolicy = RetryPolicy(),
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.model_name = model_name
        self.client = client
        self._capabilities = capabilities
        self._options = options
        self._output_limit = default_max_output_tokens or capabilities.max_output_tokens
        self._retry = retry
        self._sleep = sleep
        self._jitter = jitter

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    async def aclose(self) -> None:
        await self.client.close()

    def _params(self, request: ModelRequest) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model_name,
            **_input_params(request, self.model_name),
            "store": False,
            "service_tier": "default",
            "max_output_tokens": min(
                request.sampling.max_output_tokens or self._output_limit,
                self.capabilities.max_output_tokens,
            ),
        }
        if self.capabilities.reasoning:
            params["include"] = ["reasoning.encrypted_content"]
            if self._options.effort is not None:
                params["reasoning"] = {"effort": self._options.effort}
        if request.tools:
            params["parallel_tool_calls"] = self.capabilities.parallel_tool_calls
        return params

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        params = self._params(request)
        for number in range(1, self._retry.max_attempts + 1):
            attempt = _Attempt(number, self.model_name)
            try:
                async with aclosing(self._attempt(params, attempt)) as events:
                    async for event in events:
                        if isinstance(event, (TextDelta, ToolCall, ReasoningBlock)):
                            attempt.content_sent = True
                        yield event
                return
            except Exception as exc:
                failure = _classify(exc)
            yield UsageReport(number, AttemptStatus.ERROR, attempt.usage)
            if not failure.transient:
                raise ModelCallFailed(failure.code, failure.status) from None
            if (
                attempt.content_sent
                or number == self._retry.max_attempts
                or failure.retry_after > self._retry.max_delay
            ):
                raise ProviderUnavailable(failure.code, failure.status) from None
            delay = self._retry.delay(number, failure.retry_after, self._jitter())
            logger.warning(
                "model_retry model=%s attempt=%d error=%s status=%s delay_ms=%d",
                self.model_name,
                number,
                failure.code,
                failure.status,
                round(delay * 1000),
            )
            await self._sleep(delay)

    async def _attempt(
        self, params: dict[str, Any], attempt: "_Attempt"
    ) -> AsyncIterator[ModelEvent]:
        yield attempt.progress()
        stream = await self.client.responses.create(**params, stream=True)
        response: responses.Response | None = None
        try:
            async for raw in stream:
                if raw.type in {"response.completed", "response.incomplete", "response.failed"}:
                    response = raw.response
                    attempt.update_usage(response)
                    yield attempt.progress()
                    if raw.type == "response.failed":
                        raise _stream_failure(getattr(response.error, "code", None))
                    break
                if raw.type in {"response.created", "response.in_progress"}:
                    if attempt.update_usage(raw.response):
                        yield attempt.progress()
                elif raw.type == "error":
                    raise _stream_failure(raw.code)
                else:
                    for event in attempt.accept(raw):
                        yield event
        finally:
            # A turn deadline cancels the active read and would also cancel an unshielded close.
            with anyio.CancelScope(shield=True):
                await stream.close()
        if response is None:
            raise _Failure("stream_incomplete", transient=True)

        reason = attempt.stop_reason(response)
        for event in attempt.finish(response, reason):
            yield event
        if reason is StopReason.END_TURN and attempt.has_calls:
            reason = StopReason.TOOL_USE
        yield Stop(reason, response.id, response.model)
        yield UsageReport(attempt.number, AttemptStatus.OK, attempt.usage)


@dataclass
class _Output:
    text: list[str] = field(default_factory=list)
    item: responses.ResponseOutputItem | None = None
    streamed_text: bool = False


@dataclass
class _Attempt:
    number: int
    model_name: str
    usage: Usage = field(default_factory=Usage)
    content_sent: bool = False
    has_calls: bool = False
    refusal: bool = False
    next_index: int = 0
    output: dict[int, _Output] = field(default_factory=dict)

    def progress(self) -> UsageReport:
        return UsageReport(self.number, AttemptStatus.OK, self.usage, final=False)

    def update_usage(self, response: responses.Response) -> bool:
        usage = response.usage
        if usage is None:
            return False
        details = usage.input_tokens_details
        cached = details.cached_tokens
        # Earlier Responses models and recordings may lack cache-write usage.
        writes = getattr(details, "cache_write_tokens", 0) or 0
        write_details = getattr(details, "cache_write_tokens_details", None)
        long_writes = 0 if write_details is None else write_details.ttl_12h_tokens
        self.usage = Usage(
            input_tokens=usage.input_tokens - cached - writes,
            cache_read_tokens=cached,
            cache_write_tokens=writes,
            cache_write_1h_tokens=long_writes,
            output_tokens=usage.output_tokens,
        )
        return True

    def accept(self, raw: responses.ResponseStreamEvent) -> Iterator[ModelEvent]:
        if raw.type in {"response.refusal.delta", "response.refusal.done"}:
            self.refusal = True
            return
        if raw.type not in {"response.output_text.delta", "response.output_item.done"}:
            return
        if raw.output_index < self.next_index:
            return
        output = self.output.setdefault(raw.output_index, _Output())
        if raw.type == "response.output_text.delta":
            output.text.append(raw.delta)
            output.streamed_text = True
        else:
            output.item = raw.item
            if raw.item.type == "message":
                self.refusal |= _is_refusal(raw.item)
        yield from self._drain()

    def _drain(self) -> Iterator[ModelEvent]:
        while (output := self.output.get(self.next_index)) is not None:
            yield from self._text(output)
            item = output.item
            # A terminal status is needed before validating or exposing a tool call. Keeping it
            # pending also prevents later items from overtaking it.
            if item is None or item.type == "function_call":
                return
            yield from self._completed_item(output)
            del self.output[self.next_index]
            self.next_index += 1

    def _text(self, output: _Output) -> Iterator[TextDelta]:
        for text in output.text:
            if text:
                yield TextDelta(text)
        output.text.clear()

    def _completed_item(self, output: _Output) -> Iterator[ModelEvent]:
        item = output.item
        if item is None:
            return
        if item.type == "reasoning" and item.encrypted_content:
            yield self._remember(item)
        elif item.type == "message":
            text = "".join(part.text for part in item.content if part.type == "output_text")
            if text and not output.streamed_text:
                yield TextDelta(text)
            if text and item.status == "completed" and not _is_refusal(item):
                yield self._remember(item)

    def _remember(self, item: responses.ResponseOutputItem) -> ReasoningBlock:
        # Keep replay-only data after its normalized output, invisible to tools and SSE.
        return ReasoningBlock(
            _PROVIDER,
            {"model": self.model_name, "item": item.model_dump(mode="json", exclude_none=True)},
        )

    def stop_reason(self, response: responses.Response) -> StopReason:
        details = response.incomplete_details
        if (
            self.refusal
            or any(_is_refusal(item) for item in response.output)
            or (details and details.reason == "content_filter")
        ):
            return StopReason.REFUSAL
        if details and details.reason == "max_output_tokens":
            return StopReason.MAX_TOKENS
        if response.status == "completed":
            return StopReason.END_TURN
        return StopReason.OTHER

    def finish(self, response: responses.Response, reason: StopReason) -> Iterator[ModelEvent]:
        # Terminal snapshots also carry completed items. Fill gaps without replaying text deltas.
        for index, item in enumerate(response.output):
            if index >= self.next_index:
                self.output.setdefault(index, _Output()).item = item
        for index in sorted(self.output):
            output = self.output[index]
            yield from self._text(output)
            item = output.item
            if item is not None and item.type == "function_call":
                if reason is StopReason.END_TURN:
                    if item.status in {"incomplete", "in_progress"}:
                        raise _Failure("invalid_tool_arguments")
                    self.has_calls = True
                    yield ToolCall(item.call_id, item.name, _arguments(item.arguments))
                    yield self._remember(item)
            else:
                yield from self._completed_item(output)


def _is_refusal(item: responses.ResponseOutputItem) -> bool:
    return item.type == "message" and any(part.type == "refusal" for part in item.content)


def _arguments(value: str) -> dict[str, Any]:
    if not value.strip():
        return {}
    try:
        args = json.loads(value)
    except ValueError:
        raise _Failure("invalid_tool_arguments") from None
    if not isinstance(args, dict):
        raise _Failure("invalid_tool_arguments")
    return args


@dataclass
class _Failure(Exception):
    code: str
    status: int | None = None
    transient: bool = False
    retry_after: float = 0.0


def _stream_failure(code: str | None) -> _Failure:
    # Provider error messages and unrecognized codes can contain request content.
    return _Failure(code, transient=True) if code in _TRANSIENT_CODES else _Failure("stream_error")


def _classify(exc: Exception) -> _Failure:
    if isinstance(exc, _Failure):
        return exc
    if isinstance(exc, APIStatusError):
        status = exc.status_code
        if status == 200:
            return _stream_failure(exc.code)
        return _Failure(
            f"http_{status}",
            status,
            status in {408, 409, 429} or status >= 500,
            _retry_after(exc.response.headers),
        )
    if isinstance(exc, APITimeoutError | httpx2.TimeoutException):
        return _Failure("timeout", transient=True)
    if isinstance(exc, APIConnectionError | httpx2.TransportError):
        return _Failure("connection_error", transient=True)
    if isinstance(exc, APIError):
        return _stream_failure(exc.code)
    return _Failure("invalid_response")


def _retry_after(headers: Mapping[str, str]) -> float:
    milliseconds = headers.get("retry-after-ms")
    if milliseconds is not None:
        try:
            delay = float(milliseconds) / 1000
        except ValueError:
            pass
        else:
            if isfinite(delay) and delay >= 0:
                return delay
    value = headers.get("retry-after")
    if value is None:
        return 0.0
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except ValueError, TypeError, OverflowError:
            return 0.0
