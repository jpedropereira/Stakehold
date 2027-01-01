"""Contributions reads through the job, with only the database and clock replaced."""

import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from portfolio import jobs
from portfolio.accounts import repository as accounts_repository
from portfolio.accounts.repository import Account
from portfolio.transactions import repository as transactions_repository
from portfolio.transactions.base import CanonicalTransaction

USER = UUID("00000000-0000-7000-8000-000000000001")


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        assert tz is UTC
        return cls(2026, 3, 15, tzinfo=UTC)


class Connection:
    closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def database(monkeypatch):
    conn = Connection()
    settings = object()
    monkeypatch.setattr(jobs, "load_settings", lambda: settings)
    monkeypatch.setattr(jobs, "datetime", FixedDatetime)

    def connect(actual_settings, user_id):
        assert (actual_settings, user_id) == (settings, USER)
        return conn

    monkeypatch.setattr(jobs, "user_connection", connect)
    return conn


def _account(account_id, label):
    return Account(account_id, USER, "manual", label, datetime(2026, 1, 1, tzinfo=UTC))


def _txn(account, kind, amount, day):
    return CanonicalTransaction(
        account_id=account,
        broker_transaction_ref=f"{kind}-{day}",
        transaction_type=kind,
        trade_datetime=datetime(2026, 1, day, tzinfo=UTC),
        instrument_identifier=None,
        instrument_identifier_kind=None,
        quantity=None,
        price=None,
        native_currency="EUR",
        native_amount=Decimal(amount),
        eur_amount=Decimal(amount),
        fx_rate=None,
        fx_rate_source=None,
        fees_native=None,
    )


def test_job_combines_owned_accounts_in_one_read(monkeypatch, database, caplog):
    accounts = [_account(1, "Ledger"), _account(2, "Trades"), _account(3, "Empty")]
    reads = []

    def list_accounts(conn, user_id):
        assert (conn, user_id) == (database, USER)
        return accounts

    def list_transactions(conn, account_ids, *, transaction_types):
        assert conn is database
        reads.append((list(account_ids), transaction_types))
        return {
            1: [
                _txn(1, "DEPOSIT", "100.25", 2),
                _txn(1, "BUY", "-70", 3),
                _txn(1, "WITHDRAWAL", "-20.25", 5),
            ],
            2: [_txn(2, "BUY", "-40", 4), _txn(2, "SELL", "10", 6)],
        }

    monkeypatch.setattr(accounts_repository, "list_by_user", list_accounts)
    monkeypatch.setattr(transactions_repository, "list_by_accounts", list_transactions)

    with caplog.at_level(logging.INFO, logger="portfolio.jobs"):
        result = jobs.get_contributions(user_id=USER)

    assert reads == [([1, 2, 3], ("DEPOSIT", "WITHDRAWAL", "BUY", "SELL"))]
    assert result == {
        "monthly": [
            {"month": date(2026, 1, 1), "net_eur": Decimal("110")},
            {"month": date(2026, 2, 1), "net_eur": Decimal("0")},
            {"month": date(2026, 3, 1), "net_eur": Decimal("0")},
        ],
        "events": [
            {
                "date": date(2026, 1, 2),
                "account_label": "Ledger",
                "amount_eur": Decimal("100.25"),
                "source": "DEPOSITS",
            },
            {
                "date": date(2026, 1, 4),
                "account_label": "Trades",
                "amount_eur": Decimal("40"),
                "source": "NET_TRADES",
            },
            {
                "date": date(2026, 1, 5),
                "account_label": "Ledger",
                "amount_eur": Decimal("-20.25"),
                "source": "DEPOSITS",
            },
            {
                "date": date(2026, 1, 6),
                "account_label": "Trades",
                "amount_eur": Decimal("-10"),
                "source": "NET_TRADES",
            },
        ],
        "summary": {
            "total_net_eur": Decimal("110"),
            "average_per_month_eur": Decimal("36.6667"),
            "months_with_contribution": 1,
            "longest_gap_months": 2,
            "last_contribution_date": date(2026, 1, 4),
            "last_contribution_amount_eur": Decimal("40"),
        },
    }
    assert database.closed
    assert "4 event(s), 3 month(s)" in caplog.text


@pytest.mark.parametrize("accounts", [[], [_account(1, "Empty")]])
def test_job_returns_empty_result(monkeypatch, database, accounts, caplog):
    monkeypatch.setattr(accounts_repository, "list_by_user", lambda conn, user_id: accounts)
    monkeypatch.setattr(transactions_repository, "list_by_accounts", lambda *args, **kw: {})

    with caplog.at_level(logging.INFO, logger="portfolio.jobs"):
        result = jobs.get_contributions(user_id=USER)

    assert result == {
        "monthly": [],
        "events": [],
        "summary": {
            "total_net_eur": Decimal("0"),
            "average_per_month_eur": Decimal("0"),
            "months_with_contribution": 0,
            "longest_gap_months": 0,
            "last_contribution_date": None,
            "last_contribution_amount_eur": None,
        },
    }
    assert database.closed
    assert "0 event(s), 0 month(s)" in caplog.text


def test_job_closes_connection_on_error(monkeypatch, database):
    def fail(conn, user_id):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(accounts_repository, "list_by_user", fail)
    with pytest.raises(RuntimeError, match="database unavailable"):
        jobs.get_contributions(user_id=USER)
    assert database.closed
