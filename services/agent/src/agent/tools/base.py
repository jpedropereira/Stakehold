"""The `Tool` protocol and the values a tool takes and returns (.claude/rules/tools.md)."""

import re
from collections.abc import Mapping, Sequence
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
    # Schema-validated and reduced by the API (api/schemas.py's PageContext) before it gets here.
    page_context: Mapping[str, Any] | None = None


# One key, optionally followed by `[]` for "each element of this list". Keys are joined with dots:
# `holdings[].account_label`, `excluded[].reason`, `tags[]`.
_PATH_SEGMENT = r"[A-Za-z_][A-Za-z0-9_]*(?:\[\])?"
_PATH = re.compile(rf"{_PATH_SEGMENT}(?:\.{_PATH_SEGMENT})*")


@dataclass(frozen=True)
class PathStep:
    key: str
    each: bool


def parse_path(path: str) -> tuple[PathStep, ...]:
    """Parse an untrusted-field path (docs/tools-and-loop.md, "Untrusted fields")."""
    if not _PATH.fullmatch(path):
        raise ValueError(f"malformed untrusted path: {path!r}")
    return tuple(
        PathStep(segment.removesuffix("[]"), segment.endswith("[]")) for segment in path.split(".")
    )


def labelled_content(content: Any, untrusted_paths: Sequence[str], tool: str) -> Any:
    """`content` with the value at each untrusted path wrapped as
    `{"untrusted": "tool:<tool>:<path>", "value": ...}`: the form the model is shown.

    It lives with `ToolResult` rather than in `context/` because the size cap is measured on this
    form, and both a tool shaping its rows (tools/shaping.py) and the runner's backstop measure
    it. The context assembler renders it into the envelope (context/blocks.py).
    """
    for path in untrusted_paths:
        content = _label(content, parse_path(path), f"tool:{tool}:{path}")
    return content


def _label(node: Any, steps: Sequence[PathStep], provenance: str) -> Any:
    """Return a copy of `node` with the value at `steps` wrapped.

    A path that reaches nothing (a missing key, a null) leaves the node as it was. A path that goes
    through a value of the wrong shape (a string or list where a mapping was expected, a mapping
    where a list was) wraps that value whole: the tool declared untrusted text somewhere below it,
    so it fails closed, losing only the label's precision.
    """
    if not steps:
        return {"untrusted": provenance, "value": node}
    if node is None:
        return node
    if not isinstance(node, Mapping):
        return {"untrusted": provenance, "value": node}
    step, rest = steps[0], steps[1:]
    if step.key not in node:
        return node
    child = node[step.key]
    if step.each and child is not None:
        if isinstance(child, (list, tuple)):
            labelled: Any = [_label(item, rest, provenance) for item in child]
        else:
            labelled = {"untrusted": provenance, "value": child}
    else:
        labelled = _label(child, rest, provenance)
    return {**node, step.key: labelled}


@dataclass(frozen=True)
class ToolResult:
    """What a tool returns.

    - `content` is what the model is shown, as JSON-able data. The context assembler renders it,
      labelling the fields listed in `untrusted_paths` (see `parse_path` for their syntax). A tool
      never pre-renders it as prompt text.
    - `data` is structured output for graders, never shown to the model.
    - `truncated` says the tool dropped rows to stay under the size cap, and `content` says which.
    - `partial` says part of the result failed to load, and `content` says which. The rest is good,
      so the call succeeded, but the runner doesn't reuse it: a second call may load the part.
    - `error` is set, with a short code, when the tool failed. The model is still shown `content`,
      so it can say what failed.
    """

    content: Mapping[str, Any]
    data: Mapping[str, Any] = field(default_factory=dict)
    untrusted_paths: tuple[str, ...] = ()
    truncated: bool = False
    error: str | None = None
    partial: bool = False

    def __post_init__(self) -> None:
        # A malformed path would silently label nothing, so it fails where the tool builds it.
        for path in self.untrusted_paths:
            parse_path(path)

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
