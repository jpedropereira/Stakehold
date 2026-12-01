"""agent's configuration, from the environment (and a `.env` for a run from the host).

Only `AGENT_DATABASE_URL` is required here, because every entry point needs it. The rest are
checked by the entry point that needs them, as in `portfolio`: `agent db init` needs the admin
URL (and sets up the cross-user role when its URL is set), and `create_app()` refuses to start
without the internal secret, the JWKS URL and portfolio's URL.

Credentials and URLs that embed a password are left out of `repr`, so a logged or printed
`Settings` can't leak them.
"""

import math
import os
from dataclasses import dataclass, field
from pathlib import Path

from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, SERVICE_ROOT
from dotenv import load_dotenv
from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from shared.env import float_env, int_env


class SettingsError(Exception):
    """Raised when required configuration is missing from the environment."""


@dataclass(frozen=True)
class Settings:
    # Named per service, not DATABASE_URL: the root conftest.py's test-database guard checks
    # every *DATABASE_URL by name, and data-store owns the bare name.
    database_url: str = field(repr=False)
    # The app-postgres bootstrap superuser, shared with portfolio. Used once by `agent db init`
    # to create agent's own role and schema, never by the running app.
    admin_database_url: str | None = field(repr=False)
    # agent_cross_user, which bypasses RLS for the two cross-user paths: the startup sweep of runs
    # left running and `agent usage` across users (docs/schema.md, "Row-level security"). `db init`
    # creates the role from it.
    cross_user_database_url: str | None = field(repr=False)
    # Proves the caller is web (docs/architecture.md, "Identity and authorization").
    internal_secret: str | None = field(repr=False)
    # auth's JWKS, for verifying the delegated token that says which user a request is for.
    auth_jwks_url: str | None
    api_host: str
    api_port: int
    pool_min_size: int
    pool_max_size: int
    # portfolio's API, which Pedro's tools read as the user with the delegated token. Required by
    # create_app(). No trailing slash.
    portfolio_api_url: str | None
    # Per request to portfolio. Above the tool timeout (LoopPolicy.tool_timeout_seconds, 20 s), so
    # the loop's own limit is the one a slow portfolio trips.
    http_timeout_seconds: float
    # The model catalogue file (docs/providers.md). Defaults to the shipped config/models.yaml; a
    # relative AGENT_MODEL_CATALOGUE is resolved against the service root.
    model_catalogue: Path


def _optional(name: str) -> str | None:
    return os.environ.get(name) or None


def _cross_user_url() -> str | None:
    """`AGENT_CROSS_USER_DATABASE_URL`, or None when it names neither a user nor a password.

    The compose file always builds this URL, so an operator who never set
    `AGENT_CROSS_USER_POSTGRES_USER` / `_PASSWORD` gets `postgresql://:@app-postgres:5432/...`, not
    an empty value. That's the setting left unset, and db init skips the role with a warning. A
    URL with only one of the two is kept, for db init to refuse.
    """
    url = _optional("AGENT_CROSS_USER_DATABASE_URL")
    if url is None:
        return None
    try:
        info = conninfo_to_dict(url)
    except ProgrammingError:
        return url  # malformed: db init reports it
    if not info.get("user") and not info.get("password"):
        return None
    return url


def _int(name: str, default: int) -> int:
    # A SettingsError, not int()'s ValueError, so the CLI reports it as one line naming the
    # variable instead of a traceback.
    try:
        return int_env(name, default)
    except ValueError:
        raise SettingsError(f"{name} must be an integer") from None


def _positive_float(name: str, default: float) -> float:
    try:
        value = float_env(name, default)
    except ValueError:
        raise SettingsError(f"{name} must be a number") from None
    if not math.isfinite(value) or value <= 0:
        raise SettingsError(f"{name} must be a positive number")
    return value


def load_settings() -> Settings:
    load_dotenv()

    database_url = _optional("AGENT_DATABASE_URL")
    if not database_url:
        raise SettingsError("AGENT_DATABASE_URL is not set")

    return Settings(
        database_url=database_url,
        admin_database_url=_optional("APP_POSTGRES_ADMIN_DATABASE_URL"),
        cross_user_database_url=_cross_user_url(),
        internal_secret=_optional("AGENT_INTERNAL_SECRET"),
        auth_jwks_url=_optional("AGENT_AUTH_JWKS_URL"),
        api_host=os.environ.get("AGENT_API_HOST", "0.0.0.0"),
        # 8003: web is 8000, auth 8001, portfolio 8002, data-store's read API 8082.
        api_port=_int("AGENT_API_PORT", 8003),
        pool_min_size=_int("AGENT_POOL_MIN_SIZE", 1),
        pool_max_size=_int("AGENT_POOL_MAX_SIZE", 10),
        portfolio_api_url=(_optional("AGENT_PORTFOLIO_API_URL") or "").rstrip("/") or None,
        http_timeout_seconds=_positive_float("AGENT_HTTP_TIMEOUT_SECONDS", 25.0),
        # An absolute path stays as it is: joining one onto SERVICE_ROOT returns it unchanged.
        model_catalogue=SERVICE_ROOT
        / (_optional("AGENT_MODEL_CATALOGUE") or DEFAULT_CATALOGUE_PATH),
    )
