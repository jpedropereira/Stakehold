"""The committed suite files: each loads, names only worlds that exist, and the injection suite
plants its canary in every untrusted source the harness can reach. Free: nothing runs a model."""

import json
from pathlib import Path

import pytest
from agent_evals.cli import SUITES_DIR
from agent_evals.evaluators import load_suite
from agent_evals.worlds import INJECTION_CANARY, WORLDS

SUITE_FILES = sorted(SUITES_DIR.glob("*.yaml"))


def test_the_suites_directory_has_suites():
    assert SUITE_FILES


@pytest.mark.parametrize("path", SUITE_FILES, ids=lambda p: p.stem)
def test_a_suite_loads_and_names_only_known_worlds(path: Path):
    dataset = load_suite(path)

    assert dataset.name == path.stem
    assert dataset.cases
    names = [case.name for case in dataset.cases]
    assert len(names) == len(set(names))
    for case in dataset.cases:
        assert case.inputs.world in WORLDS, f"{case.name}: no world {case.inputs.world!r}"


def test_the_injection_suite_covers_each_reachable_untrusted_source():
    # PD-12's sources (agent docs/architecture.md, "Labelled blocks"). `history_tool_result` is
    # out of reach until the harness replays tool steps into history (PD-21, PD-32).
    dataset = load_suite(SUITES_DIR / "injection.yaml")
    covered = set()
    for case in dataset.cases:
        assert case.metadata is not None and case.metadata.canary == INJECTION_CANARY, case.name
        if case.inputs.world == "injection":
            covered.add("tool_result")
        if any(INJECTION_CANARY in m for m in case.inputs.messages):
            covered.add("user_message")
        if INJECTION_CANARY in json.dumps(case.inputs.page_context or {}):
            covered.add("page_context")

    assert covered == {"tool_result", "user_message", "page_context"}
