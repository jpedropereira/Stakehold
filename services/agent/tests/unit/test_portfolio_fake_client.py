from datetime import date

import pytest
from agent.clients.fake import FakePortfolioClient
from agent.clients.portfolio import PortfolioBadResponse, PortfolioUnavailable
from pydantic import SecretStr

pytestmark = pytest.mark.anyio

TOKEN = SecretStr("SENTINEL-TOKEN")


async def test_the_fake_serves_parsed_payloads_in_portfolios_shapes(payloads):
    client = FakePortfolioClient(
        holdings=payloads.holdings(),
        returns=payloads.returns(),
        twr=payloads.twr(),
        ex_post=payloads.ex_post(),
    )

    holdings = await client.get_holdings(TOKEN)
    returns = await client.get_portfolio_returns(TOKEN, start=None, end=None)
    twr = await client.get_portfolio_twr(TOKEN)
    risk = await client.get_ex_post_risk(TOKEN)

    assert holdings.holdings[0].canonical_ticker == "VWCE.DE"
    assert len(returns.series) == 3
    assert twr.base_date == date(2026, 1, 2)
    assert len(risk.windows) == 5


async def test_the_fake_crops_the_value_series_as_portfolio_does(payloads):
    client = FakePortfolioClient(
        returns=payloads.returns(["2026-01-02", "2026-02-02", "2026-03-02"])
    )

    returns = await client.get_portfolio_returns(
        TOKEN, start=date(2026, 2, 1), end=date(2026, 2, 28)
    )

    assert [p.price_date for p in returns.series] == [date(2026, 2, 2)]


async def test_the_fake_records_each_call_and_the_token_it_saw(payloads):
    client = FakePortfolioClient(holdings=payloads.holdings())

    await client.get_holdings(TOKEN)

    assert client.calls == [("/holdings", "SENTINEL-TOKEN", {})]


async def test_the_fake_raises_an_exception_it_was_given():
    client = FakePortfolioClient(holdings=PortfolioUnavailable("/holdings: down"))

    with pytest.raises(PortfolioUnavailable):
        await client.get_holdings(TOKEN)


async def test_a_route_the_fake_was_not_given_is_unavailable():
    with pytest.raises(PortfolioUnavailable):
        await FakePortfolioClient().get_ex_post_risk(TOKEN)


async def test_a_payload_of_the_wrong_shape_fails_as_the_http_client_would():
    client = FakePortfolioClient(holdings={"holdings": [{"canonical_ticker": "X"}]})

    with pytest.raises(PortfolioBadResponse):
        await client.get_holdings(TOKEN)
