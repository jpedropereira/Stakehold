"""Persistence for the transaction ledger: append-only except for an explicit edit or delete by
its owner.

The one write path both manual entry (pipeline.py) and, later, broker import (task 6) share --
splitting persistence into broker_import/ would let the two paths drift. See
docs/modules.md's module table.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from portfolio.transactions.base import CanonicalTransaction

_DISTINCT_INSTRUMENTS_SQL = """
    SELECT DISTINCT t.instrument_identifier_kind, t.instrument_identifier, a.broker, a.account_label
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    WHERE a.user_id = %s AND t.instrument_identifier IS NOT NULL
    ORDER BY t.instrument_identifier_kind, t.instrument_identifier, a.broker, a.account_label
"""

# Unscoped: the admin page's view across every user. Only kind/identifier/broker leave here --
# never which user or account holds the instrument.
_DISTINCT_INSTRUMENTS_ALL_SQL = """
    SELECT DISTINCT t.instrument_identifier_kind, t.instrument_identifier, a.broker
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    WHERE t.instrument_identifier IS NOT NULL
    ORDER BY t.instrument_identifier_kind, t.instrument_identifier, a.broker
"""

# %(broker)s IS NULL matches any broker: an ISIN mapping applies at every broker, a SYMBOL
# mapping only at its own.
_ACCOUNTS_USING_INSTRUMENT_SQL = """
    SELECT DISTINCT a.user_id, a.account_label
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    WHERE t.instrument_identifier_kind = %(identifier_kind)s
      AND t.instrument_identifier = %(identifier)s
      AND (%(broker)s::text IS NULL OR a.broker = %(broker)s)
    ORDER BY a.user_id, a.account_label
"""

_LIST_BY_ACCOUNTS_SQL = """
    SELECT account_id, broker_transaction_ref, transaction_type, trade_datetime,
           instrument_identifier, instrument_identifier_kind, quantity, price,
           native_currency, native_amount, eur_amount, fx_rate, fx_rate_source, fees_native
    FROM transactions
    WHERE account_id = ANY(%s)
"""

_GET_ONE_SQL = (
    _LIST_BY_ACCOUNTS_SQL.replace("account_id = ANY(%s)", "account_id = %s")
    + " AND broker_transaction_ref = %s"
)

# The key columns are the WHERE, never the SET: an edit can't move a row to another account or
# reference.
_UPDATE_ONE_SQL = """
    UPDATE transactions SET
        transaction_type = %s, trade_datetime = %s, instrument_identifier = %s,
        instrument_identifier_kind = %s, quantity = %s, price = %s, native_currency = %s,
        native_amount = %s, eur_amount = %s, fx_rate = %s, fx_rate_source = %s, fees_native = %s
    WHERE account_id = %s AND broker_transaction_ref = %s
"""

_DELETE_ONE_SQL = "DELETE FROM transactions WHERE account_id = %s AND broker_transaction_ref = %s"

_DELETE_BY_ACCOUNT_SQL = "DELETE FROM transactions WHERE account_id = %s"

_INSERT_SQL = """
    INSERT INTO transactions (
        account_id, broker_transaction_ref, transaction_type, trade_datetime,
        instrument_identifier, instrument_identifier_kind, quantity, price,
        native_currency, native_amount, eur_amount, fx_rate, fx_rate_source, fees_native
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (account_id, broker_transaction_ref) DO NOTHING
"""


def insert_transactions(conn, transactions: Sequence[CanonicalTransaction]) -> int:
    """Insert every row, skipping one already seen for its (account_id, ref) pair.

    Returns the count actually written -- a re-import/re-entry is a safe no-op for rows already
    present, not a resync (see schema.md's "Loading strategy" for transactions). One execute()
    per row rather than executemany(): rowcount after a single-row execute is unambiguous, and
    executemany's aggregate rowcount isn't a guarantee this code wants to lean on. Does not
    commit -- the calling pipeline owns the transaction.
    """
    if not transactions:
        return 0

    saved = 0
    with conn.cursor() as cur:
        for txn in transactions:
            cur.execute(
                _INSERT_SQL,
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
                ),
            )
            saved += cur.rowcount
    return saved


def list_distinct_instruments(conn, user_id: UUID) -> list[tuple[str, str, str, str]]:
    """Every (kind, identifier, broker, account_label) this user's transactions reference.

    Powers list-unmapped-instruments: the caller diffs these against the loaded TickerMappings
    in application code, through the same TickerMappings.resolve a rebuild uses, so "unmapped"
    can never mean something different in the two places. Scoped through accounts.user_id,
    with the owning account's label for attribution and broker for broker-scoped SYMBOL
    mappings (schema.md). The join avoids an unscoped account lookup.
    """
    with conn.cursor() as cur:
        cur.execute(_DISTINCT_INSTRUMENTS_SQL, (user_id,))
        return [
            (kind, identifier, broker, label) for kind, identifier, broker, label in cur.fetchall()
        ]


def list_distinct_instruments_all(conn) -> list[tuple[str, str, str]]:
    """list_distinct_instruments across every user, for the admin's global unmapped list."""
    with conn.cursor() as cur:
        cur.execute(_DISTINCT_INSTRUMENTS_ALL_SQL)
        return [(kind, identifier, broker) for kind, identifier, broker in cur.fetchall()]


def list_accounts_using_instrument(
    conn, *, identifier_kind: str, identifier: str, broker: str | None
) -> list[tuple[UUID, str]]:
    """(user_id, account_label) of every account whose transactions reference this instrument --
    the accounts a mapping change has to rebuild. `broker` None means any broker (an ISIN)."""
    with conn.cursor() as cur:
        cur.execute(
            _ACCOUNTS_USING_INSTRUMENT_SQL,
            {"identifier_kind": identifier_kind, "identifier": identifier, "broker": broker},
        )
        return [(user_id, account_label) for user_id, account_label in cur.fetchall()]


def list_by_accounts(
    conn, account_ids: Sequence[int], *, transaction_types: Sequence[str] | None = None
) -> dict[int, list[CanonicalTransaction]]:
    """Every one of `account_ids`' transaction logs in one round trip, grouped by account_id and
    each ordered oldest first -- the read the positions rebuild (task 7) replays. Avoids the N+1
    query a rebuild spanning every account a user owns would otherwise cost by fetching one
    account at a time. Unscoped by user_id, like insert_transactions: the caller only ever
    reaches this with account_ids already resolved through accounts/repository.py, the isolation
    chokepoint. `transaction_types`, when given, filters at the SQL level so rows a caller would
    only discard anyway (rebuild_positions' cash-only rows) never cross the wire. An account_id
    with no matching rows simply has no key -- read via `.get(account_id, [])`, not
    `[account_id]`."""
    if not account_ids:
        return {}

    sql = _LIST_BY_ACCOUNTS_SQL
    params: list[object] = [list(account_ids)]
    if transaction_types is not None:
        sql += " AND transaction_type = ANY(%s)"
        params.append(list(transaction_types))
    sql += " ORDER BY account_id, trade_datetime, broker_transaction_ref"

    with conn.cursor() as cur:
        cur.execute(sql, params)
        grouped: dict[int, list[CanonicalTransaction]] = {}
        for row in cur.fetchall():
            txn = CanonicalTransaction(*row)
            grouped.setdefault(txn.account_id, []).append(txn)
        return grouped


def list_by_account(
    conn, account_id: int, *, transaction_types: Sequence[str] | None = None
) -> list[CanonicalTransaction]:
    """One account's transaction log, oldest first -- a single-account view over
    list_by_accounts, for a caller that only ever needs one (e.g. a rebuild scoped via
    --account). Ordered by (trade_datetime, broker_transaction_ref) -- the ref is only a
    tiebreaker for same-timestamp rows, served by the existing (account_id, trade_datetime)
    index."""
    return list_by_accounts(conn, [account_id], transaction_types=transaction_types).get(
        account_id, []
    )


def list_page(
    conn,
    account_id: int,
    *,
    transaction_types: Sequence[str] | None = None,
    instrument_identifier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    newest_first: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> list[CanonicalTransaction]:
    """One account's transaction log, filtered and paged, for the read API (TA-3). With no
    options it is exactly list_by_account: the whole log, oldest first.

    - `instrument_identifier` matches the identifier as recorded, whatever its kind, ignoring
      case. It is not resolved through ticker_mappings, so an ISIN-recorded row matches its
      ISIN, not its ticker.
    - `date_from`/`date_to` are inclusive whole days in UTC, the convention schema.md uses for
      trade_datetime: `date_to` reads up to, not including, the next day's midnight.
    - Ordered by (trade_datetime, broker_transaction_ref), both ascending or both descending.
      The ref breaks same-timestamp ties, so the order is total and an offset page never repeats
      or skips a row between requests. The (account_id, trade_datetime) index serves it.

    Unscoped by user_id, like list_by_accounts: the caller resolves account_id first."""
    sql = _LIST_BY_ACCOUNTS_SQL.replace("account_id = ANY(%s)", "account_id = %s")
    params: list[object] = [account_id]
    if transaction_types is not None:
        sql += " AND transaction_type = ANY(%s)"
        params.append(list(transaction_types))
    if instrument_identifier is not None:
        sql += " AND upper(instrument_identifier) = upper(%s)"
        params.append(instrument_identifier)
    if date_from is not None:
        sql += " AND trade_datetime >= %s"
        params.append(_utc_midnight(date_from))
    if date_to is not None:
        sql += " AND trade_datetime < %s"
        params.append(_utc_midnight(date_to + timedelta(days=1)))
    direction = "DESC" if newest_first else "ASC"
    sql += f" ORDER BY trade_datetime {direction}, broker_transaction_ref {direction}"
    if limit is not None:
        sql += " LIMIT %s"
        params.append(limit)
    if offset:
        sql += " OFFSET %s"
        params.append(offset)

    with conn.cursor() as cur:
        cur.execute(sql, params)
        return [CanonicalTransaction(*row) for row in cur.fetchall()]


def _utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def get_one(conn, *, account_id: int, broker_transaction_ref: str) -> CanonicalTransaction | None:
    """One transaction by its (account_id, broker_transaction_ref) key, or None. Unscoped by
    user_id, like delete_one."""
    with conn.cursor() as cur:
        cur.execute(_GET_ONE_SQL, (account_id, broker_transaction_ref))
        row = cur.fetchone()
    return None if row is None else CanonicalTransaction(*row)


def update_one(conn, txn: CanonicalTransaction) -> int:
    """Rewrites the row `txn`'s key addresses with `txn`'s other fields. Returns the row count
    changed (0 or 1). Unscoped by user_id, like delete_one. Does not commit."""
    with conn.cursor() as cur:
        cur.execute(
            _UPDATE_ONE_SQL,
            (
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
                txn.account_id,
                txn.broker_transaction_ref,
            ),
        )
        return cur.rowcount


def delete_one(conn, *, account_id: int, broker_transaction_ref: str) -> int:
    """Removes one transaction, addressed by the same (account_id, broker_transaction_ref) key
    imports are idempotent on. Returns the row count removed (0 or 1). Unscoped by user_id, like
    insert_transactions: the caller resolves account_id through accounts/repository.py, the
    isolation chokepoint. Does not commit."""
    with conn.cursor() as cur:
        cur.execute(_DELETE_ONE_SQL, (account_id, broker_transaction_ref))
        return cur.rowcount


def delete_by_account(conn, account_id: int) -> int:
    """Removes every transaction in one account, ahead of deleting the account itself (the
    foreign key has no ON DELETE). Returns the row count removed. Unscoped by user_id, like
    delete_one. Does not commit."""
    with conn.cursor() as cur:
        cur.execute(_DELETE_BY_ACCOUNT_SQL, (account_id,))
        return cur.rowcount
