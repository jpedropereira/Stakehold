"""`run_suite`: one suite on one model, from the cost check to the written reports.

One invocation is one cell of the model × prompt matrix (docs/architecture.md, "Runner"). The
matrix loop over several models, a per-provider concurrency cap and `retry_task` come with
the first run that needs them.

Progress goes to the `agent_evals` logger (.claude/rules/logging.md): a start line with the
estimate, one line per finished run, and a summary. A run refused by the ceiling says so, and so
does a suite with no cases.
"""

import hashlib
import json
import logging
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path

from agent.models.binding import ModelRef
from agent.personas.spec import AgentSpec
from agent_evals.cost import DEFAULT_MAX_COST_USD, CostGuard, estimate_cost
from agent_evals.evaluators import CODE_EVALUATORS, Suite
from agent_evals.report import (
    RunMetadata,
    RunRecord,
    SuiteSummary,
    record_of,
    summarize,
    write_reports,
)
from agent_evals.task import ModelFactory, make_task
from pydantic_evals.lifecycle import CaseLifecycle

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
class SuiteRun:
    summary: SuiteSummary
    records: list[RunRecord]
    metadata: RunMetadata | None
    json_path: Path | None
    markdown_path: Path | None


async def run_suite(
    dataset: Suite,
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
    clock: Callable[[], float] = time.monotonic,
) -> SuiteRun:
    suite = dataset.name
    cases = [case.inputs for case in dataset.cases]
    if not cases:
        logger.warning("eval_done suite=%s: no cases, nothing run", suite)
        return SuiteRun(SuiteSummary([], {}, Decimal(0)), [], None, None, None)

    # A model the persona's policy doesn't list runs only when asked, for this run alone: the
    # policy is narrowed to it, and the reports say so, so its rates never pass for the persona's
    # as shipped. Without the flag the runner refuses it, and every case ends errored.
    listed = spec.model_policy.models
    off_policy = off_policy_model and bool(listed) and model_ref.catalogue_id not in listed
    if off_policy:
        spec = replace(
            spec, model_policy=replace(spec.model_policy, models=(model_ref.catalogue_id,))
        )

    estimate = await estimate_cost(cases, repeats=repeats, spec=spec, model_ref=model_ref)
    if estimate > max_cost_usd:
        logger.warning(
            "eval_refused suite=%s model=%s estimated_usd=%.4f ceiling_usd=%s",
            suite,
            model_ref.catalogue_id,
            estimate,
            max_cost_usd,
        )
        raise OverCeiling(estimate, max_cost_usd)

    started_at = datetime.now(UTC)
    start = clock()
    logger.info(
        "eval_start suite=%s cases=%d model=%s persona=%s repeats=%d estimated_usd=%.4f "
        "ceiling_usd=%s",
        suite,
        len(cases),
        model_ref.catalogue_id,
        spec.name,
        repeats,
        estimate,
        max_cost_usd,
    )

    guard = CostGuard(max_cost_usd)
    task = make_task(spec=spec, model_factory=model_factory, model_ref=model_ref, guard=guard)
    # Every code grader runs on every suite; a suite file adds only what's its own (a judge).
    # A code grader the suite names as well is dropped, or it would run twice under two names.
    graded = Suite(
        name=suite,
        cases=[
            replace(case, evaluators=_own_evaluators(case.evaluators)) for case in dataset.cases
        ],
        evaluators=[*CODE_EVALUATORS, *_own_evaluators(dataset.evaluators)],
        report_evaluators=dataset.report_evaluators,
    )
    report = await graded.evaluate(
        task,
        name=f"{suite}:{model_ref.catalogue_id}",
        task_name=spec.name,
        repeat=repeats,
        max_concurrency=max_concurrency,
        progress=False,
        lifecycle=_logged(suite),
        metadata={"model": model_ref.catalogue_id, "persona": spec.name},
    )

    order = {case.name: i for i, case in enumerate(dataset.cases)}
    records = sorted(
        (record_of(r) for r in [*report.cases, *report.failures]),
        key=lambda r: (order.get(r.case, len(order)), r.run),
    )
    summary = summarize(records, guard.spent)
    metadata = RunMetadata(
        suite=suite,
        dataset_hash=_dataset_hash(dataset),
        persona=spec.name,
        prompt_hash=prompt_hash if prompt_hash is not None else spec.prompt_hash,
        catalogue_id=model_ref.catalogue_id,
        provider=model_ref.provider,
        provider_model=model_ref.model_name,
        pricing_version=model_ref.pricing.pricing_version,
        repeats=repeats,
        max_concurrency=max_concurrency,
        max_cost_usd=max_cost_usd,
        estimated_cost_usd=estimate,
        git_sha=_git_sha(),
        pydantic_evals_version=version("pydantic-evals"),
        started_at=started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        wall_seconds=round(clock() - start, 3),
        off_policy_model=off_policy,
    )
    json_path, markdown_path = write_reports(metadata, summary, records, out_dir)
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


def _own_evaluators(evaluators):
    code = {type(e) for e in CODE_EVALUATORS}
    return [e for e in evaluators if type(e) not in code]


def _logged(suite: str) -> type[CaseLifecycle]:
    class LogEachRun(CaseLifecycle):
        async def teardown(self, result) -> None:
            if result is None:
                logger.warning(
                    "eval_case suite=%s case=%s outcome=cancelled", suite, self.case.name
                )
                return
            record = record_of(result)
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
