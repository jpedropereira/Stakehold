"""The `Tool` protocol and the values a tool takes and returns (.claude/rules/tools.md)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from pydantic import BaseModel, SecretStr


class ToolKind(StrEnum):
    READ = "read"
    PROPOSAL = "proposal"


class ToolStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    REFUSED = "refused"


@dataclass(frozen=True)
class ToolContext:
    """Who the turn is for. It's built by the driver from the verified token, never from model
    output, and never reaches the model: the context assembler isn't given it.

    `token` is a `SecretStr`, so a stray `repr` or log line shows it redacted. Only a client sending
    it to `portfolio` calls `get_secret_value()`.
    """

    user_id: UUID
    token: SecretStr
    # Schema-validated by the API (PD-22) before it gets here.
    page_context: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ToolResult:
    """What a tool returns.

    - `content` is what the model is shown, as JSON-able data. The context assembler renders it,
      labelling the fields listed in `untrusted_paths`. A tool never pre-renders it as prompt text.
    - `data` is structured output for graders, never shown to the model.
    - `truncated` says the tool dropped rows to stay under the size cap, and `content` says which.
    - `error` is set, with a short code, when the tool failed. The model is still shown `content`,
      so it can say what failed.
    """

    content: Mapping[str, Any]
    data: Mapping[str, Any] = field(default_factory=dict)
    untrusted_paths: tuple[str, ...] = ()
    truncated: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @classmethod
    def failure(cls, code: str, message: str, **details: Any) -> "ToolResult":
        return cls(content={"error": code, "message": message, **details}, error=code)


class Tool(Protocol):
    name: str
    description: str
    kind: ToolKind
    input_model: type[BaseModel]

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult: ...
