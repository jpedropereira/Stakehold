"""The pre-tool guard and the tool hook points (docs/tools-and-loop.md, "Pre-tool guard").

The guard catches mistakes early and makes them visible. It isn't the boundary: `PortfolioClient`
has no write method, the token is read-scoped, and `portfolio` refuses tokens on write routes.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from agent.context.types import ToolOutcome
from agent.personas.spec import AgentSpec
from agent.tools.base import Tool, ToolKind, ToolResult
from agent.tools.registry import ToolRegistry
from pydantic import BaseModel, ValidationError

_MAX_LOC_PART = 64

_MESSAGES = {
    "unknown_tool": "There is no tool by that name available to you.",
    "not_read_only": "That tool is not read-only, and only read-only tools may run.",
    "invalid_arguments": "The arguments did not match the tool's input schema.",
    "tool_budget": "This turn has used all of its tool calls. Answer from what you have.",
}


class RefusalReason(StrEnum):
    UNKNOWN_TOOL = "unknown_tool"
    NOT_READ_ONLY = "not_read_only"
    INVALID_ARGUMENTS = "invalid_arguments"
    TOOL_BUDGET = "tool_budget"


@dataclass(frozen=True)
class Refusal:
    """A call that won't run. `reason` is a `RefusalReason`, or a pre-tool hook's own short code.

    `errors` holds validation errors as location, type and message only. The raw input is never
    echoed back.
    """

    reason: str
    errors: tuple[Mapping[str, Any], ...] = ()

    def to_result(self) -> ToolResult:
        content: dict[str, Any] = {
            "refused": str(self.reason),
            "message": _MESSAGES.get(self.reason, "The call was refused."),
        }
        if self.errors:
            content["errors"] = [dict(e) for e in self.errors]
        return ToolResult(content=content, error=str(self.reason))


@dataclass(frozen=True)
class Approved:
    tool: Tool
    args: BaseModel


class PreToolGuard:
    def __init__(self, registry: ToolRegistry, spec: AgentSpec) -> None:
        self._registry = registry
        self._spec = spec

    def check(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        preloaded: bool,
        tool_calls_spent: int,
    ) -> Approved | Refusal:
        allowed = self._spec.preloaded_tools if preloaded else self._spec.offered_tools
        tool = self._registry.get(name)
        if tool is None or name not in allowed:
            return Refusal(RefusalReason.UNKNOWN_TOOL)
        if tool.kind is not ToolKind.READ:
            return Refusal(RefusalReason.NOT_READ_ONLY)
        try:
            parsed = tool.input_model.model_validate(args)
        except ValidationError as exc:
            return Refusal(RefusalReason.INVALID_ARGUMENTS, _safe_errors(exc))
        if not preloaded and tool_calls_spent >= self._spec.loop_policy.max_tool_calls:
            return Refusal(RefusalReason.TOOL_BUDGET)
        return Approved(tool, parsed)


def _safe_errors(exc: ValidationError) -> tuple[Mapping[str, Any], ...]:
    return tuple(
        {
            "loc": tuple(str(part)[:_MAX_LOC_PART] for part in error["loc"]),
            "type": error["type"],
            "msg": error["msg"],
        }
        for error in exc.errors(include_url=False, include_context=False, include_input=False)
    )


@dataclass(frozen=True)
class ToolInvocation:
    """An approved call, as the hooks see it."""

    name: str
    call_id: str | None
    args: BaseModel
    preloaded: bool
    step: int


class PreToolHook(Protocol):
    async def before_tool(self, invocation: ToolInvocation) -> Refusal | None:
        """Runs after the guard approves a call. A `Refusal` stops the call."""
        ...


class PostToolHook(Protocol):
    async def after_tool(self, invocation: ToolInvocation, outcome: ToolOutcome) -> ToolOutcome:
        """Runs after the call, before its result reaches the model. It may return a changed
        outcome."""
        ...
