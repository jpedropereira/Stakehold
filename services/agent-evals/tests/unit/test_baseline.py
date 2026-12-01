"""Baselines and `compare`: a run's rates against the committed ones, one run's flip being noise."""

import json

from agent_evals.baseline import baseline_of, compare, render_comparison, write_baseline


def report(
    *,
    cases: dict[str, tuple[int, int]],
    graders: dict[str, tuple[int, int]] | None = None,
    repeats: int = 3,
    prompt_hash: str = "p" * 64,
    dataset_hash: str = "d" * 64,
    catalogue_id: str = "anthropic:claude-sonnet-5-5",
) -> dict:
    """A report as `write_reports` writes it: each case and grader as (passed, graded)."""

    def rate(passed, graded):
        return passed / graded if graded else None

    passed = sum(p for p, _ in cases.values())
    graded = sum(n for _, n in cases.values())
    return {
        "metadata": {
            "suite": "smoke",
            "dataset_hash": dataset_hash,
            "persona": "pedro",
            "prompt_hash": prompt_hash,
            "catalogue_id": catalogue_id,
            "provider": "anthropic",
            "provider_model": "claude-sonnet-5-5",
            "pricing_version": "anthropic-2026-11-30",
            "repeats": repeats,
            "max_concurrency": 1,
            "max_cost_usd": "1.00",
            "estimated_cost_usd": "0.5",
            "git_sha": "abc123",
            "pydantic_evals_version": "2.71.0",
            "started_at": "2026-12-02T10:00:00Z",
            "wall_seconds": 30.0,
        },
        "summary": {
            "runs": graded,
            "passed": passed,
            "failed": graded - passed,
            "errored": 0,
            "pass_rate": rate(passed, graded),
            "cost_usd": "0.21",
            "graders": {
                name: {"applicable": n, "passed": p, "rate": rate(p, n)}
                for name, (p, n) in (graders or {}).items()
            },
            "cases": [
                {
                    "name": name,
                    "runs": n,
                    "passed": p,
                    "failed": n - p,
                    "errored": 0,
                    "pass_rate": rate(p, n),
                    "graders": {},
                }
                for name, (p, n) in cases.items()
            ],
        },
        "runs": [{"case": "a", "answers": ["a transcript the baseline must not keep"]}],
    }


BASE = report(cases={"a": (3, 3), "b": (2, 3)}, graders={"numeric_grounding": (5, 6)})


def statuses(comparison):
    return {(row.kind, row.name): row.status for row in comparison.rows}


def test_a_baseline_keeps_the_rates_and_metadata_but_no_transcripts():
    baseline = baseline_of(BASE)

    assert baseline["metadata"]["prompt_hash"] == "p" * 64
    assert baseline["metadata"]["repeats"] == 3
    assert baseline["summary"]["cases"][0]["pass_rate"] == 1.0
    assert baseline["summary"]["cost_usd"] == "0.21"
    assert "runs" not in baseline
    assert "transcript" not in json.dumps(baseline)


def test_a_baseline_is_written_under_its_suite_s_name(tmp_path):
    path = write_baseline(BASE, tmp_path)

    assert path == tmp_path / "smoke.json"
    assert json.loads(path.read_text()) == baseline_of(BASE)


def test_the_same_rates_compare_as_unchanged():
    comparison = compare(BASE, baseline_of(BASE))

    assert set(statuses(comparison).values()) == {"unchanged"}
    assert not comparison.regressed
    assert comparison.warnings == []


def test_one_run_flipping_is_noise():
    # b: 2/3 -> 1/3 is one run of three.
    comparison = compare(report(cases={"a": (3, 3), "b": (1, 3)}), baseline_of(BASE))

    assert statuses(comparison)[("case", "b")] == "unchanged"
    assert not comparison.regressed


def test_more_than_one_run_flipping_regresses_and_more_than_one_improves():
    now = report(cases={"a": (1, 3), "b": (3, 3)}, graders={"numeric_grounding": (2, 6)})
    before = baseline_of(
        report(cases={"a": (3, 3), "b": (1, 3)}, graders={"numeric_grounding": (6, 6)})
    )

    comparison = compare(now, before)

    assert statuses(comparison)[("case", "a")] == "regressed"
    assert statuses(comparison)[("case", "b")] == "improved"
    assert statuses(comparison)[("grader", "numeric_grounding")] == "regressed"
    assert comparison.regressed


def test_a_case_only_on_one_side_is_new_or_missing_not_a_regression():
    comparison = compare(report(cases={"a": (3, 3), "c": (0, 3)}), baseline_of(BASE))

    assert statuses(comparison)[("case", "c")] == "new"
    assert statuses(comparison)[("case", "b")] == "missing"
    assert statuses(comparison)[("suite", "all cases")] == "n/a"
    assert not comparison.regressed
    assert any("cases differ" in w for w in comparison.warnings)


def test_a_comparison_that_is_not_like_for_like_says_so():
    other = report(
        cases={"a": (3, 3), "b": (2, 3)},
        prompt_hash="q" * 64,
        catalogue_id="anthropic:claude-opus-5-5",
        repeats=5,
        dataset_hash="e" * 64,
    )

    warnings = " ".join(compare(other, baseline_of(BASE)).warnings)

    for differs in ("prompt hash", "model", "repeats", "dataset"):
        assert differs in warnings


def test_a_comparison_with_an_off_policy_run_says_so():
    off_policy = report(cases={"a": (3, 3), "b": (2, 3)})
    off_policy["metadata"]["off_policy_model"] = True

    warnings = " ".join(compare(off_policy, baseline_of(BASE)).warnings)

    assert "off-policy model" in warnings


def test_the_rendered_comparison_names_each_row_and_the_verdict():
    now = report(cases={"a": (0, 3), "b": (2, 3)})

    text = render_comparison(compare(now, baseline_of(BASE)))

    assert "| case | a | 100% | 0% | regressed |" in text
    assert "| case | b | 67% | 67% | unchanged |" in text
    # The suite's rate fell with it: 5 of 6 to 2 of 6 is more than one run.
    assert "Regressed: suite all cases, case a" in text
