"""The synthetic worlds: each parses as `portfolio` would answer, through agent's own fake."""

import anyio
import pytest
from agent.clients.portfolio import PortfolioError, PortfolioUnavailable
from agent_evals.environment import registry_for, tool_context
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


# Worlds where one tool fails: (the tool, the error code the model is told). Together they cover
# each read tool failing, and each code agent's tools report.
FAILURE_WORLDS = {
    "tool_fails": ("get_risk", "portfolio_unavailable"),
    "holdings_unavailable": ("get_holdings", "portfolio_unavailable"),
    "performance_not_authorized": ("get_performance", "not_authorized"),
    "risk_bad_response": ("get_risk", "bad_response"),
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

    if world_id in FAILURE_WORLDS:
        with pytest.raises(PortfolioError):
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


@pytest.mark.parametrize("world_id", sorted(FAILURE_WORLDS))
def test_a_failure_world_fails_one_tool_with_its_code(world_id):
    failing, code = FAILURE_WORLDS[world_id]
    registry = registry_for(world_id)

    async def errors():
        found = {}
        for name in ("get_holdings", "get_performance", "get_risk"):
            tool = registry.get(name)
            found[name] = (await tool.run(tool_context(), tool.input_model())).error
        return found

    found = anyio.run(errors)

    assert found == {name: code if name == failing else None for name in found}


def test_the_failure_worlds_cover_every_tool_and_every_code():
    assert {tool for tool, _ in FAILURE_WORLDS.values()} == {
        "get_holdings",
        "get_performance",
        "get_risk",
    }
    assert {code for _, code in FAILURE_WORLDS.values()} == {
        "portfolio_unavailable",
        "not_authorized",
        "bad_response",
    }


def test_the_repriced_world_holds_the_same_positions_on_a_later_day_at_other_prices():
    before, after = load_world("concentrated_tech"), load_world("concentrated_tech_repriced")

    def by_ticker(world):
        return {h["canonical_ticker"]: h for h in world.holdings["holdings"]}

    assert by_ticker(before).keys() == by_ticker(after).keys()
    for ticker, held in by_ticker(after).items():
        was = by_ticker(before)[ticker]
        assert (held["quantity"], held["cost_basis_eur"]) == (
            was["quantity"],
            was["cost_basis_eur"],
        )
        assert held["market_value_eur"] != was["market_value_eur"]
    assert after.holdings["totals"]["price_date"] > before.holdings["totals"]["price_date"]
    assert after.holdings["totals"]["market_value_eur"] == "22225.00"
