"""Bootstrapping a service's roles and schema in a Postgres instance it shares.

`app-postgres` hosts several services (portfolio, agent), each under its own non-superuser role
and like-named schema, and each with a cross-user role that bypasses row-level security for the
few paths that must see every user. Each service's `db init` runs these once on the instance's
admin connection. They live here rather than in one service because the steps, and above all
keeping a role's password out of the server log, must not drift between copies. What each
cross-user role is granted differs per service, so the grants stay in the service.
"""

from psycopg import sql
from shared.db.connection import transaction


def ensure_role_and_schema(admin_conn, role: str, password: str) -> bool:
    """Create the service's own non-superuser role and its like-named schema, if missing.

    Returns True if the role was created by this call, False if it already existed.

    `admin_conn` is a Postgres superuser only because the official postgres image's bootstrap
    (`POSTGRES_USER`) always grants that -- this is the one place that privilege gets used, so
    nothing after it (the rest of the caller's run, or the running app) ever holds it. Owning its
    own schema is sufficient isolation on its own: Postgres denies cross-schema access by default,
    so `role` gets no more reach than `schema`, and no GRANTs beyond AUTHORIZATION are needed.
    A role connecting under its own name gets this schema first on its search_path for free
    (Postgres's built-in `"$user"` entry), which is why nothing downstream has to
    schema-qualify a single table name.
    """
    created = False
    with transaction(admin_conn):
        with admin_conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is None:
                # CREATE ROLE embeds the password as a literal, not a bind parameter -- with
                # `log_statement=mod` (app-postgres's compose command) that would otherwise
                # write it to the server log verbatim. SET LOCAL reverts automatically when this
                # transaction commits, so it can't leak into later connections or statements.
                cur.execute("SET LOCAL log_statement = 'none'")
                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
                created = True
            cur.execute(
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(
                    sql.Identifier(role), sql.Identifier(role)
                )
            )
    return created


def ensure_cross_user_role(admin_conn, role: str, password: str, schema: str) -> None:
    """Create the service's cross-user role, which bypasses row-level security, if missing.

    BYPASSRLS can only be granted by a superuser, which is why this runs on the admin connection
    beside ensure_role_and_schema. The role is created with no privileges: the service grants it
    exactly what its cross-user paths need. It gets `schema` as its search_path, because unlike
    the service role it has no like-named schema for Postgres's "$user" entry to find."""
    with transaction(admin_conn):
        with admin_conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is None:
                # Same reason as in ensure_role_and_schema: keep the password out of the log.
                cur.execute("SET LOCAL log_statement = 'none'")
                cur.execute(
                    sql.SQL("CREATE ROLE {} LOGIN BYPASSRLS PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
            cur.execute(
                sql.SQL("ALTER ROLE {} SET search_path = {}").format(
                    sql.Identifier(role), sql.Identifier(schema)
                )
            )
