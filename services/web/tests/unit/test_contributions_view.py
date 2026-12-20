"""contributions_view.py (CT-5): what the Contributions page shows of portfolio's contributions,
decided without I/O -- the tiles' figures, the list newest first with each source's label, and
which accounts are estimated from net trades."""

from datetime import date
from decimal import Decimal

import pytest
from web.contributions_view import build_contributions_view, gap_label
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
