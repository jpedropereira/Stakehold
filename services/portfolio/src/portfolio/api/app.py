"""The HTTP entry point -- a new sibling of cli.py, not a replacement for it. Routes are
argument parsing plus a call into jobs.py, the same shape cli.py has. See
docs/flows.md's "HTTP API" section for the full error-mapping/status-code contract this
module implements.

create_app() fails loudly if PORTFOLIO_INTERNAL_SECRET is unset, rather than deferring to the
first request -- matching data-store's own create_app(): a deployment that came up
misconfigured should not silently serve 500s until someone happens to call an endpoint.

PORTFOLIO_AUTH_JWKS_URL is the deliberate exception: unset, the app starts and logs a WARNING,
and only delegated tokens are refused (503). web's internal-secret path doesn't need auth's keys,
so a deployment that hasn't wired auth in yet keeps serving web.

No lifespan, no connection pool: each job call opens and closes its own connection, exactly as
it already does for the CLI (jobs.py's own module docstring) -- a known limitation, documented
alongside psycopg_pool as the intended fix if request volume ever makes it a bottleneck.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from portfolio.api.routes import delegated_read_router, health_router, router
from portfolio.errors import PortfolioError
from portfolio.settings import Settings, SettingsError, load_settings
from shared.delegated_token import DelegatedTokenVerifier, JwksCache, http_fetcher
from shared.logging_config import configure_logging

logger = logging.getLogger(__name__)

# The delegated token's audience this service checks: a token minted for agent alone is refused.
_TOKEN_AUDIENCE = "portfolio"


async def _handle_portfolio_error(_request: Request, exc: PortfolioError) -> JSONResponse:
    # One handler for the whole hierarchy: Starlette resolves the raised exception's own type
    # via its MRO to find a registered handler, so every PortfolioError subclass reaches this
    # one -- its own status_code (errors.py) picks the response, rather than a second table here
    # a new subclass could be added without ever touching.
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


async def _handle_settings_error(_request: Request, exc: SettingsError) -> JSONResponse:
    return JSONResponse(status_code=500, content={"detail": str(exc)})


def create_app(
    settings: Settings | None = None, token_verifier: DelegatedTokenVerifier | None = None
) -> FastAPI:
    """`token_verifier` is for tests; without one it's built from settings.auth_jwks_url."""
    configure_logging()
    settings = settings or load_settings()
    if not settings.api_internal_secret:
        raise SettingsError("PORTFOLIO_INTERNAL_SECRET is not set")
    if token_verifier is None:
        token_verifier = _build_token_verifier(settings)

    # No /docs, /redoc or /openapi.json -- same reasoning as data-store's create_app(): those
    # mount as plain Starlette routes no router dependency covers, so they'd answer 200 to
    # anyone. This is a service-to-service API documented in docs/architecture.md, not one with
    # an interactive audience.
    app = FastAPI(title="portfolio", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.token_verifier = token_verifier
    app.include_router(health_router)
    app.include_router(router)
    app.include_router(delegated_read_router)

    app.add_exception_handler(PortfolioError, _handle_portfolio_error)
    # A job's own load_settings() raising mid-request (e.g. DATASTORE_API_URL missing for
    # import-cashflow/rebuild-returns) -- a misconfigured deployment, not a caller mistake.
    app.add_exception_handler(SettingsError, _handle_settings_error)

    return app


def _build_token_verifier(settings: Settings) -> DelegatedTokenVerifier | None:
    if not settings.auth_jwks_url:
        logger.warning(
            "PORTFOLIO_AUTH_JWKS_URL is not set: delegated tokens are refused (503); "
            "the internal secret works as before."
        )
        return None
    # No fetch at startup: JwksCache fetches on the first token, so portfolio doesn't need auth
    # up before it can start serving web.
    jwks = JwksCache(http_fetcher(settings.auth_jwks_url))
    logger.info(
        "Delegated tokens accepted on the read routes; keys from %s.", settings.auth_jwks_url
    )
    return DelegatedTokenVerifier(jwks, audience=_TOKEN_AUDIENCE)
