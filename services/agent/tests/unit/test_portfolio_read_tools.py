"""What every read tool shares: registration, failures and the preload."""

import pytest
from agent.clients.fake import FakePortfolioClient
from agent.clients.portfolio import (
    PortfolioBadResponse,
    PortfolioRejected,
    PortfolioUnavailable,
)
from agent.models.scripted import ScriptedChatModel, answer
from agent.personas.spec import AgentSpec
from agent.runtime.events import ToolFinished
from agent.tools.base import ToolKind, ToolStatus
from agent.tools.portfolio_read import portfolio_read_tools
from agent.tools.registry import ToolRegistry

pytestmark = pytest.mark.anyio

NAMES = ("get_holdings", "get_performance", "get_risk", "get_concentration", "get_backtest")


def tools_failing_with(error: Exception):
    client = FakePortfolioClient(
        holdings=error,
        returns=error,
        twr=error,
        ex_post=error,
        holdings_mix=error,
        ex_ante=error,
        look_through=error,
        backtest=error,
    )
    return {tool.name: tool for tool in portfolio_read_tools(client)}


def test_the_portfolio_tools_are_read_tools():
    tools = portfolio_read_tools(FakePortfolioClient())

    assert tuple(t.name for t in tools) == NAMES
    assert all(t.kind is ToolKind.READ for t in tools)
    assert all(t.description for t in tools)


def test_every_tool_registers_so_no_argument_can_name_a_user():
    # Registration refuses an input model that allows extra fields or has an identity-like field
    # (tools/registry.py): this is the "no tool argument can name a user" check.
    registry = ToolRegistry(portfolio_read_tools(FakePortfolioClient()))

    assert registry.names() == NAMES


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (PortfolioUnavailable("/x: answered 503"), "portfolio_unavailable"),
        (PortfolioRejected("/x: answered 401"), "not_authorized"),
        (PortfolioBadResponse("/x: response wasn't JSON"), "bad_response"),
    ],
)
@pytest.mark.parametrize("name", NAMES)
async def test_a_portfolio_failure_is_a_result_the_model_sees(name, error, code, tool_ctx):
    tool = tools_failing_with(error)[name]

    result = await tool.run(tool_ctx, tool.input_model())

    assert result.error == code
    assert result.content["error"] == code
    assert result.content["message"]
    # The route and portfolio's status are for logs, not for the model.
    assert "/x" not in result.content["message"]


async def test_performance_fails_when_either_of_its_calls_fails(payloads, tool_ctx):
    client = FakePortfolioClient(returns=payloads.returns(), twr=PortfolioUnavailable("/twr"))
    tool = {t.name: t for t in portfolio_read_tools(client)}["get_performance"]

    result = await tool.run(tool_ctx, tool.input_model())

    assert result.error == "portfolio_unavailable"


async def test_the_runner_preloads_the_holdings_through_the_real_tool(harness, payloads):
    client = FakePortfolioClient(
        holdings=payloads.holdings(), ex_post=payloads.ex_post(), returns=payloads.returns()
    )
    spec = AgentSpec(
        name="pedro",
        offered_tools=("get_performance", "get_risk"),
        preloaded_tools=("get_holdings",),
    )
    h = harness(
        ScriptedChatModel([answer("You hold one fund.")]),
        tools=portfolio_read_tools(client),
        spec=spec,
    )

    await h.run()

    (finished,) = h.of(ToolFinished)
    assert finished.preloaded and finished.status is ToolStatus.OK
    (preloaded,) = h.assembler.calls[0]["preloaded"]
    assert preloaded.result.content["holdings"][0]["ticker"] == "VWCE.DE"
    assert "holdings[].account_label" in preloaded.result.untrusted_paths
    assert [t.name for t in h.model.requests[0].tools] == ["get_performance", "get_risk"]
