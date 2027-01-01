"""What portfolio's read-only cross-user role may read. `portfolio db init` creates the role with
shared.db.roles.ensure_cross_user_role and grants it these tables.

Row-level security (db/schema.sql) shows the service role only one user's rows at a time. The
few reads that must enumerate across users connect as this second role instead: it bypasses
RLS, and it can only SELECT. See docs/architecture.md's "User isolation".
"""

from psycopg import sql
from shared.db.connection import transaction

# What the cross-user role may read: exactly the tables its enumeration queries touch
# (accounts_repository.list_user_ids, positions_repository.list_accounts_holding,
# transactions_repository.list_accounts_using_instrument and list_distinct_instruments_all),
# plus ticker_mappings for the admin unmapped list. SELECT only -- it can never write.
_CROSS_USER_READABLE_TABLES = ("accounts", "transactions", "position_snapshots", "ticker_mappings")


def grant_cross_user_reads(conn, role: str, schema: str) -> None:
    """SELECT on the cross-user tables, granted by their owner (the service role). GRANT is
    idempotent, so a rerun changes nothing."""
    with transaction(conn):
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT ON {} TO {}").format(
                    sql.SQL(", ").join(sql.Identifier(t) for t in _CROSS_USER_READABLE_TABLES),
                    sql.Identifier(role),
                )
            )
