"""`runs.outcome` is validated in code, because `budget_exceeded:<which>` and `error:<type>` are
open-ended (docs/schema.md, `runs`)."""

import pytest
from agent.conversations.domain import RunStatus, validate_finish, validate_outcome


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


_COMPLETED = ["answered", "consent_required", "no_permitted_model", "budget_exceeded:cost"]
_FAILED = ["provider_unavailable", "aborted", "interrupted", "error:TimeoutError"]


@pytest.mark.parametrize("outcome", _COMPLETED)
def test_a_run_that_ended_as_designed_is_completed(outcome):
    validate_finish(RunStatus.COMPLETED, outcome)
    with pytest.raises(ValueError, match="completed"):
        validate_finish(RunStatus.FAILED, outcome)


@pytest.mark.parametrize("outcome", _FAILED)
def test_a_run_that_went_wrong_is_failed(outcome):
    validate_finish(RunStatus.FAILED, outcome)
    with pytest.raises(ValueError, match="failed"):
        validate_finish(RunStatus.COMPLETED, outcome)


def test_finishing_still_refuses_an_undocumented_outcome():
    with pytest.raises(ValueError, match="documented"):
        validate_finish(RunStatus.COMPLETED, "done")
