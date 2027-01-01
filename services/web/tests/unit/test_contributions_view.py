"""contributions_view.py (CT-5): what the Contributions page shows of portfolio's contributions,
decided without I/O -- the tiles' figures, the list newest first with each source's label, and
which accounts are estimated from net trades -- and the monthly chart's data island (CT-6)."""

from datetime import date
from decimal import Decimal

import pytest
from web.contributions_view import (
    build_contributions_chart_payload,
    build_contributions_view,
    gap_label,
)
from web.portfolio_client.base import (
    ContributionEvent,
    Contributions,
    ContributionSummary,
    MonthlyContribution,
)

_EMPTY_SUMMARY = ContributionSummary(
    total_net_eur=Decimal("0"),
    average_per_month_eur=Decimal("0"),
    months_with_contribution=0,
    longest_gap_months=0,
    last_contribution_date=None,
    last_contribution_amount_eur=None,
)


def _event(day, label="ISA", amount="100.00", source="DEPOSITS"):
    return ContributionEvent(
        date=day, account_label=label, amount_eur=Decimal(amount), source=source
    )


def _contributions(events=(), months=0, summary=_EMPTY_SUMMARY):
    monthly = tuple(
        MonthlyContribution(month=date(2026, 1 + i, 1), net_eur=Decimal("0")) for i in range(months)
    )
    return Contributions(monthly=monthly, events=tuple(events), summary=summary)


def test_lists_events_newest_first():
    events = [_event(date(2026, 1, 5)), _event(date(2026, 2, 5)), _event(date(2026, 3, 5))]

    view = build_contributions_view(_contributions(events, months=3))

    assert [r.date for r in view.rows] == [date(2026, 3, 5), date(2026, 2, 5), date(2026, 1, 5)]


def test_a_row_keeps_its_account_and_signed_amount():
    view = build_contributions_view(
        _contributions([_event(date(2026, 1, 5), "Broker B", "-250.50")], months=1)
    )

    (row,) = view.rows
    assert (row.account_label, row.amount_eur) == ("Broker B", Decimal("-250.50"))


@pytest.mark.parametrize("source, label", [("DEPOSITS", "Deposits"), ("NET_TRADES", "Net trades")])
def test_a_row_names_its_source(source, label):
    view = build_contributions_view(_contributions([_event(date(2026, 1, 5), source=source)], 1))

    assert view.rows[0].source_label == label


def test_no_fallback_accounts_when_every_account_has_a_ledger():
    view = build_contributions_view(_contributions([_event(date(2026, 1, 5))], months=1))

    assert view.fallback_accounts == ()


def test_fallback_accounts_are_each_net_trades_account_once_sorted():
    events = [
        _event(date(2026, 1, 5), "Zeta", source="NET_TRADES"),
        _event(date(2026, 1, 6), "ISA", source="DEPOSITS"),
        _event(date(2026, 2, 5), "Alpha", source="NET_TRADES"),
        _event(date(2026, 3, 5), "Zeta", source="NET_TRADES"),
    ]

    view = build_contributions_view(_contributions(events, months=3))

    assert view.fallback_accounts == ("Alpha", "Zeta")


def test_tiles_carry_portfolios_summary_and_the_months_covered():
    summary = ContributionSummary(
        total_net_eur=Decimal("1200.00"),
        average_per_month_eur=Decimal("100.00"),
        months_with_contribution=9,
        longest_gap_months=2,
        last_contribution_date=date(2026, 12, 1),
        last_contribution_amount_eur=Decimal("150.00"),
    )

    tiles = build_contributions_view(
        _contributions([_event(date(2026, 1, 5))], months=12, summary=summary)
    ).tiles

    assert tiles.total_net_eur == Decimal("1200.00")
    assert tiles.average_per_month_eur == Decimal("100.00")
    assert (tiles.months_with_contribution, tiles.months_total) == (9, 12)
    assert tiles.longest_gap == "2 months"
    assert tiles.last_date == date(2026, 12, 1)
    assert tiles.last_amount_eur == Decimal("150.00")


@pytest.mark.parametrize("months, label", [(0, "None"), (1, "1 month"), (5, "5 months")])
def test_gap_label(months, label):
    assert gap_label(months) == label


def test_no_events_is_empty():
    view = build_contributions_view(_contributions())

    assert view.empty
    assert view.rows == ()
    assert view.fallback_accounts == ()
    assert view.tiles.last_date is None


def test_events_make_it_not_empty():
    assert not build_contributions_view(_contributions([_event(date(2026, 1, 5))], 1)).empty


def _month(year, month, net):
    return MonthlyContribution(month=date(year, month, 1), net_eur=Decimal(net))


def test_chart_payload_labels_each_month_as_iso_year_and_month():
    payload = build_contributions_chart_payload(
        [_month(2025, 11, "100"), _month(2025, 12, "0"), _month(2026, 1, "50")]
    )

    assert payload["months"] == ["2025-11", "2025-12", "2026-01"]


def test_chart_payload_keeps_a_month_with_no_contribution():
    payload = build_contributions_chart_payload(
        [_month(2026, 1, "100"), _month(2026, 2, "0"), _month(2026, 3, "40")]
    )

    assert payload["net_eur"] == [100.0, 0.0, 40.0]
    assert payload["cumulative_eur"] == [100.0, 100.0, 140.0]


def test_chart_payload_running_total_falls_with_a_withdrawal():
    payload = build_contributions_chart_payload(
        [_month(2026, 1, "500"), _month(2026, 2, "-120.50"), _month(2026, 3, "200")]
    )

    assert payload["net_eur"] == [500.0, -120.5, 200.0]
    assert payload["cumulative_eur"] == [500.0, 379.5, 579.5]


def test_chart_payload_sums_in_decimal_before_converting():
    """Summed as floats, 0.1 + 0.2 is 0.30000000000000004; the island carries the exact cents."""
    payload = build_contributions_chart_payload([_month(2026, 1, "0.10"), _month(2026, 2, "0.20")])

    assert payload["cumulative_eur"] == [0.1, 0.3]


def test_the_view_carries_the_chart_payload():
    contributions = Contributions(
        monthly=(_month(2026, 1, "100"), _month(2026, 2, "-30")),
        events=(_event(date(2026, 1, 5)), _event(date(2026, 2, 5), amount="-30")),
        summary=_EMPTY_SUMMARY,
    )

    view = build_contributions_view(contributions)

    assert view.chart == {
        "months": ["2026-01", "2026-02"],
        "net_eur": [100.0, -30.0],
        "cumulative_eur": [100.0, 70.0],
    }


def test_no_chart_when_there_are_no_contributions():
    assert build_contributions_view(_contributions()).chart is None
