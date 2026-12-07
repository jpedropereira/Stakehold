"""Read-only consumption rollups over recorded model attempts."""

import csv
import sys
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from agent.settings import SettingsError, load_settings
from psycopg import Error
from psycopg_pool import PoolTimeout
from shared.db.pool import connection_pool

_GROUPS = {
    "day": "(calls.finished_at AT TIME ZONE 'UTC')::date",
    "user": "calls.user_id",
    "conversation": "runs.conversation_id",
    "run": "calls.run_id",
}
_COLUMNS = (
    "runs",
    "model_calls",
    "failed_or_aborted_calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cost_usd",
    "cache_efficiency",
)


def report_window(
    since: date | None, until: date | None, *, today: date
) -> tuple[datetime, datetime]:
    last = until or today
    try:
        first = since or last - timedelta(days=6)
        end = last + timedelta(days=1)
    except OverflowError:
        raise ValueError("date window is out of range") from None
    if first > last:
        raise ValueError("--since must be on or before --until")
    return datetime.combine(first, time.min, UTC), datetime.combine(end, time.min, UTC)


def _rows(conn, group: str, user: UUID | None, start: datetime, end: datetime):
    key = _GROUPS[group]
    details = ", runs.outcome, runs.catalogue_model_id" if group == "run" else ""
    rows = conn.execute(
        f"""
        SELECT {key}, count(DISTINCT calls.run_id), count(*),
               count(*) FILTER (WHERE calls.status IN ('error', 'aborted')),
               sum(calls.input_tokens), sum(calls.output_tokens),
               sum(calls.cache_read_tokens), sum(calls.cache_write_tokens),
               sum(calls.cost_usd),
               coalesce(round(sum(calls.cache_read_tokens)::numeric /
                   nullif(sum(calls.input_tokens) + sum(calls.cache_read_tokens) +
                          sum(calls.cache_write_tokens), 0), 6), 0){details},
               array_agg(DISTINCT calls.pricing_version ORDER BY calls.pricing_version)
        FROM model_calls AS calls JOIN runs ON runs.id = calls.run_id
        WHERE calls.finished_at >= %s AND calls.finished_at < %s
          AND (%s::uuid IS NULL OR calls.user_id = %s)
        GROUP BY {key}{details}
        ORDER BY {key}
        """,
        (start, end, user, user),
    ).fetchall()
    versions = sorted({version for row in rows for version in row[-1]})
    return [row[:-1] for row in rows], versions


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _print_table(columns, rows) -> None:
    lines = [columns, *(tuple(map(_cell, row)) for row in rows)]
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    for line in lines:
        print(
            "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        )


def report(args) -> int:
    settings = load_settings()
    if not settings.cross_user_database_url:
        raise SettingsError("AGENT_CROSS_USER_DATABASE_URL is not set")
    start, end = args.window
    window = f"{start.date()} and {(end - timedelta(days=1)).date()} UTC"
    scope = "all users" if args.user is None else str(args.user)
    print(f"Reading model calls between {window}, for {scope}, by {args.by}", file=sys.stderr)
    try:
        with connection_pool(settings.cross_user_database_url) as pool:
            with pool.connection() as conn:
                conn.execute("SET TRANSACTION READ ONLY")
                rows, versions = _rows(conn, args.by, args.user, start, end)
    except (Error, PoolTimeout, ValueError) as exc:
        print(f"agent usage: database report failed ({type(exc).__name__})", file=sys.stderr)
        return 1

    columns = (args.by, *_COLUMNS)
    if args.by == "run":
        columns += ("outcome", "catalogue_model_id")
    if args.format == "csv":
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(map(_cell, row) for row in rows)
    elif rows:
        _print_table(columns, rows)

    if not rows:
        print(f"no model calls between {window}", file=sys.stderr)
    print(
        f"{len(rows)} groups between {window}. Pricing versions: {', '.join(versions) or 'none'}. "
        "Cost for streams that failed part-way is a lower bound.",
        file=sys.stderr,
    )
    return 0
