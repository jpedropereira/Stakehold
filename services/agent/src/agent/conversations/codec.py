"""Between the normalized `Message` and a `messages` row's `role` and `content` (docs/schema.md).

Postgres only checks that `content` is an array, so block shapes are validated here, both when a
row is written and when it's read: a row that doesn't match fails loudly rather than reaching the
model half-understood.

The normalized type has two roles, with tool results in a `user` message as Anthropic's wire
format has them. A row has three: what the user typed (`user`), what the model produced
(`assistant`), and the tool results the app produced (`tool`), kept apart from the user's own
words. A `user` message holding only tool results is stored as `tool`.

`action_proposal` is reserved in docs/schema.md, but there's no type for it until proposal tools
exist, so it's refused like any unknown block.

It also maps a run's `preloaded` value, the preloaded results the turn showed with its message
(docs/schema.md, "The `preloaded` value"), to `StoredPreload`s and back.
"""

from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Any, Literal

from agent.context.types import StoredPreload
from agent.models.types import (
    ContentBlock,
    Message,
    ReasoningBlock,
    Role,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

CONTENT_VERSION = 1


class StoredRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ContentError(ValueError):
    """A message or a row that doesn't match the block schema. Its message never carries content:
    it can be logged, and content never goes to logs."""


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _Text(_Block):
    type: Literal["text"]
    text: str


class _ToolCall(_Block):
    type: Literal["tool_call"]
    id: str
    name: str
    args: dict[str, Any]


class _ToolResult(_Block):
    type: Literal["tool_result"]
    call_id: str
    content: str
    is_error: bool
    untrusted_paths: list[str]
    truncated: bool


class _Reasoning(_Block):
    type: Literal["reasoning"]
    provider: str
    payload: dict[str, Any]


_StoredBlock = Annotated[_Text | _ToolCall | _ToolResult | _Reasoning, Field(discriminator="type")]
_CONTENT = TypeAdapter(list[_StoredBlock])

# Which blocks each stored role may hold. An assistant row may be empty: a turn cut off before the
# model said anything is still recorded, marked incomplete.
_ALLOWED: dict[StoredRole, tuple[type, ...]] = {
    StoredRole.USER: (_Text,),
    StoredRole.ASSISTANT: (_Text, _ToolCall, _Reasoning),
    StoredRole.TOOL: (_ToolResult,),
}
_MAY_BE_EMPTY = {StoredRole.ASSISTANT}
_NAMES = {
    _Text: "text",
    _ToolCall: "tool_call",
    _ToolResult: "tool_result",
    _Reasoning: "reasoning",
}


def encode(message: Message) -> tuple[StoredRole, list[dict[str, Any]]]:
    """The row's role and its `content` array, ready to be stored as JSONB."""
    role = _stored_role(message)
    blocks = [_encode_block(block) for block in message.content]
    _check_blocks(role, [type(_to_model(b)) for b in blocks])
    return role, blocks


def decode(role: str, content: Any, content_version: int) -> Message:
    """The normalized `Message` a row holds."""
    if content_version != CONTENT_VERSION:
        raise ContentError(f"unsupported content_version {content_version}")
    try:
        stored_role = StoredRole(role)
    except ValueError:
        raise ContentError("unknown message role") from None
    try:
        models = _CONTENT.validate_python(content)
    except ValidationError as exc:
        # The locations and error types only: pydantic's own message quotes the input.
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['type']}" for e in exc.errors(include_input=False)
        )
        raise ContentError(f"malformed message content ({problems})") from None
    _check_blocks(stored_role, [type(m) for m in models])
    normalized_role = Role.ASSISTANT if stored_role is StoredRole.ASSISTANT else Role.USER
    return Message(normalized_role, tuple(_decode_block(m) for m in models))


class _Preloaded(_Block):
    tool: str
    content: str
    is_error: bool
    untrusted_paths: list[str]
    truncated: bool


_PRELOADED = TypeAdapter(list[_Preloaded])


def encode_preloaded(preloads: Sequence[StoredPreload]) -> list[dict[str, Any]] | None:
    """A run's `preloaded` value: None when the turn showed none, since it matched the newest copy.
    The content stays a JSON string, so jsonb can't reorder its keys or change its numbers."""
    if not preloads:
        return None
    return [
        _Preloaded(
            tool=p.name,
            content=p.content,
            is_error=p.is_error,
            untrusted_paths=list(p.untrusted_paths),
            truncated=p.truncated,
        ).model_dump()
        for p in preloads
    ]


def decode_preloaded(value: Any) -> tuple[StoredPreload, ...]:
    """The preloaded results a stored `preloaded` value holds. An empty array is refused: a turn
    that showed none stores NULL."""
    if value is None:
        return ()
    try:
        models = _PRELOADED.validate_python(value)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['type']}" for e in exc.errors(include_input=False)
        )
        raise ContentError(f"malformed preloaded value ({problems})") from None
    if not models:
        raise ContentError("malformed preloaded value (empty)")
    return tuple(
        StoredPreload(
            name=m.tool,
            content=m.content,
            untrusted_paths=tuple(m.untrusted_paths),
            is_error=m.is_error,
            truncated=m.truncated,
        )
        for m in models
    )


def _stored_role(message: Message) -> StoredRole:
    if message.role is Role.ASSISTANT:
        return StoredRole.ASSISTANT
    if message.content and all(isinstance(b, ToolResultBlock) for b in message.content):
        return StoredRole.TOOL
    return StoredRole.USER


def _check_blocks(role: StoredRole, kinds: list[type]) -> None:
    if not kinds and role not in _MAY_BE_EMPTY:
        raise ContentError(f"a {role.value} message can't be empty")
    allowed = _ALLOWED[role]
    for kind in kinds:
        if kind not in allowed:
            raise ContentError(f"a {role.value} message can't hold a {_NAMES[kind]} block")


def _encode_block(block: ContentBlock) -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text}
    if isinstance(block, ToolCallBlock):
        return {"type": "tool_call", "id": block.id, "name": block.name, "args": dict(block.args)}
    if isinstance(block, ToolResultBlock):
        return {
            "type": "tool_result",
            "call_id": block.call_id,
            "content": block.content,
            "is_error": block.is_error,
            "untrusted_paths": list(block.untrusted_paths),
            "truncated": block.truncated,
        }
    if isinstance(block, ReasoningBlock):
        # The adapter's payload as it handed it over: opaque, never reshaped.
        return {"type": "reasoning", "provider": block.provider, "payload": dict(block.payload)}
    raise ContentError(f"unknown block type {type(block).__name__}")


def _to_model(block: dict[str, Any]) -> _Block:
    try:
        return _CONTENT.validate_python([block])[0]
    except ValidationError:
        raise ContentError(f"malformed {block.get('type')} block") from None


def _decode_block(model: _Block) -> ContentBlock:
    if isinstance(model, _Text):
        return TextBlock(model.text)
    if isinstance(model, _ToolCall):
        return ToolCallBlock(model.id, model.name, model.args)
    if isinstance(model, _ToolResult):
        return ToolResultBlock(
            call_id=model.call_id,
            content=model.content,
            is_error=model.is_error,
            untrusted_paths=tuple(model.untrusted_paths),
            truncated=model.truncated,
        )
    assert isinstance(model, _Reasoning)
    return ReasoningBlock(model.provider, model.payload)
