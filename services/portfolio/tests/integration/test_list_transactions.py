"""transactions_repository.list_page against a real Postgres (TA-3): each filter, their
combination, both orders and the limit/offset page boundaries. The unit tests pin the SQL it
builds; these check that Postgres reads it the way the page needs -- inclusive UTC days, a
case-insensitive identifier match and a total order that keeps offset paging stable.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from portfolio.accounts.repository import insert_account
from portfolio.transactions.base import CanonicalTransaction
from portfolio.transactions.repository import insert_transactions, list_page

pytestmark = pytest.mark.integration


def _txn(account_id, ref, when, *, kind="BUY", identifier="VWCE.DE", identifier_kind="TICKER"):
    cash = kind in ("DEPOSIT", "WITHDRAWAL", "FEE")
    return CanonicalTransaction(
        account_id=account_id,
        broker_transaction_ref=ref,
        transaction_type=kind,
        trade_datetime=when,
        instrument_identifier=None if cash else identifier,
        instrument_identifier_kind=None if cash else identifier_kind,
        quantity=None if cash else Decimal("1"),
        price=None if cash else Decimal("100"),
        native_currency="EUR",
        native_amount=Decimal("-100"),
        eur_amount=Decimal("-100"),
        fx_rate=None,
        fx_rate_source=None,
        fees_native=None,
    )


@pytest.fixture
def conn(pg_connect):
    with pg_connect() as connection:
        yield connection


@pytest.fixture
def account(conn):
    account_id = insert_account(conn, user_id=uuid.uuid4(), broker="acme", account_label="main")
    conn.commit()
    return account_id


def _seed(conn, rows):
    insert_transactions(conn, rows)
    conn.commit()


def _refs(rows):
    return [row.broker_transaction_ref for row in rows]


# --- filters ---


def test_no_options_returns_the_whole_log_oldest_first(conn, account):
    _seed(
        conn,
        [
            _txn(account, "b", datetime(2026, 2, 1, tzinfo=UTC)),
            _txn(account, "a", datetime(2026, 1, 1, tzinfo=UTC)),
        ],
    )

    assert _refs(list_page(conn, account)) == ["a", "b"]


def test_only_the_given_account_is_read(conn, account):
    other = insert_account(conn, user_id=uuid.uuid4(), broker="acme", account_label="other")
    _seed(
        conn,
        [
            _txn(account, "mine", datetime(2026, 1, 1, tzinfo=UTC)),
            _txn(other, "theirs", datetime(2026, 1, 1, tzinfo=UTC)),
        ],
    )

    assert _refs(list_page(conn, account)) == ["mine"]


def test_type_filter_keeps_only_the_given_types(conn, account):
    day = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        conn,
        [
            _txn(account, "buy", day, kind="BUY"),
            _txn(account, "sell", day + timedelta(hours=1), kind="SELL"),
            _txn(account, "deposit", day + timedelta(hours=2), kind="DEPOSIT"),
        ],
    )

    assert _refs(list_page(conn, account, transaction_types=["DEPOSIT"])) == ["deposit"]
    assert _refs(list_page(conn, account, transaction_types=["BUY", "SELL"])) == ["buy", "sell"]


def test_ticker_filter_matches_the_recorded_identifier_ignoring_case(conn, account):
    day = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        conn,
        [
            _txn(account, "vwce", day, identifier="VWCE.DE"),
            _txn(
                account,
                "isin",
                day + timedelta(hours=1),
                identifier="IE00BK5BQT80",
                identifier_kind="ISIN",
            ),
            _txn(account, "cash", day + timedelta(hours=2), kind="DEPOSIT"),
        ],
    )

    assert _refs(list_page(conn, account, instrument_identifier="vwce.de")) == ["vwce"]
    assert _refs(list_page(conn, account, instrument_identifier="IE00BK5BQT80")) == ["isin"]
    # A partial identifier is not a match: the filter is exact.
    assert list_page(conn, account, instrument_identifier="VWCE") == []


def test_date_range_includes_both_whole_utc_days(conn, account):
    _seed(
        conn,
        [
            _txn(account, "before", datetime(2026, 1, 9, 23, 59, 59, tzinfo=UTC)),
            _txn(account, "first-day-start", datetime(2026, 1, 10, 0, 0, tzinfo=UTC)),
            _txn(account, "last-day-end", datetime(2026, 1, 20, 23, 59, 59, tzinfo=UTC)),
            _txn(account, "after", datetime(2026, 1, 21, 0, 0, tzinfo=UTC)),
        ],
    )

    rows = list_page(conn, account, date_from=date(2026, 1, 10), date_to=date(2026, 1, 20))

    assert _refs(rows) == ["first-day-start", "last-day-end"]


def test_date_range_can_be_open_on_either_side(conn, account):
    _seed(
        conn,
        [
            _txn(account, "jan", datetime(2026, 1, 15, tzinfo=UTC)),
            _txn(account, "feb", datetime(2026, 2, 15, tzinfo=UTC)),
        ],
    )

    assert _refs(list_page(conn, account, date_from=date(2026, 2, 1))) == ["feb"]
    assert _refs(list_page(conn, account, date_to=date(2026, 1, 31))) == ["jan"]


def test_a_single_day_range_reads_that_day(conn, account):
    _seed(
        conn,
        [
            _txn(account, "on", datetime(2026, 3, 5, 12, tzinfo=UTC)),
            _txn(account, "off", datetime(2026, 3, 6, 12, tzinfo=UTC)),
        ],
    )

    day = date(2026, 3, 5)
    assert _refs(list_page(conn, account, date_from=day, date_to=day)) == ["on"]


def test_filters_combine(conn, account):
    _seed(
        conn,
        [
            _txn(account, "match", datetime(2026, 1, 15, tzinfo=UTC), kind="BUY"),
            _txn(account, "wrong-type", datetime(2026, 1, 16, tzinfo=UTC), kind="SELL"),
            _txn(account, "wrong-ticker", datetime(2026, 1, 17, tzinfo=UTC), identifier="IWDA.AS"),
            _txn(account, "wrong-date", datetime(2026, 2, 15, tzinfo=UTC), kind="BUY"),
        ],
    )

    rows = list_page(
        conn,
        account,
        transaction_types=["BUY"],
        instrument_identifier="VWCE.DE",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 1, 31),
    )

    assert _refs(rows) == ["match"]


def test_no_match_is_an_empty_list(conn, account):
    _seed(conn, [_txn(account, "a", datetime(2026, 1, 1, tzinfo=UTC))])

    assert list_page(conn, account, transaction_types=["DIVIDEND"]) == []


# --- order ---


def test_newest_first_reverses_the_order_including_same_timestamp_ties(conn, account):
    same = datetime(2026, 1, 1, 10, tzinfo=UTC)
    _seed(
        conn,
        [
            _txn(account, "t1-a", same),
            _txn(account, "t1-b", same),
            _txn(account, "t0", same - timedelta(days=1)),
            _txn(account, "t2", same + timedelta(days=1)),
        ],
    )

    assert _refs(list_page(conn, account)) == ["t0", "t1-a", "t1-b", "t2"]
    assert _refs(list_page(conn, account, newest_first=True)) == ["t2", "t1-b", "t1-a", "t0"]


# --- page boundaries ---


@pytest.fixture
def seven_rows(conn, account):
    """r0 (oldest) .. r6 (newest), with two pairs sharing a timestamp so the ref tiebreak is
    part of every page boundary."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    stamps = [0, 1, 1, 2, 3, 3, 4]
    _seed(
        conn,
        [_txn(account, f"r{i}", start + timedelta(days=day)) for i, day in enumerate(stamps)],
    )
    return account


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (0, ["r6", "r5", "r4"]),  # first page
        (3, ["r3", "r2", "r1"]),  # last full page
        (6, ["r0"]),  # partial last page
        (7, []),  # exactly the end
        (50, []),  # well past the end
    ],
)
def test_limit_and_offset_page_through_newest_first(conn, seven_rows, offset, expected):
    rows = list_page(conn, seven_rows, newest_first=True, limit=3, offset=offset)

    assert _refs(rows) == expected


def test_pages_cover_every_row_exactly_once(conn, seven_rows):
    seen = []
    for offset in range(0, 9, 2):
        seen += _refs(list_page(conn, seven_rows, newest_first=True, limit=2, offset=offset))

    assert seen == ["r6", "r5", "r4", "r3", "r2", "r1", "r0"]


def test_limit_one_more_than_the_page_shows_whether_an_older_page_exists(conn, seven_rows):
    """The way web decides whether to offer an Older link: ask for page size + 1."""
    page_size = 3

    assert len(list_page(conn, seven_rows, newest_first=True, limit=page_size + 1)) == 4
    last = list_page(conn, seven_rows, newest_first=True, limit=page_size + 1, offset=6)
    assert len(last) == 1


def test_paging_applies_after_filtering(conn, account):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    _seed(
        conn,
        [
            _txn(account, f"{kind.lower()}{i}", start + timedelta(hours=2 * i + n), kind=kind)
            for i in range(3)
            for n, kind in enumerate(("BUY", "SELL"))
        ],
    )

    rows = list_page(
        conn, account, transaction_types=["SELL"], newest_first=True, limit=2, offset=1
    )

    assert _refs(rows) == ["sell1", "sell0"]
