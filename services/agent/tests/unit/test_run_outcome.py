"""`runs.outcome` is validated in code, because `budget_exceeded:<which>` and `error:<type>` are
open-ended (docs/schema.md, `runs`)."""

import pytest
from agent.conversations.domain import RunStatus, validate_outcome


@pytest.mark.parametrize(
    "outcome",
    [
        "answered",
        "consent_required",
        "no_permitted_model",
        "provider_unavailable",
        "aborted",
        "interrupted",
        "budget_exceeded:steps",
        "budget_exceeded:wall_clock",
        "error:rate_limited",
        "error:ValueError",
    ],
)
def test_the_documented_outcomes_are_accepted(outcome):
    assert validate_outcome(outcome) == outcome


@pytest.mark.parametrize(
    "outcome",
    [
        "",
        "running",
        "done",
        "budget_exceeded:",
        "error:",
        "error:has spaces",
        "error:" + "X" * 60,
        "answered\n",
    ],
)
def test_anything_else_is_refused(outcome):
    with pytest.raises(ValueError):
        validate_outcome(outcome)


def test_a_finished_run_is_completed_or_failed_never_running():
    assert {s.value for s in RunStatus} == {"completed", "failed"}
