"""Contributions through the HTTP API and the real user-scoped Postgres role."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from portfolio import jobs
from portfolio.api.app import create_app
from portfolio.db.connection import user_connection
from portfolio.settings import load_settings
from portfolio.transactions import repository as transactions_repository

pytestmark = pytest.mark.integration
USER_A = UUID("00000000-0000-7000-8000-00000000000a")
USER_B = UUID("00000000-0000-7000-8000-00000000000b")
SECRET = "contributions-test-secret"  # pragma: allowlist secret


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 3, 15, tzinfo=UTC)


def _account(cur, user, label):
    cur.execute(
        "INSERT INTO accounts (user_id, broker, account_label) VALUES (%s, 'manual', %s) "
        "RETURNING id",
        (user, label),
    )
    return cur.fetchone()[0]


def _transaction(cur, account, kind, amount, day):
    cur.execute(
        "INSERT INTO transactions (account_id, broker_transaction_ref, transaction_type, "
        "trade_datetime, native_currency, native_amount, eur_amount) "
        "VALUES (%s, %s, %s, %s, 'EUR', %s, %s)",
        (account, f"{kind}-{day}", kind, datetime(2026, 1, day, tzinfo=UTC), amount, amount),
    )


def test_contributions_are_isolated_by_user(pg_connect, monkeypatch):
    with pg_connect() as conn, conn.cursor() as cur:
        ledger = _account(cur, USER_A, "Ledger")
        trades = _account(cur, USER_A, "Trades")
        other = _account(cur, USER_B, "Ledger")
        _transaction(cur, ledger, "DEPOSIT", 100, 1)
        _transaction(cur, ledger, "BUY", -90, 2)
        _transaction(cur, ledger, "DIVIDEND", 500, 3)
        _transaction(cur, trades, "BUY", -50, 4)
        _transaction(cur, trades, "SELL", 10, 5)
        _transaction(cur, other, "DEPOSIT", 900, 1)

    settings = replace(load_settings(), api_internal_secret=SECRET)
    # Even explicitly requesting another user's account ID is filtered by Postgres RLS.
    conn = user_connection(settings, USER_A)
    try:
        visible = transactions_repository.list_by_accounts(conn, [ledger, trades, other])
        assert set(visible) == {ledger, trades}
    finally:
        conn.close()

    monkeypatch.setattr(jobs, "datetime", FixedDatetime)
    client = TestClient(create_app(settings))
    headers = {"X-Internal-Secret": SECRET}
    a = client.get("/contributions", params={"user_id": str(USER_A)}, headers=headers)
    b = client.get("/contributions", params={"user_id": str(USER_B)}, headers=headers)

    assert a.status_code == b.status_code == 200
    a_body, b_body = a.json(), b.json()
    assert [
        (e["account_label"], Decimal(e["amount_eur"]), e["source"]) for e in a_body["events"]
    ] == [
        ("Ledger", Decimal("100"), "DEPOSITS"),
        ("Trades", Decimal("50"), "NET_TRADES"),
        ("Trades", Decimal("-10"), "NET_TRADES"),
    ]
    assert [(m["month"], Decimal(m["net_eur"])) for m in a_body["monthly"]] == [
        ("2026-01-01", Decimal("140")),
        ("2026-02-01", Decimal("0")),
        ("2026-03-01", Decimal("0")),
    ]
    assert Decimal(a_body["summary"]["total_net_eur"]) == 140
    assert [(e["account_label"], Decimal(e["amount_eur"])) for e in b_body["events"]] == [
        ("Ledger", Decimal("900")),
    ]
    assert Decimal(b_body["summary"]["total_net_eur"]) == 900
    assert client.get("/contributions", params={"user_id": str(USER_A)}).status_code == 401
