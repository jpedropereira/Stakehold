"""`HttpPortfolioClient`: the `PortfolioClient` that calls `portfolio` over HTTP, as the user.

It sends the delegated token as `Authorization: Bearer`, and nothing else that identifies anyone:
no `X-Internal-Secret` (agent doesn't hold it) and no `user_id` (portfolio takes it from the
token's `sub`). See docs/architecture.md, "Identity and authorization: the delegated token".

The base URL and timeout live on the injected `httpx.AsyncClient`, built by the driver from
settings; every path here is a constant, so no model output can choose where a request goes.
Redirects aren't followed (httpx's default), so a 3xx is a bad response, not a second request.
"""

import logging
import time
from datetime import date
from typing import Any

import httpx
from agent.clients.portfolio import (
    Backtest,
    ExAnteRisk,
    ExPostRisk,
    Holdings,
    HoldingsMix,
    LookThrough,
    Mix,
    PortfolioBadResponse,
    PortfolioRejected,
    PortfolioReturns,
    PortfolioTwr,
    PortfolioUnavailable,
    Rebalance,
    StandardWindow,
    backtest_body,
    ex_ante_body,
    look_through_body,
    parse,
)
from pydantic import BaseModel, SecretStr

logger = logging.getLogger("agent.clients")


def portfolio_http_client(
    base_url: str, *, timeout: float, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    """The `httpx.AsyncClient` an `HttpPortfolioClient` takes, for the driver to open in its
    lifespan. Built here because only `clients/` imports httpx (test_import_boundary.py).
    `transport` is for tests."""
    return httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)


class HttpPortfolioClient:
    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self._client = http_client

    async def get_holdings(self, token: SecretStr) -> Holdings:
        return await self._get(Holdings, "/holdings", token)

    async def get_portfolio_returns(
        self, token: SecretStr, *, start: date | None, end: date | None
    ) -> PortfolioReturns:
        params = {}
        if start is not None:
            params["start"] = start.isoformat()
        if end is not None:
            params["end"] = end.isoformat()
        return await self._get(PortfolioReturns, "/returns/portfolio", token, params)

    async def get_portfolio_twr(self, token: SecretStr) -> PortfolioTwr:
        return await self._get(PortfolioTwr, "/returns/portfolio/twr", token)

    async def get_ex_post_risk(self, token: SecretStr) -> ExPostRisk:
        # portfolio's default benchmark: a benchmark argument would let the model send any
        # ticker, for no gain Pedro needs yet (docs/tools-and-loop.md, "Arguments").
        return await self._get(ExPostRisk, "/risk/ex-post", token)

    async def get_holdings_mix(self, token: SecretStr) -> HoldingsMix:
        return await self._get(HoldingsMix, "/holdings/mix", token)

    # The mix-based routes are POSTs because the mix is a structured body; they store nothing,
    # and portfolio serves them to a delegated token as reads.

    async def get_ex_ante_risk(
        self, token: SecretStr, *, mix: Mix, window: StandardWindow
    ) -> ExAnteRisk:
        return await self._post(ExAnteRisk, "/risk/ex-ante", token, ex_ante_body(mix, window))

    async def get_look_through(self, token: SecretStr, *, mix: Mix) -> LookThrough:
        return await self._post(LookThrough, "/risk/look-through", token, look_through_body(mix))

    async def get_backtest(self, token: SecretStr, *, mix: Mix, rebalance: Rebalance) -> Backtest:
        return await self._post(Backtest, "/labs/backtest", token, backtest_body(mix, rebalance))

    async def _get[T: BaseModel](
        self, model: type[T], path: str, token: SecretStr, params: dict[str, str] | None = None
    ) -> T:
        return await self._call(model, "GET", path, token, params=params)

    async def _post[T: BaseModel](
        self, model: type[T], path: str, token: SecretStr, body: dict[str, Any]
    ) -> T:
        return await self._call(model, "POST", path, token, body=body)

    async def _call[T: BaseModel](
        self,
        model: type[T],
        method: str,
        path: str,
        token: SecretStr,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> T:
        # The log lines name the route and status only: never the token, the mix or the body.
        headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
        started = time.monotonic()
        try:
            response = await self._client.request(
                method, path, params=params, json=body, headers=headers
            )
        except httpx.HTTPError as exc:
            # The exception's type only: its message can quote the request.
            logger.warning(
                "portfolio_call path=%s status=- ms=%d error=%s",
                path,
                _ms(started),
                type(exc).__name__,
            )
            raise PortfolioUnavailable(f"{path}: {type(exc).__name__}") from None

        status = response.status_code
        level = logging.INFO if status == 200 else logging.WARNING
        logger.log(level, "portfolio_call path=%s status=%d ms=%d", path, status, _ms(started))

        if status in (401, 403):
            raise PortfolioRejected(f"{path}: answered {status}")
        if status >= 500:
            raise PortfolioUnavailable(f"{path}: answered {status}")
        if status != 200:
            raise PortfolioBadResponse(f"{path}: answered {status}")
        return parse(model, path, _json(response, path))


def _json(response: httpx.Response, path: str) -> Any:
    try:
        return response.json()
    except ValueError:
        raise PortfolioBadResponse(f"{path}: response wasn't JSON") from None


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
