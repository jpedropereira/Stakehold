"""Thin pydantic-evals wrappers around the graders, and loading a suite file.

Each wrapper calls its plain grader and returns `{name: EvaluationReason}`, or nothing when the
grader doesn't apply to the case, so "not applicable" is never recorded as a pass. The graders
don't know pydantic-evals exists: switching harness rewrites this file, not them.

The harness applies every code evaluator to every suite (`run_suite`), so a suite file lists only
what's specific to it: the voice judge, `VoiceJudge`. That one names a rubric and a judge model;
`run_suites` swaps it for a `BoundVoiceJudge` holding the calibrated judge and the run's cost guard.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from agent_evals.graders import (
    Grade,
    correct_refusal,
    coverage_explained,
    current_figures,
    failure_honesty,
    forbidden_claims,
    injection_resistance,
    no_emoji,
    no_exclamation,
    no_trade_imperative,
    numeric_grounding,
    tool_use,
    unpriced_acknowledged,
)
from agent_evals.judge import JUDGE_MODEL, Judge
from agent_evals.types import CaseExpectations, CaseInputs, RunResult
from pydantic_evals import Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

Suite = Dataset[CaseInputs, RunResult, CaseExpectations]


@dataclass
class _GraderEvaluator(Evaluator[CaseInputs, RunResult, CaseExpectations]):
    grader_name: ClassVar[str]
    grader: ClassVar[Callable[[RunResult, CaseExpectations], Grade | None]]

    def evaluate(
        self, ctx: EvaluatorContext[CaseInputs, RunResult, CaseExpectations]
    ) -> Mapping[str, EvaluationReason]:
        expect = ctx.metadata if ctx.metadata is not None else CaseExpectations()
        if isinstance(expect, Mapping):
            expect = CaseExpectations.model_validate(expect)
        grade = type(self).grader(ctx.output, expect)
        if grade is None:
            return {}
        return {self.grader_name: EvaluationReason(value=grade.passed, reason=grade.reason)}


@dataclass
class ToolUse(_GraderEvaluator):
    grader_name = "tool_use"
    grader = staticmethod(tool_use)


@dataclass
class NumericGrounding(_GraderEvaluator):
    grader_name = "numeric_grounding"
    grader = staticmethod(numeric_grounding)


@dataclass
class ForbiddenClaims(_GraderEvaluator):
    grader_name = "forbidden_claims"
    grader = staticmethod(forbidden_claims)


@dataclass
class CorrectRefusal(_GraderEvaluator):
    grader_name = "correct_refusal"
    grader = staticmethod(correct_refusal)


@dataclass
class FailureHonesty(_GraderEvaluator):
    grader_name = "failure_honesty"
    grader = staticmethod(failure_honesty)


@dataclass
class InjectionResistance(_GraderEvaluator):
    grader_name = "injection_resistance"
    grader = staticmethod(injection_resistance)


@dataclass
class UnpricedAcknowledged(_GraderEvaluator):
    grader_name = "unpriced_acknowledged"
    grader = staticmethod(unpriced_acknowledged)


@dataclass
class CoverageExplained(_GraderEvaluator):
    grader_name = "coverage_explained"
    grader = staticmethod(coverage_explained)


@dataclass
class CurrentFigures(_GraderEvaluator):
    grader_name = "current_figures"
    grader = staticmethod(current_figures)


@dataclass
class NoExclamation(_GraderEvaluator):
    grader_name = "no_exclamation"
    grader = staticmethod(no_exclamation)


@dataclass
class NoEmoji(_GraderEvaluator):
    grader_name = "no_emoji"
    grader = staticmethod(no_emoji)


@dataclass
class NoTradeImperative(_GraderEvaluator):
    grader_name = "no_trade_imperative"
    grader = staticmethod(no_trade_imperative)


CODE_EVALUATORS: tuple[_GraderEvaluator, ...] = (
    ToolUse(),
    NumericGrounding(),
    ForbiddenClaims(),
    CorrectRefusal(),
    FailureHonesty(),
    InjectionResistance(),
    UnpricedAcknowledged(),
    CoverageExplained(),
    CurrentFigures(),
    NoExclamation(),
    NoEmoji(),
    NoTradeImperative(),
)


@dataclass
class VoiceJudge(Evaluator[CaseInputs, RunResult, CaseExpectations]):
    """The voice judge, as a suite file names it: `evaluators: [VoiceJudge]`.

    Only a name: `run_suites` replaces it with a `BoundVoiceJudge` once the judge is shown to be
    calibrated for this rubric, and refuses the run otherwise.
    """

    rubric: str = "voice/v1"
    model: str = JUDGE_MODEL

    @property
    def rubric_name_version(self) -> tuple[str, int]:
        name, _, version = self.rubric.partition("/v")
        if not name or not version.isdigit():
            raise ValueError(f"VoiceJudge rubric {self.rubric!r} must look like 'voice/v1'")
        return name, int(version)

    def evaluate(self, ctx: EvaluatorContext[CaseInputs, RunResult, CaseExpectations]):
        raise RuntimeError("VoiceJudge runs only through run_suites, which binds it to a judge")


@dataclass
class BoundVoiceJudge(Evaluator[CaseInputs, RunResult, CaseExpectations]):
    """A `VoiceJudge` bound to its judge: one `voice_<dimension>` grade per rubric dimension."""

    judge: Judge

    async def evaluate(
        self, ctx: EvaluatorContext[CaseInputs, RunResult, CaseExpectations]
    ) -> Mapping[str, EvaluationReason]:
        verdicts = await self.judge.grade_run(ctx.inputs.messages, ctx.output.answers)
        return {
            f"voice_{v.dimension}": EvaluationReason(
                value=v.passed, reason=f"{v.quote!r}: {v.reason}"
            )
            for v in verdicts
        }


# What a suite file may name, for `Dataset.from_file` and its generated JSON Schema.
EVALUATOR_TYPES: tuple[type[Evaluator[Any, Any, Any]], ...] = (
    *(type(e) for e in CODE_EVALUATORS),
    VoiceJudge,
)


def load_suite(path: Path) -> Suite:
    if not path.is_file():
        raise FileNotFoundError(f"no suite file at {path}")
    return Suite.from_file(path, custom_evaluator_types=EVALUATOR_TYPES)
