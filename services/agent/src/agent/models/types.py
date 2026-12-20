"""The normalized types that cross the `ChatModel` port.

All of these are `agent`'s own. No provider SDK type crosses the port: adapters translate a
`ModelRequest` into their provider's request and the provider's stream back into `ModelEvent`s
(docs/providers.md).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any


class Role(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True)
class SystemBlock:
    """One block of the system prompt.

    `cache_breakpoint` is a hint: an adapter whose model supports prompt caching ends a cached
    prefix after this block, and one whose model doesn't ignores it.
    """

    text: str
    cache_breakpoint: bool = False


@dataclass(frozen=True)
class TextBlock:
    text: str


@dataclass(frozen=True)
class ToolCallBlock:
    """A tool call the assistant made, replayed in a later request."""

    id: str
    name: str
    args: Mapping[str, Any]


@dataclass(frozen=True)
class ToolResultBlock:
    """A tool's result, answering the `ToolCallBlock` with the same `call_id`.

    In history (as `messages` stores it, docs/schema.md), `content` is the tool's own content
    serialized as JSON, never the rendered envelope, `untrusted_paths` are the paths its
    `ToolResult` listed, so the context assembler can label those fields again on replay, and
    `truncated` is its `ToolResult.truncated`, so a partial result still says so on replay. In a
    request the assembler builds, `content` is the envelope, which carries both, and
    `untrusted_paths` is empty and `truncated` false: adapters ignore the two fields.
    """

    call_id: str
    content: str
    is_error: bool = False
    untrusted_paths: tuple[str, ...] = ()
    truncated: bool = False


@dataclass(frozen=True)
class ReasoningBlock:
    """The provider's opaque reasoning and associated output needed for replay.

    Anthropic's thinking blocks are signed and must be sent back unchanged on later requests, so
    the adapter streams one of these per block and replays its `payload` as is. An adapter drops a
    block whose `provider` isn't its own. OpenAI also uses this block to keep the original
    output that accompanies its reasoning. `payload` is JSON-able, so it can be persisted. It's
    content: never logged, never put on a span or an `AgentEvent`.
    """

    provider: str
    payload: Mapping[str, Any]


ContentBlock = TextBlock | ToolCallBlock | ToolResultBlock | ReasoningBlock


@dataclass(frozen=True)
class Message:
    role: Role
    content: tuple[ContentBlock, ...]
    cache_breakpoint: bool = False


@dataclass(frozen=True)
class ToolSpec:
    """A tool as the model sees it. `input_schema` is generated from the tool's input model."""

    name: str
    description: str
    input_schema: Mapping[str, Any]


@dataclass(frozen=True)
class Sampling:
    temperature: float | None = None
    max_output_tokens: int | None = None


@dataclass(frozen=True)
class ModelRequest:
    system: tuple[SystemBlock, ...]
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    sampling: Sampling = field(default_factory=Sampling)
    # A hint, like the cache breakpoints: ignored by a model without reasoning.
    reasoning_budget_tokens: int | None = None


@dataclass(frozen=True)
class ModelCapabilities:
    tool_calling: bool
    parallel_tool_calls: bool
    streaming: bool
    context_window: int
    max_output_tokens: int
    prompt_caching: bool
    reasoning: bool


class StopReason(StrEnum):
    END_TURN = "end_turn"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    OTHER = "other"


class AttemptStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    ABORTED = "aborted"


@dataclass(frozen=True)
class Usage:
    """One attempt's token counts, provider-neutral.

    `input_tokens` is *uncached* input, as Anthropic counts it, because each of the four counts
    has its own price. `cache_write_1h_tokens` is the part of `cache_write_tokens` written with the
    longer retention (Anthropic 1 hour, OpenAI 12 hours): a subset, not a fifth kind
    (docs/observability.md, "Token accounting").
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_1h_tokens: int = 0

    def __post_init__(self) -> None:
        for f in fields(self):
            if getattr(self, f.name) < 0:
                raise ValueError(f"{f.name} must not be negative")
        if self.cache_write_1h_tokens > self.cache_write_tokens:
            raise ValueError("cache_write_1h_tokens is a subset of cache_write_tokens")

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            *(getattr(self, f.name) + getattr(other, f.name) for f in fields(self)),
        )

    @property
    def total_input_tokens(self) -> int:
        """All input, cached or not: what the GenAI conventions call input tokens."""
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCall:
    """A complete tool call: the adapter reassembles streamed argument fragments first."""

    id: str
    name: str
    args: Mapping[str, Any]


@dataclass(frozen=True)
class Stop:
    reason: StopReason
    response_id: str | None = None
    response_model: str | None = None


@dataclass(frozen=True)
class UsageReport:
    """One adapter attempt's usage.

    The adapter retries transient errors itself, and reports every attempt it makes, failed ones
    included, so each can be recorded and billed. The contract:

    - an attempt ends with exactly one report with `final=True`, carrying its status;
    - a successful attempt emits its `Stop` before that final report;
    - non-final reports carry the usage seen so far (cumulative, the last one wins), so a
      stream cut off by the runner is still recorded with what the provider had reported;
    - after its last retry fails, the adapter raises a `ModelError`.
    """

    attempt: int
    status: AttemptStatus
    usage: Usage
    final: bool = True


ModelEvent = TextDelta | ToolCall | ReasoningBlock | UsageReport | Stop
