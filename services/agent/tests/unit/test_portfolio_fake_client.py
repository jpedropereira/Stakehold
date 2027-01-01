from datetime import date
from decimal import Decimal

import pytest
from agent.clients.fake import FakePortfolioClient
from agent.clients.portfolio import (
    PortfolioBadResponse,
    PortfolioUnavailable,
    Rebalance,
    StandardWindow,
)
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

    assert client.calls == [("/holdings", "SENTINEL-TOKEN", {}, None)]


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


MIX = (("VWCE.DE", Decimal("0.7000")), ("AGGH.L", Decimal("0.3000")))


async def test_the_fake_serves_the_slice_two_routes_and_records_each_mix_it_was_sent(payloads):
    client = FakePortfolioClient(
        holdings_mix=payloads.holdings_mix(),
        ex_ante=payloads.ex_ante(),
        look_through=payloads.look_through(),
        backtest=payloads.backtest(),
    )

    mix = await client.get_holdings_mix(TOKEN)
    ex_ante = await client.get_ex_ante_risk(TOKEN, mix=MIX, window=StandardWindow.Y1)
    look = await client.get_look_through(TOKEN, mix=MIX)
    backtest = await client.get_backtest(TOKEN, mix=MIX, rebalance=Rebalance.NONE)

    assert mix.mix() == MIX
    assert ex_ante.window is not None
    assert look.exposures is not None
    assert backtest.mix is not None
    assets = [{"ticker": "VWCE.DE", "weight": "0.7000"}, {"ticker": "AGGH.L", "weight": "0.3000"}]
    assert client.calls == [
        ("/holdings/mix", "SENTINEL-TOKEN", {}, None),
        ("/risk/ex-ante", "SENTINEL-TOKEN", {}, {"assets": assets, "window": "1Y"}),
        ("/risk/look-through", "SENTINEL-TOKEN", {}, {"assets": assets}),
        (
            "/labs/backtest",
            "SENTINEL-TOKEN",
            {},
            {"assets": assets, "period": "1M", "rebalance": "none"},
        ),
    ]


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.get_holdings_mix(TOKEN),
        lambda c: c.get_ex_ante_risk(TOKEN, mix=MIX, window=StandardWindow.Y3),
        lambda c: c.get_look_through(TOKEN, mix=MIX),
        lambda c: c.get_backtest(TOKEN, mix=MIX, rebalance=Rebalance.NONE),
    ],
)
async def test_a_slice_two_route_the_fake_was_not_given_is_unavailable(call):
    with pytest.raises(PortfolioUnavailable):
        await call(FakePortfolioClient())


async def test_a_route_can_answer_from_the_request_body(payloads):
    # So a synthetic world can answer for the window or the mix it was asked about.
    def ex_ante(body):
        payload = payloads.ex_ante()
        payload["window"]["label"] = body["window"]
        return payload

    client = FakePortfolioClient(ex_ante=ex_ante)

    risk = await client.get_ex_ante_risk(TOKEN, mix=MIX, window=StandardWindow.Y10)

    assert risk.window is not None and risk.window.label == "10Y"


async def test_a_route_answering_from_the_body_may_raise():
    def down(body):
        raise PortfolioUnavailable("/labs/backtest: down")

    with pytest.raises(PortfolioUnavailable):
        await FakePortfolioClient(backtest=down).get_backtest(
            TOKEN, mix=MIX, rebalance=Rebalance.NONE
        )
