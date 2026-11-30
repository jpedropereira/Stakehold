"""GET /transactions: an account's transaction log, newest first (UI-8), filtered by date range,
type and ticker and paged 50 rows at a time (TA-3).

On its own router, like deletion.py, because routes.py is close to the repo's 64KB file limit.
It renders through routes.py's helpers, so a cookie set earlier in the request (the CSRF cookie,
a renewed session) still reaches the response.

portfolio filters, orders and pages; web only reads the query and builds the links. Paging is
Newer / Older with no total: web asks for one row more than a page shows, and that extra row is
what says an older page exists. The filters and the page are the URL (a GET form), so a filtered
page can be bookmarked or reloaded and needs no JS.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response
from web.api.csrf import ensure_csrf_cookie
from web.api.deps import get_portfolio_client, get_settings, get_templates, require_user
from web.api.routes import (
    _TRANSACTION_TYPES,
    _TRANSACTIONS_UNAVAILABLE,
    _account_header_context,
    _account_page_context,
    _query_int,
    _render,
    _render_account_not_found,
    _write_outcome,
)
from web.auth_client.base import AuthUser
from web.portfolio_client.base import PortfolioClient
from web.portfolio_client.errors import AccountNotFound, PortfolioClientError
from web.settings import Settings
from web.ticker_names import load_names

logger = logging.getLogger(__name__)

router = APIRouter()

PAGE_SIZE = 50


@dataclass(frozen=True)
class LogFilters:
    """What the filter form asked for. `values` is each field as typed, to refill the form;
    the parsed fields are what portfolio is sent. `errors` maps a field to what is wrong with
    it: with any error, nothing is listed."""

    values: dict[str, str]
    date_from: date | None = None
    date_to: date | None = None
    transaction_type: str | None = None
    ticker: str | None = None
    errors: dict[str, str] | None = None

    @property
    def active(self) -> bool:
        return any((self.date_from, self.date_to, self.transaction_type, self.ticker))

    def params(self) -> list[tuple[str, str]]:
        """The filters that are set, as query parameters, for links that keep them."""
        return [(name, value) for name, value in self.values.items() if value]


def _parse_date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def parse_filters(request: Request) -> LogFilters:
    values = {
        name: request.query_params.get(name, "").strip()
        for name in ("from", "to", "type", "ticker")
    }
    errors: dict[str, str] = {}
    dates: dict[str, date | None] = {}
    for name, label in (("from", "From"), ("to", "To")):
        raw = values[name]
        dates[name] = _parse_date(raw) if raw else None
        if raw and dates[name] is None:
            errors[name] = f"{label} isn't a date. Use the date picker, or type it as YYYY-MM-DD."
    if dates["from"] and dates["to"] and dates["from"] > dates["to"]:
        errors["from"] = "From must be on or before To."
    if values["type"] and values["type"] not in _TRANSACTION_TYPES:
        errors["type"] = "Type must be one of the listed types."
    return LogFilters(
        values=values,
        date_from=dates["from"],
        date_to=dates["to"],
        transaction_type=values["type"] or None,
        ticker=values["ticker"] or None,
        errors=errors or None,
    )


def _log_url(account_label: str, filters: LogFilters, page: int = 1) -> str:
    params = [("account", account_label), *filters.params()]
    if page > 1:
        params.append(("page", str(page)))
    return "/transactions?" + urlencode(params)


@router.get("/transactions")
async def transactions_page(
    request: Request,
    response: Response,
    account: str = Query(..., min_length=1),
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    portfolio_client: PortfolioClient = Depends(get_portfolio_client),
):
    """The account's transaction log, newest first: one page of it, filtered as the query
    says. A malformed page number reads as the first page; a malformed filter lists nothing
    and says what is wrong, because an unfiltered table must never pass for a filtered one."""
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    filters = parse_filters(request)
    page = max(_query_int(request, "page") or 1, 1)

    async def load_page():
        if filters.errors:
            return None
        return await portfolio_client.list_transactions(
            user_id=user.user_id,
            account_label=account,
            transaction_types=[filters.transaction_type] if filters.transaction_type else None,
            ticker=filters.ticker,
            date_from=filters.date_from,
            date_to=filters.date_to,
            newest_first=True,
            limit=PAGE_SIZE + 1,
            offset=(page - 1) * PAGE_SIZE,
        )

    header, transactions = await asyncio.gather(
        _account_header_context(portfolio_client, user.user_id, account),
        load_page(),
        return_exceptions=True,
    )
    if isinstance(header, BaseException):
        raise header
    if isinstance(transactions, AccountNotFound) or header["account_known"] is False:
        return _render_account_not_found(
            request, response, templates, user=user, csrf_token=csrf_token
        )
    error = None
    if isinstance(transactions, PortfolioClientError):
        # None, not []: the template must not read an outage as "no transactions yet".
        logger.exception(
            "portfolio service unavailable listing transactions.", exc_info=transactions
        )
        transactions, error = None, _TRANSACTIONS_UNAVAILABLE
    elif isinstance(transactions, BaseException):
        raise transactions
    has_older = transactions is not None and len(transactions) > PAGE_SIZE
    if transactions is not None:
        transactions = transactions[:PAGE_SIZE]
    # Only a TICKER identifier is a ticker; an ISIN or broker SYMBOL has no tracked name.
    has_tickers = any(t.instrument_identifier_kind == "TICKER" for t in transactions or ())
    return _render(
        request,
        response,
        templates,
        "transactions.html",
        {
            "user": user,
            "csrf_token": csrf_token,
            "account_label": account,
            "transactions": transactions,
            "ticker_names": await load_names(portfolio_client) if has_tickers else {},
            "error": error,
            "filters": filters,
            "transaction_types": _TRANSACTION_TYPES,
            "page": page,
            "newer_url": _log_url(account, filters, page - 1) if page > 1 else None,
            "older_url": _log_url(account, filters, page + 1) if has_older else None,
            "first_page_url": _log_url(account, filters),
            "clear_url": "/transactions?" + urlencode([("account", account)]),
            # Set by deletion.py's redirect after a delete: 1 if it deleted the row, 0 if the
            # row was already gone.
            "deleted": _query_int(request, "deleted"),
            # Set by editing.py's redirect after an edit: "1" saved, "0" nothing changed,
            # "gone" the row wasn't there. Anything else shows nothing.
            "edited": request.query_params.get("edited"),
            "outcome": _write_outcome(request),
            **_account_page_context("transactions"),
            **header,
        },
    )
