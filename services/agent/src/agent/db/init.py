"""`agent db init`: agent's roles, schema and tables in app-postgres.

Sync, because it's a one-shot CLI, as `shared.db.aio`'s docstring says such entry points stay.
It runs once, before `agent-api` starts (the compose file's `db-init` service). Every step is
idempotent, so a rerun changes nothing and says so.

1. On the admin connection: role and schema `agent` (`shared.db.roles`, as portfolio's `db init`
   does), then the `agent_cross_user` role when `AGENT_CROSS_USER_DATABASE_URL` is set.
2. As `agent`: `schema.sql`, so `agent` owns the tables, then the cross-user role's grants.

**It refuses a role it shouldn't hand to agent-api.** `ensure_role_and_schema` accepts any role
that already exists, so a misconfigured `AGENT_DATABASE_URL` naming the instance's admin role, or
another tenant's role, would otherwise be reported as "already present", and agent-api would then
connect with that role's reach. So the role must be the one docs/schema.md names, `agent`. It
must not be the admin URL's user, and if it already exists it must be neither a superuser nor
`BYPASSRLS`.
"""

import logging
from pathlib import Path

from agent.db import TABLES
from agent.settings import Settings, SettingsError, load_settings
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from shared.db.connection import apply_schema, get_connection, transaction
from shared.db.roles import ensure_cross_user_role, ensure_role_and_schema
from shared.logging_config import configure_logging

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_NOTHING_TO_DO = "nothing_to_do"

# docs/schema.md: schema `agent`, owned by a non-superuser role `agent`.
ROLE = "agent"
CROSS_USER_ROLE = "agent_cross_user"

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# What agent_cross_user may do (docs/schema.md, "Row-level security"): read runs and model_calls
# for `agent usage`, and close a run for the startup sweep. Nothing else, so it can't touch
# content, consent or spend.
_CROSS_USER_READS = ("runs", "model_calls")
_CROSS_USER_RUN_UPDATES = ("status", "outcome", "finished_at")


class UnsafeRole(Exception):
    """The role already exists with rights agent-api must never hold."""


def run_db_init(
    settings: Settings | None = None,
) -> dict[str, str | bool | int | list[str] | None]:
    """Create agent's roles, schema and tables, whichever are missing.

    Returns `status` (`ok` when it created or added anything, `nothing_to_do` when everything was
    already there), `role`, `role_created`, `schema_created`, `tables_created` (a count),
    `columns_added` (`table.column` for each column `schema.sql` added to a table that already
    existed, as an `ADD COLUMN IF NOT EXISTS` does on a database from before it),
    `cross_user_role` (its name, or None when its URL isn't set) and `cross_user_created`, so each
    outcome reads differently and none looks like a failure. Each role and its password come from
    the URL that role then connects with, so the two can't disagree.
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
    cross_user_password = _cross_user_password(settings)

    logger.info("db init: ensuring role and schema %r exist.", role)
    admin_conn = get_connection(settings.admin_database_url)
    try:
        _refuse_elevated_role(admin_conn, role)
        schema_existed = _schema_exists(admin_conn, role)
        role_created = ensure_role_and_schema(admin_conn, role, password)
        cross_user_created = False
        if cross_user_password is not None:
            logger.info("db init: ensuring cross-user role %r exists.", CROSS_USER_ROLE)
            cross_user_created = not _role_exists(admin_conn, CROSS_USER_ROLE)
            ensure_cross_user_role(admin_conn, CROSS_USER_ROLE, cross_user_password, role)
    finally:
        admin_conn.close()

    schema_created = not schema_existed
    if role_created:
        logger.info("db init: role and schema %r created.", role)
    elif schema_created:
        logger.info("db init: role %r already existed; schema %r created.", role, role)
    else:
        logger.info("db init: role and schema %r already present.", role)

    conn = get_connection(settings.database_url)
    try:
        logger.info("db init: applying %s (tables: %s).", SCHEMA_PATH.name, ", ".join(TABLES))
        before = _existing_tables(conn, role)
        columns_before = _existing_columns(conn, role)
        apply_schema(conn, SCHEMA_PATH)
        columns_after = _existing_columns(conn, role)
        if cross_user_password is not None:
            _grant_cross_user(conn, role)
    finally:
        conn.close()

    tables_created = len(set(TABLES) - before)
    logger.info("db init: schema applied, %d table(s) created.", tables_created)
    # Only columns of tables that existed before: a new table's columns came with it.
    columns_added = sorted(
        f"{table}.{column}" for table, column in columns_after - columns_before if table in before
    )
    if columns_added:
        logger.info(
            "db init: %d column(s) added to existing tables: %s.",
            len(columns_added),
            ", ".join(columns_added),
        )
    if cross_user_password is None:
        # Not a failure: every per-user path works without it. The startup sweep and `agent
        # usage` across users need it.
        logger.warning(
            "db init: AGENT_CROSS_USER_DATABASE_URL is not set, so no cross-user role was set up; "
            "the startup sweep and cross-user usage reports won't run."
        )
    else:
        logger.info(
            "db init: cross-user role %r %s.",
            CROSS_USER_ROLE,
            "created" if cross_user_created else "already present",
        )

    created_any = (
        role_created or schema_created or tables_created or columns_added or cross_user_created
    )
    return {
        "status": STATUS_OK if created_any else STATUS_NOTHING_TO_DO,
        "role": role,
        "role_created": role_created,
        "schema_created": schema_created,
        "tables_created": tables_created,
        "tables_total": len(TABLES),
        "columns_added": columns_added,
        "cross_user_role": CROSS_USER_ROLE if cross_user_password is not None else None,
        "cross_user_created": cross_user_created,
    }


def _cross_user_password(settings: Settings) -> str | None:
    """The cross-user role's password from its URL, or None when the URL isn't set.

    The role is fixed by name for the reason `ROLE` is: a URL naming `agent` or the admin role
    would otherwise hand that role BYPASSRLS.
    """
    if not settings.cross_user_database_url:
        return None
    info = conninfo_to_dict(settings.cross_user_database_url)
    if not info.get("user") or not info.get("password"):
        raise SettingsError("AGENT_CROSS_USER_DATABASE_URL must include a user and a password")
    if info["user"] != CROSS_USER_ROLE:
        raise SettingsError(
            f"AGENT_CROSS_USER_DATABASE_URL's user must be '{CROSS_USER_ROLE}' (docs/schema.md)"
        )
    return info["password"]


def _grant_cross_user(conn, schema: str) -> None:
    """Granted by the tables' owner, `agent`. GRANT is idempotent, so a rerun changes nothing."""
    role = sql.Identifier(CROSS_USER_ROLE)
    with transaction(conn):
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), role)
            )
            cur.execute(
                sql.SQL("GRANT SELECT ON {} TO {}").format(
                    sql.SQL(", ").join(map(sql.Identifier, _CROSS_USER_READS)), role
                )
            )
            cur.execute(
                sql.SQL("GRANT UPDATE ({}) ON {} TO {}").format(
                    sql.SQL(", ").join(map(sql.Identifier, _CROSS_USER_RUN_UPDATES)),
                    sql.Identifier("runs"),
                    role,
                )
            )


def _existing_tables(conn, schema: str) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_name = ANY(%s)",
            (schema, list(TABLES)),
        )
        return {row[0] for row in cur.fetchall()}


def _existing_columns(conn, schema: str) -> set[tuple[str, str]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = ANY(%s)",
            (schema, list(TABLES)),
        )
        return {(row[0], row[1]) for row in cur.fetchall()}


def _role_exists(admin_conn, role: str) -> bool:
    with admin_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        return cur.fetchone() is not None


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
