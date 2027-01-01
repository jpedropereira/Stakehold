"""macro_trend (MC-7): how far a macro series has moved, and the word for it."""

from datetime import date
from decimal import Decimal

import pytest
from web.datastore_client.base import MacroPoint
from web.formatting import signed_points1
from web.macro_trend import change_over, direction


def _points(*pairs):
    return tuple(MacroPoint(day, Decimal(value)) for day, value in pairs)


def _monthly(year, first_month, *values):
    return _points(*((date(year, first_month + i, 1), v) for i, v in enumerate(values)))


def test_the_change_is_the_latest_value_less_the_one_that_many_months_earlier():
    points = _monthly(2026, 1, "2.0", "2.1", "2.2", "2.7")

    assert change_over(points, 3) == Decimal("0.7")


def test_a_fall_is_negative():
    assert change_over(_monthly(2026, 1, "3.0", "2.9", "2.8", "2.5"), 3) == Decimal("-0.5")


def test_a_comparison_can_cross_a_year_boundary():
    points = _points((date(2025, 11, 1), "4.0"), (date(2026, 2, 1), "4.3"))

    assert change_over(points, 3) == Decimal("0.3")


def test_twelve_months_earlier_is_the_same_month_a_year_before():
    points = _points((date(2025, 12, 1), "1.0"), (date(2026, 12, 1), "1.5"))

    assert change_over(points, 12) == Decimal("0.5")


def test_quarterly_points_compare_with_the_previous_quarter():
    points = _points((date(2026, 4, 1), "2.2"), (date(2026, 7, 1), "2.3"))

    assert change_over(points, 3) == Decimal("0.1")


def test_a_gap_between_the_two_periods_does_not_shift_the_comparison():
    """US CPI has no October 2025 or October 2026 figure. Counting back three points from
    November would land on July."""
    points = _points(
        (date(2026, 7, 1), "9.0"),
        (date(2026, 8, 1), "2.4"),
        (date(2026, 9, 1), "2.6"),
        (date(2026, 11, 1), "2.9"),
    )

    assert change_over(points, 3) == Decimal("0.5")


def test_a_gap_at_the_earlier_period_is_no_comparison():
    points = _points((date(2025, 9, 1), "4.4"), (date(2026, 10, 1), "4.1"))

    assert change_over(points, 12) is None


@pytest.mark.parametrize("points", [(), _monthly(2026, 1, "2.0"), _monthly(2026, 1, "2.0", "2.1")])
def test_too_little_history_is_no_comparison(points):
    assert change_over(points, 3) is None


def test_between_three_and_twelve_months_of_history_gives_only_the_shorter_change():
    points = _monthly(2026, 1, "2.0", "2.1", "2.2", "2.3", "2.4")

    assert change_over(points, 3) == Decimal("0.3")
    assert change_over(points, 12) is None


def test_a_flat_series_is_steady():
    change = change_over(_monthly(2026, 1, "2.0", "2.0", "2.0", "2.0"), 3)

    assert change == 0
    assert direction(change) == "steady"


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ("0.5", "rising"),
        ("0.2", "rising"),
        ("0.15", "rising"),
        ("0.149", "steady"),
        ("0.1", "steady"),
        ("0", "steady"),
        ("-0.1", "steady"),
        ("-0.149", "steady"),
        ("-0.15", "easing"),
        ("-0.2", "easing"),
        ("-0.5", "easing"),
    ],
)
def test_direction_needs_two_tenths_of_a_point_either_way(change, word):
    assert direction(Decimal(change)) == word


@pytest.mark.parametrize("change", ["0.15", "0.149", "-0.15", "-0.149"])
def test_the_word_agrees_with_the_figure_as_shown(change):
    """A reader sees one decimal: +0.2 is never called steady, nor +0.1 rising."""
    shown = signed_points1(Decimal(change) / 100)

    assert (direction(Decimal(change)) == "steady") == ("0.1" in shown)


def test_no_change_to_judge_is_no_direction():
    assert direction(None) is None
