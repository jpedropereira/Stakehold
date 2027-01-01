"""labs/calculator.py's rebalancing (LF-2): the mix split again by its target weights at the
close of the last trading day of each calendar month, quarter or year inside a period, beside
buy and hold.

Every expected value is worked out by hand in the comment beside it. Returns are fractions
(0.10 is +10%), quantized to 8 places like portfolio's other pct figures.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest
from portfolio.datastore_client.base import PricePoint
from portfolio.labs.calculator import (
    AssetInput,
    Period,
    Rebalance,
    compute_backtest,
    rebalance_dates,
)

_EIGHT_PLACES = Decimal("0.00000001")

# 2026: Jan 2 and Jan 30 are Fridays, Feb 2 a Monday, Feb 27 a Friday, Mar 31 a Tuesday.
JAN2 = date(2026, 1, 2)
JAN29 = date(2026, 1, 29)
JAN30 = date(2026, 1, 30)
FEB2 = date(2026, 2, 2)
FEB27 = date(2026, 2, 27)
MAR2 = date(2026, 3, 2)
MAR31 = date(2026, 3, 31)
APR1 = date(2026, 4, 1)


def _q(value):
    return Decimal(value).quantize(_EIGHT_PLACES, rounding=ROUND_HALF_UP)


def _asset(ticker, weight, points):
    """points: (date, simple_return as a string, or None for the anchor). The close plays no
    part in the calculation, so it's a constant."""
    prices = [PricePoint(d, Decimal("100"), None if r is None else Decimal(r)) for d, r in points]
    return AssetInput(ticker=ticker, weight=Decimal(weight), prices=prices)


def _max(assets, rebalance):
    result = compute_backtest(assets, growth_period=Period.MAX, rebalance=rebalance)
    return result


# A doubles in January and is flat after; B is flat in January and gains 50% in February.
# Bought 50/50 on Jan 2. The only month-end inside (Jan 2, Feb 27) is Jan 30; Feb 27 is the end.
def _january_february():
    a = _asset("A", "0.5", [(JAN2, None), (JAN30, "1.0"), (FEB2, "0"), (FEB27, "0")])
    b = _asset("B", "0.5", [(JAN2, None), (JAN30, "0"), (FEB2, "0"), (FEB27, "0.5")])
    return [a, b]


def test_buy_and_hold_is_the_default_and_lets_the_weights_drift():
    # 0.5 x 2 + 0.5 x 1.5 - 1.
    result = compute_backtest(_january_february(), growth_period=Period.MAX)

    assert result.mix.periods[Period.MAX].return_pct == _q("0.75")


def test_monthly_splits_the_mix_again_at_each_month_end():
    # At Jan 30's close the mix is 0.5 x 2 + 0.5 x 1 = 1.5, split 0.75 / 0.75. In February A is
    # flat and B gains 50%: 0.75 + 0.75 x 1.5 = 1.875.
    result = _max(_january_february(), Rebalance.MONTHLY)

    assert result.mix.periods[Period.MAX].return_pct == _q("0.875")
    # Jan 2, Jan 30, Feb 2, Feb 27: the rebalance moves nothing on the day itself.
    assert result.growth.mix == [_q("0"), _q("0.5"), _q("0.5"), _q("0.875")]


@pytest.mark.parametrize("rebalance", [Rebalance.QUARTERLY, Rebalance.YEARLY, Rebalance.NONE])
def test_without_a_boundary_inside_the_period_the_mix_is_buy_and_hold(rebalance):
    # No quarter- or year-end falls inside (Jan 2, Feb 27).
    result = _max(_january_february(), rebalance)

    assert result.mix.periods[Period.MAX].return_pct == _q("0.75")


# Sep 1 2025 (a Monday) to Jan 30 2026. A doubles in September and loses 25% in the fourth
# quarter; B is flat until it doubles in January. Sep 30 is a quarter-end, Dec 31 a month-,
# quarter- and year-end. There are no trading days in October or November.
SEP1 = date(2025, 9, 1)
SEP30 = date(2025, 9, 30)
DEC31 = date(2025, 12, 31)


def _september_january():
    a = _asset("A", "0.5", [(SEP1, None), (SEP30, "1.0"), (DEC31, "-0.25"), (JAN30, "0")])
    b = _asset("B", "0.5", [(SEP1, None), (SEP30, "0"), (DEC31, "0"), (JAN30, "1.0")])
    return [a, b]


@pytest.mark.parametrize(
    "rebalance, expected",
    [
        # 0.5 x 2 x 0.75 + 0.5 x 2 - 1.
        (Rebalance.NONE, "0.75"),
        # Dec 31: A is 0.75, B 0.5, so 1.25, split 0.625 / 0.625. January: 0.625 + 1.25.
        (Rebalance.YEARLY, "0.875"),
        # Sep 30: 0.5 x 2 + 0.5 = 1.5, split 0.75 / 0.75. Dec 31: 0.75 x 0.75 + 0.75 = 1.3125,
        # split 0.65625 / 0.65625. January: 0.65625 + 1.3125 = 1.96875.
        (Rebalance.QUARTERLY, "0.96875"),
        # The same month-ends as the quarters: October and November have no trading days.
        (Rebalance.MONTHLY, "0.96875"),
    ],
)
def test_each_frequency_rebalances_on_its_own_boundaries(rebalance, expected):
    result = _max(_september_january(), rebalance)

    assert result.mix.periods[Period.MAX].return_pct == _q(expected)


def test_a_rebalance_day_only_one_asset_traded_carries_the_others_value():
    # B doesn't trade on Jan 30, so January's last trading day is A's, and B's value is its
    # Jan 29 close carried forward: the same 1.5 split as when both trade.
    a = _asset("A", "0.5", [(JAN2, None), (JAN30, "1.0"), (FEB2, "0"), (FEB27, "0")])
    b = _asset("B", "0.5", [(JAN2, None), (JAN29, "0"), (FEB2, "0"), (FEB27, "0.5")])

    result = _max([a, b], Rebalance.MONTHLY)

    assert result.mix.periods[Period.MAX].return_pct == _q("0.875")


def test_an_asset_joining_max_on_a_month_end_is_one_split():
    # C's first day is Jan 30, a month-end. The mix is only A until then, worth 2, and is split
    # 1 / 1 there once. February: A flat, C +50%: 1 + 1.5 = 2.5.
    a = _asset("A", "0.5", [(JAN2, None), (JAN30, "1.0"), (FEB2, "0"), (FEB27, "0")])
    c = _asset("C", "0.5", [(JAN30, None), (FEB2, "0"), (FEB27, "0.5")])

    for rebalance in Rebalance:
        result = _max([a, c], rebalance)
        assert result.mix.periods[Period.MAX].return_pct == _q("1.5"), rebalance


def test_monthly_rebalancing_and_a_late_joiner_in_max_combine():
    # A from Jan 2, C from Feb 2, 50/50. Jan 30 is a month-end with only A held: no change, 2.
    # Feb 2: C joins, split 1 / 1. Feb 27: A 1, C 1.5, so 2.5, split 1.25 / 1.25. March: A flat,
    # C doubles: 1.25 + 2.5 = 3.75.
    a = _asset(
        "A",
        "0.5",
        [(JAN2, None), (JAN30, "1.0"), (FEB2, "0"), (FEB27, "0"), (MAR2, "0"), (MAR31, "0")],
    )
    c = _asset("C", "0.5", [(FEB2, None), (FEB27, "0.5"), (MAR2, "0"), (MAR31, "1.0")])

    assert _max([a, c], Rebalance.MONTHLY).mix.periods[Period.MAX].return_pct == _q("2.75")
    # Without rebalancing only the join splits: 1 + 1 x 1.5 x 2 = 4.
    assert _max([a, c], Rebalance.NONE).mix.periods[Period.MAX].return_pct == _q("3")


def test_rebalancing_leaves_each_assets_own_row_alone():
    plain = _max(_january_february(), Rebalance.NONE)
    monthly = _max(_january_february(), Rebalance.MONTHLY)

    assert monthly.assets == plain.assets
    assert monthly.growth.assets == plain.growth.assets


def test_a_period_rebalances_from_its_own_start_on_the_shared_calendar():
    # 1M ends Feb 27 and starts Jan 27; the base is the close on or before it, Jan 2. Jan 30 is
    # inside, so 1M monthly reads as Max does.
    result = compute_backtest(
        _january_february(), growth_period=Period.M1, rebalance=Rebalance.MONTHLY
    )

    assert result.mix.periods[Period.M1].start == date(2026, 1, 27)
    assert result.mix.periods[Period.M1].return_pct == _q("0.875")
    assert result.growth.mix[-1] == _q("0.875")


# --- rebalance_dates ---

DAYS = [DEC31, JAN2, JAN30, FEB2, FEB27, MAR31, APR1]


@pytest.mark.parametrize(
    "rebalance, start, end, expected",
    [
        (Rebalance.MONTHLY, JAN2, APR1, [JAN30, FEB27, MAR31]),
        (Rebalance.QUARTERLY, JAN2, APR1, [MAR31]),
        (Rebalance.YEARLY, JAN2, APR1, []),
        (Rebalance.NONE, JAN2, APR1, []),
        # Dec 31 is before the start, so it isn't in the period.
        (Rebalance.YEARLY, date(2025, 12, 1), APR1, [DEC31]),
        # The start itself is where the mix is bought: never a rebalance.
        (Rebalance.MONTHLY, JAN30, APR1, [FEB27, MAR31]),
        # The end is the last figure: a rebalance there would change nothing.
        (Rebalance.MONTHLY, JAN2, MAR31, [JAN30, FEB27]),
        # A start on no trading day (a clamped period start on a weekend).
        (Rebalance.MONTHLY, date(2026, 1, 31), APR1, [FEB27, MAR31]),
        # The end's own month is cut short by it: its last day up to the end is the end.
        (Rebalance.MONTHLY, JAN2, FEB2, [JAN30]),
    ],
)
def test_rebalance_dates_are_the_last_trading_day_of_each_boundary(rebalance, start, end, expected):
    assert rebalance_dates(DAYS, start, end, rebalance) == expected


@pytest.mark.parametrize(
    "spelled, expected",
    [("none", []), ("yearly", [DEC31]), ("monthly", [DEC31, JAN30, FEB27, MAR31])],
)
def test_rebalance_dates_read_a_plain_string_as_its_rebalancing(spelled, expected):
    # A caller outside the API (a script, a test) may pass portfolio's spelling, not the enum:
    # "none" is buy and hold, never the yearly fall-through. Dec 31 is a year-end inside.
    assert rebalance_dates(DAYS, date(2025, 12, 1), APR1, spelled) == expected


def test_rebalance_dates_refuse_an_unknown_rebalancing():
    with pytest.raises(ValueError):
        rebalance_dates(DAYS, JAN2, APR1, "weekly")


def test_compute_backtest_reads_a_plain_string_as_its_rebalancing():
    # The Sep-Jan fixture spans Dec 31: yearly would read 0.875.
    result = _max(_september_january(), "none")

    assert result.mix.periods[Period.MAX].return_pct == _q("0.75")
