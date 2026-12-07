"""`agent usage`: the window, and the rollup printed as a table or CSV.

Presentation only. The query is `usage_rollup_repository`'s and the transaction
`usage_rollup_service`'s. The result goes to stdout, progress and the footer to stderr.
"""

import csv
import sys
from dataclasses import astuple
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from agent.observability.usage_rollup_service import read_rollup
from agent.settings import SettingsError, load_settings
from psycopg import Error
from psycopg_pool import PoolTimeout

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
_RUN_COLUMNS = ("outcome", "catalogue_model_id")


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
        if until is None:
            raise ValueError("--since must not be after today (UTC)")
        raise ValueError("--since must be on or before --until")
    return datetime.combine(first, time.min, UTC), datetime.combine(end, time.min, UTC)


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _print_table(columns, rows) -> None:
    lines = [columns, *rows]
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
        rollup = read_rollup(settings.cross_user_database_url, args.by, args.user, start, end)
    except (Error, PoolTimeout, ValueError) as exc:
        print(f"agent usage: database report failed ({type(exc).__name__})", file=sys.stderr)
        return 1

    by_run = args.by == "run"
    columns = (args.by, *_COLUMNS, *(_RUN_COLUMNS if by_run else ()))
    width = len(columns)
    rows = [tuple(map(_cell, astuple(row)[:width])) for row in rollup.rows]
    if args.format == "csv":
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
    elif rows:
        _print_table(columns, rows)

    if not rows:
        print(f"no model calls between {window}", file=sys.stderr)
    if args.by == "day":
        # Days are cut by each call's finished_at, so the daily runs don't sum to a run count.
        print(
            "A run counts on each UTC day it has calls: one that spans midnight is in two days' "
            "runs.",
            file=sys.stderr,
        )
    print(
        f"{len(rows)} groups between {window}. "
        f"Pricing versions: {', '.join(rollup.pricing_versions) or 'none'}. "
        "Cost for streams that failed part-way is a lower bound.",
        file=sys.stderr,
    )
    return 0
