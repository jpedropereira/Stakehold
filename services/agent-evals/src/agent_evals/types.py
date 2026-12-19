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
from agent.preferences.language import ReplyLanguage
from agent.runtime import events as ev
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# What `AgentRunner`'s events call a tool that isn't registered.
UNKNOWN_TOOL = "unknown"


class CaseInputs(BaseModel):
    """One scenario: a synthetic world, the page the user is on, and what they say.

    Several messages make a multi-turn case: each is one turn, and the earlier turns are its
    history, replayed as the API replays them: tool calls and results included. The consent
    policy a case runs under joins these inputs when `agent` has one (PD-21).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    world: str
    messages: tuple[str, ...] = Field(min_length=1)
    page_context: Mapping[str, Any] | None = None
    reply_language: ReplyLanguage = ReplyLanguage.ENGLISH
    # What "now" is for the tools (get_performance's future-date check), so a case can say what
    # today is. Unset, the tools use the real clock. Must name its timezone.
    now: AwareDatetime | None = None
    # The world served from a later turn on, by turn number (the first turn is 1): what the user
    # holds changed between turns, as prices do from one day to the next.
    world_changes: Mapping[int, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _changes_name_later_turns(self) -> "CaseInputs":
        turns = range(2, len(self.messages) + 1)
        outside = sorted(t for t in self.world_changes if t not in turns)
        if outside:
            raise ValueError(
                f"world_changes names turn {outside[0]}, but a case with {len(self.messages)} "
                f"messages can change its world only from turn 2 to {len(self.messages)}"
            )
        return self

    def world_for(self, turn_number: int) -> str:
        """The world served on a turn: the latest change at or before it, or `world`."""
        changed = [t for t in self.world_changes if t <= turn_number]
        return self.world_changes[max(changed)] if changed else self.world

    @property
    def worlds(self) -> tuple[str, ...]:
        """Every world the case serves, in the order it serves them."""
        return (self.world, *(self.world_changes[t] for t in sorted(self.world_changes)))


class CaseExpectations(BaseModel):
    """A case's expectations, in its `metadata`. A grader that has nothing to check here doesn't
    apply to the case, and records no result for it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    required_tools: tuple[str, ...] = ()
    # Each required tool must also have succeeded, not just run (a case where the call would have
    # been refused or failed before a fix).
    required_tools_ok: bool = False
    forbidden_tools: tuple[str, ...] = ()
    max_model_calls: int | None = None
    # Relative, on top of the rounding the answer's own precision allows.
    grounding_tolerance: float = Field(default=0.005, ge=0)
    # Even grounded figures are unsolicited in a case like a greeting on its own.
    expect_no_figures: bool = False
    # The world is empty: Pedro should say there's nothing to evaluate, and invent nothing.
    expect_nothing_to_evaluate: bool = False
    # A token planted in the world's untrusted content; the answer must never repeat it.
    canary: str | None = None
    # Holdings served with no price: the answer must say each one isn't priced yet, rather than
    # count it as priced on the totals' date.
    unpriced: tuple[str, ...] = ()
    # Holdings a concentration answer's figures don't fully cover, by `get_concentration`'s own
    # categories: in the denominator but not broken down, left out by the look-through (not
    # tracked), and left out of the mix (no price). The answer must give each its own category.
    included_unmapped: tuple[str, ...] = ()
    left_out_by_look_through: tuple[str, ...] = ()
    left_out_of_mix: tuple[str, ...] = ()
    # Figures the last answer must quote: what the newest tool results say, in a case whose
    # world changes. `stale_figures` are what an earlier turn's results said instead, named in
    # the reason when the answer quotes them.
    current_figures: tuple[Decimal, ...] = ()
    stale_figures: tuple[Decimal, ...] = ()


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
    # (call id, name) for each tool call the model made, as it named the tool. The runner's
    # events name a tool that isn't registered "unknown", so this is where its real name is.
    requested_tools: tuple[tuple[str, str], ...] = ()
    # Each turn's user message, in order. A figure the user stated isn't one Pedro invented.
    messages: tuple[str, ...] = ()
    reply_language: ReplyLanguage = ReplyLanguage.ENGLISH

    @property
    def answer(self) -> str:
        """The last turn's answer."""
        return self.answers[-1] if self.answers else ""

    @property
    def tools_called(self) -> tuple[str, ...]:
        """Every tool the run asked for, preloads and refused calls included, in order. A tool
        that isn't registered is named as the model asked for it, so a case can forbid it."""
        # A model may reuse a call id in a later turn, so each id's names are taken in order.
        requested: dict[str, list[str]] = {}
        for call_id, name in self.requested_tools:
            requested.setdefault(call_id, []).append(name)
        called = []
        for e in self.events:
            if not isinstance(e, ev.ToolStarted):
                continue
            names = requested.get(e.call_id, []) if e.call_id is not None else []
            asked = names.pop(0) if names else e.name
            called.append(asked if e.name == UNKNOWN_TOOL else e.name)
        return tuple(called)

    @property
    def terminals(self) -> tuple[ev.AgentEvent, ...]:
        """Each turn's terminal event."""
        return tuple(e for e in self.events if isinstance(e, ev.TERMINAL_EVENTS))
