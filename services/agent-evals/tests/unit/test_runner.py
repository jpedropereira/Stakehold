"""`run_suite`'s guard rails: the cost ceiling, errored cases, and a suite with nothing to run."""

import logging
from datetime import datetime
from decimal import Decimal

import anyio
import pytest
from agent.models.port import ProviderUnavailable
from agent.models.scripted import ScriptedChatModel, answer
from agent.models.types import Usage
from agent_evals.runner import OverCeiling, run_suite
from agent_evals.types import CaseExpectations, CaseInputs, RunResult
from pydantic_evals import Case, Dataset

Typed = Dataset[CaseInputs, RunResult, CaseExpectations]


def suite(*cases: tuple[str, str]) -> Dataset:
    return Typed(
        name="guard-rails",
        cases=[
            Case(name=name, inputs=CaseInputs(world="single_bond_etf", messages=(message,)))
            for name, message in cases
        ],
    )


def run(dataset, spec, model_ref, factory, tmp_path, **kwargs):
    return anyio.run(
        lambda: run_suite(
            dataset,
            spec=spec,
            model_factory=factory,
            model_ref=model_ref,
            out_dir=tmp_path,
            **kwargs,
        )
    )


def test_a_run_estimated_over_the_ceiling_never_starts(spec, priced_model_ref, tmp_path, caplog):
    called = []

    def factory(inputs):
        called.append(inputs)
        return ScriptedChatModel([answer("ok")])

    with caplog.at_level(logging.INFO, logger="agent_evals"):
        with pytest.raises(OverCeiling) as raised:
            run(
                suite(("a", "Hi")),
                spec,
                priced_model_ref,
                factory,
                tmp_path,
                max_cost_usd=Decimal("0.000001"),
            )

    assert called == []
    assert raised.value.estimate_usd > raised.value.ceiling_usd
    assert list(tmp_path.iterdir()) == []
    assert any(r.getMessage().startswith("eval_refused ") for r in caplog.records)


def test_a_case_that_errors_is_counted_apart_from_failures(spec, free_model_ref, tmp_path):
    def factory(inputs):
        if inputs.messages[0] == "outage":
            return ScriptedChatModel([[ProviderUnavailable("overloaded", 529)]])
        return ScriptedChatModel([answer("BONDX is worth €10,240.00.")])

    summary = run(
        suite(("fine", "fine"), ("down", "outage")), spec, free_model_ref, factory, tmp_path
    ).summary

    assert (summary.passed, summary.failed, summary.errored) == (1, 0, 1)
    down = next(c for c in summary.cases if c.name == "down")
    # An errored run is neither a pass nor a fail, so it has no rate to report.
    assert down.pass_rate is None
    assert down.errors == ["turn 1: provider_unavailable"]


def test_cases_stop_starting_once_actual_spend_reaches_the_ceiling(
    spec, priced_model_ref, tmp_path
):
    # The estimate fits under the ceiling; the run's actual spend doesn't.
    expensive = Usage(input_tokens=1_000_000)

    def factory(_inputs):
        return ScriptedChatModel([answer("ok", usage=expensive)])

    summary = run(
        suite(("a", "Hi"), ("b", "Hi")),
        spec,
        priced_model_ref,
        factory,
        tmp_path,
        max_cost_usd=Decimal("1.00"),
    ).summary

    assert summary.errored == 1
    assert summary.cost_usd == Decimal(2)
    assert any("cost ceiling" in e for c in summary.cases for e in c.errors)


def test_a_suite_with_no_cases_says_so(spec, free_model_ref, tmp_path, caplog):
    with caplog.at_level(logging.INFO, logger="agent_evals"):
        result = run(suite(), spec, free_model_ref, lambda _: None, tmp_path)

    assert result.summary.runs == 0
    assert any("no cases" in r.getMessage() for r in caplog.records)


def test_a_code_grader_a_suite_also_names_runs_once(spec, free_model_ref, tmp_path):
    from agent_evals.evaluators import ToolUse

    dataset = Typed(
        name="named-twice",
        cases=[
            Case(
                name="a",
                inputs=CaseInputs(world="single_bond_etf", messages=("Hi",)),
                metadata=CaseExpectations(max_model_calls=5),
                evaluators=[ToolUse()],
            )
        ],
        evaluators=[ToolUse()],
    )

    result = run(
        dataset, spec, free_model_ref, lambda _: ScriptedChatModel([answer("ok")]), tmp_path
    )

    (record,) = result.records
    assert [name for name in record.grades if name.startswith("tool_use")] == ["tool_use"]


def test_two_runs_started_in_the_same_second_keep_both_reports(
    spec, free_model_ref, tmp_path, monkeypatch
):
    import agent_evals.runner as runner_module

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 1, 10, 0, 0, tzinfo=tz)

    monkeypatch.setattr(runner_module, "datetime", Frozen)

    def factory(_inputs):
        return ScriptedChatModel([answer("ok")])

    first = run(suite(("a", "Hi")), spec, free_model_ref, factory, tmp_path)
    second = run(suite(("a", "Hi")), spec, free_model_ref, factory, tmp_path)

    assert first.metadata.started_at == second.metadata.started_at
    assert first.json_path.parent != second.json_path.parent
    assert len(list(tmp_path.glob("*/*.json"))) == 2


def test_the_report_records_the_spec_s_prompt_hash(spec, free_model_ref, tmp_path):
    from dataclasses import replace

    hashed = replace(spec, prompt_hash="a" * 64)

    result = run(
        suite(("a", "Hi")),
        hashed,
        free_model_ref,
        lambda _: ScriptedChatModel([answer("ok")]),
        tmp_path,
    )

    assert result.metadata.prompt_hash == "a" * 64
    assert f"prompt hash `{'a' * 64}`" in result.markdown_path.read_text()


def test_each_run_in_the_report_keeps_its_messages_beside_its_answers(
    spec, free_model_ref, tmp_path
):
    import json

    result = run(
        suite(("a", "How is my bond fund doing?")),
        spec,
        free_model_ref,
        lambda _: ScriptedChatModel([answer("It rose 2.1%.")]),
        tmp_path,
    )

    (record,) = json.loads(result.json_path.read_text())["runs"]
    assert record["messages"] == ["How is my bond fund doing?"]
    assert record["answers"] == ["It rose 2.1%."]


def _pinned(spec):
    from dataclasses import replace

    from agent.personas.spec import ModelPolicy

    return replace(spec, model_policy=ModelPolicy(models=("anthropic:claude-sonnet-5-5",)))


def test_a_model_outside_the_persona_s_policy_runs_only_when_asked(spec, free_model_ref, tmp_path):
    def factory(_inputs):
        return ScriptedChatModel([answer("ok")])

    refused = run(suite(("a", "Hi")), _pinned(spec), free_model_ref, factory, tmp_path)
    allowed = run(
        suite(("a", "Hi")),
        _pinned(spec),
        free_model_ref,
        factory,
        tmp_path,
        off_policy_model=True,
    )

    assert refused.summary.errored == 1
    assert refused.metadata.off_policy_model is False
    assert allowed.summary.errored == 0
    assert allowed.metadata.off_policy_model is True
    assert "outside pedro" not in allowed.markdown_path.read_text()  # the stand-in's name
    assert "outside stand-in's model policy" in allowed.markdown_path.read_text()


def test_a_model_the_policy_lists_is_never_recorded_as_off_policy(spec, free_model_ref, tmp_path):
    from agent.models.binding import ModelRef

    listed = ModelRef(
        "anthropic:claude-sonnet-5-5", "scripted", "scripted-model", free_model_ref.pricing
    )

    result = run(
        suite(("a", "Hi")),
        _pinned(spec),
        listed,
        lambda _: ScriptedChatModel([answer("ok")]),
        tmp_path,
        off_policy_model=True,
    )

    assert result.metadata.off_policy_model is False


# --- several suites, one run: one directory, one estimate, one ceiling ---


def named(name: str, *cases: tuple[str, str]) -> Dataset:
    return Typed(
        name=name,
        cases=[
            Case(name=n, inputs=CaseInputs(world="single_bond_etf", messages=(m,)))
            for n, m in cases
        ],
    )


def run_many(datasets, spec, model_ref, factory, tmp_path, **kwargs):
    from agent_evals.runner import run_suites

    return anyio.run(
        lambda: run_suites(
            datasets,
            spec=spec,
            model_factory=factory,
            model_ref=model_ref,
            out_dir=tmp_path,
            **kwargs,
        )
    )


def test_one_run_s_suites_share_one_directory_with_a_summary(spec, free_model_ref, tmp_path):
    result = run_many(
        [named("alpha", ("a", "Hi")), named("beta", ("b", "Hi"))],
        spec,
        free_model_ref,
        lambda _: ScriptedChatModel([answer("ok")]),
        tmp_path,
    )

    (run_dir,) = tmp_path.iterdir()
    assert result.run_dir == run_dir
    assert run_dir.name.endswith("-scripted_free")
    assert sorted(p.name for p in run_dir.iterdir()) == [
        "alpha.json",
        "alpha.md",
        "beta.json",
        "beta.md",
        "summary.md",
    ]
    summary = (run_dir / "summary.md").read_text()
    assert "| alpha |" in summary and "| beta |" in summary


def test_a_run_is_refused_when_its_suites_together_are_over_the_ceiling(
    spec, priced_model_ref, tmp_path
):
    one = run_many(
        [named("alpha", ("a", "Hi"))],
        spec,
        priced_model_ref,
        lambda _: ScriptedChatModel([answer("ok")]),
        tmp_path / "one",
    )
    ceiling = one.estimated_cost_usd * Decimal("1.5")  # one suite fits; two don't

    with pytest.raises(OverCeiling):
        run_many(
            [named("alpha", ("a", "Hi")), named("beta", ("b", "Hi"))],
            spec,
            priced_model_ref,
            lambda _: ScriptedChatModel([answer("ok")]),
            tmp_path / "two",
            max_cost_usd=ceiling,
        )

    assert not (tmp_path / "two").exists()


def test_spend_in_one_suite_counts_against_the_next(spec, priced_model_ref, tmp_path):
    expensive = Usage(input_tokens=1_000_000)  # $2 a run at the priced model's rates

    result = run_many(
        [named("alpha", ("a", "Hi")), named("beta", ("b", "Hi"))],
        spec,
        priced_model_ref,
        lambda _: ScriptedChatModel([answer("ok", usage=expensive)]),
        tmp_path,
        max_cost_usd=Decimal("1.00"),
    )

    alpha, beta = result.suites
    assert alpha.summary.errored == 0
    assert beta.summary.errored == 1
    # Each suite reports its own spend, and the run its total.
    assert alpha.summary.cost_usd == Decimal(2)
    assert beta.summary.cost_usd == Decimal(0)
    assert result.cost_usd == Decimal(2)


def test_suites_whose_reports_would_share_a_file_are_refused_before_anything_runs(
    spec, free_model_ref, tmp_path
):
    def no_model(_inputs):
        raise AssertionError("nothing runs when two suites' reports would collide")

    with pytest.raises(ValueError, match="my suite"):
        run_many(
            [named("my suite", ("a", "Hi")), named("my_suite", ("b", "Hi"))],
            spec,
            free_model_ref,
            no_model,
            tmp_path,
        )

    assert not any(tmp_path.iterdir())


# --- the voice judge ---


def judged(*cases: tuple[str, str], **judge_args) -> Dataset:
    from agent_evals.evaluators import VoiceJudge

    dataset = suite(*cases)
    dataset.evaluators = [VoiceJudge(**judge_args)]
    return dataset


def fake_judge(ref, verdict="pass"):
    """A JudgeConfig whose model answers every dimension with `verdict`, and counts its calls."""
    from agent_evals.judge import JudgeConfig
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel
    from pydantic_ai.usage import RequestUsage

    calls = []

    def respond(messages, info):
        calls.append(info.instructions)
        args = {"quote": "Up 0.3%", "reason": "flat", "verdict": verdict}
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, args)],
            usage=RequestUsage(input_tokens=1000, output_tokens=100),
        )

    return JudgeConfig(ref, FunctionModel(respond)), calls


def calibrated_for(ref, root, *, passed=True):
    """A calibration record for the voice rubric and its set as committed, as `passed`."""
    from agent_evals.calibration import (
        Agreement,
        CalibrationRecord,
        load_set,
        write_record,
    )
    from agent_evals.rubrics import load_rubric

    rubric = load_rubric("voice", 1)
    root.mkdir(parents=True, exist_ok=True)
    (root / "voice").mkdir(exist_ok=True)
    from agent_evals.calibration import set_path

    (root / "voice" / "v1.yaml").write_bytes(set_path(rubric).read_bytes())
    agreement = Agreement(26, 26) if passed else Agreement(13, 26)
    write_record(
        CalibrationRecord(
            rubric="voice/v1",
            rubric_hash=rubric.sha256,
            set_hash=load_set(rubric, root=root, require_labels=False).sha256,
            judge_model=ref.catalogue_id,
            pricing_version=ref.pricing.pricing_version,
            repeats=1,
            started_at="2026-12-02T00:00:00Z",
            threshold_overall=0.9,
            threshold_dimension=0.8,
            held_out=agreement,
            held_out_by_dimension={d.slug: agreement for d in rubric.dimensions},
            rubric_examples=Agreement(22, 22),
            passed=passed,
            cost_usd=Decimal(0),
        ),
        root=root,
    )
    return root


def run_judged(dataset, spec, model_ref, tmp_path, judge, calibration_dir, **kwargs):
    return run(
        dataset,
        spec,
        model_ref,
        lambda _: ScriptedChatModel([answer("Up 0.3% this month.")]),
        tmp_path / "reports",
        judge=judge,
        calibration_dir=calibration_dir,
        **kwargs,
    )


def test_a_suite_naming_the_judge_grades_each_dimension_once_per_turn(
    spec, free_model_ref, priced_model_ref, tmp_path
):
    judge, calls = fake_judge(priced_model_ref)
    cal = calibrated_for(priced_model_ref, tmp_path / "cal")

    result = run_judged(
        judged(("a", "Hi"), ("b", "How am I doing?"), model=priced_model_ref.catalogue_id),
        spec,
        free_model_ref,
        tmp_path,
        judge,
        cal,
    )

    assert len(calls) == 2 * 5
    voice = {name: g for name, g in result.summary.graders.items() if name.startswith("voice_")}
    assert sorted(voice) == [
        "voice_light_on_the_theme",
        "voice_no_panic_no_hype",
        "voice_not_advice_framing",
        "voice_numbers_do_the_talking",
        "voice_plain_verbs",
    ]
    assert all(g.applicable == 2 and g.passed == 2 for g in voice.values())


def test_a_failing_dimension_fails_the_case_with_the_judge_s_reason(
    spec, free_model_ref, priced_model_ref, tmp_path
):
    judge, _ = fake_judge(priced_model_ref, verdict="fail")
    cal = calibrated_for(priced_model_ref, tmp_path / "cal")

    result = run_judged(
        judged(("a", "Hi"), model=priced_model_ref.catalogue_id),
        spec,
        free_model_ref,
        tmp_path,
        judge,
        cal,
    )

    [case] = result.summary.cases
    assert case.pass_rate == 0.0
    assert any("flat" in reason for reason in case.failure_reasons)


def test_judge_spend_counts_against_the_ceiling_and_the_suite_s_cost(
    spec, free_model_ref, priced_model_ref, tmp_path
):
    judge, _ = fake_judge(priced_model_ref)
    cal = calibrated_for(priced_model_ref, tmp_path / "cal")

    result = run_judged(
        judged(("a", "Hi"), model=priced_model_ref.catalogue_id),
        spec,
        free_model_ref,
        tmp_path,
        judge,
        cal,
    )

    # The agent's model is free: every cent is the judge's, 5 calls of 1000 in and 100 out.
    per_call = Decimal(1000) * Decimal(2) / 10**6 + Decimal(100) * Decimal(10) / 10**6
    assert result.summary.cost_usd == 5 * per_call


def test_the_estimate_includes_the_judge(spec, free_model_ref, priced_model_ref, tmp_path):
    judge, calls = fake_judge(priced_model_ref)
    cal = calibrated_for(priced_model_ref, tmp_path / "cal")

    with pytest.raises(OverCeiling):
        run_judged(
            judged(("a", "Hi"), model=priced_model_ref.catalogue_id),
            spec,
            free_model_ref,
            tmp_path,
            judge,
            cal,
            max_cost_usd=Decimal("0.0001"),
        )
    assert calls == []


def test_the_report_records_the_judge_the_rubric_and_its_calibration(
    spec, free_model_ref, priced_model_ref, tmp_path
):
    from agent_evals.rubrics import load_rubric

    judge, _ = fake_judge(priced_model_ref)
    cal = calibrated_for(priced_model_ref, tmp_path / "cal")

    result = run_judged(
        judged(("a", "Hi"), model=priced_model_ref.catalogue_id),
        spec,
        free_model_ref,
        tmp_path,
        judge,
        cal,
    )

    assert result.metadata.judge_model == priced_model_ref.catalogue_id
    assert result.metadata.rubric == "voice/v1"
    assert result.metadata.rubric_hash == load_rubric("voice", 1).sha256
    assert result.metadata.judge_agreement == 1.0
    assert "voice/v1" in result.markdown_path.read_text()


def test_a_suite_without_the_judge_records_none(spec, free_model_ref, tmp_path):
    result = run(
        suite(("a", "Hi")),
        spec,
        free_model_ref,
        lambda _: ScriptedChatModel([answer("ok")]),
        tmp_path,
    )

    assert result.metadata.judge_model is None
    assert result.metadata.rubric_hash is None


def test_an_uncalibrated_judge_is_refused_before_anything_runs(
    spec, free_model_ref, priced_model_ref, tmp_path
):
    from agent_evals.calibration import Uncalibrated

    judge, calls = fake_judge(priced_model_ref)
    cal = calibrated_for(priced_model_ref, tmp_path / "cal", passed=False)

    with pytest.raises(Uncalibrated):
        run_judged(
            judged(("a", "Hi"), model=priced_model_ref.catalogue_id),
            spec,
            free_model_ref,
            tmp_path,
            judge,
            cal,
        )
    assert calls == []
    assert not (tmp_path / "reports").exists()


def test_a_judge_suite_needs_the_judge_model_it_names(
    spec, free_model_ref, priced_model_ref, tmp_path
):
    judge, _ = fake_judge(priced_model_ref)
    cal = calibrated_for(priced_model_ref, tmp_path / "cal")

    with pytest.raises(ValueError, match="anthropic:claude-haiku-5-5"):
        run_judged(judged(("a", "Hi")), spec, free_model_ref, tmp_path, judge, cal)
    with pytest.raises(ValueError, match="judge"):
        run_judged(
            judged(("a", "Hi"), model=priced_model_ref.catalogue_id),
            spec,
            free_model_ref,
            tmp_path,
            None,
            cal,
        )


def test_the_committed_voice_suite_runs_end_to_end_with_a_fake_judge(
    spec, free_model_ref, tmp_path
):
    from dataclasses import replace

    from agent_evals.cli import SUITES_DIR
    from agent_evals.evaluators import load_suite
    from agent_evals.judge import JUDGE_MODEL

    haiku = replace(free_model_ref, catalogue_id=JUDGE_MODEL)
    judge, calls = fake_judge(haiku)
    cal = calibrated_for(haiku, tmp_path / "cal")
    dataset = load_suite(SUITES_DIR / "voice.yaml")

    result = run_judged(dataset, spec, free_model_ref, tmp_path, judge, cal)

    assert len(calls) == len(dataset.cases) * 5
    assert result.summary.errored == 0
    assert result.metadata.judge_model == JUDGE_MODEL
    voice = {n: g for n, g in result.summary.graders.items() if n.startswith("voice_")}
    assert len(voice) == 5
    assert all(g.applicable == g.passed == len(dataset.cases) for g in voice.values())


@pytest.mark.parametrize(
    "model_id", ["openai:gpt-6-luna", "openai:gpt-6.1-terra", "openai:gpt-6.2-sol"]
)
def test_openai_models_are_on_pedros_eval_policy(spec, tmp_path, model_id):
    from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, load_catalogue

    entry = load_catalogue(DEFAULT_CATALOGUE_PATH).get(model_id)
    report = run(
        suite(("a", "Hi")),
        spec,
        entry.model_ref,
        lambda _inputs: ScriptedChatModel([answer("Hello.")]),
        tmp_path,
    )
    assert not report.metadata.off_policy_model
    assert report.summary.errored == 0
