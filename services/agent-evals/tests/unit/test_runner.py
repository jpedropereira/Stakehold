"""`run_suite`'s guard rails: the cost ceiling, errored cases, and a suite with nothing to run."""

import logging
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
