"""The real DataStoreClient, calling data-store's read API (MC-3)."""

from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

import httpx
from web.datastore_client.base import MacroPoint, MacroSeries
from web.datastore_client.errors import DataStoreUnavailable, MacroSeriesNotFound


def _decimal(value) -> Decimal:
    """data-store's Decimal fields arrive as JSON strings; a number is accepted too. A bool is an
    int to Python and would read as 1, so it's refused, as are null and non-finite values."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise TypeError(f"{value!r} is not a number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{value!r} is not a number") from exc
    if not result.is_finite():
        raise ValueError(f"{value!r} is not a finite number")
    return result


def _str(body: dict, key: str) -> str:
    value = body[key]
    if not isinstance(value, str):
        raise TypeError(f"{key} is not a string")
    return value


def _macro_series(body) -> MacroSeries:
    if not isinstance(body, dict):
        raise TypeError("the response is not an object")
    points = body["points"]
    if not isinstance(points, list):
        raise TypeError("points is not a list")
    return MacroSeries(
        source=_str(body, "source"),
        code=_str(body, "code"),
        region=_str(body, "region"),
        category=_str(body, "category"),
        measure=_str(body, "measure"),
        frequency=_str(body, "frequency"),
        unit=_str(body, "unit"),
        first_date=date.fromisoformat(body["first_date"]),
        last_date=date.fromisoformat(body["last_date"]),
        points=tuple(
            MacroPoint(date=date.fromisoformat(p["date"]), value=_decimal(p["value"]))
            for p in points
        ),
    )


class HttpDataStoreClient:
    """Calls data-store over HTTP. Every call sends `Authorization: Bearer <secret>`: data-store's
    own scheme (data-store/docs/read-api.md, "Security"), not the X-Internal-Secret header auth,
    portfolio and agent take. The secret is data-store's INTERNAL_API_SECRET. No browser session
    is involved, so the shared httpx.AsyncClient has nothing per-visitor to leak."""

    configured = True

    def __init__(self, client: httpx.AsyncClient, internal_secret: str):
        self._client = client
        self._internal_secret = internal_secret

    async def _get(self, path: str, params: dict) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._internal_secret}"}
        try:
            return await self._client.get(path, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise DataStoreUnavailable(str(exc)) from exc

    async def get_macro_series(
        self, *, source: str, code: str, region: str, start: date, end: date
    ) -> MacroSeries:
        path = f"/macro/series/{quote(source, safe='')}/{quote(code, safe='')}"
        params = {"region": region, "start": start.isoformat(), "end": end.isoformat()}
        response = await self._get(path, params)
        if response.status_code == 404:
            raise MacroSeriesNotFound(f"{source}/{code}/{region}")
        if response.status_code != 200:
            raise DataStoreUnavailable(f"unexpected data-store response {response.status_code}")
        try:
            return _macro_series(response.json())
        except (KeyError, TypeError, ValueError) as exc:
            raise DataStoreUnavailable(f"malformed data-store response: {exc}") from exc
