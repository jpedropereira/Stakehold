"""`FakePortfolioClient`: a `PortfolioClient` serving fixed payloads, for tests and the evals.

It lives in the package, not in `tests/`, so the eval harness can serve its synthetic worlds
through it (docs/architecture.md, "Internal layering", `clients/`), as `models/scripted.py` does
for the model.

Each route is given as raw JSON in `portfolio`'s response shape, or as an exception to raise.
Payloads go through the same `parse` as the HTTP client's, so a world of the wrong shape fails the
way a real response would. A route that wasn't given answers as if `portfolio` were down.
"""

from collections.abc import Mapping
from datetime import date
from typing import Any

from agent.clients.portfolio import (
    ExPostRisk,
    Holdings,
    PortfolioReturns,
    PortfolioTwr,
    PortfolioUnavailable,
    parse,
)
from pydantic import BaseModel, SecretStr

Served = Mapping[str, Any] | BaseException | None


class FakePortfolioClient:
    def __init__(
        self,
        *,
        holdings: Served = None,
        returns: Served = None,
        twr: Served = None,
        ex_post: Served = None,
    ) -> None:
        self._served = {
            "/holdings": holdings,
            "/returns/portfolio": returns,
            "/returns/portfolio/twr": twr,
            "/risk/ex-post": ex_post,
        }
        # (path, the token's value, the query params), in call order.
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def set_holdings(self, holdings: Served) -> None:
        """Serve other holdings from now on, as `portfolio` does once a transaction is recorded
        or new prices come in, so a later turn sees them change."""
        self._served["/holdings"] = holdings

    async def get_holdings(self, token: SecretStr) -> Holdings:
        return self._serve(Holdings, "/holdings", token)

    async def get_portfolio_returns(
        self, token: SecretStr, *, start: date | None, end: date | None
    ) -> PortfolioReturns:
        params = {}
        if start is not None:
            params["start"] = start.isoformat()
        if end is not None:
            params["end"] = end.isoformat()
        returns = self._serve(PortfolioReturns, "/returns/portfolio", token, params)
        # portfolio crops the series to start/end; so does the fake, so a tool sees what it would.
        series = tuple(
            p
            for p in returns.series
            if (start is None or p.price_date >= start) and (end is None or p.price_date <= end)
        )
        return returns.model_copy(update={"series": series})

    async def get_portfolio_twr(self, token: SecretStr) -> PortfolioTwr:
        return self._serve(PortfolioTwr, "/returns/portfolio/twr", token)

    async def get_ex_post_risk(self, token: SecretStr) -> ExPostRisk:
        return self._serve(ExPostRisk, "/risk/ex-post", token)

    def _serve[T: BaseModel](
        self, model: type[T], path: str, token: SecretStr, params: dict[str, str] | None = None
    ) -> T:
        self.calls.append((path, token.get_secret_value(), params or {}))
        served = self._served[path]
        if isinstance(served, BaseException):
            raise served
        if served is None:
            raise PortfolioUnavailable(f"{path}: not served by this fake")
        return parse(model, path, served)
