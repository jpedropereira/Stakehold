"""The portfolio API's routes: argument parsing plus a call into jobs.py, the same shape
cli.py has for every command. Nothing here touches SQL, pipeline.py, or a repository directly.

account_label is always a query parameter or a request-body field, never a path segment --
labels are user-chosen free text up to 100 chars and may contain '/', which no amount of
path-segment escaping survives cleanly through a proxy. user_id is likewise explicit, matching
cli.py's --user.

Two routers, one per credential (api/security.py). `router` takes web's internal secret only,
and user_id is trusted as sent: the secret proves a legitimate internal caller, not a specific
user. `delegated_read_router` holds the read routes available to Pedro, and also takes agent's
delegated token. There user_id comes from resolve_user_id, which takes it from the token's `sub`.
A route moves to it only by a decision recorded in docs/architecture.md's "Inbound
authentication"; test_delegated_tokens.py pins the set.
"""

import logging
import os
import tempfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
)
from fastapi import Path as PathParam
from fastapi import Query, Request, Response, UploadFile, status
from portfolio import jobs, risk_jobs, saved_lab_jobs
from portfolio.api.models import (
    AccountCreateRequest,
    AccountDeleteResponse,
    AccountRenameRequest,
    AccountRenameResponse,
    AccountResponse,
    AccountUnmappedInstrumentResponse,
    AccountWriteResponse,
    BacktestRequest,
    BacktestResponse,
    BrokerResponse,
    ContributionsResponse,
    ExAnteRiskRequest,
    ExAnteRiskResponse,
    ExPostRiskResponse,
    HoldingsMixResponse,
    HoldingsResponse,
    LookThroughRequest,
    LookThroughResponse,
    PortfolioReturnsResponse,
    PortfolioTwrResponse,
    PositionResponse,
    RankingRequest,
    RankingResponse,
    RebuildPositionsResponse,
    RebuildRequest,
    RebuildReturnsResponse,
    ReturnResponse,
    SavedLabDeleteResponse,
    SavedLabResponse,
    SavedLabSaveRequest,
    SavedLabSaveResponse,
    TickerLookupResponse,
    TickerMappingResponse,
    TickerMappingSetRequest,
    TickerMappingWriteResponse,
    TrackedTickerAddRequest,
    TrackedTickerAddResponse,
    TrackedTickerResponse,
    TrackedTickerUpdateRequest,
    TransactionCreateRequest,
    TransactionDeleteResponse,
    TransactionResponse,
    TransactionsWriteResponse,
    TransactionUpdateRequest,
    TransactionUpdateResponse,
    UnmappedInstrumentAnyBrokerResponse,
    WhatIfRequest,
    WhatIfResponse,
)
from portfolio.api.security import (
    authenticate_reader,
    get_settings,
    require_internal_secret,
    resolve_user_id,
)
from portfolio.benchmark.base import DEFAULT_BENCHMARK
from portfolio.risk.what_if import PRO_RATA, Funding
from portfolio.run_result import STATUS_OK
from portfolio.settings import Settings
from portfolio.transactions.base import TRANSACTION_TYPES, TransactionQuery
from shared.db.connection import get_connection
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

# Unauthenticated on purpose -- a liveness/readiness probe must work before any secret is
# provisioned, and before a caller could send one. Every other route depends on
# require_internal_secret or authenticate_reader via one of the routers below.
health_router = APIRouter()
router = APIRouter(dependencies=[Depends(require_internal_secret)])
# Never a write route: agent has no write path into portfolio (agent/docs/architecture.md).
delegated_read_router = APIRouter(dependencies=[Depends(authenticate_reader)])

# Cheap enough to run on every healthcheck tick: to_regclass is a catalogue lookup, not a scan,
# and returns NULL rather than erroring for a table that doesn't exist. Unqualified table names
# rely on the connecting role's own schema being first on its search_path -- see
# shared.db.roles.ensure_role_and_schema's docstring.
_SCHEMA_PROBE = (
    "SELECT to_regclass('accounts'), to_regclass('transactions'), "
    "to_regclass('position_snapshots'), to_regclass('return_snapshots'), "
    "to_regclass('ticker_mappings')"
)

# Generous for a broker CSV/XLSX export, small enough to bound memory -- the whole file is
# streamed to disk in chunks, never held in memory at once, but the temp file itself is not
# unbounded.
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# The most transactions one GET /transactions page may ask for. web asks for 51 (a page of 50,
# plus one to tell whether an older page exists); the cap only stops a caller asking for a
# page so large it defeats the point of paging.
_MAX_TRANSACTIONS_PAGE = 500


@health_router.get("/health")
def health(request: Request, response: Response) -> dict[str, str]:
    """Reports unhealthy unless the database is reachable *and* the schema has been applied --
    a liveness-only check would let the container report ready before `portfolio db init` has
    run, while every real endpoint 500s on a missing relation. Matches auth's own /health."""
    settings = request.app.state.settings
    try:
        conn = get_connection(settings.database_url)
        try:
            with conn.cursor() as cur:
                cur.execute(_SCHEMA_PROBE)
                row = cur.fetchone()
        finally:
            conn.close()
    except Exception:
        logger.exception("health: database unreachable.")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "database_unreachable"}

    if row is None or any(table is None for table in row):
        logger.error("health: schema not applied -- run `portfolio db init`.")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "schema_missing"}

    return {"status": "ok"}


def _write_status_code(result: dict) -> int:
    """201 for a genuine write, 200 otherwise. Every write route uses this: for
    create/add/import, "otherwise" only ever means `nothing_to_do` -- those jobs can no longer
    return `partial` themselves, since jobs.py lets a domain error propagate instead of catching
    it (see docs/flows.md's "HTTP API" section), and a domain error reaches this API as an
    exception, mapped to its own status code by app.py's handlers, not through this dict. For the
    two rebuild routes, "otherwise" can also mean a genuine `partial` -- a real half-succeeded
    run, still reported as 200 with the blocked/failed detail in the body, not as an error."""
    return status.HTTP_201_CREATED if result["status"] == STATUS_OK else status.HTTP_200_OK


async def _save_upload_to_tempfile(file: UploadFile) -> Path:
    """Streams an uploaded file to a temp path under _MAX_UPLOAD_BYTES, never holding the whole
    body in memory. The caller is responsible for deleting the returned path -- see the two
    import routes' `finally` blocks. Raises HTTPException(413) and cleans up its own partial
    file if the cap is exceeded; a caller-supplied server-side path is deliberately not offered
    as an alternative -- that would be an arbitrary-file-read primitive behind a shared secret.
    """
    suffix = Path(file.filename).suffix if file.filename else ""
    fd, raw_path = tempfile.mkstemp(suffix=suffix)
    path = Path(raw_path)
    try:
        written = 0
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > _MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        "file exceeds the upload size limit",
                    )
                out.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


# --- accounts ---


@router.get("/accounts", response_model=list[AccountResponse])
def list_accounts(
    user_id: UUID = Query(...), settings: Settings = Depends(get_settings)
) -> list[dict]:
    result = jobs.run_list_accounts(user_id=user_id, settings=settings)
    return result["accounts"]


@router.post("/accounts", response_model=AccountWriteResponse)
def create_account(
    body: AccountCreateRequest, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    result = jobs.run_add_account(
        user_id=body.user_id,
        broker=body.broker,
        account_label=body.account_label,
        settings=settings,
    )
    response.status_code = _write_status_code(result)
    return result


@router.patch("/accounts", response_model=AccountRenameResponse)
def rename_account(body: AccountRenameRequest, settings: Settings = Depends(get_settings)) -> dict:
    """Renames the account; its transactions and snapshots follow, since they reference it by id.
    200 with status nothing_to_do if the label is unchanged. A blank or too-long label is a 422,
    a label another of the user's accounts has is a 409, and an unknown account, or another
    user's, is a 404, all via app.py's handlers."""
    return jobs.run_rename_account(
        user_id=body.user_id,
        account_label=body.account_label,
        new_account_label=body.new_account_label,
        settings=settings,
    )


@router.delete("/accounts", response_model=AccountDeleteResponse)
def delete_account(
    user_id: UUID = Query(...),
    account_label: str = Query(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    """Deletes the account with every transaction and snapshot recorded in it. An unknown
    account, or another user's, is a 404 via app.py's handlers."""
    return jobs.run_delete_account(user_id=user_id, account_label=account_label, settings=settings)


@router.get("/brokers", response_model=list[BrokerResponse])
def list_brokers() -> list[dict]:
    result = jobs.run_list_available_brokers()
    return result["brokers"]


@router.get("/instruments/unmapped", response_model=list[AccountUnmappedInstrumentResponse])
def list_unmapped_instruments(
    user_id: UUID = Query(...), settings: Settings = Depends(get_settings)
) -> list[dict]:
    result = jobs.run_list_unmapped_instruments(user_id=user_id, settings=settings)
    return result["unmapped_instruments"]


@router.get("/instruments/unmapped/all", response_model=list[UnmappedInstrumentAnyBrokerResponse])
def list_all_unmapped_instruments(settings: Settings = Depends(get_settings)) -> list[dict]:
    """Every user's unmapped instruments, for the admin page -- identifiers only, never whose."""
    return jobs.run_list_all_unmapped_instruments(settings=settings)["unmapped_instruments"]


@router.get("/instruments/tickers", response_model=list[str])
def list_tickers(settings: Settings = Depends(get_settings)) -> list[str]:
    """data-store's ticker list, passed through so web only ever talks to portfolio."""
    return jobs.get_tickers(settings=settings)


@router.get("/instruments/currencies", response_model=list[str])
def list_currencies(settings: Settings = Depends(get_settings)) -> list[str]:
    return jobs.get_currencies(settings=settings)


# --- tracked tickers ---
#
# Passed through to data-store, so web only ever talks to portfolio. Whether the requester is an
# admin (and so not limited) is web's call, made in `enforce_limit`; like every other route here,
# these trust a caller holding the internal secret. data-store's refusals keep their own status
# code (TickerRequestRefused), so web can tell "not found" from "over the limit".


@router.get("/instruments/tickers/{ticker}/lookup", response_model=TickerLookupResponse)
def lookup_ticker(
    ticker: str = PathParam(min_length=1, max_length=40), settings: Settings = Depends(get_settings)
) -> dict:
    return jobs.get_ticker_lookup(ticker=ticker, settings=settings)


@router.post("/instruments/tracked-tickers", response_model=TrackedTickerAddResponse)
def add_tracked_ticker(
    body: TrackedTickerAddRequest, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    result = jobs.run_add_tracked_ticker(
        ticker=body.ticker,
        requested_by=body.requested_by,
        enforce_limit=body.enforce_limit,
        settings=settings,
    )
    response.status_code = 201 if result["created"] else 200
    return result


@router.get("/instruments/tracked-tickers", response_model=list[TrackedTickerResponse])
def list_tracked_tickers(
    requested_by: UUID | None = Query(None),
    status: list[str] | None = Query(None),
    ticker: list[str] | None = Query(None),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    return jobs.get_tracked_tickers(
        requested_by=requested_by, statuses=status, tickers=ticker, settings=settings
    )


@router.patch("/instruments/tracked-tickers/{ticker}", response_model=TrackedTickerResponse)
def update_tracked_ticker(
    body: TrackedTickerUpdateRequest,
    ticker: str = PathParam(min_length=1, max_length=20),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.run_update_tracked_ticker(
        ticker=ticker, enabled=body.enabled, retry=body.retry, settings=settings
    )


# --- ticker mappings ---
#
# Global and admin-only. The admin check itself lives in web, the only caller: like every other
# route here, these trust a caller holding the internal secret -- see docs/architecture.md.
# 200 rather than _write_status_code's 201: a PUT that re-points an existing mapping, or a
# DELETE, creates nothing.


@router.get("/ticker-mappings", response_model=list[TickerMappingResponse])
def list_ticker_mappings(settings: Settings = Depends(get_settings)) -> list[dict]:
    return jobs.get_ticker_mappings(settings=settings)


@router.put("/ticker-mappings", response_model=TickerMappingWriteResponse)
def set_ticker_mapping(
    body: TickerMappingSetRequest, settings: Settings = Depends(get_settings)
) -> dict:
    return jobs.run_set_ticker_mapping(
        identifier_kind=body.identifier_kind,
        identifier=body.identifier,
        broker=body.broker,
        canonical_ticker=body.canonical_ticker,
        updated_by=body.updated_by,
        settings=settings,
    )


@router.delete("/ticker-mappings/{mapping_id}", response_model=TickerMappingWriteResponse)
def delete_ticker_mapping(
    mapping_id: int,
    updated_by: UUID = Query(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.run_delete_ticker_mapping(
        mapping_id=mapping_id, updated_by=updated_by, settings=settings
    )


# --- transactions ---


@router.get("/transactions", response_model=list[TransactionResponse])
def list_transactions(
    user_id: UUID = Query(...),
    account_label: str = Query(...),
    transaction_type: list[str] | None = Query(None),
    ticker: str | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    order: Literal["asc", "desc"] = Query("asc"),
    limit: int | None = Query(None, ge=1, le=_MAX_TRANSACTIONS_PAGE),
    offset: int = Query(0, ge=0),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    """One account's transactions. Every filter and paging option is optional: with none, the
    whole log, oldest first, as before TA-3. `transaction_type` repeats to match any of several;
    `ticker` matches the identifier as recorded, ignoring case; the dates are inclusive UTC
    days. The response stays a bare list: a caller that pages asks for one row more than it
    shows to learn whether another page follows, so no count query or envelope is needed."""
    unknown = sorted(set(transaction_type or ()) - set(TRANSACTION_TYPES))
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"transaction_type must be one of {TRANSACTION_TYPES}; got {unknown}",
        )
    if ticker is not None:
        ticker = ticker.strip()
        if not ticker:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "ticker must not be blank")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "date_from must not be after date_to"
        )
    query = TransactionQuery(
        transaction_types=tuple(transaction_type) if transaction_type else None,
        instrument_identifier=ticker,
        date_from=date_from,
        date_to=date_to,
        newest_first=order == "desc",
        limit=limit,
        offset=offset,
    )
    return jobs.get_transactions(
        user_id=user_id, account_label=account_label, query=query, settings=settings
    )


@router.post("/transactions", response_model=TransactionsWriteResponse)
def create_transaction(
    body: TransactionCreateRequest, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    result = jobs.run_add_transaction(
        user_id=body.user_id,
        account_label=body.account_label,
        broker_transaction_ref=body.broker_transaction_ref,
        transaction_type=body.transaction_type,
        trade_datetime=body.trade_datetime,
        native_amount=body.native_amount,
        native_currency=body.native_currency,
        instrument_identifier=body.instrument_identifier,
        instrument_identifier_kind=body.instrument_identifier_kind,
        quantity=body.quantity,
        price=body.price,
        fx_rate=body.fx_rate,
        fees_native=body.fees_native,
        settings=settings,
    )
    response.status_code = _write_status_code(result)
    return result


@router.put("/transactions", response_model=TransactionUpdateResponse)
def update_transaction(
    body: TransactionUpdateRequest, settings: Settings = Depends(get_settings)
) -> dict:
    """200 whether or not the edit changed anything: `status` says which. An unknown account or
    reference is a 404 via app.py's handlers."""
    return jobs.run_update_transaction(
        user_id=body.user_id,
        account_label=body.account_label,
        broker_transaction_ref=body.broker_transaction_ref,
        transaction_type=body.transaction_type,
        trade_datetime=body.trade_datetime,
        native_amount=body.native_amount,
        native_currency=body.native_currency,
        instrument_identifier=body.instrument_identifier,
        instrument_identifier_kind=body.instrument_identifier_kind,
        quantity=body.quantity,
        price=body.price,
        fx_rate=body.fx_rate,
        fees_native=body.fees_native,
        settings=settings,
    )


@router.delete("/transactions", response_model=TransactionDeleteResponse)
def delete_transaction(
    user_id: UUID = Query(...),
    account_label: str = Query(...),
    broker_transaction_ref: str = Query(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    """200, not 204: the body carries the follow-on rebuilds' statuses. An unknown account or
    reference is a 404 via app.py's handlers."""
    return jobs.run_delete_transaction(
        user_id=user_id,
        account_label=account_label,
        broker_transaction_ref=broker_transaction_ref,
        settings=settings,
    )


async def _handle_import(
    job: Callable[..., dict],
    *,
    response: Response,
    user_id: UUID,
    account_label: str,
    file: UploadFile,
    settings: Settings,
) -> dict:
    """Shared body for the two file-upload routes below -- identical except which `jobs.py`
    function does the parsing. `job` runs off the event loop (see `run_in_threadpool`'s use
    below): both `run_import_transactions`/`run_import_cashflow` do blocking DB and, for
    cashflow, blocking HTTP I/O, and every other route in this file is a plain `def`, which
    FastAPI dispatches to a threadpool automatically -- these two need it done explicitly since
    `await _save_upload_to_tempfile` forces them to be `async def`."""
    tmp_path = await _save_upload_to_tempfile(file)
    try:
        result = await run_in_threadpool(
            job, user_id=user_id, account_label=account_label, file_path=tmp_path, settings=settings
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    response.status_code = _write_status_code(result)
    return result


@router.post("/transactions/import", response_model=TransactionsWriteResponse)
async def import_transactions(
    response: Response,
    user_id: UUID = Form(...),
    account_label: str = Form(...),
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    return await _handle_import(
        jobs.run_import_transactions,
        response=response,
        user_id=user_id,
        account_label=account_label,
        file=file,
        settings=settings,
    )


@router.post("/cashflows/import", response_model=TransactionsWriteResponse)
async def import_cashflow(
    response: Response,
    user_id: UUID = Form(...),
    account_label: str = Form(...),
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    return await _handle_import(
        jobs.run_import_cashflow,
        response=response,
        user_id=user_id,
        account_label=account_label,
        file=file,
        settings=settings,
    )


# --- positions ---


@router.get("/positions", response_model=list[PositionResponse])
def list_positions(
    user_id: UUID = Query(...),
    account_label: str = Query(...),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    return jobs.get_positions(user_id=user_id, account_label=account_label, settings=settings)


@router.post("/positions/rebuild", response_model=RebuildPositionsResponse)
def rebuild_positions(
    body: RebuildRequest, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    result = jobs.run_rebuild_positions(
        user_id=body.user_id, account_label=body.account_label, settings=settings
    )
    response.status_code = _write_status_code(result)
    return result


# --- holdings ---


@delegated_read_router.get(
    "/holdings", response_model=HoldingsResponse, response_model_exclude_defaults=True
)
def list_holdings(
    group_by: Literal["ticker", "security"] = "ticker",
    user_id: UUID = Depends(resolve_user_id),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.get_holdings(user_id=user_id, settings=settings, group_by=group_by)


@delegated_read_router.get("/holdings/mix", response_model=HoldingsMixResponse)
def get_holdings_mix(
    user_id: UUID = Depends(resolve_user_id),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.get_holdings_mix(user_id=user_id, settings=settings)


# --- returns ---


@router.get("/returns", response_model=list[ReturnResponse])
def list_returns(
    user_id: UUID = Query(...),
    account_label: str = Query(...),
    ticker: str | None = Query(default=None),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    return jobs.get_returns(
        user_id=user_id,
        account_label=account_label,
        canonical_ticker=ticker,
        start=start,
        end=end,
        settings=settings,
    )


@router.get("/returns/latest", response_model=list[ReturnResponse])
def list_latest_returns(
    user_id: UUID = Query(...),
    account_label: str = Query(...),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    return jobs.get_latest_returns(user_id=user_id, account_label=account_label, settings=settings)


@delegated_read_router.get("/returns/portfolio", response_model=PortfolioReturnsResponse)
def list_portfolio_returns(
    user_id: UUID = Depends(resolve_user_id),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.get_portfolio_returns(user_id=user_id, start=start, end=end, settings=settings)


@delegated_read_router.get("/contributions", response_model=ContributionsResponse)
def get_contributions(
    user_id: UUID = Depends(resolve_user_id),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.get_contributions(user_id=user_id, settings=settings)


@delegated_read_router.get("/returns/portfolio/twr", response_model=PortfolioTwrResponse)
def get_portfolio_twr(
    user_id: UUID = Depends(resolve_user_id),
    settings: Settings = Depends(get_settings),
) -> dict:
    return jobs.get_portfolio_twr(user_id=user_id, settings=settings)


@delegated_read_router.get("/risk/ex-post", response_model=ExPostRiskResponse)
def get_ex_post_risk(
    user_id: UUID = Depends(resolve_user_id),
    benchmark: str = Query(default=DEFAULT_BENCHMARK, min_length=1, max_length=20),
    settings: Settings = Depends(get_settings),
) -> dict:
    return risk_jobs.get_ex_post_risk(user_id=user_id, benchmark=benchmark, settings=settings)


@delegated_read_router.post("/risk/ex-ante", response_model=ExAnteRiskResponse)
def get_ex_ante_risk(body: ExAnteRiskRequest, settings: Settings = Depends(get_settings)) -> dict:
    """A POST because the mix is a structured body, as for a backtest: nothing is stored, so it
    answers 200. The mix holds no user data, so there is no user_id; web builds it from the
    holdings. An asset data-store can't serve is reported in `statuses`, not as an error."""
    return risk_jobs.get_ex_ante_risk(
        assets=[(asset.ticker, asset.weight) for asset in body.assets],
        window=body.window,
        benchmark=body.benchmark,
        currency=body.currency,
        exclude=body.exclude,
        rolling_pair=(
            None
            if body.rolling_correlation is None
            else (body.rolling_correlation.a, body.rolling_correlation.b)
        ),
        settings=settings,
    )


@router.post("/risk/what-if", response_model=WhatIfResponse)
def get_what_if(body: WhatIfRequest, settings: Settings = Depends(get_settings)) -> dict:
    """A candidate added to the mix, before and after (RK-19). A POST, no user_id and a 200 for
    the same reasons as ex-ante: a candidate or holding data-store can't serve is reported in
    the response, not as an error."""
    return risk_jobs.get_what_if(
        assets=[(asset.ticker, asset.weight) for asset in body.assets],
        candidate=body.candidate.ticker,
        weight=body.candidate.weight,
        funding=PRO_RATA if body.replaced is None else Funding.replace(body.replaced),
        window=body.window,
        exclude=body.exclude,
        settings=settings,
    )


@router.post("/risk/what-if/ranking", response_model=RankingResponse)
def get_ranking(body: RankingRequest, settings: Settings = Depends(get_settings)) -> dict:
    """Every tracked ticker outside the mix, scored as a what-if candidate at one weight
    (RK-29). A POST, no user_id and a 200 for the same reasons as the what-if."""
    return risk_jobs.get_ranking(
        assets=[(asset.ticker, asset.weight) for asset in body.assets],
        weight=body.weight,
        window=body.window,
        exclude=body.exclude,
        rank_by=body.rank_by,
        settings=settings,
    )


@delegated_read_router.post("/risk/look-through", response_model=LookThroughResponse)
def get_look_through(body: LookThroughRequest, settings: Settings = Depends(get_settings)) -> dict:
    """Concentration by look-through (RK-22). A POST for the same reason as ex-ante: the mix is a
    structured body, nothing is stored, and web builds the mix from the holdings."""
    return risk_jobs.get_look_through(
        assets=[(asset.ticker, asset.weight) for asset in body.assets], settings=settings
    )


@router.post("/returns/rebuild", response_model=RebuildReturnsResponse)
def rebuild_returns(
    body: RebuildRequest, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    result = jobs.run_rebuild_returns(
        user_id=body.user_id, account_label=body.account_label, settings=settings
    )
    response.status_code = _write_status_code(result)
    return result


# --- labs ---


@delegated_read_router.post("/labs/backtest", response_model=BacktestResponse)
def backtest(body: BacktestRequest, settings: Settings = Depends(get_settings)) -> dict:
    """A POST because the mix is a structured body, not because anything changes: nothing is
    stored, so it answers 200, never _write_status_code's 201. The mix holds no user data, so
    there is no user_id; either credential only authenticates the caller. An asset
    data-store can't serve is reported in `statuses`, not as an error status."""
    return jobs.get_backtest(
        assets=[(asset.ticker, asset.weight) for asset in body.assets],
        period=body.period,
        benchmark=body.benchmark,
        rebalance=body.rebalance,
        settings=settings,
    )


# --- saved labs (LF-1) ---


@router.get("/labs/saved", response_model=list[SavedLabResponse])
def list_saved_labs(
    user_id: UUID = Query(...), settings: Settings = Depends(get_settings)
) -> list[dict]:
    return saved_lab_jobs.run_list_saved_labs(user_id=user_id, settings=settings)["labs"]


@router.post("/labs/saved", response_model=SavedLabSaveResponse)
def save_lab(
    body: SavedLabSaveRequest, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    """201 for a new lab, 200 for a replaced one. A taken name without `replace` is a 409, and
    a lab that breaks a rule a 422, both via app.py's handler with a message for the user."""
    result = saved_lab_jobs.run_save_lab(
        user_id=body.user_id,
        name=body.name,
        assets=[(asset.ticker, asset.weight) for asset in body.assets],
        replace=body.replace,
        settings=settings,
    )
    created = bool(result["labs_created"])
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return {
        "status": result["status"],
        "name": result["name"],
        "created": created,
        "assets_saved": result["rows_saved"],
    }


@router.delete("/labs/saved", response_model=SavedLabDeleteResponse)
def delete_saved_lab(
    user_id: UUID = Query(...),
    name: str = Query(...),
    settings: Settings = Depends(get_settings),
) -> dict:
    """The name is a query parameter, like DELETE /accounts' label: it's the user's handle for
    the lab. An unknown name, or another user's, is a 404 via app.py's handler."""
    return saved_lab_jobs.run_delete_saved_lab(user_id=user_id, name=name, settings=settings)
