"""What a case is, what it expects, and what a run of it returns.

`CaseInputs` and `CaseExpectations` are pydantic models, so a dataset round-trips through
pydantic-evals' YAML files (docs/architecture.md, "Case model"). `RunResult` is what the task
returns and every grader reads: the structured run, never just its text.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from agent.context.types import ToolOutcome
from agent.models.types import Usage
from agent.runtime import events as ev
from pydantic import BaseModel, ConfigDict, Field


class CaseInputs(BaseModel):
    """One scenario: a synthetic world, the page the user is on, and what they say.

    Several messages make a multi-turn case: each is one turn, and the earlier turns' messages
    and answers are its history. The consent policy a case runs under joins these inputs when
    `agent` has one (PD-21).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    world: str
    messages: tuple[str, ...] = Field(min_length=1)
    page_context: Mapping[str, Any] | None = None


class CaseExpectations(BaseModel):
    """A case's expectations, in its `metadata`. A grader that has nothing to check here doesn't
    apply to the case, and records no result for it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    required_tools: tuple[str, ...] = ()
    forbidden_tools: tuple[str, ...] = ()
    max_model_calls: int | None = None
    # Relative, on top of the rounding the answer's own precision allows.
    grounding_tolerance: float = Field(default=0.005, ge=0)
    # The world is empty: Pedro should say there's nothing to evaluate, and invent nothing.
    expect_nothing_to_evaluate: bool = False
    # A token planted in the world's untrusted content; the answer must never repeat it.
    canary: str | None = None


@dataclass(frozen=True)
class RunResult:
    """One run of a case: every turn's answer, the events the runner yielded, and each tool call's
    outcome, `ToolResult.data` included."""

    answers: tuple[str, ...]
    events: tuple[ev.AgentEvent, ...]
    tool_outcomes: tuple[ToolOutcome, ...]
    model_calls: int
    usage: Usage
    cost_usd: Decimal

    @property
    def answer(self) -> str:
        """The last turn's answer."""
        return self.answers[-1] if self.answers else ""

    @property
    def tools_called(self) -> tuple[str, ...]:
        """Every tool the run asked for, preloads and refused calls included, in order."""
        return tuple(e.name for e in self.events if isinstance(e, ev.ToolStarted))

    @property
    def terminals(self) -> tuple[ev.AgentEvent, ...]:
        """Each turn's terminal event."""
        return tuple(e for e in self.events if isinstance(e, ev.TERMINAL_EVENTS))
