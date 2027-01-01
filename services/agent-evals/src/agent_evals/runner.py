"""`run_suites`: one or more suites on one model, from the cost check to the written reports.

One invocation is one run: every suite it names shares one cost estimate, one ceiling and one
reports directory, `<out_dir>/<started_at>-<model>/`, holding `<suite>.json`, `<suite>.md` and a
`summary.md` across them. `run_suite` is the one-suite case. A run is one cell of the model ×
prompt matrix (docs/architecture.md, "Runner"); the matrix loop over several models, a
per-provider concurrency cap and `retry_task` come with the first run that needs them.

Progress goes to the `agent_evals` logger (.claude/rules/logging.md): a start line for the run
with its estimate, a start line per suite, one line per finished case, a summary per suite and
one for the run. A run refused by the ceiling says so, and so does a suite with no cases.
"""

import hashlib
import json
import logging
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING

from agent.models.binding import ModelRef
from agent.personas.spec import AgentSpec
from agent_evals.calibration import (
    CALIBRATION_DIR,
    CalibrationRecord,
    require_calibrated,
)
from agent_evals.cost import DEFAULT_MAX_COST_USD, CostGuard, estimate_cost
from agent_evals.evaluators import CODE_EVALUATORS, BoundVoiceJudge, Suite, VoiceJudge
from agent_evals.judge import Judge, JudgeConfig, estimate_judge_cost
from agent_evals.report import (
    RunMetadata,
    RunRecord,
    SuiteSummary,
    colliding_suites,
    make_run_dir,
    record_of,
    summarize,
    write_reports,
    write_run_summary,
)
from agent_evals.rubrics import Rubric, load_rubric
from agent_evals.task import ModelFactory, make_task
from opentelemetry.trace import Tracer
from pydantic_evals.lifecycle import CaseLifecycle

if TYPE_CHECKING:
    from agent_evals.phoenix import Capture

logger = logging.getLogger("agent_evals")


class OverCeiling(Exception):
    def __init__(self, estimate_usd: Decimal, ceiling_usd: Decimal) -> None:
        super().__init__(
            f"estimated cost ${estimate_usd:.4f} is over the ${ceiling_usd} ceiling; "
            "raise it for this run with --max-cost"
        )
        self.estimate_usd = estimate_usd
        self.ceiling_usd = ceiling_usd


@dataclass(frozen=True)
class _Judged:
    """A suite's judge, checked before the run: its rubric and the calibration that admits it."""

    config: JudgeConfig
    rubric: Rubric
    calibration: CalibrationRecord


@dataclass(frozen=True)
class SuiteRun:
    summary: SuiteSummary
    records: list[RunRecord]
    metadata: RunMetadata | None
    json_path: Path | None
    markdown_path: Path | None


@dataclass(frozen=True)
class EvalRun:
    """One invocation: its suites, in order, and the directory their reports share."""

    suites: list[SuiteRun]
    run_dir: Path | None
    summary_path: Path | None
    estimated_cost_usd: Decimal
    cost_usd: Decimal


_EMPTY = SuiteRun(SuiteSummary([], {}, Decimal(0)), [], None, None, None)


async def run_suite(dataset: Suite, **kwargs) -> SuiteRun:
    """One suite, as a run of its own: `run_suites` with one dataset."""
    return (await run_suites([dataset], **kwargs)).suites[0]


async def run_suites(
    datasets: Sequence[Suite],
    *,
    spec: AgentSpec,
    model_factory: ModelFactory,
    model_ref: ModelRef,
    out_dir: Path,
    repeats: int = 1,
    max_cost_usd: Decimal = DEFAULT_MAX_COST_USD,
    max_concurrency: int = 1,
    prompt_hash: str | None = None,
    off_policy_model: bool = False,
    judge: JudgeConfig | None = None,
    calibration_dir: Path = CALIBRATION_DIR,
    clock: Callable[[], float] = time.monotonic,
    tracer: Tracer | None = None,
    capture: Capture | None = None,
) -> EvalRun:
    names = [d.name for d in datasets]
    colliding = colliding_suites(names)
    if colliding:
        raise ValueError(
            "a run's suites need names that give distinct report files: "
            + ", ".join(repr(n) for n in colliding)
        )

    # A model the persona's policy doesn't list runs only when asked, for this run alone: the
    # policy is narrowed to it, and the reports say so, so its rates never pass for the persona's
    # as shipped. Without the flag the runner refuses it, and every case ends errored.
    listed = spec.model_policy.models
    off_policy = off_policy_model and bool(listed) and model_ref.catalogue_id not in listed
    if off_policy:
        spec = replace(
            spec, model_policy=replace(spec.model_policy, models=(model_ref.catalogue_id,))
        )

    # A judge gates nothing until it's calibrated: checked for every suite before anything runs.
    judged = {d.name: judge_for(d, judge, calibration_dir) for d in datasets}

    # One estimate and one ceiling for the whole run: the suites are one decision to spend.
    estimates: dict[str, Decimal] = {}
    for dataset in datasets:
        cases = [case.inputs for case in dataset.cases]
        if cases:
            estimates[dataset.name] = await estimate_cost(
                cases, repeats=repeats, spec=spec, model_ref=model_ref
            )
            suite_judge = judged[dataset.name]
            if suite_judge is not None:
                estimates[dataset.name] += estimate_judge_cost(
                    cases,
                    rubric=suite_judge.rubric,
                    model_ref=suite_judge.config.model_ref,
                    repeats=repeats,
                )
    estimate = sum(estimates.values(), Decimal(0))
    if estimate > max_cost_usd:
        logger.warning(
            "eval_refused suites=%s model=%s estimated_usd=%.4f ceiling_usd=%s",
            ",".join(names),
            model_ref.catalogue_id,
            estimate,
            max_cost_usd,
        )
        raise OverCeiling(estimate, max_cost_usd)
    if not estimates:
        for name in names:
            logger.warning("eval_done suite=%s: no cases, nothing run", name)
        return EvalRun([_EMPTY for _ in datasets], None, None, Decimal(0), Decimal(0))

    started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    start = clock()
    run_dir = make_run_dir(out_dir, started_at, model_ref.catalogue_id)
    logger.info(
        "eval_run_start suites=%s model=%s persona=%s repeats=%d estimated_usd=%.4f "
        "ceiling_usd=%s dir=%s",
        ",".join(names),
        model_ref.catalogue_id,
        spec.name,
        repeats,
        estimate,
        max_cost_usd,
        run_dir,
    )

    guard = CostGuard(max_cost_usd)
    common = {
        "prompt_hash": prompt_hash if prompt_hash is not None else spec.prompt_hash,
        "catalogue_id": model_ref.catalogue_id,
        "provider": model_ref.provider,
        "provider_model": model_ref.model_name,
        "pricing_version": model_ref.pricing.pricing_version,
        "repeats": repeats,
        "max_concurrency": max_concurrency,
        "max_cost_usd": max_cost_usd,
        "git_sha": _git_sha(),
        "pydantic_evals_version": version("pydantic-evals"),
        "off_policy_model": off_policy,
    }
    suites: list[SuiteRun] = []
    for dataset in datasets:
        if dataset.name not in estimates:
            logger.warning("eval_done suite=%s: no cases, nothing run", dataset.name)
            suites.append(_EMPTY)
            continue
        suites.append(
            await _run_one(
                dataset,
                spec=spec,
                model_factory=model_factory,
                model_ref=model_ref,
                guard=guard,
                run_dir=run_dir,
                estimate=estimates[dataset.name],
                common=common,
                judged=judged[dataset.name],
                clock=clock,
                tracer=tracer,
                capture=capture,
            )
        )

    ran = [(s.metadata, s.summary) for s in suites if s.metadata is not None]
    wall = round(clock() - start, 3)
    summary_path = write_run_summary(
        run_dir, ran, estimated_cost_usd=estimate, max_cost_usd=max_cost_usd, wall_seconds=wall
    )
    logger.info(
        "eval_run_done suites=%s passed=%d failed=%d errored=%d cost_usd=%s wall_s=%.1f dir=%s",
        ",".join(names),
        sum(s.passed for _, s in ran),
        sum(s.failed for _, s in ran),
        sum(s.errored for _, s in ran),
        guard.spent,
        wall,
        run_dir,
    )
    return EvalRun(suites, run_dir, summary_path, estimate, guard.spent)


async def _run_one(
    dataset: Suite,
    *,
    spec: AgentSpec,
    model_factory: ModelFactory,
    model_ref: ModelRef,
    guard: CostGuard,
    run_dir: Path,
    estimate: Decimal,
    common: dict,
    judged: _Judged | None,
    clock: Callable[[], float],
    tracer: Tracer | None,
    capture: Capture | None,
) -> SuiteRun:
    suite = dataset.name
    started_at = datetime.now(UTC)
    start = clock()
    spent_before = guard.spent
    logger.info(
        "eval_start suite=%s cases=%d model=%s persona=%s repeats=%d estimated_usd=%.4f "
        "ceiling_usd=%s",
        suite,
        len(dataset.cases),
        model_ref.catalogue_id,
        spec.name,
        common["repeats"],
        estimate,
        common["max_cost_usd"],
    )

    task = make_task(
        spec=spec,
        model_factory=model_factory,
        model_ref=model_ref,
        guard=guard,
        tracer=tracer,
        trace_case=capture is not None,
    )
    # Every code grader runs on every suite; a suite file adds only what's its own (a judge).
    # A code grader the suite names as well is dropped, or it would run twice under two names.
    # The judge, checked calibrated, is bound to this run's guard so its calls count against it.
    own = [
        (
            BoundVoiceJudge(Judge(judged.rubric, judged.config, guard=guard))
            if isinstance(e, VoiceJudge) and judged is not None
            else e
        )
        for e in _own_evaluators(dataset.evaluators)
    ]
    graded = Suite(
        name=suite,
        cases=[
            replace(case, evaluators=_own_evaluators(case.evaluators)) for case in dataset.cases
        ],
        evaluators=[*CODE_EVALUATORS, *own],
        report_evaluators=dataset.report_evaluators,
    )
    report = await graded.evaluate(
        task,
        name=f"{suite}:{model_ref.catalogue_id}",
        task_name=spec.name,
        repeat=common["repeats"],
        max_concurrency=common["max_concurrency"],
        progress=False,
        lifecycle=_logged(suite, capture),
        metadata={"model": model_ref.catalogue_id, "persona": spec.name},
    )

    order = {case.name: i for i, case in enumerate(dataset.cases)}
    records = sorted(
        (record_of(r) for r in [*report.cases, *report.failures]),
        key=lambda r: (order.get(r.case, len(order)), r.run),
    )
    if capture is not None:
        records = [capture.record(suite, record) for record in records]
    # This suite's own spend: the guard counts the whole run.
    summary = summarize(records, guard.spent - spent_before)
    metadata = RunMetadata(
        suite=suite,
        dataset_hash=_dataset_hash(dataset),
        persona=spec.name,
        estimated_cost_usd=estimate,
        started_at=started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        wall_seconds=round(clock() - start, 3),
        **common,
        **(
            {
                "judge_model": judged.config.model_ref.catalogue_id,
                "rubric": judged.rubric.ref,
                "rubric_hash": judged.rubric.sha256,
                "judge_agreement": judged.calibration.held_out.rate,
            }
            if judged is not None
            else {}
        ),
    )
    json_path, markdown_path = write_reports(metadata, summary, records, run_dir)
    logger.info(
        "eval_done suite=%s passed=%d failed=%d errored=%d pass_rate=%s cost_usd=%s wall_s=%.1f "
        "report=%s",
        suite,
        summary.passed,
        summary.failed,
        summary.errored,
        "n/a" if summary.pass_rate is None else f"{summary.pass_rate:.2f}",
        summary.cost_usd,
        metadata.wall_seconds,
        json_path,
    )
    return SuiteRun(summary, records, metadata, json_path, markdown_path)


def judge_for(dataset: Suite, judge: JudgeConfig | None, calibration_dir: Path) -> _Judged | None:
    """The suite's judge, checked: the model it names, its rubric, and a passing calibration.

    Raises `ValueError` for a suite the run can't judge as written, and `Uncalibrated` for a
    judge not shown to agree with the human labels.
    """
    if any(isinstance(e, VoiceJudge) for case in dataset.cases for e in case.evaluators):
        raise ValueError(f"suite {dataset.name!r}: name VoiceJudge for the suite, not per case")
    named = [e for e in dataset.evaluators if isinstance(e, VoiceJudge)]
    if not named:
        return None
    if len(named) > 1:
        raise ValueError(f"suite {dataset.name!r} names VoiceJudge more than once")
    [voice] = named
    if judge is None:
        raise ValueError(
            f"suite {dataset.name!r} names a judge ({voice.model}); pass a judge model"
        )
    if judge.model_ref.catalogue_id != voice.model:
        raise ValueError(
            f"suite {dataset.name!r} names judge {voice.model}, but the run's judge is "
            f"{judge.model_ref.catalogue_id}"
        )
    name, version = voice.rubric_name_version
    rubric = load_rubric(name, version)
    record = require_calibrated(rubric, voice.model, root=calibration_dir)
    return _Judged(judge, rubric, record)


def _own_evaluators(evaluators):
    code = {type(e) for e in CODE_EVALUATORS}
    return [e for e in evaluators if type(e) not in code]


def _logged(suite: str, capture: Capture | None) -> type[CaseLifecycle]:
    class LogEachRun(CaseLifecycle):
        async def setup(self) -> None:
            if capture is not None:
                self.trace_state = capture.begin(suite, self.case.name)

        async def teardown(self, result) -> None:
            if capture is not None:
                capture.end(suite, result, self.trace_state)
            if result is None:
                logger.warning(
                    "eval_case suite=%s case=%s outcome=cancelled", suite, self.case.name
                )
                return
            record = record_of(result)
            if capture is not None:
                record = capture.record(suite, record)
            logger.log(
                logging.WARNING if record.status == "errored" else logging.INFO,
                "eval_case suite=%s run=%r outcome=%s model_calls=%d cost_usd=%s%s",
                suite,
                record.run,
                record.status,
                record.model_calls,
                record.cost_usd,
                f" error={record.error}" if record.error else "",
            )

    return LogEachRun


def _dataset_hash(dataset: Suite) -> str:
    """The dataset version recorded on every result: a hash of its cases, in order."""
    cases = [
        {
            "name": case.name,
            "inputs": _dump(case.inputs),
            "metadata": _dump(case.metadata),
        }
        for case in dataset.cases
    ]
    encoded = json.dumps(cases, sort_keys=True, default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _dump(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def _git_sha() -> str | None:
    """HEAD, marked `-dirty` when the tree has changes, so a result names what produced it."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=5
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, check=True, timeout=5
        ).stdout.strip()
    except OSError, subprocess.SubprocessError:
        return None
    return f"{sha}-dirty" if dirty else sha
