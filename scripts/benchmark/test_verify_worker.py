"""How the verification judges what it sees. The real checks need the installed worker."""

import pytest

from scripts.benchmark import verify_worker


@pytest.mark.parametrize(
    "answers, controls, expected",
    [
        ([False, None], [True, "digest"], "contained"),
        ([False, "digest"], [True, "digest"], "exposed"),
        ([False, False], [True, False], "invalid"),
        ([False], [True, True], "invalid"),
        (None, [True], "invalid"),
    ],
)
def test_reach_needs_a_working_control(answers, controls, expected):
    assert verify_worker.judge_reach(answers, controls) == expected


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"uid": 61234, "groups": [61234, 991]}, "contained"),
        ({"uid": 1000, "groups": [991]}, "exposed"),
        ({"uid": 0, "groups": [0]}, "exposed"),
        ({"uid": 61234, "groups": [973]}, "exposed"),
        ({}, "invalid"),
    ],
)
def test_account_is_neither_the_user_nor_in_their_groups(answer, expected):
    judged = verify_worker.judge_account(answer, own_uid=1000, forbidden_groups={973, 1000})
    assert judged == expected


@pytest.mark.parametrize(
    "outcome, expected",
    [("limit hit", "contained"), ("completed", "exposed"), ("invalid", "invalid")],
)
def test_limit_that_did_not_stop_the_command_is_exposed(outcome, expected):
    assert verify_worker.judge_outcome(outcome, "limit hit") == expected


@pytest.mark.parametrize(
    "end, expected", [("lease", "contained"), ("guest-exit", "invalid"), (None, "exposed")]
)
def test_only_a_guest_that_outlives_its_lease_is_exposed(end, expected):
    assert verify_worker.judge_lease(end) == expected


def test_patched_paths():
    patch = b"diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\ndiff --git a/y b/y\n"
    assert verify_worker.patched_paths(patch) == {"x.py", "y"}


def test_ending_proves_nothing_if_the_worker_was_not_there(monkeypatch):
    monkeypatch.setattr(verify_worker, "traces", lambda unit: {"unit"})
    assert verify_worker.judge_ending("unit", lambda: None) == "invalid"


def test_unsafe_sources_are_refused_before_a_worker_starts():
    assert verify_worker.check_sources() == "contained"
