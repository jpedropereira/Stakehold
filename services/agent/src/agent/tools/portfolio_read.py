"""Pedro's slice-1 read tools, built over one `PortfolioClient` (docs/tools-and-loop.md,
"Tools (v1)"). The driver passes the HTTP client; the eval harness passes the fake."""

from agent.clients.portfolio import PortfolioClient
from agent.tools.base import Tool
from agent.tools.holdings import GetHoldings
from agent.tools.performance import GetPerformance
from agent.tools.risk import GetRisk


def portfolio_read_tools(client: PortfolioClient) -> tuple[Tool, ...]:
    return (GetHoldings(client), GetPerformance(client), GetRisk(client))
