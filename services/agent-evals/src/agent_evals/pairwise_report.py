"""Comparing two run reports with the pairwise judge (docs/architecture.md, "The pairwise judge").

The input is two reports `agent-evals run` already wrote, of the same suite and dataset, such as a
Haiku run and a Sonnet run of `voice`. Their answers are already paid for, so a comparison costs
judge calls only. Runs pair by case, in order: the i-th run of a case on side A with the i-th on
side B, cut to the side with fewer. Each turn both sides answered is one unit, judged in both
orders. A pair where either run errored is skipped, and a case on one side only is listed.

The output is a directory beside the run reports, `<started_at>-pairwise-<suite>/`, holding
`pairwise.json` (every unit's verdicts) and `pairwise.md`: win/tie/loss from A's side, overall and
per case, beside both reports' pass rates.
"""

import json
import logging
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent_evals.cost import CostGuard
from agent_evals.judge import JudgeConfig
from agent_evals.pairwise import (
    PairVerdict,
    PairwiseJudge,
    Preamble,
    estimate_compare_cost,
)
from agent_evals.report import make_run_dir
from agent_evals.rubrics import Rubric
from agent_evals.runner import OverCeiling

logger = logging.getLogger("agent_evals")


class ReportMismatch(ValueError):
    """Two reports that can't be compared: different suites or datasets, or no messages."""


@dataclass(frozen=True)
class Unit:
    case: str
    run_a: str
    run_b: str
    turn: int
    message: str
    reply_a: str
    reply_b: str


@dataclass(frozen=True)
class Skipped:
    case: str
    run_a: str
    run_b: str
    reason: str


@dataclass(frozen=True)
class Pairing:
    units: list[Unit]
    skipped: list[Skipped]
    only_a: list[str]
    only_b: list[str]
    warnings: list[str]


@dataclass
class Tally:
    a: int = 0
    tie: int = 0
    b: int = 0
    flipped: int = 0
    skipped: int = 0

    @property
    def units(self) -> int:
        return self.a + self.tie + self.b

    def add(self, verdict: PairVerdict) -> None:
        setattr(self, verdict.outcome, getattr(self, verdict.outcome) + 1)
        self.flipped += verdict.flipped

    def as_json(self) -> dict[str, int]:
        return {
            "a": self.a,
            "tie": self.tie,
            "b": self.b,
            "flipped": self.flipped,
            "units": self.units,
            "skipped": self.skipped,
        }


@dataclass(frozen=True)
class ComparisonResult:
    run_dir: Path
    json_path: Path
    markdown_path: Path
    overall: Tally
    cases: dict[str, Tally]
    cost_usd: Decimal
    estimated_cost_usd: Decimal
    warnings: list[str] = field(default_factory=list)


def pair_reports(a: Mapping[str, Any], b: Mapping[str, Any]) -> Pairing:
    meta_a, meta_b = a["metadata"], b["metadata"]
    for key in ("suite", "dataset_hash"):
        if meta_a.get(key) != meta_b.get(key):
            raise ReportMismatch(
                f"the reports differ in {key} ({meta_a.get(key)!r} and {meta_b.get(key)!r}): "
                "only runs of the same cases can be compared"
            )
    for side, document in (("A", a), ("B", b)):
        if any("messages" not in r for r in document["runs"]):
            raise ReportMismatch(
                f"report {side} has runs with no messages: it was written before reports kept "
                "them; run the suite again"
            )

    runs_a, runs_b = _by_case(a["runs"]), _by_case(b["runs"])
    units, skipped = [], []
    for case, case_runs in runs_a.items():
        for run_a, run_b in zip(case_runs, runs_b.get(case, [])):
            errored = [s for s, r in (("A", run_a), ("B", run_b)) if r["status"] == "errored"]
            if errored:
                reason = f"{' and '.join(errored)} errored"
                skipped.append(Skipped(case, run_a["run"], run_b["run"], reason))
                continue
            turns = zip(run_a["messages"], run_a["answers"], run_b["answers"])
            for turn, (message, reply_a, reply_b) in enumerate(turns, 1):
                units.append(
                    Unit(case, run_a["run"], run_b["run"], turn, message, reply_a, reply_b)
                )

    warnings = []
    if (meta_a.get("catalogue_id"), meta_a.get("prompt_hash")) == (
        meta_b.get("catalogue_id"),
        meta_b.get("prompt_hash"),
    ):
        warnings.append(
            "both sides ran the same model and prompt: this measures the judge's and the model's "
            "noise, not a change"
        )
    return Pairing(
        units,
        skipped,
        only_a=[c for c in runs_a if c not in runs_b],
        only_b=[c for c in runs_b if c not in runs_a],
        warnings=warnings,
    )


def estimate_pairing_cost(
    pairing: Pairing, rubric: Rubric, preamble: Preamble, judge_config: JudgeConfig
) -> Decimal:
    return sum(
        (
            estimate_compare_cost(
                rubric,
                preamble,
                u.message,
                u.reply_a,
                u.reply_b,
                model_ref=judge_config.model_ref,
            )
            for u in pairing.units
        ),
        Decimal(0),
    )


async def compare_reports(
    a: Mapping[str, Any],
    b: Mapping[str, Any],
    *,
    labels: tuple[str, str],
    rubric: Rubric,
    preamble: Preamble,
    judge_config: JudgeConfig,
    calibration_agreement: float | None,
    max_cost_usd: Decimal,
    out_dir: Path,
    started_at: str,
) -> ComparisonResult:
    """Judge every unit of the two reports and write the comparison. Refuses with `OverCeiling`
    before any call, and before writing anything, when the estimate is over the ceiling."""
    pairing = pair_reports(a, b)
    estimate = estimate_pairing_cost(pairing, rubric, preamble, judge_config)
    suite = a["metadata"]["suite"]
    logger.info(
        "pairwise_start suite=%s a=%s b=%s units=%d skipped=%d judge=%s estimated_usd=%.4f "
        "ceiling_usd=%s",
        suite,
        a["metadata"].get("catalogue_id"),
        b["metadata"].get("catalogue_id"),
        len(pairing.units),
        len(pairing.skipped),
        judge_config.model_ref.catalogue_id,
        estimate,
        max_cost_usd,
    )
    if estimate > max_cost_usd:
        logger.info("pairwise_refused estimated_usd=%.4f ceiling_usd=%s", estimate, max_cost_usd)
        raise OverCeiling(estimate, max_cost_usd)
    for warning in pairing.warnings:
        logger.warning("pairwise_warning %s", warning)

    guard = CostGuard(max_cost_usd)
    judge = PairwiseJudge(rubric, preamble, judge_config, guard=guard)
    results: list[tuple[Unit, PairVerdict]] = []
    overall, cases = Tally(skipped=len(pairing.skipped)), defaultdict(Tally)
    for skip in pairing.skipped:
        cases[skip.case].skipped += 1
    for case, units in _units_by_case(pairing.units).items():
        for unit in units:
            verdict = await judge.compare(unit.message, unit.reply_a, unit.reply_b)
            results.append((unit, verdict))
            overall.add(verdict)
            cases[case].add(verdict)
        tally = cases[case]
        logger.info(
            "pairwise_case case=%s a=%d tie=%d b=%d flipped=%d spent_usd=%.4f",
            case,
            tally.a,
            tally.tie,
            tally.b,
            tally.flipped,
            guard.spent,
        )
    if not pairing.units:
        logger.info(
            "pairwise_nothing_to_judge suite=%s skipped=%d only_a=%d only_b=%d",
            suite,
            len(pairing.skipped),
            len(pairing.only_a),
            len(pairing.only_b),
        )

    run_dir = make_run_dir(out_dir, started_at, f"pairwise-{suite}")
    metadata = {
        "suite": suite,
        "dataset_hash": a["metadata"]["dataset_hash"],
        "a": _side(a, labels[0]),
        "b": _side(b, labels[1]),
        "judge_model": judge_config.model_ref.catalogue_id,
        "pricing_version": judge_config.model_ref.pricing.pricing_version,
        "rubric": rubric.ref,
        "rubric_hash": rubric.sha256,
        "preamble": preamble.ref,
        "preamble_hash": preamble.sha256,
        "calibration_agreement": calibration_agreement,
        "max_cost_usd": str(max_cost_usd),
        "estimated_cost_usd": str(estimate),
        "cost_usd": str(guard.spent),
        "started_at": started_at,
        "warnings": pairing.warnings,
    }
    ordered = dict(sorted(cases.items()))
    json_path = run_dir / "pairwise.json"
    json_path.write_text(
        json.dumps(
            {
                "metadata": metadata,
                "overall": overall.as_json(),
                "cases": [{"case": c, **t.as_json()} for c, t in ordered.items()],
                "skipped": [asdict(s) for s in pairing.skipped],
                "only_a": pairing.only_a,
                "only_b": pairing.only_b,
                "units": [_unit_json(u, v) for u, v in results],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    markdown_path = run_dir / "pairwise.md"
    markdown_path.write_text(_markdown(metadata, a, b, overall, ordered, pairing))
    logger.info(
        "pairwise_done suite=%s a=%d tie=%d b=%d flipped=%d skipped=%d cost_usd=%.4f path=%s",
        suite,
        overall.a,
        overall.tie,
        overall.b,
        overall.flipped,
        overall.skipped,
        guard.spent,
        run_dir,
    )
    return ComparisonResult(
        run_dir,
        json_path,
        markdown_path,
        overall,
        ordered,
        guard.spent,
        estimate,
        pairing.warnings,
    )


def _by_case(runs: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for record in runs:
        grouped.setdefault(record["case"], []).append(record)
    return grouped


def _units_by_case(units: list[Unit]) -> dict[str, list[Unit]]:
    grouped: dict[str, list[Unit]] = {}
    for unit in units:
        grouped.setdefault(unit.case, []).append(unit)
    return grouped


def _side(document: Mapping[str, Any], label: str) -> dict[str, Any]:
    meta = document["metadata"]
    return {
        "report": label,
        "model": meta.get("catalogue_id"),
        "prompt_hash": meta.get("prompt_hash"),
        "git_sha": meta.get("git_sha"),
        "repeats": meta.get("repeats"),
        "off_policy_model": meta.get("off_policy_model", False),
    }


def _unit_json(unit: Unit, verdict: PairVerdict) -> dict[str, Any]:
    return {
        **asdict(unit),
        "outcome": verdict.outcome,
        "flipped": verdict.flipped,
        "a_first": asdict(verdict.a_first),
        "b_first": asdict(verdict.b_first),
        "cost_usd": str(verdict.cost_usd),
    }


def _markdown(
    meta: Mapping[str, Any],
    a: Mapping[str, Any],
    b: Mapping[str, Any],
    overall: Tally,
    cases: Mapping[str, Tally],
    pairing: Pairing,
) -> str:
    side_a, side_b = meta["a"], meta["b"]
    lines = [
        f"# Pairwise voice comparison: {meta['suite']}",
        "",
        "| | A | B |",
        "|---|---|---|",
        f"| Report | `{side_a['report']}` | `{side_b['report']}` |",
        f"| Model | {side_a['model']} | {side_b['model']} |",
        f"| Prompt hash | `{_short(side_a['prompt_hash'])}` | `{_short(side_b['prompt_hash'])}` |",
        f"| Git SHA | `{side_a['git_sha']}` | `{side_b['git_sha']}` |",
        "",
        f"- Judge: {meta['judge_model']}, held-out calibration agreement "
        f"{_pct(meta['calibration_agreement'])}",
        f"- Rubric: {meta['rubric']} `{meta['rubric_hash']}`",
        f"- Preamble: {meta['preamble']} `{meta['preamble_hash']}`",
        f"- Cost: ${Decimal(meta['cost_usd']):.4f} (estimated "
        f"${Decimal(meta['estimated_cost_usd']):.4f}, ceiling ${meta['max_cost_usd']})",
        f"- Started {meta['started_at']}",
    ]
    lines += [f"- **Warning:** {w}" for w in meta["warnings"]]
    lines += ["", "## Win, tie, loss (from A's side)", ""]
    if not overall.units:
        lines += [
            f"Nothing to judge: {overall.skipped} pairs skipped, "
            f"{len(pairing.only_a) + len(pairing.only_b)} cases on one side only.",
        ]
    else:
        lines += [
            "| Result | Units | Rate |",
            "|---|---:|---:|",
            f"| A wins | {overall.a} | {_pct(overall.a / overall.units)} |",
            f"| Tie | {overall.tie} | {_pct(overall.tie / overall.units)} |",
            f"| B wins | {overall.b} | {_pct(overall.b / overall.units)} |",
            "",
            f"{overall.flipped} of {overall.units} units flipped with the order (counted as "
            f"ties). {overall.skipped} pairs skipped.",
        ]
    lines += [
        "",
        "## Pass rates beside it",
        "",
        "| Rate | A | B |",
        "|---|---:|---:|",
        f"| Suite pass rate | {_pct(a['summary'].get('pass_rate'))} | "
        f"{_pct(b['summary'].get('pass_rate'))} |",
    ]
    graders_a, graders_b = a["summary"].get("graders", {}), b["summary"].get("graders", {})
    for name in sorted(set(graders_a) | set(graders_b)):
        rate_a = graders_a.get(name, {}).get("rate")
        rate_b = graders_b.get(name, {}).get("rate")
        lines.append(f"| {name} | {_pct(rate_a)} | {_pct(rate_b)} |")
    if cases:
        lines += [
            "",
            "## Cases",
            "",
            "| Case | A wins | Tie | B wins | Flipped | Skipped |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for case, t in cases.items():
            lines.append(f"| {case} | {t.a} | {t.tie} | {t.b} | {t.flipped} | {t.skipped} |")
    if pairing.only_a or pairing.only_b:
        lines += ["", f"Cases in A only: {', '.join(pairing.only_a) or 'none'}."]
        lines += [f"Cases in B only: {', '.join(pairing.only_b) or 'none'}."]
    return "\n".join(lines).rstrip() + "\n"


def _short(value: str | None) -> str:
    return "n/a" if not value else value[:12]


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.0%}"
