"""What the chat panel shows, decided without HTTP or templates (chat-ui.md, "States"; PD-25).

A run's ending is read from two places: live, from the stream's terminal event, and on reload,
from agent's record of the turn (run status and outcome, agent/docs/architecture.md, "Run
boundary"). Both reduce to one `Ending`, so a reloaded conversation shows what the live one did,
and the templates render each kind's copy once.
"""

from dataclasses import dataclass
from typing import Literal

from web.agent_client.base import (
    AgentEvent,
    BudgetExceeded,
    ConsentRequired,
    ModelUnavailable,
    NoPermittedModel,
    ProviderConsentRequired,
    RunCompleted,
    RunFailed,
    Turn,
)

EndingKind = Literal[
    "answered",
    "budget",
    "consent",
    "provider",
    "failed",
    "running",
    "model_unavailable",
    "provider_consent_required",
]


@dataclass(frozen=True)
class Ending:
    """How an answer ended. `incomplete` marks text that stopped early: a length stop, Stop
    pressed, a dropped stream, a failure or budget that cut it short."""

    kind: EndingKind
    incomplete: bool = False


_PROVIDER_UNAVAILABLE = "provider_unavailable"
_CONSENT_OUTCOMES = frozenset({"consent_required", "no_permitted_model"})


def ending_from_turn(turn: Turn) -> Ending:
    if turn.status == "running":
        return Ending("running")
    if turn.status is None:
        # The message was saved but no run was recorded for it: agent failed before it began.
        return Ending("failed")
    outcome = turn.outcome or ""
    if outcome in ("model_unavailable", "provider_consent_required"):
        return Ending(outcome)
    if outcome in _CONSENT_OUTCOMES:
        return Ending("consent")
    if outcome.startswith("budget_exceeded"):
        return Ending("budget", incomplete=turn.incomplete)
    if turn.status == "failed":
        if outcome == "aborted":
            # Stop pressed or the stream dropped: never an error, always unfinished.
            return Ending("answered", incomplete=True)
        kind = "provider" if outcome == _PROVIDER_UNAVAILABLE else "failed"
        return Ending(kind, incomplete=turn.incomplete)
    return Ending("answered", incomplete=turn.incomplete)


def ending_from_event(event: AgentEvent, *, has_text: bool = True) -> Ending:
    """The ending a terminal event means. `has_text` is whether any answer text arrived: a
    failure cuts short only text the user can see."""
    match event:
        case RunCompleted(incomplete=incomplete):
            return Ending("answered", incomplete=incomplete)
        case BudgetExceeded(budget=budget):
            # The steps budget's last model call has no tools, so it still answers in full
            # (agent's tools-and-loop.md, "Loop policy"); the others can stop mid-answer.
            return Ending("budget", incomplete=budget != "steps" and has_text)
        case RunFailed(reason=reason):
            kind = "provider" if reason == _PROVIDER_UNAVAILABLE else "failed"
            return Ending(kind, incomplete=has_text)
        case ModelUnavailable():
            return Ending("model_unavailable")
        case ProviderConsentRequired():
            return Ending("provider_consent_required")
        case ConsentRequired() | NoPermittedModel():
            return Ending("consent")
    raise ValueError(f"not a terminal event: {event!r}")


def interrupted() -> Ending:
    """The stream dropped, or the user pressed Stop: whatever arrived stays, marked."""
    return Ending("answered", incomplete=True)


# Tool name -> (while it runs, if it fails). Arguments and results are never shown (agent's
# contract keeps them server-side). A preloaded tool (get_holdings, every turn) gets no label:
# one each turn would only say the same thing.
_TOOL_LABELS = {
    "get_performance": ("Reading your returns…", "Couldn't read your returns."),
    "get_risk": ("Reading your risk figures…", "Couldn't read your risk figures."),
    "get_concentration": ("Reading what your funds hold…", "Couldn't read what your funds hold."),
    "get_backtest": ("Running the backtest…", "Couldn't run the backtest."),
}
_UNKNOWN_TOOL = ("Looking something up…", "Couldn't look that up.")


def tool_label(name: str) -> str:
    return _TOOL_LABELS.get(name, _UNKNOWN_TOOL)[0]


def tool_failed_label(name: str) -> str:
    return _TOOL_LABELS.get(name, _UNKNOWN_TOOL)[1]


# Fixed per-route questions, no model call. They name only what Pedro's tools answer. On Labs,
# get_backtest reads the page's mix, or the holdings when the page shows the default (PD-31).
_OVERVIEW = ("How has my portfolio done?", "What are my largest holdings?")
_RISK = ("What does my volatility figure mean?", "How risky is my portfolio?")
_LABS = ("How would this mix have done?", "How has my portfolio done?")


def suggestions_for(route: str | None) -> tuple[str, ...]:
    if route and (route == "/risk" or route.startswith("/risk/")):
        return _RISK
    if route == "/labs":
        return _LABS
    return _OVERVIEW
