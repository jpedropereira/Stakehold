"""Labs growth chart data and backtest coverage notes."""

from datetime import date
from decimal import Decimal

from web.labs_view import (
    LeftOutRun,
    build_growth_payload,
    mix_left_out_runs,
)
from web.portfolio_client.base import (
    BACKTEST_PERIODS,
    BacktestBenchmark,
    BacktestGrowth,
    BacktestPeriodReturn,
    BacktestRow,
)


def _growth(mix, assets, left_out=()):
    return BacktestGrowth(
        period="Max",
        dates=(date(2021, 3, 15), date(2021, 3, 16)),
        mix=mix,
        assets=assets,
        left_out=left_out,
    )


def test_growth_payload_keeps_the_assets_order_and_their_missing_lines():
    growth = _growth(
        mix=(Decimal("0"), Decimal("0.5")),
        assets={"B": (Decimal("0"), Decimal("1")), "A": None},
    )

    assert build_growth_payload(growth) == {
        "period": "Max",
        "dates": ["2021-03-15", "2021-03-16"],
        "mix": [0.0, 0.5],
        "assets": [
            {"ticker": "B", "name": None, "values": [0.0, 1.0]},
            {"ticker": "A", "name": None, "values": None},
        ],
        "left_out": [],
        "benchmark": None,
    }


def test_growth_payload_names_the_assets_the_mixs_line_leaves_out():
    growth = _growth(
        mix=(Decimal("0"), Decimal("0.5")),
        assets={"B": (Decimal("0"), Decimal("0.5")), "A": None},
        left_out=("A",),
    )

    assert build_growth_payload(growth)["left_out"] == ["A"]


def test_growth_payload_keeps_a_late_assets_null_points():
    growth = _growth(mix=(Decimal("0"), Decimal("0.5")), assets={"A": (None, Decimal("0"))})

    assert build_growth_payload(growth)["assets"] == [
        {"ticker": "A", "name": None, "values": [None, 0.0]}
    ]


def test_growth_payload_rounds_to_six_significant_digits():
    """Shorter than portfolio's eight-place strings, and still exact to the hundredth of a
    percent the tooltip shows."""
    growth = _growth(
        mix=(Decimal("0E-8"), Decimal("1.23456789012")),
        assets={"A": (Decimal("-0.000123456789"), Decimal("12.3456789"))},
    )

    payload = build_growth_payload(growth)

    assert payload["mix"] == [0.0, 1.23457]
    assert payload["assets"][0]["values"] == [-0.000123457, 12.3457]
    assert all(type(v) is float for v in payload["mix"] + payload["assets"][0]["values"])


def test_growth_payload_names_each_line_that_has_a_name():
    """UX-3: the tooltip prints "TICKER — Name". A ticker with no name carries None, and so
    does every line when no names are given."""
    growth = _growth(
        mix=(Decimal("0"), Decimal("0.5")),
        assets={"B": (Decimal("0"), Decimal("1")), "A": None, "C": (Decimal("0"), Decimal("0"))},
    )

    payload = build_growth_payload(growth, names={"B": "Beta Fund", "A": "Alpha Corp"})

    assert [(a["ticker"], a["name"]) for a in payload["assets"]] == [
        ("B", "Beta Fund"),
        ("A", "Alpha Corp"),
        ("C", None),
    ]
    assert [a["name"] for a in build_growth_payload(growth)["assets"]] == [None, None, None]


# --- the assets the mix leaves out ----------------------------------------------------------


def _mix(**left_out):
    """The mix's row, with each period's left_out from {period: tickers}; others leave none."""
    return BacktestRow(
        ticker=None,
        weight=Decimal("1"),
        periods={
            p: BacktestPeriodReturn(
                start=date(2025, 10, 9),
                end=date(2026, 10, 9),
                covered=True,
                return_pct=Decimal("0.01"),
                gaps=0,
                left_out=tuple(left_out.get(p, ())),
            )
            for p in BACKTEST_PERIODS
        },
    )


def test_a_mix_that_leaves_nothing_out_has_no_runs():
    assert mix_left_out_runs(_mix()) == []


def test_consecutive_periods_leaving_out_the_same_assets_are_one_run():
    mix = _mix(**{"3M": ["BRK-B"], "6M": ["BRK-B"], "1Y": ["BRK-B"], "2Y": ["BRK-B"]})

    assert mix_left_out_runs(mix) == [LeftOutRun(first="3M", last="2Y", tickers=("BRK-B",))]


def test_a_single_period_is_a_run_of_one():
    assert mix_left_out_runs(_mix(**{"5Y": ["A"]})) == [
        LeftOutRun(first="5Y", last="5Y", tickers=("A",))
    ]


def test_a_change_in_who_is_left_out_starts_a_new_run():
    # A shorter history drops out a period earlier, so the longer periods leave out more.
    mix = _mix(**{"1Y": ["A"], "2Y": ["A", "B"], "5Y": ["A", "B"]})

    assert mix_left_out_runs(mix) == [
        LeftOutRun(first="1Y", last="1Y", tickers=("A",)),
        LeftOutRun(first="2Y", last="5Y", tickers=("A", "B")),
    ]


def test_a_period_leaving_nothing_out_splits_runs_of_the_same_assets():
    mix = _mix(**{"1M": ["A"], "6M": ["A"]})

    assert mix_left_out_runs(mix) == [
        LeftOutRun(first="1M", last="1M", tickers=("A",)),
        LeftOutRun(first="6M", last="6M", tickers=("A",)),
    ]


def _benchmark(growth=None, reason=None, **changes):
    fields = dict(
        ticker="IWDA.AS",
        available=True,
        reason=None,
        first_date=date(2009, 9, 25),
        growth=growth,
        growth_reason=reason,
    )
    fields.update(changes)
    return BacktestBenchmark(**fields)


def test_growth_payload_carries_the_benchmark_line_rounded():
    growth = _growth(mix=(Decimal("0"), Decimal("0.5")), assets={})
    benchmark = _benchmark(growth=(Decimal("0E-8"), Decimal("0.123456789")))

    payload = build_growth_payload(growth, benchmark)

    assert payload["benchmark"] == {
        "ticker": "IWDA.AS",
        "name": None,
        "values": [0.0, 0.123457],
        "reason": None,
    }


def test_growth_payload_says_why_there_is_no_benchmark_line():
    growth = _growth(mix=(Decimal("0"), Decimal("0.5")), assets={})
    reason = "benchmark history too short (from 2019-07-29)"

    payload = build_growth_payload(growth, _benchmark(reason=reason, ticker="VWCE.DE"))

    assert payload["benchmark"] == {
        "ticker": "VWCE.DE",
        "name": None,
        "values": None,
        "reason": reason,
    }


def test_growth_payload_with_no_line_and_no_reason_still_gives_one():
    growth = _growth(mix=(Decimal("0"), Decimal("0.5")), assets={})

    payload = build_growth_payload(growth, _benchmark())

    assert payload["benchmark"]["reason"] == "not available"


def test_growth_payload_names_the_benchmark():
    growth = _growth(mix=(Decimal("0"), Decimal("0.5")), assets={})
    benchmark = _benchmark(growth=(Decimal("0"), Decimal("0.1")))

    named = build_growth_payload(growth, benchmark, {"IWDA.AS": "iShares Core MSCI World"})
    unnamed = build_growth_payload(growth, benchmark, {"AAPL": "Apple Inc."})

    assert named["benchmark"]["name"] == "iShares Core MSCI World"
    assert unnamed["benchmark"]["name"] is None
