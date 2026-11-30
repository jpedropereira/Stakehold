"""`agent db init`: agent's own role and schema in app-postgres.

Sync, because it's a one-shot CLI, as `shared.db.aio`'s docstring says such entry points stay.
It runs once, before `agent-api` starts (the compose file's `db-init` service).

Today it only creates role and schema `agent` through the admin-role step portfolio's `db init`
uses (`shared.db.roles`). There are no tables yet: PD-21 adds `schema.sql`, its application
here, and the `agent_cross_user` role (docs/schema.md).

**It refuses a role it shouldn't hand to agent-api.** `ensure_role_and_schema` accepts any role
that already exists, so a misconfigured `AGENT_DATABASE_URL` naming the instance's admin role, or
another tenant's role, would otherwise be reported as "already present", and agent-api would then
connect with that role's reach. So the role must be the one docs/schema.md names, `agent`. It
must not be the admin URL's user, and if it already exists it must be neither a superuser nor
`BYPASSRLS`.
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

# docs/schema.md: schema `agent`, owned by a non-superuser role `agent`.
ROLE = "agent"


class UnsafeRole(Exception):
    """The role already exists with rights agent-api must never hold."""


def run_db_init(settings: Settings | None = None) -> dict[str, str | bool]:
    """Create agent's role and like-named schema if missing.

    Returns `status` (`ok` when it created the role or the schema, `nothing_to_do` when both were
    already there), `role`, and `role_created` / `schema_created`, so each outcome reads
    differently and none looks like a failure. The role and its password come from
    `AGENT_DATABASE_URL`, the URL the app then connects with, so the two can't disagree.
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
    if role != ROLE:
        raise SettingsError(f"AGENT_DATABASE_URL's user must be '{ROLE}' (docs/schema.md)")
    if conninfo_to_dict(settings.admin_database_url).get("user") == role:
        raise SettingsError(
            "APP_POSTGRES_ADMIN_DATABASE_URL and AGENT_DATABASE_URL name the same role; the "
            "admin role must be the instance's bootstrap role, not agent's"
        )

    logger.info("db init: ensuring role and schema %r exist.", role)
    admin_conn = get_connection(settings.admin_database_url)
    try:
        _refuse_elevated_role(admin_conn, role)
        schema_existed = _schema_exists(admin_conn, role)
        role_created = ensure_role_and_schema(admin_conn, role, password)
    finally:
        admin_conn.close()

    schema_created = not schema_existed
    if role_created:
        logger.info("db init: role and schema %r created.", role)
    elif schema_created:
        logger.info("db init: role %r already existed; schema %r created.", role, role)
    else:
        logger.info("db init: role and schema %r already present; nothing to do.", role)
    status = STATUS_OK if role_created or schema_created else STATUS_NOTHING_TO_DO
    return {
        "status": status,
        "role": role,
        "role_created": role_created,
        "schema_created": schema_created,
    }


def _refuse_elevated_role(admin_conn, role: str) -> None:
    with admin_conn.cursor() as cur:
        cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (role,))
        row = cur.fetchone()
    if row is None:
        return
    superuser, bypassrls = row
    if superuser or bypassrls:
        rights = " and ".join(
            name for name, held in (("superuser", superuser), ("BYPASSRLS", bypassrls)) if held
        )
        raise UnsafeRole(
            f"role '{role}' already exists with {rights}; agent-api must not connect with it. "
            "Drop or alter that role by hand, then rerun."
        )


def _schema_exists(admin_conn, schema: str) -> bool:
    with admin_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
        return cur.fetchone() is not None
