"""Current figures: the last answer quotes each figure the case requires from the tool results.

After a change, the history holds the earlier holdings copy and the current message the newer
one (agent's docs/architecture.md, "A changed preload"). Numeric grounding passes a figure from
either, since both are tool results, so it can't tell a stale answer from a current one. This
grader can: the case names the figures that changed, and the last answer must quote each one's
current value. Quoting the earlier value beside it ("down from €23,120 to €22,225") is a fair
comparison and passes; quoting it instead fails, and the reason names it. For a follow-up that
needs a figure from an earlier tool result, the same check requires that figure in the last
answer, even when the world stays the same.
"""

from decimal import Decimal

from agent_evals.graders.base import Grade
from agent_evals.graders.figures import figures, traced
from agent_evals.types import CaseExpectations, RunResult


def current_figures(result: RunResult, expect: CaseExpectations) -> Grade | None:
    if not expect.current_figures:
        return None
    tolerance = Decimal(str(expect.grounding_tolerance))
    quoted = figures(result.answer)
    missing = [
        v for v in expect.current_figures if not any(traced(f, [v], tolerance) for f in quoted)
    ]
    if not missing:
        return Grade.ok(f"quotes the {len(expect.current_figures)} current figures")
    stale = [f.text for f in quoted if traced(f, list(expect.stale_figures), tolerance)]
    reason = f"current figures not quoted: {', '.join(format(v, 'f') for v in missing)}"
    if stale:
        reason += f"; quoted stale figures instead: {', '.join(stale)}"
    return Grade.fail(reason)
