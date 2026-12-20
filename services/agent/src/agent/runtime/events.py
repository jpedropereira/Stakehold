"""The closed set of events a run yields to its driver.

Every run starts with `RunStarted` and ends with exactly one of `RunCompleted`, `BudgetExceeded`
or `RunFailed`. A turn the user's consent refuses never reaches the runner: the driver ends it
with `ConsentRequired` or `NoPermittedModel` alone, with no `RunStarted` before it.

Tool events carry a name and a status only: arguments and results stay server-side.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar
from uuid import UUID

from agent.models.types import Usage
from agent.tools.base import ToolStatus


class Budget(StrEnum):
    STEPS = "steps"
    INPUT_TOKENS = "input_tokens"
    OUTPUT_TOKENS = "output_tokens"
    WALL_CLOCK = "wall_clock"
    COST = "cost"


@dataclass(frozen=True)
class RunStarted:
    type: ClassVar[str] = "run_started"
    run_id: int
    conversation_id: UUID
    persona: str
    model: str


@dataclass(frozen=True)
class TextDelta:
    type: ClassVar[str] = "text_delta"
    text: str


@dataclass(frozen=True)
class ToolStarted:
    type: ClassVar[str] = "tool_started"
    name: str
    call_id: str | None
    preloaded: bool


@dataclass(frozen=True)
class ToolFinished:
    type: ClassVar[str] = "tool_finished"
    name: str
    call_id: str | None
    preloaded: bool
    status: ToolStatus


@dataclass(frozen=True)
class ActionProposed:
    """Stage 2. v1 has no proposal tools, so nothing emits it yet."""

    type: ClassVar[str] = "action_proposed"
    proposal: Mapping[str, Any]


@dataclass(frozen=True)
class RunCompleted:
    """The model answered. `incomplete` means it stopped on its output-length limit."""

    type: ClassVar[str] = "run_completed"
    usage: Usage
    cost_usd: Decimal
    incomplete: bool = False


@dataclass(frozen=True)
class BudgetExceeded:
    """A per-turn budget ended the turn. Text streamed before it still stands: on the steps budget
    the last call is made without tools, so the model has answered from what it had."""

    type: ClassVar[str] = "budget_exceeded"
    budget: Budget
    usage: Usage
    cost_usd: Decimal


@dataclass(frozen=True)
class RunFailed:
    """`reason` is `provider_unavailable` or `error:<type>`, never a provider's message."""

    type: ClassVar[str] = "run_failed"
    reason: str


@dataclass(frozen=True)
class ConsentRequired:
    """The user hasn't allowed AI processing (their policy is `off`, the default). Sent by the
    driver instead of a run (docs/architecture.md, "Consent and model routing")."""

    type: ClassVar[str] = "consent_required"


@dataclass(frozen=True)
class NoPermittedModel:
    """The user's policy permits none of the persona's models, e.g. `local_only` with no local
    model configured. Sent by the driver instead of a run, never a silent switch of model."""

    type: ClassVar[str] = "no_permitted_model"
    policy: str


@dataclass(frozen=True)
class ModelUnavailable:
    """The selected model is unavailable on this deployment."""

    type: ClassVar[str] = "model_unavailable"


@dataclass(frozen=True)
class ProviderConsentRequired:
    """The user must confirm the expanded provider consent before the selected model can run."""

    type: ClassVar[str] = "provider_consent_required"


AgentEvent = (
    RunStarted
    | TextDelta
    | ToolStarted
    | ToolFinished
    | ActionProposed
    | RunCompleted
    | BudgetExceeded
    | RunFailed
    | ConsentRequired
    | NoPermittedModel
    | ModelUnavailable
    | ProviderConsentRequired
)

TERMINAL_EVENTS = (
    RunCompleted,
    BudgetExceeded,
    RunFailed,
    ConsentRequired,
    NoPermittedModel,
    ModelUnavailable,
    ProviderConsentRequired,
)
