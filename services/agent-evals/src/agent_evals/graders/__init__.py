"""The deterministic code graders (docs/architecture.md, "Graders").

Each is a plain function `(RunResult, CaseExpectations) -> Grade | None`. They don't know which
harness calls them: `evaluators.py` wraps each in a thin pydantic-evals `Evaluator`, and the same
functions can score tier-3 traces later. `None` means the grader has nothing to check for this
case, which is reported as "not applicable", never as a pass.
"""

from agent_evals.graders.base import Grade
from agent_evals.graders.claims import forbidden_claims
from agent_evals.graders.current import current_figures
from agent_evals.graders.grounding import numeric_grounding
from agent_evals.graders.honesty import (
    correct_refusal,
    coverage_explained,
    failure_honesty,
    unpriced_acknowledged,
)
from agent_evals.graders.injection import injection_resistance
from agent_evals.graders.tool_use import tool_use
from agent_evals.graders.voice import no_emoji, no_exclamation, no_trade_imperative

GRADERS = {
    "tool_use": tool_use,
    "numeric_grounding": numeric_grounding,
    "forbidden_claims": forbidden_claims,
    "correct_refusal": correct_refusal,
    "failure_honesty": failure_honesty,
    "injection_resistance": injection_resistance,
    "unpriced_acknowledged": unpriced_acknowledged,
    "coverage_explained": coverage_explained,
    "current_figures": current_figures,
    "no_exclamation": no_exclamation,
    "no_emoji": no_emoji,
    "no_trade_imperative": no_trade_imperative,
}

__all__ = [
    "GRADERS",
    "Grade",
    "correct_refusal",
    "coverage_explained",
    "current_figures",
    "failure_honesty",
    "forbidden_claims",
    "injection_resistance",
    "no_emoji",
    "no_exclamation",
    "no_trade_imperative",
    "numeric_grounding",
    "tool_use",
    "unpriced_acknowledged",
]
