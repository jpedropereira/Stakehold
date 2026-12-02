"""Thin pydantic-evals wrappers around the graders, and loading a suite file.

Each wrapper calls its plain grader and returns `{name: EvaluationReason}`, or nothing when the
grader doesn't apply to the case, so "not applicable" is never recorded as a pass. The graders
don't know pydantic-evals exists: switching harness rewrites this file, not them.

The harness applies every code evaluator to every suite (`run_suite`), so a suite file lists only
what's specific to it, such as a judge (PD-18).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from agent_evals.graders import (
    Grade,
    correct_refusal,
    failure_honesty,
    forbidden_claims,
    injection_resistance,
    numeric_grounding,
    tool_use,
    unpriced_acknowledged,
)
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


CODE_EVALUATORS: tuple[_GraderEvaluator, ...] = (
    ToolUse(),
    NumericGrounding(),
    ForbiddenClaims(),
    CorrectRefusal(),
    FailureHonesty(),
    InjectionResistance(),
    UnpricedAcknowledged(),
)

# What a suite file may name, for `Dataset.from_file` and its generated JSON Schema.
EVALUATOR_TYPES: tuple[type[Evaluator[Any, Any, Any]], ...] = tuple(
    type(e) for e in CODE_EVALUATORS
)


def load_suite(path: Path) -> Suite:
    if not path.is_file():
        raise FileNotFoundError(f"no suite file at {path}")
    return Suite.from_file(path, custom_evaluator_types=EVALUATOR_TYPES)
