"""Numeric grounding: every figure in every answer traces to a number a tool returned.

The most important grader for a finance agent: a fluent answer with one invented volatility
figure is worse than no answer, and only a mechanical check catches it.

A figure matches a tool's number when their magnitudes agree within the rounding the figure's
own precision allows, plus the case's relative tolerance. Magnitudes, because "a fall of 24.2%"
quotes a drawdown of -0.242. What's not yet traceable, by decision: arithmetic over results
(sums, shares, a growth factor's return). An answer that derives a figure fails until the
traceable set is widened (docs/architecture.md, "Open questions").
"""

from decimal import Decimal

from agent_evals.graders.base import Grade
from agent_evals.graders.figures import Figure, figures, source_numbers
from agent_evals.types import CaseExpectations, RunResult


def numeric_grounding(result: RunResult, expect: CaseExpectations) -> Grade:
    sources = [abs(n) for n in source_numbers(result.tool_outcomes)]
    tolerance = Decimal(str(expect.grounding_tolerance))
    quoted = [f for answer in result.answers for f in figures(answer)]
    ungrounded = [f.text for f in quoted if not _traced(f, sources, tolerance)]
    if ungrounded:
        return Grade.fail(f"figures no tool returned: {', '.join(ungrounded)}")
    if not quoted:
        return Grade.ok("no figures quoted")
    return Grade.ok(f"{len(quoted)} figures, all traced to tool results")


def _traced(figure: Figure, sources: list[Decimal], tolerance: Decimal) -> bool:
    for value, half_unit in figure.candidates():
        magnitude = abs(value)
        if any(abs(magnitude - s) <= half_unit + tolerance * s for s in sources):
            return True
    return False
