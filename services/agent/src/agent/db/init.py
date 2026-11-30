"""`agent db init`: agent's own role and schema in app-postgres.

Sync, because it's a one-shot CLI, as `shared.db.aio`'s docstring says such entry points stay.
It runs once, before `agent-api` starts (the compose file's `db-init` service).

Today it only creates role and schema `agent` through the admin-role step portfolio's `db init`
uses (`shared.db.roles`). There are no tables yet: PD-21 adds `schema.sql`, its application
here, and the `agent_cross_user` role (docs/schema.md).
"""

import logging

from agent.settings import Settings, SettingsError, load_settings
from psycopg.conninfo import conninfo_to_dict
from shared.db.connection import get_connection
from shared.db.roles import ensure_role_and_schema
from shared.logging_config import configure_logging

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_NOTHING_TO_DO = "nothing_to_do"


def run_db_init(settings: Settings | None = None) -> dict[str, str]:
    """Create agent's role and like-named schema if missing.

    Returns `status` (`ok` when the role was created, `nothing_to_do` on a rerun) and the
    `role`, so a rerun reads differently from a first run and neither looks like a failure.
    The role and its password come from `AGENT_DATABASE_URL`, the URL the app then connects with,
    so the two can't disagree.
    """
    configure_logging()
    settings = settings or load_settings()
    if not settings.admin_database_url:
        raise SettingsError("APP_POSTGRES_ADMIN_DATABASE_URL is not set")

    conn_info = conninfo_to_dict(settings.database_url)
    role = conn_info.get("user")
    password = conn_info.get("password")
    if not role or not password:
        # Named without the URL itself, which may carry a password.
        raise SettingsError("AGENT_DATABASE_URL must include a user and a password")

    logger.info("db init: ensuring role and schema %r exist.", role)
    admin_conn = get_connection(settings.admin_database_url)
    try:
        created = ensure_role_and_schema(admin_conn, role, password)
    finally:
        admin_conn.close()

    if created:
        logger.info("db init: role and schema %r created.", role)
        return {"status": STATUS_OK, "role": role}
    logger.info("db init: role %r already existed; schema ensured, nothing else to do.", role)
    return {"status": STATUS_NOTHING_TO_DO, "role": role}
