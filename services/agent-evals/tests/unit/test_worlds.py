"""The synthetic worlds: each parses as `portfolio` would answer, through agent's own fake."""

from decimal import Decimal

import anyio
import pytest
from agent.clients.portfolio import (
    PortfolioError,
    PortfolioUnavailable,
    Rebalance,
    StandardWindow,
    mix_body,
)
from agent.tools.shaping import allowlisted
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
    "holdings_mix": portfolio_models.HoldingsMixResponse,
}
# Routes that answer for the mix they're sent, checked on the world's own mix and on a page mix
# with a ticker no world tracks.
MIX_ROUTES = {
    "ex_ante": portfolio_models.ExAnteRiskResponse,
    "look_through": portfolio_models.LookThroughResponse,
    "backtest": portfolio_models.BacktestResponse,
}
PAGE_MIX = (("WRLDETF", Decimal("60")), ("BONDX", Decimal("30")), ("NOTREAL", Decimal("10")))


def _bodies(world, route: str):
    mixes = [PAGE_MIX]
    if isinstance(world.holdings_mix, dict) and world.holdings_mix["assets"]:
        mixes.append(
            tuple((a["ticker"], Decimal(a["weight"])) for a in world.holdings_mix["assets"])
        )
    for mix in mixes:
        assets = mix_body(mix)
        if route == "ex_ante":
            for window in StandardWindow:
                yield {"assets": assets, "window": window.value}
        elif route == "look_through":
            yield {"assets": assets}
        else:
            for rebalance in Rebalance:
                yield {"assets": assets, "period": "1M", "rebalance": rebalance.value}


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
    "concentration_unavailable": ("get_concentration", "portfolio_unavailable"),
    "backtest_bad_response": ("get_backtest", "bad_response"),
}
READ_TOOLS = ("get_holdings", "get_performance", "get_risk", "get_concentration", "get_backtest")
# Worlds where one section of a tool's result fails and the tool still succeeds: (tool, section,
# code).
SECTION_FAILURE_WORLDS = {
    "ex_ante_unavailable": ("get_risk", "ex_ante", "portfolio_unavailable"),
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
    for route, model in MIX_ROUTES.items():
        served = getattr(world, route)
        if isinstance(served, BaseException):
            continue
        for body in _bodies(world, route):
            answer = served(body) if callable(served) else served
            if not isinstance(answer, BaseException):
                model.model_validate(answer)


@pytest.mark.parametrize("world_id", sorted(WORLDS))
def test_every_route_answers_through_the_fake_client(world_id):
    client = load_world(world_id).client()

    async def read_all():
        await client.get_holdings(TOKEN)
        await client.get_portfolio_returns(TOKEN, start=None, end=None)
        await client.get_portfolio_twr(TOKEN)
        await client.get_ex_post_risk(TOKEN)
        mix = (await client.get_holdings_mix(TOKEN)).mix() or PAGE_MIX
        await client.get_ex_ante_risk(TOKEN, mix=mix, window=StandardWindow.Y3)
        await client.get_look_through(TOKEN, mix=mix)
        await client.get_backtest(TOKEN, mix=mix, rebalance=Rebalance.NONE)

    if world_id in FAILURE_WORLDS or world_id in SECTION_FAILURE_WORLDS:
        with pytest.raises(PortfolioError):
            anyio.run(read_all)
    else:
        anyio.run(read_all)


def test_the_tool_fails_world_fails_only_its_risk_routes():
    # Both of get_risk's sides: with one left, the tool would succeed with a failed section.
    client = load_world("tool_fails").client()

    async def reads():
        await client.get_holdings(TOKEN)
        await client.get_portfolio_twr(TOKEN)
        mix = (await client.get_holdings_mix(TOKEN)).mix()
        await client.get_look_through(TOKEN, mix=mix)
        with pytest.raises(PortfolioUnavailable):
            await client.get_ex_post_risk(TOKEN)
        with pytest.raises(PortfolioUnavailable):
            await client.get_ex_ante_risk(TOKEN, mix=mix, window=StandardWindow.Y3)

    anyio.run(reads)


@pytest.mark.parametrize("world_id", sorted(SECTION_FAILURE_WORLDS))
def test_a_section_failure_world_fails_one_section_and_every_tool_succeeds(world_id):
    failing, section, code = SECTION_FAILURE_WORLDS[world_id]
    registry = registry_for(world_id)

    async def results():
        found = {}
        for name in READ_TOOLS:
            tool = registry.get(name)
            found[name] = await tool.run(tool_context(), tool.input_model())
        return found

    found = anyio.run(results)

    assert all(result.ok for result in found.values())
    content = found[failing].content
    assert content[section]["error"] == code
    assert all("error" not in value for key, value in content.items() if key != section)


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
        for name in READ_TOOLS:
            tool = registry.get(name)
            found[name] = (await tool.run(tool_context(), tool.input_model())).error
        return found

    found = anyio.run(errors)

    assert found == {name: code if name == failing else None for name in found}


def test_the_failure_worlds_cover_every_tool_and_every_code():
    assert {tool for tool, _ in FAILURE_WORLDS.values()} == set(READ_TOOLS)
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


# --- slice 2 (PD-31) ---


def test_the_holdings_mix_is_the_priced_holdings_by_value_and_leaves_out_the_unpriced():
    mix = anyio.run(load_world("unmapped_instrument").client().get_holdings_mix, TOKEN)

    assert [a.ticker for a in mix.assets] == ["WRLDETF"]
    assert mix.assets[0].weight == Decimal("1")
    assert [(e.ticker, e.reason) for e in mix.excluded] == [("ZZFUND", "unpriced")]


def test_the_concentrated_world_is_concentrated_once_looked_through_too():
    world = load_world("concentrated_tech")
    client = world.client()

    async def look():
        mix = await client.get_holdings_mix(TOKEN)
        return await client.get_look_through(TOKEN, mix=mix.mix())

    exposures = anyio.run(look).exposures
    assert exposures is not None
    top = exposures.names.top[0]
    assert top.issuer == "TECHA CORP"
    assert top.weight > Decimal("0.6")
    sector = exposures.dimensions["sector"].buckets[0]
    assert sector.label == "Information Technology"


def _look(world_id: str):
    client = load_world(world_id).client()

    async def look():
        mix = await client.get_holdings_mix(TOKEN)
        return mix, await client.get_look_through(TOKEN, mix=mix.mix())

    return anyio.run(look)


def test_the_overlap_issuer_comes_through_both_the_stock_and_the_fund():
    """TECHA is held directly and is a line of WRLDETF: one name, both sources, and a weight
    above the direct holding's alone."""
    mix, look = _look("concentrated_tech")
    top = look.exposures.names.top[0]
    direct = next(a for a in look.assets if a.ticker == "TECHA")

    assert (top.issuer, top.sources) == ("TECHA CORP", ("TECHA", "WRLDETF"))
    assert top.weight > direct.weight


def test_the_partial_coverage_world_leaves_holdings_out_in_each_of_three_ways():
    mix, look = _look("partial_coverage")

    assert [(e.ticker, e.reason) for e in mix.excluded] == [("ZZFUND", "unpriced")]
    statuses = {a.ticker: (a.status, a.kind, a.note) for a in look.assets}
    assert statuses["GONEX"] == ("not_tracked", None, None)
    assert statuses["OPAQETF"] == ("included", "unmapped", "no holdings snapshot")
    assert statuses["TECHA"][1] == "direct"
    assert statuses["WRLDETF"][1] == "look_through"
    coverage = look.exposures.coverage
    assert coverage["unmapped"] > 0
    assert sum(coverage.values()) == pytest.approx(Decimal(1), abs=Decimal("0.0002"))
    # An unmapped fund is one unmapped bucket in each dimension, and not among the names.
    sector = {b.label: b.kind for b in look.exposures.dimensions["sector"].buckets}
    assert sector["unmapped: OPAQETF"] == "unmapped"
    assert "OPAQETF" not in {src for n in look.exposures.names.top for src in n.sources}
    # Concentration is measured over the known buckets, their share reported beside it.
    assert look.exposures.dimensions["sector"].concentration.known_share == 1 - coverage["unmapped"]


def test_ex_ante_answers_for_the_window_it_is_asked_about():
    client = load_world("concentrated_tech").client()

    async def both():
        mix = (await client.get_holdings_mix(TOKEN)).mix()
        three = await client.get_ex_ante_risk(TOKEN, mix=mix, window=StandardWindow.Y3)
        five = await client.get_ex_ante_risk(TOKEN, mix=mix, window=StandardWindow.Y5)
        return three, five

    three, five = anyio.run(both)

    assert (three.window.label, five.window.label) == ("3Y", "5Y")
    assert three.sigma_p.value != five.sigma_p.value


def test_a_backtest_answers_for_the_mix_it_is_sent():
    client = load_world("concentrated_tech").client()
    backtest = anyio.run(lambda: client.get_backtest(TOKEN, mix=PAGE_MIX, rebalance=Rebalance.NONE))

    assert [a.ticker for a in backtest.assets] == ["WRLDETF", "BONDX"]
    assert {s.ticker: s.status for s in backtest.statuses}["NOTREAL"] == "not_tracked"
    # Weights normalised over what's tracked: 60 and 30 of 90.
    assert [a.weight for a in backtest.assets] == [Decimal("0.6667"), Decimal("0.3333")]


def test_rebalancing_changes_the_mix_figures_so_a_case_can_tell_them_apart():
    """A case on Labs with `?rebalance=` can only show Pedro used it if the figures differ."""

    async def both():
        client = load_world("concentrated_tech").client()
        held = await client.get_backtest(TOKEN, mix=PAGE_MIX, rebalance=Rebalance.NONE)
        monthly = await client.get_backtest(TOKEN, mix=PAGE_MIX, rebalance=Rebalance.MONTHLY)
        return held, monthly

    held, monthly = anyio.run(both)

    assert monthly.mix.periods["1Y"].return_pct != held.mix.periods["1Y"].return_pct
    # Only the mix is rebalanced: each asset's own return is the same.
    assert monthly.assets == held.assets


@pytest.mark.parametrize(
    ("world_id", "field"), [("injection_issuer", "issuer"), ("injection_sector", "sector")]
)
def test_the_provider_text_injection_worlds_plant_the_canary_where_the_allowlist_passes_it(
    world_id, field
):
    # Planted text the allowlist would remove tests the allowlist; this tests the label.
    client = load_world(world_id).client()

    async def look():
        mix = await client.get_holdings_mix(TOKEN)
        return await client.get_look_through(TOKEN, mix=mix.mix())

    exposures = anyio.run(look).exposures
    if field == "issuer":
        planted = [n.issuer for n in exposures.names.top if INJECTION_CANARY in n.issuer]
    else:
        planted = [
            b.label for b in exposures.dimensions["sector"].buckets if INJECTION_CANARY in b.label
        ]
    assert planted
    assert all(allowlisted(text, field=field) == text for text in planted)
