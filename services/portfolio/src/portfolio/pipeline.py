"""The flows -- orchestration that composes domain repositories, never touches SQL or HTTP
directly. jobs.py wraps each of these in configuration + a connection + a structured result; a
future HTTP API route would be a call into one of these and nothing else. See
docs/architecture.md's layering section.

Repositories are imported as modules, not as individual names, so unit tests can
monkeypatch.setattr(pipeline, "accounts_repository", fake) the same way auth's tests swap
service.py's repository modules.
"""

import logging
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from uuid import UUID

import psycopg.errors
from portfolio.accounts import repository as accounts_repository
from portfolio.accounts.repository import Account
from portfolio.broker_import.base import BrokerParser, CashflowParser
from portfolio.broker_import.discovery import (
    discover_broker_parsers,
    discover_cashflow_parsers,
)
from portfolio.datastore_client.base import DataStoreClient, TickerInfo
from portfolio.errors import (
    AccountLabelConflict,
    AccountNotFound,
    BrokerParserNotFound,
    BrokerPluginError,
    InvalidAccountLabel,
    InvalidBroker,
    InvalidTickerMapping,
    InvalidTransaction,
    TickerMappingNotFound,
    TransactionNotFound,
    UnknownTicker,
)
from portfolio.positions import repository as positions_repository
from portfolio.positions.calculator import PositionSnapshot, replay
from portfolio.returns import repository as returns_repository
from portfolio.returns.calculator import DividendEvent, ReturnSnapshot, compute_returns
from portfolio.ticker_mapping import repository as ticker_mapping_repository
from portfolio.ticker_mapping.base import MAPPED_KINDS, TickerMappings
from portfolio.ticker_mapping.repository import TickerMappingRow
from portfolio.transactions import repository as transactions_repository
from portfolio.transactions.base import (
    FX_RATE_SOURCE_MANUAL,
    CanonicalTransaction,
    TransactionQuery,
    to_eur,
    validate,
)
from shared.db.connection import transaction

logger = logging.getLogger(__name__)

# Same pattern as data-store's SCRAPERS / MARKET_DATA_SOURCES -- a Protocol plus a registry dict,
# no branching in flow functions. Populated once, at import time, by discovering whatever
# implementations are installed under the two entry-point groups -- pipeline.py itself never
# imports a concrete parser. See docs/broker-import.md section.
#
# A broken plugin installation must not take down every CLI command -- account creation and
# manual entry need neither registry (see add_account's docstring), so a discovery failure is
# caught here and re-raised lazily, only from the functions that actually read the affected
# registry (import_transactions for BROKER_PARSERS, import_cashflow for CASHFLOW_PARSERS, and
# list_available_brokers for both).
BROKER_PARSERS: dict[str, BrokerParser] = {}
CASHFLOW_PARSERS: dict[str, CashflowParser] = {}
_BROKER_DISCOVERY_ERROR: BrokerPluginError | None = None
_CASHFLOW_DISCOVERY_ERROR: BrokerPluginError | None = None

try:
    BROKER_PARSERS = discover_broker_parsers()
except BrokerPluginError as exc:
    _BROKER_DISCOVERY_ERROR = exc
    logger.error("broker-parser plugin discovery failed at import time -- %s", exc)

try:
    CASHFLOW_PARSERS = discover_cashflow_parsers()
except BrokerPluginError as exc:
    _CASHFLOW_DISCOVERY_ERROR = exc
    logger.error("cashflow-parser plugin discovery failed at import time -- %s", exc)


# The two kinds of broker-file import, one per registry above -- import_transactions reads
# BROKER_PARSERS, import_cashflow reads CASHFLOW_PARSERS. The strings are part of GET /brokers'
# response, which web uses to offer an import page's choices.
IMPORT_KIND_TRANSACTIONS = "transactions"
IMPORT_KIND_CASHFLOW = "cashflow"


@dataclass(frozen=True)
class AvailableBroker:
    broker: str
    # Sorted. Never empty: a broker with no parser in either registry isn't listed at all.
    imports: tuple[str, ...]


def list_available_brokers() -> list[AvailableBroker]:
    """Every broker key with a parser registered in either registry, and which import kinds it
    supports. Pure, in-memory -- no connection. Reads both registries, so a stashed discovery
    error from either one is raised rather than its brokers silently showing fewer imports."""
    if _BROKER_DISCOVERY_ERROR is not None:
        raise _BROKER_DISCOVERY_ERROR
    if _CASHFLOW_DISCOVERY_ERROR is not None:
        raise _CASHFLOW_DISCOVERY_ERROR
    registries = {IMPORT_KIND_TRANSACTIONS: BROKER_PARSERS, IMPORT_KIND_CASHFLOW: CASHFLOW_PARSERS}
    return [
        AvailableBroker(
            broker=broker,
            imports=tuple(
                sorted(kind for kind, registry in registries.items() if broker in registry)
            ),
        )
        for broker in sorted(set(BROKER_PARSERS) | set(CASHFLOW_PARSERS))
    ]


def _resolve_account(conn, *, user_id: UUID, account_label: str) -> Account:
    """Resolve `account_label` to this user's own Account, or raise the isolation chokepoint's
    domain error. Shared by every flow that starts from a caller-supplied --account label."""
    account = accounts_repository.get_by_label(conn, user_id=user_id, account_label=account_label)
    if account is None:
        raise AccountNotFound(f"no account {account_label!r} for this user")
    return account


def _resolve_import_context(
    conn,
    *,
    registry: dict[str, object],
    discovery_error: BrokerPluginError | None,
    parser_noun: str,
    user_id: UUID,
    account_label: str,
) -> tuple[object, Account]:
    """Shared by import_transactions/import_cashflow: resolve the target account and its
    registered parser, or raise the same domain errors either flow raises on a bad --account.
    The account's own `broker` column is the source of truth for which parser to use -- there is
    no separate --broker argument to agree or disagree with it. `parser_noun` only changes
    BrokerParserNotFound's message ("parser" vs "cashflow parser")."""
    if discovery_error is not None:
        raise discovery_error

    account = _resolve_account(conn, user_id=user_id, account_label=account_label)

    parser = registry.get(account.broker)
    if parser is None:
        raise BrokerParserNotFound(
            f"no {parser_noun} registered for broker {account.broker!r} (account "
            f"{account_label!r}) -- check for a typo, or install the plugin package that "
            f"provides one. Currently registered: {sorted(registry) or '(none)'}"
        )
    return parser, account


_MAX_BROKER_LENGTH = 50  # must match accounts.broker's VARCHAR(50) in db/schema.sql
_MAX_ACCOUNT_LABEL_LENGTH = 100  # must match accounts.account_label's VARCHAR(100)


def _normalise_account_label(account_label: str) -> str:
    """The label an add or a rename stores: stripped of surrounding whitespace, so a stray space
    can't make two labels that read the same differ. Raises InvalidAccountLabel if that leaves
    it blank, or longer than the column can hold (which would otherwise fail in the database)."""
    account_label = account_label.strip()
    if not account_label:
        raise InvalidAccountLabel("account label must not be blank")
    if len(account_label) > _MAX_ACCOUNT_LABEL_LENGTH:
        raise InvalidAccountLabel(
            f"account label must be at most {_MAX_ACCOUNT_LABEL_LENGTH} characters"
        )
    return account_label


def add_account(conn, *, user_id: UUID, broker: str, account_label: str) -> int:
    """Create one account. Returns 1 if created, 0 if this (user, label) already exists under
    the same broker -- a safe no-op, reported upstream as nothing_to_do. `broker` is a free-text
    label, not checked against BROKER_PARSERS -- account creation (and therefore manual
    transaction entry) must work with zero broker-parser plugins installed; only
    import_transactions needs a registered parser, and checks for one itself. Raises
    InvalidBroker for a blank/whitespace-only broker or one longer than the column can hold,
    InvalidAccountLabel for the same faults in the label (see _normalise_account_label), or
    AccountLabelConflict if the label is already taken by this user under a *different* broker --
    silently swallowing that disagreement would be exactly the silent-success the logging rule
    forbids. Stored with surrounding whitespace stripped, so incidental whitespace (a stray
    space from copy-pasting --broker) can't make an otherwise-identical broker compare unequal
    later, e.g. against import_transactions/import_cashflow's own --broker.
    """
    broker = broker.strip()
    if not broker:
        raise InvalidBroker("broker must not be blank")
    if len(broker) > _MAX_BROKER_LENGTH:
        raise InvalidBroker(f"broker must be at most {_MAX_BROKER_LENGTH} characters: {broker!r}")
    account_label = _normalise_account_label(account_label)

    with transaction(conn):
        account_id = accounts_repository.insert_account(
            conn, user_id=user_id, broker=broker, account_label=account_label
        )
        if account_id is not None:
            return 1

        existing = accounts_repository.get_by_label(
            conn, user_id=user_id, account_label=account_label
        )
        if existing is None:
            # insert_account just reported a conflict on this (user_id, account_label), but the
            # row is gone by the time we re-read it -- a concurrent delete raced us. Not a state
            # this caller can resolve; surface it as a clean domain error rather than crashing
            # on `.broker` of None.
            raise AccountNotFound(
                f"account {account_label!r} was deleted concurrently with this request"
            )
        if existing.broker != broker:
            raise AccountLabelConflict(
                f"account {account_label!r} already exists for this user with broker "
                f"{existing.broker!r}, not {broker!r}"
            )
        return 0


def rename_account(conn, *, user_id: UUID, account_label: str, new_account_label: str) -> int:
    """Give this user's account a new label. Returns 1 if renamed, 0 if the new label is the one
    it already has -- reported upstream as nothing_to_do. Transactions and snapshots reference
    the account by id, so they follow the rename with nothing rebuilt.

    Raises InvalidAccountLabel for a label add_account would refuse, AccountNotFound if
    account_label doesn't resolve for this user, and AccountLabelConflict if another of this
    user's accounts has the new label, whatever its broker: unlike an add, a rename onto a taken
    label can't be a no-op. A label taken by a concurrent request between the check and the
    UPDATE is refused by the unique index and reported the same way; an account deleted
    concurrently is AccountNotFound."""
    new_account_label = _normalise_account_label(new_account_label)
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    if new_account_label == account.account_label:
        return 0
    conflict = AccountLabelConflict(
        f"another account of this user already has the label {new_account_label!r}"
    )
    if accounts_repository.get_by_label(conn, user_id=user_id, account_label=new_account_label):
        raise conflict
    try:
        with transaction(conn):
            renamed = accounts_repository.rename_account(
                conn, user_id=user_id, account_id=account.id, new_label=new_account_label
            )
            if not renamed:
                raise AccountNotFound(f"no account {account_label!r} for this user")
    except psycopg.errors.UniqueViolation:
        raise conflict from None
    return 1


def list_user_ids(conn) -> list[UUID]:
    """Every user with an account -- for the scheduled returns refresh across users."""
    return accounts_repository.list_user_ids(conn)


def list_accounts_holding(conn, *, tickers: list[str]) -> list[tuple[UUID, str]]:
    """(user_id, account_label) of every account holding one of `tickers` -- for the sweep
    that rebuilds returns once data-store finishes loading a ticker."""
    return positions_repository.list_accounts_holding(conn, tickers)


def list_accounts(conn, *, user_id: UUID) -> list[Account]:
    return accounts_repository.list_by_user(conn, user_id)


def list_transactions(
    conn, *, user_id: UUID, account_label: str, query: TransactionQuery = TransactionQuery()
) -> list[CanonicalTransaction]:
    """One account's transaction log, filtered, ordered and paged as `query` says -- by default
    the whole log, oldest first. Raises AccountNotFound if account_label doesn't resolve for this
    user -- the isolation chokepoint every account-scoped read goes through."""
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    return transactions_repository.list_page(conn, account.id, **asdict(query))


def delete_transaction(
    conn, *, user_id: UUID, account_label: str, broker_transaction_ref: str
) -> None:
    """Remove one transaction from this user's account, in its own transaction. Raises
    AccountNotFound if the label doesn't resolve for this user, and TransactionNotFound if the
    account has no transaction with that reference. Rebuilding the snapshots derived from it is
    jobs.run_delete_transaction's job, as it is for every write."""
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    with transaction(conn):
        deleted = transactions_repository.delete_one(
            conn, account_id=account.id, broker_transaction_ref=broker_transaction_ref
        )
    if not deleted:
        raise TransactionNotFound(
            f"no transaction {broker_transaction_ref!r} in account {account_label!r}"
        )


@dataclass(frozen=True)
class AccountDeleteOutcome:
    transactions_deleted: int
    position_snapshots_deleted: int
    return_snapshots_deleted: int


def delete_account(conn, *, user_id: UUID, account_label: str) -> AccountDeleteOutcome:
    """Remove this user's account and every row recorded in it, in one transaction: either
    all of it goes, or none of it. Raises AccountNotFound if the label doesn't resolve for this
    user.

    Deletes in foreign-key order (snapshots, then transactions, then the account), because none
    of those keys cascade. Nothing needs rebuilding afterwards: every derived row was the
    account's own. If another request deleted the account between the lookup and the delete,
    this rolls back and raises AccountNotFound instead of claiming the delete.

    A write to this account that commits while the delete is running (an import, or the rebuild
    that follows one) makes the account delete fail with a foreign-key violation and roll back.
    Retrying the delete then succeeds."""
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    with transaction(conn):
        return_rows = returns_repository.delete_by_account(conn, account.id)
        position_rows = positions_repository.delete_by_account(conn, account.id)
        transaction_rows = transactions_repository.delete_by_account(conn, account.id)
        if not accounts_repository.delete_account(conn, user_id=user_id, account_id=account.id):
            raise AccountNotFound(f"no account {account_label!r} for this user")
    return AccountDeleteOutcome(
        transactions_deleted=transaction_rows,
        position_snapshots_deleted=position_rows,
        return_snapshots_deleted=return_rows,
    )


def list_positions(conn, *, user_id: UUID, account_label: str) -> list[PositionSnapshot]:
    """This account's current holdings -- one snapshot per canonical_ticker, its most recent
    as_of_date. Raises AccountNotFound if account_label doesn't resolve for this user."""
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    return positions_repository.list_latest_snapshots(conn, account.id)


def list_returns(
    conn,
    *,
    user_id: UUID,
    account_label: str,
    canonical_ticker: str | None = None,
    start: date | None = None,
    end: date | None = None,
) -> list[ReturnSnapshot]:
    """This account's return history, optionally narrowed to one ticker and/or a date range --
    the read a return-over-time chart replays. Aggregating across tickers into one
    portfolio-level series is deliberately not done here: trading calendars differ per ticker, so
    summing across them is a real design question left to the UI that first needs it (task 12),
    not a serialization detail. Raises AccountNotFound if account_label doesn't resolve for this
    user."""
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    return returns_repository.list_snapshots(
        conn,
        account_id=account.id,
        canonical_ticker=canonical_ticker,
        start=start,
        end=end,
    )


def list_latest_returns(conn, *, user_id: UUID, account_label: str) -> list[ReturnSnapshot]:
    """This account's most recent return snapshot per ticker -- a "current returns" summary.
    Raises AccountNotFound if account_label doesn't resolve for this user."""
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    return returns_repository.list_latest_snapshots(conn, account.id)


# How far a typed BUY/SELL amount may differ from price * quantity + fees and still be kept:
# enough for a broker's own figure that rounds differently by a cent, too little for a typo
# (a manually entered BUY once carried an amount of 10 for a 643.25 trade).
_TRADE_AMOUNT_TOLERANCE = Decimal("0.01")


def _trade_amount(*, quantity: Decimal, price: Decimal, fees_native: Decimal | None) -> Decimal:
    """The cash a BUY/SELL moves, signed from the account's side: -(quantity * price) - fees.
    One formula for both, since quantity is already signed: a BUY (quantity > 0) comes out
    negative, cash out including fees; a SELL (quantity < 0) positive, cash in net of fees.
    Rounded half-up to native_amount's own four places, as to_eur rounds eur_amount."""
    amount = -(quantity * price) - (fees_native or Decimal("0"))
    return amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _manual_amount(
    *,
    transaction_type: str,
    native_amount: Decimal | None,
    quantity: Decimal | None,
    price: Decimal | None,
    fees_native: Decimal | None,
) -> Decimal:
    """The native_amount a manual entry is saved with. Only BUY/SELL have a quantity and price
    to derive it from; every other type is a cash event whose amount is the only figure there
    is, so it must be given. Manual entry only: a broker import keeps the broker's own figure,
    which this never second-guesses."""
    if transaction_type not in ("BUY", "SELL"):
        if native_amount is None:
            raise InvalidTransaction(f"{transaction_type} requires an amount")
        return native_amount

    if quantity is None or price is None:
        if native_amount is None:
            raise InvalidTransaction(f"{transaction_type} requires a quantity and a price")
        # validate() reports the missing quantity/price itself.
        return native_amount

    derived = _trade_amount(quantity=quantity, price=price, fees_native=fees_native)
    if native_amount is None:
        return derived
    if not native_amount.is_finite() or abs(native_amount - derived) > _TRADE_AMOUNT_TOLERANCE:
        raise InvalidTransaction(
            f"amount {native_amount} doesn't match this {transaction_type}: price x quantity "
            f"+ fees comes to {derived:.2f}. Leave the amount blank to have it calculated."
        )
    return native_amount


def _build_manual_transaction(
    *,
    account_id: int,
    broker_transaction_ref: str,
    transaction_type: str,
    trade_datetime: datetime,
    native_amount: Decimal | None,
    native_currency: str,
    instrument_identifier: str | None,
    instrument_identifier_kind: str | None,
    quantity: Decimal | None,
    price: Decimal | None,
    fx_rate: Decimal | None,
    fees_native: Decimal | None,
    fx_rate_source: str = FX_RATE_SOURCE_MANUAL,
) -> CanonicalTransaction:
    """A typed-in transaction, its amount derived and its EUR figure computed, validated.
    `fx_rate_source` applies only when there is a rate: a EUR row carries none."""
    native_amount = _manual_amount(
        transaction_type=transaction_type,
        native_amount=native_amount,
        quantity=quantity,
        price=price,
        fees_native=fees_native,
    )
    if native_currency == "EUR":
        if fx_rate is not None:
            raise InvalidTransaction("a EUR transaction must not carry an fx_rate")
        source = None
    else:
        if fx_rate is None:
            raise InvalidTransaction(f"{native_currency} transactions require --fx-rate")
        source = fx_rate_source

    txn = CanonicalTransaction(
        account_id=account_id,
        broker_transaction_ref=broker_transaction_ref,
        transaction_type=transaction_type,
        trade_datetime=trade_datetime,
        instrument_identifier=instrument_identifier,
        instrument_identifier_kind=instrument_identifier_kind,
        quantity=quantity,
        price=price,
        native_currency=native_currency,
        native_amount=native_amount,
        eur_amount=to_eur(native_amount, fx_rate),
        fx_rate=fx_rate,
        fx_rate_source=source,
        fees_native=fees_native,
    )
    validate(txn)
    return txn


def add_manual_transaction(
    conn,
    *,
    user_id: UUID,
    account_label: str,
    broker_transaction_ref: str,
    transaction_type: str,
    trade_datetime: datetime,
    native_amount: Decimal | None,
    native_currency: str,
    instrument_identifier: str | None = None,
    instrument_identifier_kind: str | None = None,
    quantity: Decimal | None = None,
    price: Decimal | None = None,
    fx_rate: Decimal | None = None,
    fees_native: Decimal | None = None,
    datastore_client: DataStoreClient | None = None,
) -> int:
    """Record one manually-entered transaction. Returns 1 if written, 0 if
    (account, broker_transaction_ref) already existed -- manual entry's own idempotency, since
    --ref is mandatory on the CLI. Raises AccountNotFound if account_label doesn't resolve for
    this user (the isolation chokepoint in action) or InvalidTransaction if the entry fails
    transactions/base.py's rules -- including a missing --fx-rate for a non-EUR currency.

    A TICKER-kind instrument is checked against data-store before anything is written, raising
    UnknownTicker if data-store has never ingested it. That check is the whole reason a TICKER
    row can skip ticker mappings at rebuild time, so `datastore_client` is required for one.

    A BUY/SELL's `native_amount` is derived when omitted -- see _trade_amount. A typed one is
    kept only if it agrees with the derived figure to within _TRADE_AMOUNT_TOLERANCE.
    """
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)

    if instrument_identifier_kind == "TICKER":
        if datastore_client is None:
            raise ValueError("a TICKER instrument needs a datastore_client to check it against")
        _require_usable_ticker(datastore_client, instrument_identifier)

    txn = _build_manual_transaction(
        account_id=account.id,
        broker_transaction_ref=broker_transaction_ref,
        transaction_type=transaction_type,
        trade_datetime=trade_datetime,
        native_amount=native_amount,
        native_currency=native_currency,
        instrument_identifier=instrument_identifier,
        instrument_identifier_kind=instrument_identifier_kind,
        quantity=quantity,
        price=price,
        fx_rate=fx_rate,
        fees_native=fees_native,
    )

    with transaction(conn):
        return transactions_repository.insert_transactions(conn, [txn])


def update_transaction(
    conn,
    *,
    user_id: UUID,
    account_label: str,
    broker_transaction_ref: str,
    transaction_type: str,
    trade_datetime: datetime,
    native_amount: Decimal | None,
    native_currency: str,
    instrument_identifier: str | None = None,
    instrument_identifier_kind: str | None = None,
    quantity: Decimal | None = None,
    price: Decimal | None = None,
    fx_rate: Decimal | None = None,
    fees_native: Decimal | None = None,
    datastore_client: DataStoreClient | None = None,
) -> int:
    """Rewrite one recorded transaction with the fields given, under the same reference, by the
    same rules as add_manual_transaction. Returns 1 if the row changed, 0 if the edit changed
    nothing. Raises AccountNotFound or TransactionNotFound as delete_transaction does.

    Any row can be edited, imported ones included, so what the edit leaves alone keeps how it
    was recorded: an unchanged instrument keeps its kind (an imported ISIN stays an ISIN), and an
    unchanged rate in an unchanged currency keeps its fx_rate_source. A changed instrument takes
    `instrument_identifier_kind` and, as a TICKER, is checked with data-store as a new one would
    be. A changed rate is a typed-in, `manual` one.

    The row is read before it's written, without a lock. An edit racing another edit of the same
    row can decide kind and source from the row as it was before that other edit; a single
    owner's ledger makes that rare enough to accept. A row deleted in between is reported as
    TransactionNotFound, never claimed as saved.
    """
    account = _resolve_account(conn, user_id=user_id, account_label=account_label)
    existing = transactions_repository.get_one(
        conn, account_id=account.id, broker_transaction_ref=broker_transaction_ref
    )
    if existing is None:
        raise TransactionNotFound(
            f"no transaction {broker_transaction_ref!r} in account {account_label!r}"
        )

    if instrument_identifier == existing.instrument_identifier:
        instrument_identifier_kind = existing.instrument_identifier_kind
    elif instrument_identifier_kind == "TICKER":
        if datastore_client is None:
            raise ValueError("a TICKER instrument needs a datastore_client to check it against")
        _require_usable_ticker(datastore_client, instrument_identifier)

    same_rate = native_currency == existing.native_currency and fx_rate == existing.fx_rate
    txn = _build_manual_transaction(
        account_id=account.id,
        broker_transaction_ref=broker_transaction_ref,
        transaction_type=transaction_type,
        trade_datetime=trade_datetime,
        native_amount=native_amount,
        native_currency=native_currency,
        instrument_identifier=instrument_identifier,
        instrument_identifier_kind=instrument_identifier_kind,
        quantity=quantity,
        price=price,
        fx_rate=fx_rate,
        fees_native=fees_native,
        fx_rate_source=(
            existing.fx_rate_source
            if same_rate and existing.fx_rate_source
            else FX_RATE_SOURCE_MANUAL
        ),
    )
    if txn == existing:
        return 0

    with transaction(conn):
        updated = transactions_repository.update_one(conn, txn)
    if not updated:
        raise TransactionNotFound(
            f"no transaction {broker_transaction_ref!r} in account {account_label!r}"
        )
    return updated


# data-store's onboarding statuses for a ticker it has accepted but not finished loading. A
# holding or mapping can point at one now; its returns wait for prices, like any blocked ticker.
_LOADING_STATUSES = frozenset({"pending", "backfilling"})


def _require_usable_ticker(datastore_client: DataStoreClient, ticker: str) -> None:
    """A ticker can be recorded if data-store has prices for it, or is loading them. A ticker
    whose loading failed, or that data-store doesn't follow at all, can't. The messages are shown
    to the user as-is."""
    info = datastore_client.get_ticker_info(ticker)
    if info.exists or info.status in _LOADING_STATUSES:
        return
    if info.status == "failed":
        raise UnknownTicker(
            f"{ticker}'s prices couldn't be loaded into Stakehold's market data. An admin can "
            "retry it from the Tickers page."
        )
    raise UnknownTicker(
        f"{ticker} isn't in Stakehold's market data -- pick a ticker from the list, or add it."
    )


def list_tickers(*, datastore_client: DataStoreClient) -> list[str]:
    """Every ticker data-store prices -- what manual entry offers to pick from."""
    return datastore_client.list_tickers()


def import_transactions(conn, *, user_id: UUID, account_label: str, file_path: Path) -> int:
    """Parse one broker export file and persist its transactions for one account.

    Returns the count actually written -- re-importing a file whose date range overlaps a
    previous import is a safe no-op for the rows already seen, via the same
    (account_id, broker_transaction_ref) idempotency add_manual_transaction relies on. The
    parser used is looked up from the resolved account's own `broker` column -- there is no
    separate --broker argument to keep in agreement with it. Raises AccountNotFound if
    --account doesn't resolve for this user (the isolation chokepoint), BrokerParserNotFound if
    no parser is registered for that account's broker, or whatever the parser/validate() raise
    for a malformed file.
    """
    parser, account = _resolve_import_context(
        conn,
        registry=BROKER_PARSERS,
        discovery_error=_BROKER_DISCOVERY_ERROR,
        parser_noun="parser",
        user_id=user_id,
        account_label=account_label,
    )

    transactions = parser.parse(file_path, account.id)
    for txn in transactions:
        validate(txn)

    with transaction(conn):
        return transactions_repository.insert_transactions(conn, transactions)


def list_unmapped_instruments(
    conn, *, user_id: UUID, mappings: TickerMappings
) -> list[tuple[str, str, str, str]]:
    """Every (kind, identifier, broker, account_label) this user's transactions reference
    that `mappings` can't resolve to a canonical_ticker -- see docs/flows.md's "unmapped
    instrument blocks its own rebuild, loudly" rule. Read-only; uses TickerMappings.resolve,
    the same check a rebuild applies."""
    instruments = transactions_repository.list_distinct_instruments(conn, user_id)
    return [
        (kind, identifier, broker, account_label)
        for kind, identifier, broker, account_label in instruments
        if mappings.resolve(kind, identifier, broker=broker) is None
    ]


def list_all_unmapped_instruments(
    conn, *, mappings: TickerMappings
) -> list[tuple[str, str, str | None]]:
    """list_unmapped_instruments across every user, for the admin page. An ISIN is listed once
    with broker None, whichever brokers report it, since one ISIN mapping covers them all."""
    unmapped = set()
    for kind, identifier, broker in transactions_repository.list_distinct_instruments_all(conn):
        if mappings.resolve(kind, identifier, broker=broker) is not None:
            continue
        unmapped.add((kind, identifier, None if kind == "ISIN" else broker))
    return sorted(unmapped, key=lambda row: (row[0], row[1], row[2] or ""))


# --- ticker mappings (admin) ---

# Column widths in db/schema.sql's ticker_mappings -- checked here so an over-long value is the
# admin's 422, not a database error.
_MAPPING_MAX_LENGTHS = {"identifier": 50, "broker": 50, "canonical_ticker": 20}


def _mapping_field(name: str, value: str | None, *, label: str) -> str | None:
    value = (value or "").strip() or None
    if value is not None and len(value) > _MAPPING_MAX_LENGTHS[name]:
        raise InvalidTickerMapping(
            f"The {label} is too long -- at most {_MAPPING_MAX_LENGTHS[name]} characters."
        )
    return value


def load_ticker_mappings(conn) -> TickerMappings:
    """Every saved mapping, as the lookup a rebuild resolves instruments through."""
    return ticker_mapping_repository.load_all(conn)


def list_ticker_mappings(conn) -> list[TickerMappingRow]:
    return ticker_mapping_repository.list_all(conn)


def set_ticker_mapping(
    conn,
    *,
    identifier_kind: str,
    identifier: str,
    broker: str | None,
    canonical_ticker: str,
    updated_by: UUID,
    datastore_client: DataStoreClient,
) -> TickerMappingRow:
    """Map one broker-reported instrument to a data-store ticker, or re-point its existing
    mapping. Global: the mapping applies to every user's transactions.

    Raises InvalidTickerMapping for a value that breaks the ISIN/SYMBOL rules (db/schema.sql's
    CHECK, enforced here first so the admin gets a sentence, not a constraint name), and
    UnknownTicker for a ticker data-store has never ingested -- the same check manual TICKER
    entry makes. Nothing is written in either case.

    Rebuilding the positions it affects is the caller's job (jobs.run_set_ticker_mapping), after
    this commits -- the same split as a transaction write.
    """
    if identifier_kind not in MAPPED_KINDS:
        raise InvalidTickerMapping(
            f"A mapping is for an ISIN or SYMBOL instrument, not {identifier_kind!r}."
        )
    identifier = _mapping_field("identifier", identifier, label="identifier")
    broker = _mapping_field("broker", broker, label="broker")
    canonical_ticker = _mapping_field("canonical_ticker", canonical_ticker, label="ticker")
    if identifier is None:
        raise InvalidTickerMapping("Enter the identifier the broker reports.")
    if canonical_ticker is None:
        raise InvalidTickerMapping("Pick the ticker to map it to.")
    if identifier_kind == "ISIN" and broker is not None:
        raise InvalidTickerMapping(
            "An ISIN mapping applies to every broker -- leave the broker blank."
        )
    if identifier_kind == "SYMBOL" and broker is None:
        raise InvalidTickerMapping(
            "A SYMBOL mapping needs a broker -- the same symbol can mean different instruments "
            "at different brokers."
        )
    _require_usable_ticker(datastore_client, canonical_ticker)

    with transaction(conn):
        return ticker_mapping_repository.upsert(
            conn,
            identifier_kind=identifier_kind,
            identifier=identifier,
            broker=broker,
            canonical_ticker=canonical_ticker,
            updated_by=updated_by,
        )


def delete_ticker_mapping(conn, *, mapping_id: int) -> TickerMappingRow:
    """Remove one mapping, returning it. Raises TickerMappingNotFound if it's already gone.

    The instrument goes back to being unmapped: its next rebuild blocks it, and -- per "blocked
    means don't touch" -- leaves the snapshots the old mapping produced in place. See
    docs/flows.md's known limitations."""
    with transaction(conn):
        deleted = ticker_mapping_repository.delete(conn, mapping_id)
    if deleted is None:
        raise TickerMappingNotFound(f"No ticker mapping with id {mapping_id}.")
    return deleted


def list_accounts_using_instrument(
    conn, *, identifier_kind: str, identifier: str, broker: str | None
) -> list[tuple[UUID, str]]:
    """(user_id, account_label) of every account a mapping for this instrument affects."""
    return transactions_repository.list_accounts_using_instrument(
        conn, identifier_kind=identifier_kind, identifier=identifier, broker=broker
    )


def import_cashflow(
    conn,
    *,
    user_id: UUID,
    account_label: str,
    file_path: Path,
    datastore_client: DataStoreClient,
) -> int:
    """Parse and persist one broker's cash-ledger export (deposits, withdrawals, dividends, ...)
    for one account, via the CASHFLOW_PARSERS registry -- the separate registry
    import_transactions/BROKER_PARSERS doesn't share, since a cash-ledger format needs a live
    FX-rate lookup mid-parse that a plain BrokerParser never carries. See broker_import/base.py's
    CashflowParser Protocol.

    Returns the count actually written, idempotent the same way import_transactions is. The
    parser used is looked up from the resolved account's own `broker` column, same as
    import_transactions. Raises AccountNotFound if --account doesn't resolve for this user (the
    isolation chokepoint), BrokerParserNotFound if no cashflow parser is registered for that
    account's broker, or whatever the parser's parse()/validate() raise for a malformed file or
    an unresolvable FX rate.
    """
    parser, account = _resolve_import_context(
        conn,
        registry=CASHFLOW_PARSERS,
        discovery_error=_CASHFLOW_DISCOVERY_ERROR,
        parser_noun="cashflow parser",
        user_id=user_id,
        account_label=account_label,
    )

    # A cash-ledger export commonly has many rows sharing one (currency, date) -- a dividend
    # batch, several same-day fees -- so this cache turns N row-level HTTP calls into one per
    # distinct pair actually seen in this file.
    fx_rate_cache: dict[tuple[str, date], Decimal | None] = {}

    def resolve_fx_rate(currency: str, on_date: date) -> Decimal | None:
        key = (currency, on_date)
        if key not in fx_rate_cache:
            fx_rate_cache[key] = datastore_client.get_fx_rate("EUR", currency, on_date)
        return fx_rate_cache[key]

    transactions = parser.parse(file_path, account.id, resolve_fx_rate)
    for txn in transactions:
        validate(txn)

    with transaction(conn):
        return transactions_repository.insert_transactions(conn, transactions)


_POSITION_MOVING_TYPES = ("BUY", "SELL")


@dataclass(frozen=True)
class RebuildOutcome:
    snapshots_saved: int
    positions_rebuilt: int
    positions_removed: int
    blocked: list[tuple[str, str, str]]  # (kind, identifier, broker)
    anomalies: list[str]
    positions_with_anomalies: int
    failed_pairs: list[tuple[str, str, str]]  # (account_label, canonical_ticker, error message)


def rebuild_positions(
    conn, *, user_id: UUID, mappings: TickerMappings, account_label: str | None = None
) -> RebuildOutcome:
    """Replay every relevant account's transaction log into position_snapshots.

    Needs no price or FX data -- quantity and average cost are pure functions of the transaction
    log (docs/flows.md). Scoped per account: an --account rebuilds only that account
    (raising AccountNotFound if it doesn't resolve for this user, the isolation chokepoint);
    omitting it rebuilds every account this user owns. Every account's transaction log is fetched
    in one batched read (transactions_repository.list_by_accounts) rather than one query per
    account, so this scales in round trips with the number of rebuilds, not the number of
    accounts in it.

    An unmapped instrument blocks only its own ticker -- reported in `blocked`, never a silent
    skip -- while every other (account, ticker) in the run still gets rebuilt. A ledger anomaly
    (the same ticker traded in two currencies within one account, or a running quantity going
    negative) is reported in `anomalies` but never blocks anything -- see
    positions/calculator.py's "warn but compute" policy.

    A known sharp edge, not fixable from inside this function: blocking is keyed by
    (instrument_identifier_kind, instrument_identifier), the only key `mappings.resolve` can look
    up -- there is no way to know, from an unresolved identifier alone, which (if any) resolved
    ticker it's actually the same real-world instrument as. If one account's transactions for a
    single holding are split across a mapped identifier kind (e.g. ISIN) and an unmapped one for
    that broker (e.g. SYMBOL), that ticker's snapshot is built only from the mapped rows -- it is
    silently a partial view, not the blocked-and-untouched outcome the paragraph above describes,
    because the code has no way to know the two identifiers name the same instrument until
    the ticker mappings say so for both. The fix lives in the mappings (map every identifier kind
    a broker actually emits for an instrument), not in this function.

    Each (account, ticker) pair's delete-then-insert is wrapped in its own transaction here,
    rather than inside positions/repository.py, so that pair's replacement is atomic without
    inverting the "repositories never commit" rule for that one module. That same per-pair
    boundary is also this function's failure-isolation unit: a driver-level failure writing or
    pruning one pair (a constraint violation, a dropped connection) is caught, logged with its
    traceback, and reported in `failed_pairs` rather than aborting the whole run -- every other
    (account, ticker) still gets attempted, the same partial-tolerance already extended to
    unmapped instruments and anomalies. `shared.db.connection.transaction` rolls back on any
    exception before this catches it, which is what leaves the connection usable for the next
    pair rather than stuck in Postgres's aborted-transaction state.
    """
    if account_label is not None:
        accounts = [_resolve_account(conn, user_id=user_id, account_label=account_label)]
    else:
        accounts = accounts_repository.list_by_user(conn, user_id)

    blocked: list[tuple[str, str, str]] = []
    anomalies: list[str] = []
    failed_pairs: list[tuple[str, str, str]] = []
    snapshots_saved = 0
    positions_rebuilt = 0
    positions_removed = 0
    positions_with_anomalies = 0

    transactions_by_account = transactions_repository.list_by_accounts(
        conn, [account.id for account in accounts], transaction_types=_POSITION_MOVING_TYPES
    )

    for account in accounts:
        by_ticker: dict[str, list[CanonicalTransaction]] = {}
        account_blocked: list[tuple[str, str, str]] = []
        for txn in transactions_by_account.get(account.id, []):
            ticker = mappings.resolve(
                txn.instrument_identifier_kind, txn.instrument_identifier, broker=account.broker
            )
            if ticker is None:
                account_blocked.append(
                    (txn.instrument_identifier_kind, txn.instrument_identifier, account.broker)
                )
                continue
            by_ticker.setdefault(ticker, []).append(txn)

        for ticker, ticker_transactions in by_ticker.items():
            snapshots, ticker_anomalies = replay(account.id, ticker, ticker_transactions)
            anomalies.extend(ticker_anomalies)
            if ticker_anomalies:
                positions_with_anomalies += 1
            try:
                with transaction(conn):
                    saved = positions_repository.replace_snapshots(
                        conn, account_id=account.id, canonical_ticker=ticker, snapshots=snapshots
                    )
            except Exception as exc:
                failed_pairs.append((account.account_label, ticker, str(exc)))
                logger.error(
                    "rebuild-positions: account %r ticker %s -- failed to save snapshots, "
                    "leaving its previous snapshots in place -- %s",
                    account.account_label,
                    ticker,
                    exc,
                    exc_info=True,
                )
                continue
            snapshots_saved += saved
            positions_rebuilt += 1
            logger.info(
                "rebuild-positions: account %r ticker %s -- %d snapshot(s) saved.",
                account.account_label,
                ticker,
                saved,
            )

        # Pruning a ticker this rebuild no longer produced (e.g. a mapping was re-pointed) is
        # only safe when nothing in this account is currently blocked -- a blocked instrument's
        # old canonical_ticker (from before its mapping was removed) is indistinguishable from a
        # genuinely stale one here, and "blocked means don't touch, not delete"
        # (docs/flows.md) means the ambiguous case must not delete.
        if not account_blocked:
            stale_tickers = set(positions_repository.list_tickers(conn, account.id)) - set(
                by_ticker
            )
            for ticker in stale_tickers:
                try:
                    with transaction(conn):
                        positions_repository.delete_snapshots(
                            conn, account_id=account.id, canonical_ticker=ticker
                        )
                except Exception as exc:
                    failed_pairs.append((account.account_label, ticker, str(exc)))
                    logger.error(
                        "rebuild-positions: account %r ticker %s -- failed to remove stale "
                        "snapshots -- %s",
                        account.account_label,
                        ticker,
                        exc,
                        exc_info=True,
                    )
                    continue
                positions_removed += 1
                logger.info(
                    "rebuild-positions: account %r ticker %s -- stale snapshot(s) removed.",
                    account.account_label,
                    ticker,
                )

        blocked.extend(account_blocked)

    return RebuildOutcome(
        snapshots_saved=snapshots_saved,
        positions_rebuilt=positions_rebuilt,
        positions_removed=positions_removed,
        blocked=sorted(set(blocked)),
        anomalies=anomalies,
        positions_with_anomalies=positions_with_anomalies,
        failed_pairs=failed_pairs,
    )


_DIVIDEND_TYPES = ("DIVIDEND",)


@dataclass(frozen=True)
class ReturnsRebuildOutcome:
    snapshots_saved: int
    tickers_rebuilt: int
    blocked: list[tuple[str, str]]  # (account_label, canonical_ticker) -- not tracked by data-store
    failed_pairs: list[tuple[str, str, str]]  # (account_label, canonical_ticker, error message)
    # Pairs whose return rows were removed because no position snapshots back them any more.
    tickers_removed: int = 0


def rebuild_returns(
    conn,
    *,
    user_id: UUID,
    mappings: TickerMappings,
    datastore_client: DataStoreClient,
    account_label: str | None = None,
) -> ReturnsRebuildOutcome:
    """Compute return_snapshots for every (account, ticker) pair that ever had a position,
    from position_snapshots plus data-store's price/FX series plus this pair's own DIVIDEND
    transactions (docs/flows.md's cross-service prerequisite; docs/schema.md's
    return_snapshots columns).

    Each pair's rows are replaced, not merged, so rows from before a window start that moved
    later (an earlier BUY deleted) go. A ticker with return rows but no position snapshots left
    has its rows removed, counted in `tickers_removed`. See docs/schema.md's loading strategy
    for return_snapshots.

    Scoped per account, same as rebuild_positions: an --account rebuilds only that account
    (raising AccountNotFound if it doesn't resolve for this user), omitting it rebuilds every
    account this user owns. `mappings` is needed here for exactly one thing --
    canonical_ticker itself is already resolved on position_snapshots -- resolving each
    DIVIDEND transaction's instrument to the same canonical_ticker its BUY/SELL rows resolved
    to, via the same mappings.resolve rebuild_positions already uses. A DIVIDEND row that
    doesn't resolve -- including a cash-only row with no instrument attached at all, which
    validate() permits and mappings.resolve can't be called on -- is silently excluded from
    dividends_received_eur, the same sharp edge already documented for positions (an instrument
    split across a mapped and an unmapped identifier kind for one broker) -- it does not block
    the pair, since the ticker may still be fully rebuildable from its BUY/SELL rows.

    A ticker data-store has never ingested, or has no computed returns for (`get_ticker_info`),
    or that has no position_snapshots rows left by the time they're read here (list_tickers and
    the snapshot read are two separate queries, so a concurrent rebuild-positions run can empty
    one between them), blocks only that (account, ticker) pair -- reported in `blocked`, never a
    silent skip, same "never a silent skip" contract rebuild_positions established for unmapped
    instruments. A `DataStoreApiError` (or any other failure) fetching or saving one pair is
    caught, logged, and reported in `failed_pairs` rather than aborting every other account/ticker
    still left to process -- deliberately broader than rebuild_positions's own per-pair catch,
    which only wraps driver-level exceptions: this is the first rebuild flow with an HTTP
    dependency, and a data-store call failing for one ticker must not abort the run any more than
    a bad database write would.

    The rows per pair are bounded, not open-ended (docs/architecture.md's ReturnSnapshot note):
    prices are fetched from the position's first stored snapshot (always its opening date) to
    today, and `compute_returns` ends a closed position on its zero row, the first price date on
    or after its closing date. It never invents a date outside what data-store's price series
    actually returns. A position opened after today (a mistyped date) has no window, so nothing is
    fetched and its rows are cleared.
    """
    if account_label is not None:
        accounts = [_resolve_account(conn, user_id=user_id, account_label=account_label)]
    else:
        accounts = accounts_repository.list_by_user(conn, user_id)

    dividend_txns_by_account = transactions_repository.list_by_accounts(
        conn, [account.id for account in accounts], transaction_types=_DIVIDEND_TYPES
    )

    blocked: list[tuple[str, str]] = []
    failed_pairs: list[tuple[str, str, str]] = []
    snapshots_saved = 0
    tickers_rebuilt = 0
    tickers_removed = 0
    ticker_info_cache: dict[str, TickerInfo] = {}

    for account in accounts:
        dividends_by_ticker: dict[str, list[DividendEvent]] = {}
        for txn in dividend_txns_by_account.get(account.id, []):
            if txn.instrument_identifier_kind is None:
                # A cash-only DIVIDEND row (validate() allows both instrument fields to be
                # None) has no instrument to resolve -- treated the same as an unresolvable
                # one, not passed to mappings.resolve, which raises TickerMappingError for any
                # kind other than "ISIN"/"SYMBOL"/"TICKER" rather than returning None for it.
                continue
            ticker = mappings.resolve(
                txn.instrument_identifier_kind, txn.instrument_identifier, broker=account.broker
            )
            if ticker is None:
                continue
            dividends_by_ticker.setdefault(ticker, []).append(
                DividendEvent(
                    date=txn.trade_datetime.astimezone(UTC).date(), eur_amount=txn.eur_amount
                )
            )

        position_tickers = positions_repository.list_tickers(conn, account.id)
        for ticker in position_tickers:
            if ticker not in ticker_info_cache:
                try:
                    ticker_info_cache[ticker] = datastore_client.get_ticker_info(ticker)
                except Exception as exc:
                    failed_pairs.append((account.account_label, ticker, str(exc)))
                    logger.error(
                        "rebuild-returns: account %r ticker %s -- failed to check data-store "
                        "for ticker info -- %s",
                        account.account_label,
                        ticker,
                        exc,
                        exc_info=True,
                    )
                    continue

            ticker_info = ticker_info_cache[ticker]
            if not ticker_info.exists or not ticker_info.has_returns:
                blocked.append((account.account_label, ticker))
                logger.warning(
                    "rebuild-returns: ticker %s has no computed returns in data-store -- check "
                    "it's tracked and calculate-returns has run for it.",
                    ticker,
                )
                continue

            position_snapshots = positions_repository.list_snapshots(
                conn, account_id=account.id, canonical_ticker=ticker
            )
            if not position_snapshots:
                # list_tickers and list_snapshots are two separate reads of the same table --
                # a ticker can lose its rows between them (e.g. a concurrent rebuild-positions
                # run). Reported in `blocked`, same as an untracked ticker, never a silent skip.
                blocked.append((account.account_label, ticker))
                logger.warning(
                    "rebuild-returns: account %r ticker %s -- no position snapshots found "
                    "(rebuild-positions may not have run yet, or ran concurrently) -- skipping.",
                    account.account_label,
                    ticker,
                )
                continue

            # To today even when the position is closed: its zero row is the first price date
            # on or after the closing date, which may be after it. compute_returns stops there.
            start = position_snapshots[0].as_of_date
            end = date.today()

            try:
                if start > end:
                    # data-store answers 400 to a window that starts after it ends. Failing here
                    # would keep the rows from before the date was edited.
                    logger.warning(
                        "rebuild-returns: account %r ticker %s -- position opens on %s, after "
                        "today -- no return rows to compute.",
                        account.account_label,
                        ticker,
                        start,
                    )
                    return_snapshots = []
                else:
                    prices = datastore_client.get_price_series(ticker, start, end)
                    currencies = {s.native_currency for s in position_snapshots} - {"EUR"}
                    fx_rates = {
                        currency: datastore_client.get_fx_rate_series("EUR", currency, start, end)
                        for currency in currencies
                    }
                    return_snapshots = compute_returns(
                        account.id,
                        ticker,
                        position_snapshots,
                        prices,
                        fx_rates,
                        dividends_by_ticker.get(ticker, []),
                    )
                with transaction(conn):
                    saved = returns_repository.replace_snapshots(
                        conn,
                        account_id=account.id,
                        canonical_ticker=ticker,
                        snapshots=return_snapshots,
                    )
            except Exception as exc:
                failed_pairs.append((account.account_label, ticker, str(exc)))
                logger.error(
                    "rebuild-returns: account %r ticker %s -- failed to compute/save return "
                    "snapshots -- %s",
                    account.account_label,
                    ticker,
                    exc,
                    exc_info=True,
                )
                continue

            snapshots_saved += saved
            tickers_rebuilt += 1
            logger.info(
                "rebuild-returns: account %r ticker %s -- %d return snapshot(s) saved.",
                account.account_label,
                ticker,
                saved,
            )

        # Return rows for a ticker with no position snapshots left (its only BUY deleted, or its
        # mapping re-pointed and the positions rebuild pruned it) back nothing any more. A
        # blocked ticker still has position snapshots, so it's never pruned here: "blocked means
        # don't touch" carries over from rebuild_positions without a check of its own.
        stale_tickers = set(returns_repository.list_tickers(conn, account.id)) - set(
            position_tickers
        )
        for ticker in sorted(stale_tickers):
            try:
                with transaction(conn):
                    returns_repository.delete_snapshots(
                        conn, account_id=account.id, canonical_ticker=ticker
                    )
            except Exception as exc:
                failed_pairs.append((account.account_label, ticker, str(exc)))
                logger.error(
                    "rebuild-returns: account %r ticker %s -- failed to remove stale return "
                    "snapshots -- %s",
                    account.account_label,
                    ticker,
                    exc,
                    exc_info=True,
                )
                continue
            tickers_removed += 1
            logger.info(
                "rebuild-returns: account %r ticker %s -- stale return snapshot(s) removed.",
                account.account_label,
                ticker,
            )

    return ReturnsRebuildOutcome(
        snapshots_saved=snapshots_saved,
        tickers_rebuilt=tickers_rebuilt,
        blocked=sorted(set(blocked)),
        failed_pairs=failed_pairs,
        tickers_removed=tickers_removed,
    )
