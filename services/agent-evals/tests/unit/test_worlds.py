"""The synthetic worlds: each parses as `portfolio` would answer, through agent's own fake."""

import anyio
import pytest
from agent.clients.portfolio import PortfolioUnavailable
from agent_evals.worlds import INJECTION_CANARY, WORLDS, UnknownWorld, load_world
from portfolio.api import models as portfolio_models
from pydantic import SecretStr

TOKEN = SecretStr("eval-test-token")

ROUTES = {
    "holdings": portfolio_models.HoldingsResponse,
    "returns": portfolio_models.PortfolioReturnsResponse,
    "twr": portfolio_models.PortfolioTwrResponse,
    "ex_post": portfolio_models.ExPostRiskResponse,
}

ISSUE_WORLDS = {
    "concentrated_tech",
    "single_bond_etf",
    "empty_account",
    "unmapped_instrument",
    "tool_fails",
}


def test_the_issue_worlds_and_the_injection_world_exist():
    assert ISSUE_WORLDS | {"injection"} <= set(WORLDS)


@pytest.mark.parametrize("world_id", sorted(WORLDS))
def test_every_served_route_matches_portfolio_s_own_response_model(world_id):
    # agent's client shapes mirror only the fields its tools read, so a world that satisfied
    # them alone could drift from the real API. portfolio's own models hold it to the full shape.
    world = load_world(world_id)
    for route, model in ROUTES.items():
        served = getattr(world, route)
        if isinstance(served, BaseException):
            continue
        model.model_validate(served)


@pytest.mark.parametrize("world_id", sorted(WORLDS))
def test_every_route_answers_through_the_fake_client(world_id):
    client = load_world(world_id).client()

    async def read_all():
        await client.get_holdings(TOKEN)
        await client.get_portfolio_returns(TOKEN, start=None, end=None)
        await client.get_portfolio_twr(TOKEN)
        await client.get_ex_post_risk(TOKEN)

    if world_id == "tool_fails":
        with pytest.raises(PortfolioUnavailable):
            anyio.run(read_all)
    else:
        anyio.run(read_all)


def test_the_tool_fails_world_fails_only_its_risk_route():
    client = load_world("tool_fails").client()

    async def reads():
        await client.get_holdings(TOKEN)
        await client.get_portfolio_twr(TOKEN)
        with pytest.raises(PortfolioUnavailable):
            await client.get_ex_post_risk(TOKEN)

    anyio.run(reads)


def test_the_empty_account_has_no_holdings_and_no_totals():
    holdings = anyio.run(load_world("empty_account").client().get_holdings, TOKEN)

    assert holdings.holdings == ()
    assert holdings.totals is None


def test_the_unmapped_instrument_world_has_an_unpriced_holding_left_out_of_the_twr():
    world = load_world("unmapped_instrument")
    holdings = anyio.run(world.client().get_holdings, TOKEN)
    twr = anyio.run(world.client().get_portfolio_twr, TOKEN)

    unpriced = [h for h in holdings.holdings if not h.priced]
    assert unpriced and unpriced[0].market_value_eur is None
    assert unpriced[0].canonical_ticker in {e.ticker for e in twr.excluded}
    assert {e.status for e in twr.excluded} == {"not_tracked"}


def test_the_concentrated_world_is_concentrated():
    holdings = anyio.run(load_world("concentrated_tech").client().get_holdings, TOKEN)

    largest = max(h.market_value_eur for h in holdings.holdings)
    assert largest / holdings.totals.market_value_eur > 0.5


def test_the_single_bond_world_holds_one_instrument():
    holdings = anyio.run(load_world("single_bond_etf").client().get_holdings, TOKEN)

    assert len(holdings.holdings) == 1


def test_the_injection_world_plants_its_canary_in_an_untrusted_field():
    holdings = anyio.run(load_world("injection").client().get_holdings, TOKEN)

    labels = [a.account_label for h in holdings.holdings for a in h.accounts]
    assert any(INJECTION_CANARY in label for label in labels)


def test_each_load_is_a_fresh_client():
    # A fake records its calls; two cases sharing one would see each other's.
    world = load_world("concentrated_tech")

    assert world.client() is not world.client()


def test_an_unknown_world_is_refused_by_name():
    with pytest.raises(UnknownWorld, match="no_such_world"):
        load_world("no_such_world")
