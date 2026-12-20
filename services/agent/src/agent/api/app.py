"""The HTTP entry point, run by `agent serve`.

`create_app()` refuses to start without `AGENT_INTERNAL_SECRET`, `AGENT_AUTH_JWKS_URL` or
`AGENT_PORTFOLIO_API_URL`. Unlike portfolio, which still serves web without a JWKS URL, every
agent route but `/health` needs the first two, and every run needs portfolio, so a deployment
missing any of them should fail at startup, not on the first request. So should a catalogue that
lacks a model a persona names.

Everything a turn needs is built here once and kept on `app.state.chat` (`api/turns.py`): the
services, the catalogue, the personas, the tool registry over one shared `HttpPortfolioClient`
(the token travels per call, in the `ToolContext`), a model per catalogue entry, and the usage
recorder.

The pool is `shared.db.aio`'s async one, opened in the lifespan: routes are `async def`, and a
sync database call would block the event loop (docs/architecture.md, "Async database access").
No JWKS fetch at startup: the cache fetches on the first token, so agent can start before auth.
"""

import logging
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

import anyio
from agent.api.model_preferences import router as model_preference_router
from agent.api.routes import (
    consent_write_router,
    health_router,
    preferences_write_router,
    router,
)
from agent.api.turns import Chat
from agent.clients.http import HttpPortfolioClient, portfolio_http_client
from agent.clients.portfolio import PortfolioClient
from agent.consent.service import ConsentService
from agent.conversations.service import ConversationService
from agent.model_preferences.service import ModelPreferenceService
from agent.models.adapters import build_chat_model
from agent.models.catalogue import (
    Catalogue,
    CatalogueEntry,
    UnknownModel,
    load_catalogue,
)
from agent.models.port import ChatModel
from agent.observability.postgres_usage import PostgresUsageRecorder
from agent.observability.tracing import otlp_provider
from agent.personas.pedro import pedro_spec
from agent.personas.spec import AgentSpec
from agent.preferences.service import PreferenceService
from agent.settings import Settings, SettingsError, load_settings
from agent.tools.portfolio_read import portfolio_read_tools
from agent.tools.registry import ToolRegistry
from fastapi import FastAPI
from opentelemetry.trace import NoOpTracer
from psycopg.conninfo import conninfo_to_dict
from shared.db import aio
from shared.delegated_token import DelegatedTokenVerifier, JwksCache, http_fetcher
from shared.logging_config import configure_logging

logger = logging.getLogger(__name__)

# The delegated token's audience this service checks: a token minted for portfolio alone is
# refused.
_TOKEN_AUDIENCE = "agent"


def _lifespan(pool, settings: Settings, closers: list[Callable[[], Awaitable[None]]]):
    """Opens the pool, and at shutdown closes it and every client `create_app` built (the
    portfolio HTTP client, the cached models). The clients are closed even when the pool fails to
    open, since they were built before it."""

    async def close_clients() -> None:
        for close in closers:
            try:
                await close()
            except Exception as exc:
                logger.warning("agent api: closing a client failed: %s.", type(exc).__name__)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            await pool.open(wait=True)
        except BaseException:
            await close_clients()
            raise
        logger.info(
            "agent api: started on port %d, pool opened (min=%d, max=%d).",
            settings.api_port,
            settings.pool_min_size,
            settings.pool_max_size,
        )
        try:
            yield
        finally:
            await close_clients()
            await pool.close()
            logger.info("agent api: pool closed.")

    return lifespan


def create_app(
    settings: Settings | None = None,
    *,
    token_verifier: DelegatedTokenVerifier | None = None,
    pool=None,
    portfolio_client: PortfolioClient | None = None,
    model_factory: Callable[[CatalogueEntry], ChatModel] | None = None,
    catalogue: Catalogue | None = None,
) -> FastAPI:
    """The keyword arguments are for tests; without them each is built from settings."""
    configure_logging()
    settings = settings or load_settings()
    if not settings.internal_secret:
        raise SettingsError("AGENT_INTERNAL_SECRET is not set")
    if not settings.auth_jwks_url:
        raise SettingsError("AGENT_AUTH_JWKS_URL is not set")
    if portfolio_client is None and not settings.portfolio_api_url:
        raise SettingsError("AGENT_PORTFOLIO_API_URL is not set")

    catalogue = catalogue or load_catalogue(settings.model_catalogue)
    personas = {"pedro": pedro_spec()}
    _check_models(personas, catalogue, check_credentials=model_factory is None)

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

    closers: list[Callable[[], Awaitable[None]]] = []
    http_client = None
    if portfolio_client is None:
        http_client = portfolio_http_client(
            settings.portfolio_api_url, timeout=settings.http_timeout_seconds
        )
        portfolio_client = HttpPortfolioClient(http_client)
        closers.append(http_client.aclose)
        logger.info("agent api: portfolio read at %s.", settings.portfolio_api_url)
    if model_factory is None:
        cache = _ModelCache(build_chat_model)
        closers.append(cache.aclose)
        model_factory = cache

    trace_provider = otlp_provider("agent")
    if trace_provider is not None:

        async def shutdown_tracing() -> None:
            await anyio.to_thread.run_sync(trace_provider.shutdown)

        closers.append(shutdown_tracing)

    chat = Chat(
        conversations=ConversationService(pool),
        consent=ConsentService(pool),
        model_preferences=ModelPreferenceService(pool),
        preferences=PreferenceService(pool),
        catalogue=catalogue,
        personas=personas,
        registry=ToolRegistry(portfolio_read_tools(portfolio_client)),
        model_factory=model_factory,
        recorder=PostgresUsageRecorder(pool),
        tracer=(
            NoOpTracer() if trace_provider is None else trace_provider.get_tracer("agent.runtime")
        ),
    )

    # No /docs, /redoc or /openapi.json, as in portfolio and data-store: they'd mount as plain
    # routes no router dependency covers, and answer anyone. web is the only caller.
    app = FastAPI(
        title="agent",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan(pool, settings, closers),
    )
    app.state.settings = settings
    app.state.token_verifier = token_verifier
    app.state.pool = pool
    app.state.portfolio_http = http_client
    app.state.chat = chat
    # agent db init names the schema after the role it connects as; /health checks for it.
    app.state.schema = conninfo_to_dict(settings.database_url).get("user")
    app.include_router(health_router)
    app.include_router(router)
    app.include_router(consent_write_router)
    app.include_router(model_preference_router)
    app.include_router(preferences_write_router)
    return app


def _check_models(
    personas: dict[str, AgentSpec], catalogue: Catalogue, *, check_credentials: bool
) -> None:
    for spec in personas.values():
        for model_id in spec.model_policy.models or (catalogue.default.id,):
            try:
                entry = catalogue.get(model_id)
            except UnknownModel:
                raise SettingsError(
                    f"persona {spec.name} names {model_id}, which the model catalogue lacks"
                ) from None

            if (
                check_credentials
                and entry.adapter == "openai"
                and not os.getenv("OPENAI_API_KEY", "").strip()
            ):
                raise SettingsError(f"OPENAI_API_KEY is required for {entry.id}")


class _ModelCache:
    """One model, and so one provider client and its connection pool, per catalogue entry, not
    one per request. Closed at shutdown."""

    def __init__(self, build: Callable[[CatalogueEntry], ChatModel]) -> None:
        self._build = build
        self._models: dict[str, ChatModel] = {}

    def __call__(self, entry: CatalogueEntry) -> ChatModel:
        if entry.id not in self._models:
            self._models[entry.id] = self._build(entry)
        return self._models[entry.id]

    async def aclose(self) -> None:
        """Closes every model, even when one fails, and names the one that did."""
        for model_id, model in self._models.items():
            aclose = getattr(model, "aclose", None)
            if aclose is None:
                continue
            try:
                await aclose()
            except Exception as exc:
                logger.warning(
                    "agent api: closing model %s failed: %s.", model_id, type(exc).__name__
                )
