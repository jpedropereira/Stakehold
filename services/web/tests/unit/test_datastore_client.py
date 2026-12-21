"""HttpDataStoreClient (MC-3): web's one direct call to data-store,
GET /macro/series/{source}/{code}. The JSON is written out in the shape data-store's MacroSeries
model serves: values are Decimal, which pydantic sends as a string."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from web.datastore_client.base import MacroPoint, MacroSeries
from web.datastore_client.errors import (
    DataStoreNotConfigured,
    DataStoreUnavailable,
    MacroSeriesNotFound,
)
from web.datastore_client.http_client import HttpDataStoreClient
from web.datastore_client.unconfigured import UnconfiguredDataStoreClient

pytestmark = pytest.mark.anyio

INTERNAL_SECRET = "test-secret"  # pragma: allowlist secret


def _client(handler) -> HttpDataStoreClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(base_url="http://data-store.internal", transport=transport)
    return HttpDataStoreClient(http_client, INTERNAL_SECRET)


def _body(**changes):
    return {
        "source": "fred",
        "code": "CPIAUCSL",
        "region": "US",
        "category": "inflation",
        "measure": "yoy_pct",
        "frequency": "monthly",
        "unit": "percent",
        "first_date": "1948-01-01",
        "last_date": "2026-10-01",
        "points": [
            {"date": "2026-09-01", "value": "2.9"},
            {"date": "2026-10-01", "value": "3.1"},
        ],
        **changes,
    }


async def _get(client, **overrides):
    kwargs = {
        "source": "fred",
        "code": "CPIAUCSL",
        "region": "US",
        "start": date(1900, 1, 1),
        "end": date(2026, 12, 20),
        **overrides,
    }
    return await client.get_macro_series(**kwargs)


async def test_sends_the_bearer_secret_and_the_series_query():
    seen = {}

    def handler(request):
        seen["request"] = request
        return httpx.Response(200, json=_body())

    await _get(_client(handler))

    request = seen["request"]
    assert request.headers["Authorization"] == f"Bearer {INTERNAL_SECRET}"
    assert "X-Internal-Secret" not in request.headers
    assert request.url.path == "/macro/series/fred/CPIAUCSL"
    assert dict(request.url.params) == {
        "region": "US",
        "start": "1900-01-01",
        "end": "2026-12-20",
    }


async def test_quotes_path_segments():
    seen = {}

    def handler(request):
        seen["path"] = request.url.raw_path
        return httpx.Response(200, json=_body())

    await _get(_client(handler), code="a/b")

    assert seen["path"].startswith(b"/macro/series/fred/a%2Fb")


async def test_parses_a_series_with_points():
    series = await _get(_client(lambda request: httpx.Response(200, json=_body())))

    assert series == MacroSeries(
        source="fred",
        code="CPIAUCSL",
        region="US",
        category="inflation",
        measure="yoy_pct",
        frequency="monthly",
        unit="percent",
        first_date=date(1948, 1, 1),
        last_date=date(2026, 10, 1),
        points=(
            MacroPoint(date(2026, 9, 1), Decimal("2.9")),
            MacroPoint(date(2026, 10, 1), Decimal("3.1")),
        ),
    )


async def test_accepts_a_value_sent_as_a_json_number():
    body = _body(points=[{"date": "2026-10-01", "value": 3.1}])

    series = await _get(_client(lambda request: httpx.Response(200, json=body)))

    assert series.points == (MacroPoint(date(2026, 10, 1), Decimal("3.1")),)


async def test_an_empty_range_is_a_series_with_no_points():
    body = _body(points=[])

    series = await _get(_client(lambda request: httpx.Response(200, json=body)))

    assert series.points == ()
    assert series.last_date == date(2026, 10, 1)


async def test_a_404_is_series_not_found():
    def handler(request):
        return httpx.Response(404, json={"detail": "macro series not found: fred/X/US"})

    with pytest.raises(MacroSeriesNotFound):
        await _get(_client(handler))


@pytest.mark.parametrize("status", [400, 401, 422, 500, 503])
async def test_any_other_status_is_unavailable(status):
    def handler(request):
        return httpx.Response(status, json={"detail": "nope"})

    with pytest.raises(DataStoreUnavailable):
        await _get(_client(handler))


async def test_a_transport_error_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(DataStoreUnavailable):
        await _get(_client(handler))


async def test_a_body_that_is_not_json_is_unavailable():
    with pytest.raises(DataStoreUnavailable):
        await _get(_client(lambda request: httpx.Response(200, text="<html>")))


@pytest.mark.parametrize(
    "body",
    [
        {"points": []},
        _body(points=[{"date": "2026-10-01"}]),
        _body(points=[{"date": "not-a-date", "value": "1"}]),
        _body(points=[{"date": "2026-10-01", "value": True}]),
        _body(points=[{"date": "2026-10-01", "value": "abc"}]),
        _body(points=[{"date": "2026-10-01", "value": None}]),
        _body(points="nope"),
        [],
    ],
)
async def test_a_malformed_body_is_unavailable(body):
    with pytest.raises(DataStoreUnavailable):
        await _get(_client(lambda request: httpx.Response(200, json=body)))


async def test_the_unconfigured_client_says_so():
    client = UnconfiguredDataStoreClient()

    assert client.configured is False
    with pytest.raises(DataStoreNotConfigured):
        await _get(client)


async def test_the_http_client_is_configured():
    assert _client(lambda request: httpx.Response(200, json=_body())).configured is True
