import json
import logging
from datetime import date
from decimal import Decimal

import httpx
import pytest
from agent.clients.http import HttpPortfolioClient, portfolio_http_client
from agent.clients.portfolio import (
    PortfolioBadResponse,
    PortfolioRejected,
    PortfolioUnavailable,
    Rebalance,
    StandardWindow,
)
from pydantic import SecretStr

pytestmark = pytest.mark.anyio

TOKEN = "SENTINEL-TOKEN-HEADER.SENTINEL-TOKEN-PAYLOAD.SENTINEL-TOKEN-SIGNATURE"


def _client(handler) -> HttpPortfolioClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(base_url="http://portfolio.internal", transport=transport)
    return HttpPortfolioClient(http_client)


def _serving(payload, captured: list[httpx.Request] | None = None, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(status, json=payload)

    return handler


async def test_holdings_are_read_with_the_bearer_token_and_no_user_id(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.holdings(), captured))

    holdings = await client.get_holdings(SecretStr(TOKEN))

    (request,) = captured
    assert request.method == "GET"
    assert request.url.path == "/holdings"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert "x-internal-secret" not in request.headers
    assert dict(request.url.params) == {}
    assert holdings.holdings[0].canonical_ticker == "VWCE.DE"
    assert holdings.holdings[0].market_value_eur == Decimal("1200.00")
    assert holdings.holdings[0].accounts[0].account_label == "Main broker"
    assert holdings.totals is not None and holdings.totals.total_return_pct == Decimal("0.2123")


async def test_portfolio_returns_send_start_and_end_when_given(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.returns(), captured))

    returns = await client.get_portfolio_returns(
        SecretStr(TOKEN), start=date(2026, 1, 1), end=date(2026, 3, 1)
    )

    (request,) = captured
    assert request.url.path == "/returns/portfolio"
    assert dict(request.url.params) == {"start": "2026-01-01", "end": "2026-03-01"}
    assert [p.price_date for p in returns.series][0] == date(2026, 1, 2)


async def test_portfolio_returns_leave_out_dates_that_are_not_given(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.returns(), captured))

    await client.get_portfolio_returns(SecretStr(TOKEN), start=None, end=None)

    assert dict(captured[0].url.params) == {}


async def test_twr_is_read_from_its_route(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.twr(excluded=[payloads.excluded()]), captured))

    twr = await client.get_portfolio_twr(SecretStr(TOKEN))

    assert captured[0].url.path == "/returns/portfolio/twr"
    assert twr.base_date == date(2026, 1, 2)
    assert twr.excluded[0].status == "not_tracked"


async def test_ex_post_risk_uses_portfolios_default_benchmark(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.ex_post(), captured))

    risk = await client.get_ex_post_risk(SecretStr(TOKEN))

    assert captured[0].url.path == "/risk/ex-post"
    assert dict(captured[0].url.params) == {}
    assert [w.label for w in risk.windows] == ["1Y", "3Y", "5Y", "10Y", "Max"]
    assert risk.windows[0].volatility.value == pytest.approx(0.12)


@pytest.mark.parametrize("status", [401, 403])
async def test_a_rejected_token_raises_rejected(status):
    client = _client(_serving({"detail": "delegated token rejected"}, status=status))

    with pytest.raises(PortfolioRejected):
        await client.get_holdings(SecretStr(TOKEN))


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_a_server_error_raises_unavailable(status):
    client = _client(_serving({"detail": "boom"}, status=status))

    with pytest.raises(PortfolioUnavailable):
        await client.get_holdings(SecretStr(TOKEN))


async def test_a_transport_error_raises_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(PortfolioUnavailable):
        await _client(handler).get_holdings(SecretStr(TOKEN))


async def test_a_timeout_raises_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(PortfolioUnavailable):
        await _client(handler).get_holdings(SecretStr(TOKEN))


@pytest.mark.parametrize("status", [404, 422, 307])
async def test_another_status_raises_bad_response(status):
    client = _client(_serving({"detail": "nope"}, status=status))

    with pytest.raises(PortfolioBadResponse):
        await client.get_holdings(SecretStr(TOKEN))


async def test_a_body_that_is_not_json_raises_bad_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    with pytest.raises(PortfolioBadResponse):
        await _client(handler).get_holdings(SecretStr(TOKEN))


async def test_a_body_of_the_wrong_shape_raises_bad_response():
    client = _client(_serving({"holdings": [{"canonical_ticker": "X"}], "totals": None}))

    with pytest.raises(PortfolioBadResponse):
        await client.get_holdings(SecretStr(TOKEN))


async def test_errors_carry_neither_the_token_nor_the_body():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"SENTINEL-BODY echoed {request.headers['authorization']}")

    with pytest.raises(PortfolioUnavailable) as caught:
        await _client(handler).get_holdings(SecretStr(TOKEN))

    assert TOKEN not in str(caught.value)
    assert "SENTINEL-BODY" not in str(caught.value)


async def test_each_call_logs_its_route_and_status_but_not_the_token(payloads, caplog):
    client = _client(_serving(payloads.holdings()))

    with caplog.at_level(logging.INFO, logger="agent.clients"):
        await client.get_holdings(SecretStr(TOKEN))

    lines = [r.getMessage() for r in caplog.records if r.name == "agent.clients"]
    assert len(lines) == 1
    assert "/holdings" in lines[0] and "status=200" in lines[0]
    assert TOKEN not in caplog.text
    assert "Main broker" not in caplog.text


async def test_a_failed_call_is_logged_as_a_warning(caplog):
    client = _client(_serving({"detail": "boom"}, status=503))

    with caplog.at_level(logging.INFO, logger="agent.clients"):
        with pytest.raises(PortfolioUnavailable):
            await client.get_holdings(SecretStr(TOKEN))

    (record,) = [r for r in caplog.records if r.name == "agent.clients"]
    assert record.levelno == logging.WARNING
    assert "status=503" in record.getMessage()


async def test_the_http_client_factory_sets_portfolio_s_address_and_the_timeout(payloads):
    captured: list[httpx.Request] = []
    http_client = portfolio_http_client(
        "http://portfolio-api:8002",
        timeout=7.5,
        transport=httpx.MockTransport(_serving(payloads.holdings(), captured)),
    )

    async with http_client:
        await HttpPortfolioClient(http_client).get_holdings(SecretStr(TOKEN))

    assert http_client.timeout == httpx.Timeout(7.5)
    assert str(captured[0].url) == "http://portfolio-api:8002/holdings"


# --- slice 2 (PD-31): the holdings mix and the routes that take a mix ---

MIX = (("VWCE.DE", Decimal("0.7000")), ("AGGH.L", Decimal("0.3000")))


async def test_the_holdings_mix_is_read_with_the_token_and_no_user_id(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.holdings_mix(excluded=[("ZZFUND", "unpriced")]), captured))

    mix = await client.get_holdings_mix(SecretStr(TOKEN))

    (request,) = captured
    assert (request.method, request.url.path) == ("GET", "/holdings/mix")
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert dict(request.url.params) == {}
    assert mix.mix() == MIX
    assert mix.excluded[0].reason == "unpriced"


async def test_ex_ante_risk_posts_the_mix_and_the_window(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.ex_ante(), captured))

    risk = await client.get_ex_ante_risk(SecretStr(TOKEN), mix=MIX, window=StandardWindow.Y5)

    (request,) = captured
    assert (request.method, request.url.path) == ("POST", "/risk/ex-ante")
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert "x-internal-secret" not in request.headers
    # No benchmark: portfolio's default, as for ex-post. No user_id: the mix holds no user data.
    assert json.loads(request.content) == {
        "assets": [
            {"ticker": "VWCE.DE", "weight": "0.7000"},
            {"ticker": "AGGH.L", "weight": "0.3000"},
        ],
        "window": "5Y",
    }
    assert risk.sigma_p is not None and risk.sigma_p.value == pytest.approx(0.118)
    assert risk.holdings[0].ticker == "VWCE.DE"


async def test_look_through_posts_the_mix(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.look_through(), captured))

    look = await client.get_look_through(SecretStr(TOKEN), mix=MIX)

    (request,) = captured
    assert (request.method, request.url.path) == ("POST", "/risk/look-through")
    assert json.loads(request.content) == {
        "assets": [
            {"ticker": "VWCE.DE", "weight": "0.7000"},
            {"ticker": "AGGH.L", "weight": "0.3000"},
        ]
    }
    assert look.exposures is not None
    assert look.exposures.names.top[0].issuer == "APPLE INC"


async def test_a_backtest_posts_the_mix_the_rebalance_and_the_shortest_period(payloads):
    captured: list[httpx.Request] = []
    client = _client(_serving(payloads.backtest(), captured))

    backtest = await client.get_backtest(SecretStr(TOKEN), mix=MIX, rebalance=Rebalance.MONTHLY)

    (request,) = captured
    assert (request.method, request.url.path) == ("POST", "/labs/backtest")
    # Every period's return comes back whatever `period` is; it only sizes the growth series,
    # which the tool drops, so the shortest is asked for.
    assert json.loads(request.content) == {
        "assets": [
            {"ticker": "VWCE.DE", "weight": "0.7000"},
            {"ticker": "AGGH.L", "weight": "0.3000"},
        ],
        "period": "1M",
        "rebalance": "monthly",
    }
    assert backtest.mix is not None and set(backtest.mix.periods) == set(payloads.BACKTEST_PERIODS)


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, PortfolioRejected), (503, PortfolioUnavailable), (422, PortfolioBadResponse)],
)
async def test_a_post_maps_failures_as_a_get_does(status, error):
    client = _client(_serving({"detail": "nope"}, status=status))

    with pytest.raises(error):
        await client.get_look_through(SecretStr(TOKEN), mix=MIX)


async def test_a_post_logs_its_route_but_not_the_mix(payloads, caplog):
    client = _client(_serving(payloads.look_through()))

    with caplog.at_level(logging.INFO, logger="agent.clients"):
        await client.get_look_through(SecretStr(TOKEN), mix=MIX)

    (line,) = [r.getMessage() for r in caplog.records if r.name == "agent.clients"]
    assert "/risk/look-through" in line and "status=200" in line
    assert "VWCE.DE" not in caplog.text and "APPLE" not in caplog.text
    assert TOKEN not in caplog.text
