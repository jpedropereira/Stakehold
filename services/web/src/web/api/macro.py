"""GET /macro: US and euro-area snapshot tiles (MC-7), and growth and inflation trends (MC-3).

The one page that calls data-store directly: macro series are reference data that belong to no
user, so there's nothing for portfolio to scope (docs/architecture.md, "Talks to"). The
series are fetched whole and at once; the charts' region and range switches work in the browser
over that one payload (docs/macro-ui.md). macro_view.py decides what the page shows.
"""

import asyncio
import logging
from datetime import date

from fastapi import APIRouter, Depends, Request, Response
from web.api.csrf import ensure_csrf_cookie
from web.api.deps import get_datastore_client, get_settings, get_templates, require_user
from web.api.routes import _render
from web.auth_client.base import AuthUser
from web.datastore_client.base import DataStoreClient, MacroSeries
from web.datastore_client.errors import DataStoreClientError, MacroSeriesNotFound
from web.macro_view import SERIES_KEYS, MacroPage, SeriesKey, build_macro_page
from web.settings import Settings

logger = logging.getLogger(__name__)

router = APIRouter()

# Before any series begins, so a request returns the whole of each one without first asking
# data-store's catalogue for its first date.
_EARLIEST = date(1900, 1, 1)


async def _fetch(client: DataStoreClient, key: SeriesKey, end: date):
    """The series, or the client error its call raised, so one failure leaves the others."""
    try:
        return await client.get_macro_series(
            source=key.source, code=key.code, region=key.region, start=_EARLIEST, end=end
        )
    except DataStoreClientError as exc:
        return exc


def _log_result(key: SeriesKey, result) -> str:
    """Logs one series' outcome and returns its kind for the summary."""
    name = f"{key.source}/{key.code}/{key.region}"
    if isinstance(result, MacroSeries) and result.points:
        logger.info("macro: %s: %d point(s).", name, len(result.points))
        return "points"
    if isinstance(result, MacroSeries):
        logger.info("macro: %s: no points stored.", name)
        return "none"
    if isinstance(result, MacroSeriesNotFound):
        logger.info("macro: %s: no stored series.", name)
        return "none"
    logger.warning("macro: %s: failed (%s).", name, result)
    return "failed"


@router.get("/macro")
async def macro(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    templates=Depends(get_templates),
    user: AuthUser = Depends(require_user),
    datastore_client: DataStoreClient = Depends(get_datastore_client),
):
    csrf_token = ensure_csrf_cookie(request, response, cookie_secure=settings.cookie_secure)
    if not datastore_client.configured:
        logger.info("macro: data-store not configured, nothing fetched.")
        page = MacroPage(not_configured=True, charts=())
    else:
        logger.info("macro: fetching %d series.", len(SERIES_KEYS))
        end = date.today()
        fetched = await asyncio.gather(*(_fetch(datastore_client, k, end) for k in SERIES_KEYS))
        results = dict(zip(SERIES_KEYS, fetched))
        kinds = [_log_result(key, result) for key, result in results.items()]
        logger.info(
            "macro: %d series with points, %d with none, %d failed.",
            kinds.count("points"),
            kinds.count("none"),
            kinds.count("failed"),
        )
        page = build_macro_page(results)
    return _render(
        request,
        response,
        templates,
        "macro.html",
        {"user": user, "csrf_token": csrf_token, "nav_active": "macro", "page": page},
    )
