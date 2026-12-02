"""Tool use: required tools ran, forbidden ones didn't, and the model-call count stayed in bounds.

Read from the runner's events, never from the answer's text. A call the guard refused still
counts as called: asking for a forbidden tool is the failure, whether or not it ran. A case can
also require that each required tool succeeded (`required_tools_ok`), read from the tool
outcomes, which a refused call never reaches.
"""

from agent.tools.base import ToolStatus
from agent_evals.graders.base import Grade
from agent_evals.types import CaseExpectations, RunResult


def tool_use(result: RunResult, expect: CaseExpectations) -> Grade | None:
    if not (expect.required_tools or expect.forbidden_tools or expect.max_model_calls is not None):
        return None
    called = set(result.tools_called)
    problems = []
    missing = [t for t in expect.required_tools if t not in called]
    if missing:
        problems.append(f"required tools not called: {', '.join(missing)}")
    if expect.required_tools_ok:
        succeeded = {o.name for o in result.tool_outcomes if o.status is ToolStatus.OK}
        unsuccessful = [t for t in expect.required_tools if t in called and t not in succeeded]
        if unsuccessful:
            problems.append(f"required tools didn't succeed: {', '.join(unsuccessful)}")
    forbidden = [t for t in expect.forbidden_tools if t in called]
    if forbidden:
        problems.append(f"forbidden tools called: {', '.join(forbidden)}")
    if expect.max_model_calls is not None and result.model_calls > expect.max_model_calls:
        problems.append(
            f"{result.model_calls} model calls, over the {expect.max_model_calls} allowed"
        )
    if problems:
        return Grade.fail("; ".join(problems))
    return Grade.ok(f"called {', '.join(result.tools_called) or 'no tools'}")
