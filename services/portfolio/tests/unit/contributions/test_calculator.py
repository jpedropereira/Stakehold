"""Contributions from hand-computed canonical transaction histories."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from portfolio.contributions.base import (
    ContributionEvent,
    ContributionSource,
    ContributionSummary,
    MonthlyContribution,
)
from portfolio.contributions.calculator import calculate_contributions
from portfolio.transactions.base import CanonicalTransaction

_JAN = date(2026, 1, 1)
_FEB = date(2026, 2, 1)
_MAR = date(2026, 3, 1)
_APR = date(2026, 4, 1)


def _txn(kind, amount, when, *, account=1, ref=None, **overrides):
    is_trade = kind in ("BUY", "SELL")
    when = datetime.fromisoformat(when) if isinstance(when, str) else when
    fields = dict(
        account_id=account,
        broker_transaction_ref=ref or f"{kind}-{when.isoformat()}",
        transaction_type=kind,
        trade_datetime=when,
        instrument_identifier="EXAMPLE" if is_trade else None,
        instrument_identifier_kind="TICKER" if is_trade else None,
        quantity=Decimal("1" if kind == "BUY" else "-1") if is_trade else None,
        price=abs(Decimal(amount)) if is_trade else None,
        native_currency="EUR",
        native_amount=Decimal(amount),
        eur_amount=Decimal(amount),
        fx_rate=None,
        fx_rate_source=None,
        fees_native=None,
    )
    fields.update(overrides)
    return CanonicalTransaction(**fields)


def test_selects_each_accounts_source_before_combining_events():
    transactions = [
        _txn("SELL", "20", "2026-02-12T10:00Z", account=2),
        _txn("BUY", "-700", "2026-01-02T10:00Z"),
        _txn("WITHDRAWAL", "-40", "2026-02-03T10:00Z"),
        _txn("BUY", "-80", "2026-01-10T10:00Z", account=2),
        _txn("DEPOSIT", "100", "2026-01-08T10:00Z"),
        _txn("SELL", "300", "2026-03-01T10:00Z"),
    ]

    events, monthly, summary = calculate_contributions(transactions, today=date(2026, 4, 15))

    deposits = ContributionSource.DEPOSITS
    net_trades = ContributionSource.NET_TRADES
    assert events == [
        ContributionEvent(1, date(2026, 1, 8), Decimal("100"), deposits),
        ContributionEvent(2, date(2026, 1, 10), Decimal("80"), net_trades),
        ContributionEvent(1, date(2026, 2, 3), Decimal("-40"), deposits),
        ContributionEvent(2, date(2026, 2, 12), Decimal("-20"), net_trades),
    ]
    assert monthly == [
        MonthlyContribution(_JAN, Decimal("180")),
        MonthlyContribution(_FEB, Decimal("-60")),
        MonthlyContribution(_MAR, Decimal("0")),
        MonthlyContribution(_APR, Decimal("0")),
    ]
    assert summary == ContributionSummary(
        Decimal("120"), Decimal("30"), 1, 3, date(2026, 1, 10), Decimal("80")
    )


def test_starts_the_series_with_a_withdrawal_and_counts_offsetting_deposits():
    transactions = [
        _txn("WITHDRAWAL", "-10", "2026-01-08T10:00Z"),
        _txn("DEPOSIT", "25", "2026-02-08T10:00Z"),
        _txn("WITHDRAWAL", "-25", "2026-02-09T10:00Z"),
    ]

    _, monthly, summary = calculate_contributions(transactions, today=date(2026, 3, 1))

    assert monthly == [
        MonthlyContribution(_JAN, Decimal("-10")),
        MonthlyContribution(_FEB, Decimal("0")),
        MonthlyContribution(_MAR, Decimal("0")),
    ]
    assert summary == ContributionSummary(
        Decimal("-10"), Decimal("-3.3333"), 1, 1, date(2026, 2, 8), Decimal("25")
    )


def test_a_single_withdrawal_selects_the_ledger_and_leaves_last_contribution_empty():
    transactions = [
        _txn("BUY", "-50", "2026-01-02T10:00Z"),
        _txn("WITHDRAWAL", "-20", "2026-02-03T10:00Z"),
    ]

    events, monthly, summary = calculate_contributions(transactions, today=date(2026, 2, 3))

    assert events == [
        ContributionEvent(1, date(2026, 2, 3), Decimal("-20"), ContributionSource.DEPOSITS)
    ]
    assert monthly == [MonthlyContribution(_FEB, Decimal("-20"))]
    assert summary == ContributionSummary(Decimal("-20"), Decimal("-20"), 0, 1, None, None)


def test_single_trade_uses_its_stored_eur_amount_and_utc_date():
    transactions = [
        _txn(
            "BUY",
            "-37.2123",
            "2026-02-01T00:30+02:00",
            native_currency="PLN",
            native_amount=Decimal("-200"),
            fx_rate=Decimal("5"),
            fx_rate_source="broker_reported",
            fees_native=Decimal("2"),
        )
    ]

    events, monthly, summary = calculate_contributions(transactions, today=date(2026, 1, 31))

    assert events == [
        ContributionEvent(1, date(2026, 1, 31), Decimal("37.2123"), ContributionSource.NET_TRADES)
    ]
    assert monthly == [MonthlyContribution(_JAN, Decimal("37.2123"))]
    assert summary == ContributionSummary(
        Decimal("37.2123"), Decimal("37.2123"), 1, 0, date(2026, 1, 31), Decimal("37.2123")
    )


def test_no_transactions_returns_empty_series_and_zero_summary():
    assert calculate_contributions([], today=_JAN) == (
        [],
        [],
        ContributionSummary(Decimal("0"), Decimal("0"), 0, 0, None, None),
    )


def test_zero_ledger_row_selects_source_but_ignored_rows_do_not_create_events():
    transactions = [
        _txn("BUY", "-20", "2026-01-02T10:00Z"),
        _txn("DEPOSIT", "0", "2026-02-03T10:00Z"),
        _txn("BUY", "0", "2026-01-03T10:00Z", account=2),
        *(
            _txn(kind, "100", "2026-01-02T10:00Z", account=2)
            for kind in ("FX", "FEE", "DIVIDEND", "ADJUSTMENT")
        ),
    ]

    assert calculate_contributions(transactions, today=_APR) == calculate_contributions(
        [], today=_APR
    )


def test_future_cash_rows_do_not_override_trade_history_or_extend_the_series():
    transactions = [
        _txn("BUY", "-25", "2026-01-05T10:00Z"),
        _txn("DEPOSIT", "50", "2026-01-06T00:01Z"),
    ]

    events, monthly, summary = calculate_contributions(transactions, today=date(2026, 1, 5))

    assert events == [
        ContributionEvent(1, date(2026, 1, 5), Decimal("25"), ContributionSource.NET_TRADES)
    ]
    assert monthly == [MonthlyContribution(_JAN, Decimal("25"))]
    assert summary.last_contribution_amount_eur == Decimal("25")


def test_sorts_by_utc_instant_then_account_and_ref_across_year_end():
    # The repeated local wall time represents two different instants. Datetime comparison
    # within the same timezone can ignore fold, so the calculator must order UTC instants.
    zone = ZoneInfo("Europe/Warsaw")
    first = datetime(2025, 10, 26, 2, 30, tzinfo=zone)
    second = first.replace(fold=1)
    transactions = [
        _txn("DEPOSIT", "4", "2026-01-02T10:00Z", account=3),
        _txn("DEPOSIT", "3", "2026-01-02T11:00+01:00", ref="b"),
        _txn("DEPOSIT", "1", "2026-01-02T10:00Z", ref="a"),
        _txn("DEPOSIT", "2", "2026-01-02T10:00Z", ref="a", account=2),
        _txn("DEPOSIT", "6", first, ref="z"),
        _txn("DEPOSIT", "7", second, ref="a"),
    ]

    events, monthly, summary = calculate_contributions(transactions, today=date(2026, 1, 2))

    assert [event.amount_eur for event in events] == [6, 7, 1, 3, 2, 4]
    assert monthly == [
        MonthlyContribution(date(2025, 10, 1), Decimal("13")),
        MonthlyContribution(date(2025, 11, 1), Decimal("0")),
        MonthlyContribution(date(2025, 12, 1), Decimal("0")),
        MonthlyContribution(_JAN, Decimal("10")),
    ]
    assert summary == ContributionSummary(
        Decimal("23"), Decimal("5.75"), 2, 2, date(2026, 1, 2), Decimal("4")
    )
