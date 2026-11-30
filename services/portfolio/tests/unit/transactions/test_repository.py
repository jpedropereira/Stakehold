from dataclasses import astuple
from datetime import UTC, date, datetime
from decimal import Decimal

from portfolio.transactions.base import CanonicalTransaction
from portfolio.transactions.repository import (
    delete_by_account,
    delete_one,
    get_one,
    insert_transactions,
    list_by_account,
    list_by_accounts,
    list_distinct_instruments,
    list_page,
    update_one,
)

NOW = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)


def _txn(**overrides):
    values = dict(
        account_id=1,
        broker_transaction_ref="manual-1",
        transaction_type="BUY",
        trade_datetime=NOW,
        instrument_identifier="IE00B4L5Y983",
        instrument_identifier_kind="ISIN",
        quantity=Decimal("10"),
        price=Decimal("95.50"),
        native_currency="EUR",
        native_amount=Decimal("-955.00"),
        eur_amount=Decimal("-955.0000"),
        fx_rate=None,
        fx_rate_source=None,
        fees_native=None,
    )
    values.update(overrides)
    return CanonicalTransaction(**values)


class FakeCursor:
    def __init__(self, rowcounts):
        # One rowcount per expected execute() call, consumed in order -- lets a test simulate
        # ON CONFLICT DO NOTHING skipping a specific row.
        self._rowcounts = iter(rowcounts)
        self.executed = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        self.rowcount = next(self._rowcounts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, rowcounts):
        self._cursor = FakeCursor(rowcounts)
        self.committed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True


def test_insert_transactions_executes_a_parameterized_insert_per_row():
    conn = FakeConnection(rowcounts=[1])

    saved = insert_transactions(conn, [_txn()])

    sql, params = conn._cursor.executed[0]
    assert "INSERT INTO transactions" in sql
    assert "ON CONFLICT" in sql
    assert "DO NOTHING" in sql
    assert params[0] == 1  # account_id
    assert params[1] == "manual-1"  # broker_transaction_ref
    assert saved == 1
    # The caller (pipeline.py) owns the transaction.
    assert conn.committed is False


def test_insert_transactions_returns_the_count_actually_written():
    conn = FakeConnection(rowcounts=[1, 0, 1])

    saved = insert_transactions(conn, [_txn(broker_transaction_ref=r) for r in ("a", "b", "c")])

    assert saved == 2


def test_insert_transactions_with_an_empty_sequence_executes_nothing():
    conn = FakeConnection(rowcounts=[])

    saved = insert_transactions(conn, [])

    assert saved == 0
    assert conn._cursor.executed == []


class FakeReadCursor:
    def __init__(self, rows):
        self._rows = rows
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeReadConnection:
    def __init__(self, rows):
        self._cursor = FakeReadCursor(rows)

    def cursor(self):
        return self._cursor


def test_list_distinct_instruments_returns_kind_identifier_broker_triples():
    conn = FakeReadConnection(rows=[("ISIN", "IE00B4L5Y983", "acme"), ("SYMBOL", "IWDA", "globex")])

    result = list_distinct_instruments(conn, user_id="u1")

    assert result == [("ISIN", "IE00B4L5Y983", "acme"), ("SYMBOL", "IWDA", "globex")]


def test_list_distinct_instruments_scopes_by_user_id():
    conn = FakeReadConnection(rows=[])

    list_distinct_instruments(conn, user_id="u1")

    sql, params = conn._cursor.executed[0]
    assert "accounts" in sql
    assert params == ("u1",)


def test_list_distinct_instruments_filters_out_cash_only_rows():
    conn = FakeReadConnection(rows=[])

    list_distinct_instruments(conn, user_id="u1")

    sql, _ = conn._cursor.executed[0]
    assert "IS NOT NULL" in sql


# --- list_by_account ---


def test_list_by_account_returns_canonical_transactions_in_row_order():
    txn = _txn()
    conn = FakeReadConnection(
        rows=[
            (
                txn.account_id,
                txn.broker_transaction_ref,
                txn.transaction_type,
                txn.trade_datetime,
                txn.instrument_identifier,
                txn.instrument_identifier_kind,
                txn.quantity,
                txn.price,
                txn.native_currency,
                txn.native_amount,
                txn.eur_amount,
                txn.fx_rate,
                txn.fx_rate_source,
                txn.fees_native,
            )
        ]
    )

    result = list_by_account(conn, account_id=1)

    assert result == [txn]


def test_list_by_account_scopes_by_account_id():
    conn = FakeReadConnection(rows=[])

    list_by_account(conn, account_id=42)

    sql, params = conn._cursor.executed[0]
    assert "WHERE account_id = ANY(%s)" in sql
    assert params == [[42]]


def test_list_by_account_orders_by_account_then_trade_datetime_then_ref():
    conn = FakeReadConnection(rows=[])

    list_by_account(conn, account_id=1)

    sql, _ = conn._cursor.executed[0]
    assert "ORDER BY account_id, trade_datetime, broker_transaction_ref" in sql


def test_list_by_account_filters_by_transaction_type_when_given():
    conn = FakeReadConnection(rows=[])

    list_by_account(conn, account_id=1, transaction_types=("BUY", "SELL"))

    sql, params = conn._cursor.executed[0]
    assert "AND transaction_type = ANY(%s)" in sql
    assert params == [[1], ["BUY", "SELL"]]


# --- list_page (TA-3) ---


def test_list_page_with_no_options_reads_the_whole_account_oldest_first():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=7)

    sql, params = conn._cursor.executed[0]
    assert "WHERE account_id = %s" in sql
    assert sql.rstrip().endswith("ORDER BY trade_datetime ASC, broker_transaction_ref ASC")
    assert "LIMIT" not in sql
    assert "OFFSET" not in sql
    assert params == [7]


def test_list_page_returns_canonical_transactions():
    txn = _txn()
    conn = FakeReadConnection(rows=[astuple(txn)])

    assert list_page(conn, account_id=1) == [txn]


def test_list_page_newest_first_orders_both_keys_descending():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=1, newest_first=True)

    sql, _ = conn._cursor.executed[0]
    assert "ORDER BY trade_datetime DESC, broker_transaction_ref DESC" in sql


def test_list_page_filters_by_transaction_type():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=1, transaction_types=["BUY", "SELL"])

    sql, params = conn._cursor.executed[0]
    assert "AND transaction_type = ANY(%s)" in sql
    assert params == [1, ["BUY", "SELL"]]


def test_list_page_filters_by_instrument_identifier_ignoring_case():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=1, instrument_identifier="vwce")

    sql, params = conn._cursor.executed[0]
    assert "AND upper(instrument_identifier) = upper(%s)" in sql
    assert params == [1, "vwce"]


def test_list_page_date_range_is_inclusive_whole_utc_days():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=1, date_from=date(2026, 1, 1), date_to=date(2026, 1, 31))

    sql, params = conn._cursor.executed[0]
    assert "AND trade_datetime >= %s" in sql
    assert "AND trade_datetime < %s" in sql
    assert params == [
        1,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    ]


def test_list_page_applies_limit_and_offset_after_the_order():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=1, limit=51, offset=100)

    sql, params = conn._cursor.executed[0]
    assert sql.index("ORDER BY") < sql.index("LIMIT %s OFFSET %s")
    assert params == [1, 51, 100]


def test_list_page_offset_without_limit_still_skips_rows():
    conn = FakeReadConnection(rows=[])

    list_page(conn, account_id=1, offset=10)

    sql, params = conn._cursor.executed[0]
    assert "LIMIT" not in sql
    assert "OFFSET %s" in sql
    assert params == [1, 10]


# --- list_by_accounts ---


def test_list_by_accounts_groups_rows_by_account_id():
    txn_a = _txn(account_id=1, broker_transaction_ref="a")
    txn_b = _txn(account_id=2, broker_transaction_ref="b")
    conn = FakeReadConnection(
        rows=[
            (
                txn.account_id,
                txn.broker_transaction_ref,
                txn.transaction_type,
                txn.trade_datetime,
                txn.instrument_identifier,
                txn.instrument_identifier_kind,
                txn.quantity,
                txn.price,
                txn.native_currency,
                txn.native_amount,
                txn.eur_amount,
                txn.fx_rate,
                txn.fx_rate_source,
                txn.fees_native,
            )
            for txn in (txn_a, txn_b)
        ]
    )

    result = list_by_accounts(conn, [1, 2])

    assert result == {1: [txn_a], 2: [txn_b]}


def test_list_by_accounts_with_no_ids_executes_nothing():
    conn = FakeReadConnection(rows=[])

    result = list_by_accounts(conn, [])

    assert result == {}
    assert conn._cursor.executed == []


def test_list_by_accounts_an_account_with_no_rows_has_no_key():
    conn = FakeReadConnection(rows=[])

    result = list_by_accounts(conn, [1])

    assert result == {}


# --- delete_one ---


def test_delete_one_executes_a_delete_scoped_to_the_account_and_ref():
    conn = FakeConnection(rowcounts=[1])

    deleted = delete_one(conn, account_id=7, broker_transaction_ref="manual-1")

    sql, params = conn._cursor.executed[0]
    assert "DELETE FROM transactions" in sql
    assert "account_id = %s" in sql and "broker_transaction_ref = %s" in sql
    assert params == (7, "manual-1")
    assert deleted == 1


def test_delete_one_returns_zero_when_no_row_matched():
    conn = FakeConnection(rowcounts=[0])

    assert delete_one(conn, account_id=7, broker_transaction_ref="missing") == 0


def test_delete_one_does_not_commit():
    conn = FakeConnection(rowcounts=[1])

    delete_one(conn, account_id=7, broker_transaction_ref="manual-1")

    assert conn.committed is False


# --- delete_by_account ---


def test_delete_by_account_removes_every_transaction_in_the_account():
    conn = FakeConnection(rowcounts=[3])

    deleted = delete_by_account(conn, 7)

    sql, params = conn._cursor.executed[0]
    assert "DELETE FROM transactions" in sql
    assert "WHERE account_id = %s" in sql
    assert params == (7,)
    assert deleted == 3


# --- get_one / update_one ---


class FakeOneRowCursor(FakeCursor):
    def __init__(self, row):
        super().__init__(rowcounts=[1 if row else 0])
        self._row = row

    def fetchone(self):
        return self._row


def test_get_one_reads_the_row_scoped_to_the_account_and_ref():
    txn = _txn(account_id=7)
    conn = FakeConnection(rowcounts=[])
    conn._cursor = FakeOneRowCursor(tuple(txn.__dict__.values()))

    found = get_one(conn, account_id=7, broker_transaction_ref="manual-1")

    sql, params = conn._cursor.executed[0]
    assert "FROM transactions" in sql
    assert "account_id = %s" in sql and "broker_transaction_ref = %s" in sql
    assert params == (7, "manual-1")
    assert found == txn


def test_get_one_returns_none_when_no_row_matched():
    conn = FakeConnection(rowcounts=[])
    conn._cursor = FakeOneRowCursor(None)

    assert get_one(conn, account_id=7, broker_transaction_ref="missing") is None


def test_update_one_rewrites_every_non_key_column_of_the_addressed_row():
    conn = FakeConnection(rowcounts=[1])
    txn = _txn(account_id=7, quantity=Decimal("12"), native_amount=Decimal("-1146.00"))

    updated = update_one(conn, txn)

    sql, params = conn._cursor.executed[0]
    assert sql.lstrip().startswith("UPDATE transactions")
    assert "WHERE account_id = %s AND broker_transaction_ref = %s" in sql
    for column in (
        "transaction_type",
        "trade_datetime",
        "instrument_identifier",
        "instrument_identifier_kind",
        "quantity",
        "price",
        "native_currency",
        "native_amount",
        "eur_amount",
        "fx_rate",
        "fx_rate_source",
        "fees_native",
    ):
        assert f"{column} = %s" in sql
    assert params[-2:] == (7, "manual-1")
    assert Decimal("12") in params and Decimal("-1146.00") in params
    assert updated == 1


def test_update_one_returns_zero_when_no_row_matched():
    conn = FakeConnection(rowcounts=[0])

    assert update_one(conn, _txn()) == 0


def test_update_one_does_not_commit():
    conn = FakeConnection(rowcounts=[1])

    update_one(conn, _txn())

    assert conn.committed is False
