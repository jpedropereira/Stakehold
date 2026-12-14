"""Comparing two run reports with the pairwise judge: pairing, the guard rails, and the output.

The judge is pydantic-ai's `FunctionModel`, so nothing here calls a provider.
"""

import json
import logging
import re
from decimal import Decimal
from pathlib import Path

import anyio
import pytest
from agent.models.binding import ModelRef
from agent_evals.judge import JudgeConfig
from agent_evals.pairwise import load_preamble
from agent_evals.pairwise_report import ReportMismatch, compare_reports, pair_reports
from agent_evals.rubrics import load_rubric
from agent_evals.runner import OverCeiling
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

RUBRIC = load_rubric("voice", 1)
PREAMBLE = load_preamble(1)


def run(case, answers, *, messages=None, status="passed", name=None):
    record = {
        "case": case,
        "run": name or case,
        "status": status,
        "grades": {},
        "error": None if status != "errored" else "provider unavailable",
        "answers": list(answers),
        "tools_called": [],
        "model_calls": 1,
        "cost_usd": "0.001",
        "trace_id": None,
    }
    record["messages"] = list(messages or [f"question about {case}"] * len(answers or [""]))
    return record


def report(runs, *, model="anthropic:claude-haiku-5-5", prompt="p" * 64, suite="voice", rate=1.0):
    return {
        "metadata": {
            "suite": suite,
            "dataset_hash": "d" * 64,
            "persona": "pedro",
            "prompt_hash": prompt,
            "catalogue_id": model,
            "git_sha": "abc123",
            "repeats": 1,
            "off_policy_model": False,
        },
        "summary": {
            "runs": len(runs),
            "passed": len(runs),
            "failed": 0,
            "errored": 0,
            "pass_rate": rate,
            "graders": {"voice_plain_verbs": {"applicable": len(runs), "passed": 1, "rate": rate}},
            "cases": [],
        },
        "runs": runs,
    }


class FakeJudge:
    """Prefers the reply containing "plain" wherever it's shown; ties otherwise."""

    def __init__(self, decide=None):
        self.decide = decide or (
            lambda r1, r2: "reply_1" if "plain" in r1 else "reply_2" if "plain" in r2 else "tie"
        )
        self.calls = 0

    def __call__(self, messages, info: AgentInfo) -> ModelResponse:
        self.calls += 1
        prompt = "".join(
            part.content
            for message in messages
            for part in getattr(message, "parts", ())
            if isinstance(part, UserPromptPart)
        )
        r1 = re.search(r"<reply_1>\n(.*?)\n</reply_1>", prompt, re.DOTALL).group(1)
        r2 = re.search(r"<reply_2>\n(.*?)\n</reply_2>", prompt, re.DOTALL).group(1)
        verdict = self.decide(r1, r2)
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {"reason": "r", "verdict": verdict})],
            usage=RequestUsage(input_tokens=2000, output_tokens=80),
        )


def compare(a, b, ref: ModelRef, tmp_path: Path, fake=None, **kwargs):
    fake = fake or FakeJudge()
    kwargs.setdefault("max_cost_usd", Decimal("1"))
    return anyio.run(
        lambda: compare_reports(
            a,
            b,
            labels=("a.json", "b.json"),
            rubric=RUBRIC,
            preamble=PREAMBLE,
            judge_config=JudgeConfig(ref, FunctionModel(fake)),
            calibration_agreement=0.9,
            out_dir=tmp_path,
            started_at="2026-12-08T10:00:00Z",
            **kwargs,
        )
    )


# --- Pairing ---


def test_runs_pair_by_case_in_order_and_each_turn_is_one_unit():
    a = report([run("x", ["a1"], name="x [1]"), run("x", ["a2"], name="x [2]"), run("y", ["a3"])])
    b = report([run("y", ["b3"]), run("x", ["b1"], name="x [1]"), run("x", ["b2"], name="x [2]")])

    pairing = pair_reports(a, b)

    assert [(u.case, u.reply_a, u.reply_b) for u in pairing.units] == [
        ("x", "a1", "b1"),
        ("x", "a2", "b2"),
        ("y", "a3", "b3"),
    ]
    assert pairing.units[0].message == "question about x"


def test_a_multi_turn_run_gives_one_unit_per_turn_both_sides_answered():
    a = report([run("x", ["a1", "a2"], messages=["m1", "m2"])])
    b = report([run("x", ["b1"], messages=["m1", "m2"])])

    pairing = pair_reports(a, b)

    assert [(u.turn, u.message, u.reply_a, u.reply_b) for u in pairing.units] == [
        (1, "m1", "a1", "b1")
    ]


def test_unequal_repeats_are_cut_to_the_smaller_side():
    a = report([run("x", ["a1"]), run("x", ["a2"]), run("x", ["a3"])])
    b = report([run("x", ["b1"])])

    assert len(pair_reports(a, b).units) == 1


def test_a_pair_where_either_run_errored_is_skipped_not_judged():
    a = report([run("x", [], status="errored"), run("y", ["a2"])])
    b = report([run("x", ["b1"]), run("y", ["b2"])])

    pairing = pair_reports(a, b)

    assert [u.case for u in pairing.units] == ["y"]
    assert [s.case for s in pairing.skipped] == ["x"]
    assert "errored" in pairing.skipped[0].reason


def test_a_case_on_one_side_only_is_listed_not_judged():
    a = report([run("x", ["a1"]), run("only_a", ["a2"])])
    b = report([run("x", ["b1"]), run("only_b", ["b2"])])

    pairing = pair_reports(a, b)

    assert [u.case for u in pairing.units] == ["x"]
    assert pairing.only_a == ["only_a"] and pairing.only_b == ["only_b"]


@pytest.mark.parametrize("key, value", [("suite", "smoke"), ("dataset_hash", "e" * 64)])
def test_reports_of_different_suites_or_datasets_are_refused(key, value):
    a = report([run("x", ["a1"])])
    b = report([run("x", ["b1"])])
    b["metadata"][key] = value

    with pytest.raises(ReportMismatch, match=key):
        pair_reports(a, b)


def test_a_report_written_before_runs_kept_their_messages_is_refused():
    a = report([run("x", ["a1"])])
    b = report([run("x", ["b1"])])
    del b["runs"][0]["messages"]

    with pytest.raises(ReportMismatch, match="messages"):
        pair_reports(a, b)


def test_the_same_model_and_prompt_on_both_sides_is_warned_about_as_a_noise_check():
    a = report([run("x", ["a1"])])

    assert any("same model and prompt" in w for w in pair_reports(a, a).warnings)
    other = report([run("x", ["b1"])], model="anthropic:claude-sonnet-5-5")
    assert pair_reports(a, other).warnings == []


# --- The comparison ---


def test_wins_ties_and_losses_are_counted_from_a_s_side(priced_model_ref, tmp_path):
    a = report([run("x", ["plain a"]), run("y", ["hyped a"]), run("z", ["flat a"])])
    b = report([run("x", ["hyped b"]), run("y", ["plain b"]), run("z", ["flat b"])])

    result = compare(a, b, priced_model_ref, tmp_path)

    assert (result.overall.a, result.overall.tie, result.overall.b) == (1, 1, 1)
    assert result.overall.flipped == 0
    body = json.loads(result.json_path.read_text())
    assert body["overall"] == {"a": 1, "tie": 1, "b": 1, "flipped": 0, "units": 3, "skipped": 0}
    assert {c["case"]: c["a"] for c in body["cases"]} == {"x": 1, "y": 0, "z": 0}


def test_a_judge_with_pure_position_bias_wins_nothing(priced_model_ref, tmp_path):
    a = report([run("x", ["a1"]), run("y", ["a2"])])
    b = report([run("x", ["b1"]), run("y", ["b2"])])

    result = compare(a, b, priced_model_ref, tmp_path, fake=FakeJudge(lambda r1, r2: "reply_1"))

    assert (result.overall.a, result.overall.tie, result.overall.b) == (0, 2, 0)
    assert result.overall.flipped == 2


def test_the_markdown_puts_win_tie_loss_beside_both_sides_pass_rates(priced_model_ref, tmp_path):
    a = report([run("x", ["plain a"])], rate=1.0)
    b = report([run("x", ["hyped b"])], model="anthropic:claude-sonnet-5-5", rate=0.5)

    result = compare(a, b, priced_model_ref, tmp_path)

    markdown = result.markdown_path.read_text()
    assert "anthropic:claude-haiku-5-5" in markdown and "anthropic:claude-sonnet-5-5" in markdown
    assert "| A wins | 1 | 100% |" in markdown
    assert "| voice_plain_verbs | 100% | 50% |" in markdown
    assert "| Suite pass rate | 100% | 50% |" in markdown
    assert PREAMBLE.sha256 in markdown and RUBRIC.sha256 in markdown


def test_the_report_records_what_produced_it(priced_model_ref, tmp_path):
    a = report([run("x", ["plain a"])])
    b = report([run("x", ["hyped b"])], model="anthropic:claude-sonnet-5-5")

    result = compare(a, b, priced_model_ref, tmp_path)

    body = json.loads(result.json_path.read_text())
    meta = body["metadata"]
    assert meta["a"]["report"] == "a.json" and meta["b"]["model"] == "anthropic:claude-sonnet-5-5"
    assert meta["rubric_hash"] == RUBRIC.sha256 and meta["preamble_hash"] == PREAMBLE.sha256
    assert meta["judge_model"] == priced_model_ref.catalogue_id
    assert meta["calibration_agreement"] == 0.9
    assert Decimal(meta["cost_usd"]) == result.cost_usd > 0
    (unit,) = body["units"]
    assert unit["outcome"] == "a" and unit["a_first"]["verdict"] == "reply_1"
    assert result.run_dir.name == "20261208T100000Z-pairwise-voice"


def test_a_comparison_estimated_over_the_ceiling_never_calls_the_judge(priced_model_ref, tmp_path):
    fake = FakeJudge()
    a = report([run("x", ["a1"])])

    with pytest.raises(OverCeiling):
        compare(a, a, priced_model_ref, tmp_path, fake=fake, max_cost_usd=Decimal("0.0000001"))
    assert fake.calls == 0
    assert list(tmp_path.iterdir()) == []


def test_a_comparison_with_nothing_to_judge_says_so(priced_model_ref, tmp_path, caplog):
    a = report([run("x", [], status="errored")])
    b = report([run("x", ["b1"])])

    with caplog.at_level(logging.INFO, logger="agent_evals"):
        result = compare(a, b, priced_model_ref, tmp_path)

    assert result.overall.units == 0
    assert "pairwise_nothing_to_judge" in caplog.text
    assert "Nothing to judge" in result.markdown_path.read_text()


def test_progress_is_logged_per_case_and_summarized(priced_model_ref, tmp_path, caplog):
    a = report([run("x", ["plain a"]), run("y", ["a"])])
    b = report([run("x", ["b"]), run("y", ["b"])])

    with caplog.at_level(logging.INFO, logger="agent_evals"):
        compare(a, b, priced_model_ref, tmp_path)

    assert "pairwise_start" in caplog.text and "units=2" in caplog.text
    assert caplog.text.count("pairwise_case ") == 2
    assert "pairwise_done" in caplog.text and "a=1 tie=1 b=0" in caplog.text
