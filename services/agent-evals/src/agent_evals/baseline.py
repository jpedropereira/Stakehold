"""Baselines, and comparing a run with one (docs/architecture.md, "Results and baselines").

A baseline is a run's report without its transcripts: the metadata that says what produced it
(model, prompt hash, dataset hash, repeats) and the pass rates, suite-wide, per grader and per
case. One per suite is committed under `baselines/`, and a change that means to move a number
updates it in the same change.

`compare` sets a run's rates beside the baseline's. **A change no bigger than one run flipping is
noise:** a rate over n graded runs moves in steps of 1/n, so a case run 3 times must move by more
than 1/3, and a grader applied 18 times by more than 1/18, to count as improved or regressed.
With one repeat, a single case can't regress; that's what one run can show.

**An errored run didn't pass.** Suite and case rates are passed over every run, errored ones
included, so an outage or a harness bug shows as a regression rather than vanishing from the
rates. A rate the baseline has and the run doesn't (a grader that no run reached) is a
regression too, never n/a.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

Status = Literal["improved", "regressed", "unchanged", "new", "missing", "n/a"]

# What a baseline keeps of a report's metadata: what produced the run, never its cost settings.
_METADATA = (
    "suite",
    "dataset_hash",
    "persona",
    "prompt_hash",
    "catalogue_id",
    "provider_model",
    "pricing_version",
    "repeats",
    "git_sha",
    "pydantic_evals_version",
    "started_at",
    "off_policy_model",
    "judge_model",
    "rubric",
    "rubric_hash",
    "judge_agreement",
)
# A difference here means the two runs didn't measure the same thing.
_LIKE_FOR_LIKE = {
    "dataset_hash": "dataset",
    "prompt_hash": "prompt hash",
    "catalogue_id": "model",
    "repeats": "repeats",
    "off_policy_model": "off-policy model",
    "judge_model": "judge model",
    "rubric_hash": "rubric",
}


def baseline_of(report: Mapping[str, Any]) -> dict[str, Any]:
    metadata = report["metadata"]
    return {
        "metadata": {key: metadata.get(key) for key in _METADATA},
        "summary": dict(report["summary"]),
    }


def write_baseline(report: Mapping[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{report['metadata']['suite']}.json"
    path.write_text(json.dumps(baseline_of(report), indent=2, ensure_ascii=False) + "\n")
    return path


@dataclass(frozen=True)
class Row:
    kind: Literal["suite", "grader", "case"]
    name: str
    baseline: float | None
    current: float | None
    status: Status


@dataclass(frozen=True)
class Comparison:
    suite: str
    rows: list[Row]
    warnings: list[str] = field(default_factory=list)

    @property
    def regressed(self) -> list[Row]:
        return [row for row in self.rows if row.status == "regressed"]


def compare(report: Mapping[str, Any], baseline: Mapping[str, Any]) -> Comparison:
    now, before = report["summary"], baseline["summary"]
    warnings = _warnings(report["metadata"], baseline["metadata"])
    if now.get("errored"):
        warnings.append(
            f"{now['errored']} of the run's {_runs(now)} runs errored; they count as not passing"
        )
    cases_before, cases_now = _case_rates(before), _case_rates(now)
    rows = [_row("suite", "all cases", _suite_rate(before), _suite_rate(now))]
    rows += _rows("grader", _grader_rates(before), _grader_rates(now))
    if set(cases_before) != set(cases_now):
        # Suite and grader rates over different cases measure different things: only the
        # cases both runs have compare.
        warnings.append("the cases differ, so only the cases both runs have are compared")
        rows = [replace(row, status="n/a") for row in rows]
    rows += _rows("case", cases_before, cases_now)
    return Comparison(suite=report["metadata"]["suite"], rows=rows, warnings=warnings)


def render_comparison(comparison: Comparison) -> str:
    lines = [
        f"# Compared with the baseline: {comparison.suite}",
        "",
        *[f"- Warning: {w}" for w in comparison.warnings],
        *([""] if comparison.warnings else []),
        "| Kind | Name | Baseline | Now | Status |",
        "|---|---|---:|---:|---|",
    ]
    for row in comparison.rows:
        lines.append(
            f"| {row.kind} | {row.name} | {_pct(row.baseline)} | {_pct(row.current)} | "
            f"{row.status} |"
        )
    lines.append("")
    regressed = comparison.regressed
    if regressed:
        lines.append("Regressed: " + ", ".join(f"{r.kind} {r.name}" for r in regressed))
    else:
        lines.append("Nothing regressed beyond one run's flip.")
    return "\n".join(lines) + "\n"


# A rate and how many graded runs it's over.
_Rate = tuple[float, int] | None


def _runs(summary: Mapping[str, Any]) -> int:
    return summary["passed"] + summary["failed"] + summary.get("errored", 0)


def _suite_rate(summary: Mapping[str, Any]) -> _Rate:
    runs = _runs(summary)
    return (summary["passed"] / runs, runs) if runs else None


def _grader_rates(summary: Mapping[str, Any]) -> dict[str, _Rate]:
    return {
        name: (g["passed"] / g["applicable"], g["applicable"]) if g["applicable"] else None
        for name, g in summary["graders"].items()
    }


def _case_rates(summary: Mapping[str, Any]) -> dict[str, _Rate]:
    return {c["name"]: _suite_rate(c) for c in summary["cases"]}


def _rows(kind, before: Mapping[str, _Rate], now: Mapping[str, _Rate]) -> list[Row]:
    names = list(before) + [name for name in now if name not in before]
    rows = []
    for name in names:
        if name not in before:
            rows.append(Row(kind, name, None, _value(now[name]), "new"))
        elif name not in now:
            rows.append(Row(kind, name, _value(before[name]), None, "missing"))
        else:
            rows.append(_row(kind, name, before[name], now[name]))
    return rows


def _row(kind, name: str, before: _Rate, now: _Rate) -> Row:
    if before is None:
        return Row(kind, name, None, _value(now), "n/a")
    if now is None:
        # The baseline measured it and this run measured nothing: every run that reached it
        # errored, or none did.
        return Row(kind, name, _value(before), None, "regressed")
    (was, was_n), (rate, n) = before, now
    # One run's flip on the side with fewer runs; the tiny allowance absorbs float error.
    noise = 1 / min(was_n, n) + 1e-9
    delta = rate - was
    status: Status = (
        "unchanged" if abs(delta) <= noise else "improved" if delta > 0 else "regressed"
    )
    return Row(kind, name, was, rate, status)


def _value(rate: _Rate) -> float | None:
    return None if rate is None else rate[0]


def _warnings(now: Mapping[str, Any], before: Mapping[str, Any]) -> list[str]:
    def get(metadata: Mapping[str, Any], key: str) -> Any:
        value = metadata.get(key)
        # Reports from before the flag existed ran on policy.
        return bool(value) if key == "off_policy_model" else value

    return [
        f"{label} differs ({get(before, key)!r} in the baseline, {get(now, key)!r} now)"
        for key, label in _LIKE_FOR_LIKE.items()
        if get(now, key) != get(before, key)
    ]


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.0%}"
