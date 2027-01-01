from dataclasses import replace
from decimal import Decimal

from portfolio.holdings.aggregator import Holding
from portfolio.holdings.mix import build_holdings_mix


def holding(ticker, value):
    return Holding(
        canonical_ticker=ticker,
        quantity=Decimal(1),
        average_cost_eur=None,
        cost_basis_eur=Decimal(0),
        native_currency=None,
        mixed_currency=False,
        average_cost_native=None,
        market_value_native=None,
        priced=value is not None,
        price_date=None,
        market_value_eur=Decimal(value) if value is not None else None,
        unrealized_return_eur=None,
        unrealized_return_pct=None,
        dividends_received_eur=None,
        total_return_eur=None,
        total_return_pct=None,
        accounts=(),
    )


def test_weights_use_all_priced_rows_and_exclusions_report_the_reason():
    mix = build_holdings_mix(
        [holding("NEW", None), holding("ZERO", 0), holding("A", 300), holding("SHORT", -100)]
    )

    assert [(a.ticker, a.weight, a.market_value_eur) for a in mix.assets] == [
        ("A", Decimal("1.5"), Decimal(300))
    ]
    assert [(item.ticker, item.reason) for item in mix.excluded] == [
        ("NEW", "unpriced"),
        ("ZERO", "non_positive_weight"),
        ("SHORT", "non_positive_weight"),
    ]


def test_priced_rows_summing_to_zero_are_unweighted():
    mix = build_holdings_mix([holding("A", 100), holding("B", -100)])

    assert not mix.assets
    assert [(item.ticker, item.reason) for item in mix.excluded] == [
        ("A", "non_positive_weight"),
        ("B", "non_positive_weight"),
    ]


def test_cap_breaks_ties_by_ticker_and_keeps_original_weights():
    equal = holding("BASE", 100)
    holdings = [replace(equal, canonical_ticker=f"T{i:02}") for i in reversed(range(51))]
    mix = build_holdings_mix([*holdings, holding("BIG", 200)])

    assert [a.ticker for a in mix.assets] == ["BIG", *(f"T{i:02}" for i in range(49))]
    assert mix.assets[0].weight == Decimal(200) / Decimal(5300)
    assert [(item.ticker, item.reason) for item in mix.excluded] == [
        ("T49", "over_cap"),
        ("T50", "over_cap"),
    ]


def test_no_holdings_returns_an_empty_mix():
    mix = build_holdings_mix([])

    assert not mix.assets
    assert not mix.excluded
