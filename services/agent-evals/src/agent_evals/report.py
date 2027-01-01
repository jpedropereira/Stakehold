"""Pass rates over repeats, and the reports a run writes (docs/architecture.md, "Results").

Every run of a case is one of three things:

- **passed:** every grader that applies passed;
- **failed:** a grader failed, i.e. the agent did badly;
- **errored:** the run couldn't be graded, i.e. a provider outage, the cost ceiling, or a harness
  bug. Never counted as a pass or a fail, so an outage can't move a pass rate.

A pass rate is passed / (passed + failed), and None when every run errored. pydantic-evals has no
report persistence, so each invocation writes its own JSON report (run metadata, the summary and
every run) and a markdown summary for people.
"""

import itertools
import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from agent_evals.graders import Grade
from agent_evals.types import RunResult
from pydantic_evals.reporting import ReportCase, ReportCaseFailure

Status = Literal["passed", "failed", "errored"]

# Our own exceptions say what happened in their message; anything else is a harness bug, whose
# type is worth keeping.
_EXPECTED_ERRORS = ("RunErrored: ", "CeilingReached: ")


@dataclass(frozen=True)
class RunRecord:
    """One run of one case, as the reports keep it."""

    case: str
    run: str
    status: Status
    grades: dict[str, Grade]
    error: str | None = None
    # Each turn's user message, beside its answer: what a pairwise comparison shows the judge.
    messages: tuple[str, ...] = ()
    answers: tuple[str, ...] = ()
    tools_called: tuple[str, ...] = ()
    model_calls: int = 0
    cost_usd: Decimal = Decimal(0)
    trace_id: str | None = None


def record_of(result: ReportCase | ReportCaseFailure) -> RunRecord:
    case = result.source_case_name or result.name
    messages = tuple(result.inputs.messages)
    if isinstance(result, ReportCaseFailure):
        error = result.error_message
        for prefix in _EXPECTED_ERRORS:
            error = error.removeprefix(prefix)
        return RunRecord(
            case,
            result.name,
            "errored",
            {},
            error=error,
            messages=messages,
            trace_id=result.trace_id,
        )

    output: RunResult = result.output
    grades = {
        name: Grade(bool(a.value), a.reason or "") for name, a in sorted(result.assertions.items())
    }
    common = {
        "messages": messages,
        "answers": output.answers,
        "tools_called": output.tools_called,
        "model_calls": output.model_calls,
        "cost_usd": output.cost_usd,
        "trace_id": result.trace_id,
    }
    if result.evaluator_failures:
        failed = "; ".join(f"{f.name}: {f.error_message}" for f in result.evaluator_failures)
        return RunRecord(
            case, result.name, "errored", grades, error=f"grader error: {failed}", **common
        )
    status: Status = "passed" if all(g.passed for g in grades.values()) else "failed"
    return RunRecord(case, result.name, status, grades, **common)


@dataclass
class GraderRate:
    applicable: int = 0
    passed: int = 0

    @property
    def rate(self) -> float | None:
        return self.passed / self.applicable if self.applicable else None


@dataclass
class CaseSummary:
    name: str
    runs: int = 0
    passed: int = 0
    failed: int = 0
    errored: int = 0
    graders: dict[str, GraderRate] = field(default_factory=dict)
    failure_reasons: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def pass_rate(self) -> float | None:
        graded = self.passed + self.failed
        return self.passed / graded if graded else None


@dataclass
class SuiteSummary:
    cases: list[CaseSummary]
    graders: dict[str, GraderRate]
    cost_usd: Decimal

    @property
    def runs(self) -> int:
        return sum(c.runs for c in self.cases)

    @property
    def passed(self) -> int:
        return sum(c.passed for c in self.cases)

    @property
    def failed(self) -> int:
        return sum(c.failed for c in self.cases)

    @property
    def errored(self) -> int:
        return sum(c.errored for c in self.cases)

    @property
    def pass_rate(self) -> float | None:
        graded = self.passed + self.failed
        return self.passed / graded if graded else None


def summarize(records: list[RunRecord], cost_usd: Decimal) -> SuiteSummary:
    cases: dict[str, CaseSummary] = {}
    graders: dict[str, GraderRate] = {}
    for record in records:
        case = cases.setdefault(record.case, CaseSummary(record.case))
        case.runs += 1
        setattr(case, record.status, getattr(case, record.status) + 1)
        if record.error:
            case.errors.append(record.error)
        if record.status == "errored":
            continue
        for name, grade in record.grades.items():
            for rates in (case.graders, graders):
                rate = rates.setdefault(name, GraderRate())
                rate.applicable += 1
                rate.passed += grade.passed
            if not grade.passed:
                case.failure_reasons.append(f"{name}: {grade.reason}")
    return SuiteSummary(list(cases.values()), graders, cost_usd)


@dataclass(frozen=True)
class RunMetadata:
    suite: str
    dataset_hash: str
    persona: str
    prompt_hash: str | None
    catalogue_id: str
    provider: str
    provider_model: str
    pricing_version: str
    repeats: int
    max_concurrency: int
    max_cost_usd: Decimal
    estimated_cost_usd: Decimal
    git_sha: str | None
    pydantic_evals_version: str
    started_at: str
    wall_seconds: float
    # The model ran outside the persona's model policy (`--off-policy-model`).
    off_policy_model: bool = False
    # The judge, for a suite that names one: its catalogue id, the rubric and its content hash,
    # and the held-out agreement of the calibration record that let it gate this run.
    judge_model: str | None = None
    rubric: str | None = None
    rubric_hash: str | None = None
    judge_agreement: float | None = None


def make_run_dir(out_dir: Path, started_at: str, catalogue_id: str) -> Path:
    """The directory one invocation's reports share: `<started_at>-<model>`, to the second. Two
    runs on a model can start in the same second: the second gets a suffix rather than writing
    into the first's directory. `mkdir` without `exist_ok` makes the claim atomic."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{started_at.replace(':', '').replace('-', '')}-{_slug(catalogue_id)}"
    for n in itertools.count(1):
        run_dir = out_dir / (stem if n == 1 else f"{stem}-{n}")
        try:
            run_dir.mkdir()
        except FileExistsError:
            continue
        return run_dir
    raise AssertionError("unreachable")


def write_reports(
    metadata: RunMetadata, summary: SuiteSummary, records: list[RunRecord], run_dir: Path
) -> tuple[Path, Path]:
    """One suite's reports in its run's directory, named after the suite. A run's suite names are
    unique; mode "x" fails rather than overwrite if they weren't."""
    json_path = run_dir / f"{suite_stem(metadata.suite)}.json"
    markdown_path = run_dir / f"{suite_stem(metadata.suite)}.md"
    json_file = json_path.open("x")
    with json_file:
        json_file.write(
            json.dumps(
                {
                    "metadata": asdict(metadata),
                    "summary": _summary_json(summary),
                    "runs": [_record_json(r) for r in records],
                },
                indent=2,
                default=_default,
                ensure_ascii=False,
            )
            + "\n"
        )
    markdown_path.write_text(render_markdown(metadata, summary))
    return json_path, markdown_path


def write_run_summary(
    run_dir: Path,
    suites: list[tuple[RunMetadata, SuiteSummary]],
    *,
    estimated_cost_usd: Decimal,
    max_cost_usd: Decimal,
    wall_seconds: float,
) -> Path:
    """`summary.md`: every suite of the run on one page, and what the run cost."""
    first = suites[0][0]
    cost = sum((s.cost_usd for _, s in suites), Decimal(0))
    lines = [
        f"# Eval run: {', '.join(m.suite for m, _ in suites)}",
        "",
        f"- Model: `{first.catalogue_id}` ({first.provider_model}, pricing "
        f"`{first.pricing_version}`)",
        *(
            [f"- **Off policy:** the model is outside {first.persona}'s model policy"]
            if first.off_policy_model
            else []
        ),
        f"- Persona: `{first.persona}`, prompt hash `{first.prompt_hash or 'n/a'}`",
        f"- Git `{first.git_sha or 'unknown'}`, repeats {first.repeats}",
        f"- Cost: ${cost:.4f} (estimated ${estimated_cost_usd:.4f}, ceiling ${max_cost_usd})",
        f"- Started {first.started_at}, took {wall_seconds:.1f} s",
        "",
        "| Suite | Runs | Passed | Failed | Errored | Pass rate | Cost |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for metadata, summary in suites:
        lines.append(
            f"| {metadata.suite} | {summary.runs} | {summary.passed} | {summary.failed} | "
            f"{summary.errored} | {_rate(summary.pass_rate)} | ${summary.cost_usd:.4f} |"
        )
    lines += ["", "Each suite's cases and failures are in `<suite>.md` beside this file."]
    path = run_dir / "summary.md"
    path.write_text("\n".join(lines) + "\n")
    return path


def render_markdown(metadata: RunMetadata, summary: SuiteSummary) -> str:
    lines = [
        f"# Eval run: {metadata.suite}",
        "",
        f"- Model: `{metadata.catalogue_id}` ({metadata.provider_model}, pricing "
        f"`{metadata.pricing_version}`)",
        f"- Persona: `{metadata.persona}`, prompt hash `{metadata.prompt_hash or 'n/a'}`",
        *(
            [
                f"- **Off policy:** the model is outside {metadata.persona}'s model policy, so "
                f"these rates aren't {metadata.persona}'s as shipped"
            ]
            if metadata.off_policy_model
            else []
        ),
        *(
            [
                f"- Judge: `{metadata.judge_model}` on rubric `{metadata.rubric}` (hash "
                f"`{(metadata.rubric_hash or '')[:12]}`), calibrated at "
                f"{_rate(metadata.judge_agreement)} agreement"
            ]
            if metadata.judge_model
            else []
        ),
        f"- Dataset hash: `{metadata.dataset_hash[:12]}`, git `{metadata.git_sha or 'unknown'}`",
        f"- Repeats: {metadata.repeats}, concurrency {metadata.max_concurrency}",
        f"- Cost: ${summary.cost_usd:.4f} (estimated ${metadata.estimated_cost_usd:.4f}, "
        f"ceiling ${metadata.max_cost_usd})",
        f"- Started {metadata.started_at}, took {metadata.wall_seconds:.1f} s",
        "",
        f"**{summary.passed} passed, {summary.failed} failed, {summary.errored} errored** of "
        f"{summary.runs} runs. Pass rate {_rate(summary.pass_rate)}.",
        "",
        "## Graders",
        "",
        "| Grader | Passed | Applied | Rate |",
        "|---|---:|---:|---:|",
    ]
    for name, rate in summary.graders.items():
        lines.append(f"| {name} | {rate.passed} | {rate.applicable} | {_rate(rate.rate)} |")
    lines += [
        "",
        "## Cases",
        "",
        "| Case | Passed | Failed | Errored | Pass rate |",
        "|---|---:|---:|---:|---:|",
    ]
    for case in summary.cases:
        lines.append(
            f"| {case.name} | {case.passed} | {case.failed} | {case.errored} | "
            f"{_rate(case.pass_rate)} |"
        )
    problems = [c for c in summary.cases if c.failure_reasons or c.errors]
    if problems:
        lines += ["", "## Failures and errors", ""]
        for case in problems:
            lines.append(f"### {case.name}")
            lines.append("")
            lines += [f"- failed: {_escape(r)}" for r in case.failure_reasons]
            lines += [f"- errored: {_escape(e)}" for e in case.errors]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _summary_json(summary: SuiteSummary) -> dict[str, Any]:
    return {
        "runs": summary.runs,
        "passed": summary.passed,
        "failed": summary.failed,
        "errored": summary.errored,
        "pass_rate": summary.pass_rate,
        "cost_usd": summary.cost_usd,
        "graders": {name: _rate_json(rate) for name, rate in summary.graders.items()},
        "cases": [
            {
                "name": c.name,
                "runs": c.runs,
                "passed": c.passed,
                "failed": c.failed,
                "errored": c.errored,
                "pass_rate": c.pass_rate,
                "graders": {name: _rate_json(rate) for name, rate in c.graders.items()},
            }
            for c in summary.cases
        ],
    }


def _rate_json(rate: GraderRate) -> dict[str, Any]:
    return {"applicable": rate.applicable, "passed": rate.passed, "rate": rate.rate}


def _record_json(record: RunRecord) -> dict[str, Any]:
    return {
        "case": record.case,
        "run": record.run,
        "status": record.status,
        "grades": {n: {"passed": g.passed, "reason": g.reason} for n, g in record.grades.items()},
        "error": record.error,
        "messages": list(record.messages),
        "answers": list(record.answers),
        "tools_called": list(record.tools_called),
        "model_calls": record.model_calls,
        "cost_usd": record.cost_usd,
        "trace_id": record.trace_id,
    }


def _default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"not JSON-serializable: {type(value).__name__}")


def _rate(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.0%}"


def suite_stem(suite: str) -> str:
    """The name a suite's report files share in a run's directory."""
    return _slug(suite)


def colliding_suites(names: list[str]) -> list[str]:
    """The suites whose report files would share a name with another's in one run: the same
    name twice, or names that differ only in characters a file name drops ("my suite",
    "my_suite"). Empty when every suite gets files of its own."""
    by_stem: dict[str, list[str]] = {}
    for name in names:
        by_stem.setdefault(suite_stem(name), []).append(name)
    return [name for group in by_stem.values() if len(group) > 1 for name in group]


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)


def _escape(text: str) -> str:
    return text.replace("\n", " ")
