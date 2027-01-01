"""formatting.py against the cases the chart scripts' formatEur and formatPct are tested on
(tests/js/chart_theme.test.mjs), so the Python and JS copies can't drift apart unnoticed."""

import json
from pathlib import Path

import pytest
from web import formatting

CASES = json.loads((Path(__file__).parents[1] / "js/format_cases.json").read_text())


@pytest.mark.parametrize(
    ("fn", "value", "expected"),
    [(fn, case["value"], case["expected"]) for fn, cases in CASES.items() for case in cases],
)
def test_formatting_matches_the_shared_cases(fn, value, expected):
    assert getattr(formatting, fn)(value) == expected
