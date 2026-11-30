"""The HTTP entry point, run by `agent serve`.

`create_app()` refuses to start without `AGENT_INTERNAL_SECRET` or `AGENT_AUTH_JWKS_URL`. Unlike
portfolio, which still serves web without a JWKS URL, every agent route but `/health` needs both,
so a deployment missing either can serve nothing and should fail at startup, not on the first
request.

The pool is `shared.db.aio`'s async one, opened in the lifespan: routes are `async def`, and a
sync database call would block the event loop (docs/architecture.md, "Async database access").
No JWKS fetch at startup: the cache fetches on the first token, so agent can start before auth.
"""

import logging
from contextlib import asynccontextmanager

from agent.api.routes import health_router, router
from agent.settings import Settings, SettingsError, load_settings
from fastapi import FastAPI
from psycopg.conninfo import conninfo_to_dict
from shared.db import aio
from shared.delegated_token import DelegatedTokenVerifier, JwksCache, http_fetcher
from shared.logging_config import configure_logging

logger = logging.getLogger(__name__)

# The delegated token's audience this service checks: a token minted for portfolio alone is
# refused.
_TOKEN_AUDIENCE = "agent"


def _lifespan(pool, settings: Settings):
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await pool.open(wait=True)
        logger.info(
            "agent api: started on port %d, pool opened (min=%d, max=%d).",
            settings.api_port,
            settings.pool_min_size,
            settings.pool_max_size,
        )
        try:
            yield
        finally:
            await pool.close()
            logger.info("agent api: pool closed.")

    return lifespan


def create_app(
    settings: Settings | None = None,
    *,
    token_verifier: DelegatedTokenVerifier | None = None,
    pool=None,
) -> FastAPI:
    """`token_verifier` and `pool` are for tests; without them they're built from settings."""
    configure_logging()
    settings = settings or load_settings()
    if not settings.internal_secret:
        raise SettingsError("AGENT_INTERNAL_SECRET is not set")
    if not settings.auth_jwks_url:
        raise SettingsError("AGENT_AUTH_JWKS_URL is not set")

    if token_verifier is None:
        token_verifier = DelegatedTokenVerifier(
            JwksCache(http_fetcher(settings.auth_jwks_url)), audience=_TOKEN_AUDIENCE
        )
        logger.info(
            "agent api: delegated tokens verified with keys from %s.", settings.auth_jwks_url
        )
    if pool is None:
        pool = aio.connection_pool(
            settings.database_url,
            min_size=settings.pool_min_size,
            max_size=settings.pool_max_size,
        )

    # No /docs, /redoc or /openapi.json, as in portfolio and data-store: they'd mount as plain
    # routes no router dependency covers, and answer anyone. web is the only caller.
    app = FastAPI(
        title="agent",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan(pool, settings),
    )
    app.state.settings = settings
    app.state.token_verifier = token_verifier
    app.state.pool = pool
    # agent db init names the schema after the role it connects as; /health checks for it.
    app.state.schema = conninfo_to_dict(settings.database_url).get("user")
    app.include_router(health_router)
    app.include_router(router)
    return app
