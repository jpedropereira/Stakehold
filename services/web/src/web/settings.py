import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from shared.env import bool_env, float_env, int_env

# services/web/src/web/settings.py -> repo root is four parents up.
_REPO_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_BRAND_DIR = _REPO_ROOT / "brand"


# agent ends a turn at 120s with its own terminal event (agent's wall-clock budget). web's read
# timeout on the answer's stream must outlast it, or a long answer is cut off by web before agent
# can say why.
AGENT_TURN_WALL_CLOCK_SECONDS = 120.0


class SettingsError(Exception):
    """Raised when required configuration is missing from the environment."""


@dataclass(frozen=True)
class Settings:
    auth_api_url: str
    internal_secret: str
    portfolio_api_url: str
    portfolio_internal_secret: str
    brand_dir: Path
    cookie_secure: bool
    api_host: str
    api_port: int
    http_timeout_seconds: float
    # Pedro's chat (PD-25). Optional: with either unset, web runs without agent and the chat
    # panel says Pedro is unavailable (agent_client/unconfigured.py). Defaults keep every
    # Settings(...) built before agent existed valid.
    agent_api_url: str | None = None
    agent_internal_secret: str | None = None
    agent_stream_timeout_seconds: float = 150.0
    # The macro page (MC-3). Optional for the same reason: with either unset, /macro says its
    # data isn't set up (datastore_client/unconfigured.py) and nothing else changes.
    data_store_api_url: str | None = None
    data_store_internal_secret: str | None = None


def load_settings() -> Settings:
    load_dotenv()

    auth_api_url = os.environ.get("WEB_AUTH_API_URL")
    if not auth_api_url:
        raise SettingsError("WEB_AUTH_API_URL is not set")

    internal_secret = os.environ.get("WEB_INTERNAL_SECRET")
    if not internal_secret:
        raise SettingsError("WEB_INTERNAL_SECRET is not set")

    portfolio_api_url = os.environ.get("WEB_PORTFOLIO_API_URL")
    if not portfolio_api_url:
        raise SettingsError("WEB_PORTFOLIO_API_URL is not set")

    # Deliberately a separate, WEB_-prefixed var from WEB_INTERNAL_SECRET above (auth's own
    # credential) -- must equal portfolio's own PORTFOLIO_INTERNAL_SECRET, the same
    # "each edge rotates independently" reasoning portfolio/settings.py documents for its own
    # two secrets.
    portfolio_internal_secret = os.environ.get("WEB_PORTFOLIO_INTERNAL_SECRET")
    if not portfolio_internal_secret:
        raise SettingsError("WEB_PORTFOLIO_INTERNAL_SECRET is not set")

    # Its own secret, as portfolio's is: must equal agent's AGENT_INTERNAL_SECRET.
    agent_api_url = (os.environ.get("WEB_AGENT_API_URL") or "").strip() or None
    agent_internal_secret = (os.environ.get("WEB_AGENT_INTERNAL_SECRET") or "").strip() or None
    agent_stream_timeout_seconds = float_env("WEB_AGENT_STREAM_TIMEOUT_SECONDS", 150.0)
    if agent_stream_timeout_seconds <= AGENT_TURN_WALL_CLOCK_SECONDS:
        raise SettingsError(
            "WEB_AGENT_STREAM_TIMEOUT_SECONDS must be longer than agent's "
            f"{AGENT_TURN_WALL_CLOCK_SECONDS:.0f}s turn"
        )

    # Must equal data-store's own INTERNAL_API_SECRET, the bearer token it checks (portfolio
    # sends the same one). Read for reference data only: macro series, which belong to no user.
    data_store_api_url = (os.environ.get("WEB_DATA_STORE_API_URL") or "").strip() or None
    data_store_internal_secret = (
        os.environ.get("WEB_DATA_STORE_INTERNAL_SECRET") or ""
    ).strip() or None

    brand_dir_raw = os.environ.get("WEB_BRAND_DIR")
    brand_dir = Path(brand_dir_raw) if brand_dir_raw else _DEFAULT_BRAND_DIR

    return Settings(
        auth_api_url=auth_api_url.rstrip("/"),
        internal_secret=internal_secret,
        portfolio_api_url=portfolio_api_url.rstrip("/"),
        portfolio_internal_secret=portfolio_internal_secret,
        brand_dir=brand_dir,
        cookie_secure=bool_env("WEB_COOKIE_SECURE", True),
        api_host=os.environ.get("WEB_API_HOST", "0.0.0.0"),
        api_port=int_env("WEB_API_PORT", 8000),
        http_timeout_seconds=float_env("WEB_HTTP_TIMEOUT_SECONDS", 10.0),
        agent_api_url=agent_api_url.rstrip("/") if agent_api_url else None,
        agent_internal_secret=agent_internal_secret,
        agent_stream_timeout_seconds=agent_stream_timeout_seconds,
        data_store_api_url=data_store_api_url.rstrip("/") if data_store_api_url else None,
        data_store_internal_secret=data_store_internal_secret,
    )
