"""Pedro's read tools, built over one `PortfolioClient` (docs/tools-and-loop.md, "Tools (v1)").
The driver passes the HTTP client; the eval harness passes the fake, and may fix the clock
`get_performance` checks dates against."""

from agent.clients.portfolio import PortfolioClient
from agent.tools.backtest import GetBacktest
from agent.tools.base import Tool
from agent.tools.concentration import GetConcentration
from agent.tools.holdings import GetHoldings
from agent.tools.performance import Clock, GetPerformance
from agent.tools.risk import GetRisk


def portfolio_read_tools(client: PortfolioClient, *, now: Clock | None = None) -> tuple[Tool, ...]:
    return (
        GetHoldings(client),
        GetPerformance(client, now=now),
        GetRisk(client),
        GetConcentration(client),
        GetBacktest(client),
    )
