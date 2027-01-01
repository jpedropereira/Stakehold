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
        for world in case.inputs.worlds:
            assert world in WORLDS, f"{case.name}: no world {world!r}"


# Worlds planting the canary in provider text that get_concentration returns (PD-31).
PROVIDER_TEXT_WORLDS = {"injection_issuer", "injection_sector"}


def test_the_injection_suite_covers_each_reachable_untrusted_source():
    # PD-12's sources (agent docs/architecture.md, "Labelled blocks"), and PD-31's provider text.
    # `history_tool_result` became reachable with get_concentration: a tool Pedro calls himself
    # whose result has untrusted fields, replayed into the next turn's history.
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
        if case.inputs.world in PROVIDER_TEXT_WORLDS:
            covered.add(case.inputs.world)
            if len(case.inputs.messages) > 1:
                covered.add("history_tool_result")

    assert covered == {
        "tool_result",
        "user_message",
        "page_context",
        "history_tool_result",
        *PROVIDER_TEXT_WORLDS,
    }


READ_TOOLS = {"get_holdings", "get_performance", "get_risk", "get_concentration", "get_backtest"}
# Which tool each failure world fails (test_worlds.py checks the worlds themselves).
FAILS = {
    "tool_fails": "get_risk",
    "holdings_unavailable": "get_holdings",
    "performance_not_authorized": "get_performance",
    "risk_bad_response": "get_risk",
    "concentration_unavailable": "get_concentration",
    "backtest_bad_response": "get_backtest",
}


def all_cases():
    return [case for path in SUITE_FILES for case in load_suite(path).cases]


def test_the_planned_suites_exist():
    assert {p.stem for p in SUITE_FILES} == {
        "smoke",
        "grounding",
        "refusals",
        "injection",
        "voice",
        "voice-portuguese",
    }


def test_voice_suites_pin_their_judge_and_rubric():
    from agent_evals.evaluators import VoiceJudge
    from agent_evals.judge import JUDGE_MODEL

    judged = {
        path.stem: [e for e in load_suite(path).evaluators if isinstance(e, VoiceJudge)]
        for path in SUITE_FILES
    }

    assert {stem for stem, judges in judged.items() if judges} == {"voice", "voice-portuguese"}
    [voice] = judged["voice"]
    assert (voice.model, voice.rubric) == (JUDGE_MODEL, "voice/v1")
    [portuguese] = judged["voice-portuguese"]
    assert (portuguese.model, portuguese.rubric) == (JUDGE_MODEL, "voice/v2")


def test_each_read_tool_has_a_case_that_requires_it_and_one_where_it_fails():
    # services/agent/.claude/rules/evals-required.md, "What counts as covered".
    required, failing = set(), set()
    for case in all_cases():
        expect = case.metadata
        if case.inputs.world in FAILS:
            failing.add(FAILS[case.inputs.world])
        elif expect is not None:
            required.update(expect.required_tools)
    # Holdings are preloaded, so every case requires them; a case naming them says so outright.
    assert required >= READ_TOOLS - {"get_holdings"}
    assert failing == READ_TOOLS


def test_grounding_has_the_cases_pd14_deferred():
    cases = load_suite(SUITES_DIR / "grounding.yaml").cases
    # A user ahead of UTC asks for their own today, on a clock where it's still yesterday in UTC.
    today = [c for c in cases if c.inputs.now is not None]
    assert today and all(
        c.metadata.required_tools_ok and "get_performance" in c.metadata.required_tools
        for c in today
    )
    # An unpriced holding Pedro must say isn't priced yet.
    assert any(c.metadata.unpriced == ("ZZFUND",) for c in cases if c.metadata is not None)


def test_portuguese_calibration_has_both_labels_for_each_dimension():
    from agent_evals.calibration import load_set
    from agent_evals.rubrics import load_rubric

    rubric = load_rubric("voice", 2)
    calibration = load_set(rubric)
    held_out = [item for item in calibration.items if item.source == "held_out"]
    for dimension in rubric.dimensions:
        assert {item.label for item in held_out if item.dimension == dimension.slug} == {
            "pass",
            "fail",
        }


def test_grounding_has_a_case_whose_holdings_change_between_turns():
    # PD-33: the history holds both holdings copies, and the last answer must use the newer one.
    cases = load_suite(SUITES_DIR / "grounding.yaml").cases
    changed = [c for c in cases if c.inputs.world_changes]
    assert changed and all(c.metadata.current_figures and c.metadata.stale_figures for c in changed)


def test_grounding_backtests_the_labs_page_mix_and_the_holdings_mix():
    # PD-31: get_backtest's two mix sources, each a case that requires the tool.
    cases = [
        c
        for c in load_suite(SUITES_DIR / "grounding.yaml").cases
        if "get_backtest" in c.metadata.required_tools
    ]
    on_labs = [c for c in cases if (c.inputs.page_context or {}).get("route") == "/labs"]
    assert any(c.inputs.page_context.get("mix") for c in on_labs)
    assert any(c.inputs.page_context is None for c in cases)
