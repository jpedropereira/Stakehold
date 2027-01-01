import logging
from contextlib import contextmanager
from datetime import date
from typing import NamedTuple

import pandas as pd
from shared.db.connection import transaction

logger = logging.getLogger(__name__)

_RAW_COLUMNS = [
    "source",
    "indicator_code",
    "region",
    "observation_date",
    "indicator_type",
    "frequency",
    "value",
    "unit",
]

# NUMERIC(20,6) -> 14 integer digits before the row is rejected by Postgres outright; guarded
# here (mirroring market_data/repository.py's _NUMERIC_BOUNDS) so one bad value from a provider
# drops just that row instead of aborting the whole COPY batch.
_RAW_NUMERIC_BOUNDS = {"value": 10**14}

_RATE_COLUMNS = [
    "source",
    "indicator_code",
    "region",
    "indicator_type",
    "measure",
    "observation_date",
    "frequency",
    "rate_value",
    "calculation_method",
]

# NUMERIC(18,8) -> 10 integer digits, same derivation as returns/repository.py's return columns.
_RATE_NUMERIC_BOUNDS = {"rate_value": 10**10}


class SavedRawIndicators(NamedTuple):
    """Rows and distinct identities committed by a raw macro upsert."""

    rows: int
    series: set[tuple[str, str, str]]


class SavedRates(NamedTuple):
    """What save_macro_indicator_rates actually stored, after dropping out-of-range rows."""

    rows: int
    series: int  # distinct (source, indicator_code, region) with at least one stored row


def save_raw_macro_indicators(conn, df: pd.DataFrame) -> SavedRawIndicators:
    """Upsert into raw_macro_indicators via a temp staging table -- same shape as
    market_data.repository.save_raw_market_data: COPY doesn't support ON CONFLICT directly, and
    FRED/Eurostat both restate recent figures (flash -> revised estimates), so overwriting on
    rerun is the normal case."""
    series = set()
    with transaction(conn), conn.cursor() as cur:
        cur.execute("""
            CREATE TEMP TABLE tmp_raw_macro_indicators (
                source VARCHAR(20), indicator_code VARCHAR(50), region VARCHAR(10),
                observation_date DATE, indicator_type VARCHAR(20), frequency VARCHAR(10),
                value NUMERIC(20,6), unit VARCHAR(100)
            ) ON COMMIT DROP
            """)

        with cur.copy(
            f"COPY tmp_raw_macro_indicators ({', '.join(_RAW_COLUMNS)}) FROM STDIN"
        ) as copy:
            for _, row in df.iterrows():
                out_of_range = _first_out_of_range(_RAW_NUMERIC_BOUNDS, row)
                if out_of_range is not None:
                    column, value = out_of_range
                    logger.warning(
                        "save_raw_macro_indicators: dropping %s %s %s -- %s=%s is out of range "
                        "for its column, skipping this row.",
                        row["source"],
                        row["indicator_code"],
                        row["observation_date"],
                        column,
                        value,
                    )
                    continue
                copy.write_row([row[column] for column in _RAW_COLUMNS])
                series.add((row["source"], row["indicator_code"], row["region"]))

        cur.execute("""
            INSERT INTO raw_macro_indicators (source, indicator_code, region, observation_date,
                                               indicator_type, frequency, value, unit)
            SELECT source, indicator_code, region, observation_date, indicator_type, frequency,
                   value, unit
            FROM tmp_raw_macro_indicators
            ON CONFLICT (source, indicator_code, region, observation_date) DO UPDATE SET
                indicator_type = EXCLUDED.indicator_type,
                frequency = EXCLUDED.frequency,
                value = EXCLUDED.value,
                unit = EXCLUDED.unit
            """)
        written = cur.rowcount
    return SavedRawIndicators(rows=written, series=series)


@contextmanager
def serialized_rebuild(conn):
    """Lock before reading so a waiting rebuild sees the previous writer's latest inputs.

    The save commits the replacement. Also end the transaction on an empty read or error.
    """
    with transaction(conn):
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext('data_store.macro_indicator_rates'))"
            )
        yield


def get_raw_indicators(conn) -> pd.DataFrame:
    """Read the entire history across all frequencies for a single rebuild."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT {', '.join(_RAW_COLUMNS)} FROM raw_macro_indicators")
        rows = cur.fetchall()
    return pd.DataFrame(rows, columns=_RAW_COLUMNS)


def save_macro_indicator_rates(conn, df: pd.DataFrame) -> SavedRates:
    """Replace everything in macro_indicator_rates with df, in one transaction.

    df is always a full rebuild, so the old rows are deleted rather than upserted over. An upsert
    would keep rows the rebuild no longer produces: a series switched from source_reported to
    yoy_pct_change has no rate for its first year, and those months would stay behind under the
    old measure. A failure rolls the delete back, leaving the previous rates in place."""
    rows = 0
    series = set()
    with transaction(conn), conn.cursor() as cur:
        cur.execute("DELETE FROM macro_indicator_rates")

        with cur.copy(
            f"COPY macro_indicator_rates ({', '.join(_RATE_COLUMNS)}) FROM STDIN"
        ) as copy:
            for _, row in df.iterrows():
                out_of_range = _first_out_of_range(_RATE_NUMERIC_BOUNDS, row)
                if out_of_range is not None:
                    column, value = out_of_range
                    logger.warning(
                        "save_macro_indicator_rates: dropping %s %s %s %s -- %s=%s is out of "
                        "range for its column, skipping this row.",
                        row["source"],
                        row["indicator_code"],
                        row["region"],
                        row["observation_date"],
                        column,
                        value,
                    )
                    continue
                copy.write_row([row[column] for column in _RATE_COLUMNS])
                rows += 1
                series.add((row["source"], row["indicator_code"], row["region"]))
    return SavedRates(rows=rows, series=len(series))


# One row per series in macro_indicator_rates. The labels and the unit come from the newest
# observation, so a label a source has since changed can't split a series in two. The unit is only
# in the raw table. Raw rows are never deleted and both tables share a key, so the join drops
# nothing.
_RATE_SERIES_SELECT = """
    SELECT s.source, s.indicator_code, s.region, r.indicator_type, r.measure, r.frequency,
           raw.unit, s.first_date, s.last_date
    FROM (
        SELECT source, indicator_code, region,
               MIN(observation_date) AS first_date, MAX(observation_date) AS last_date
        FROM macro_indicator_rates
        GROUP BY source, indicator_code, region
    ) s
    JOIN macro_indicator_rates r
      ON (r.source, r.indicator_code, r.region, r.observation_date)
       = (s.source, s.indicator_code, s.region, s.last_date)
    JOIN raw_macro_indicators raw
      ON (raw.source, raw.indicator_code, raw.region, raw.observation_date)
       = (s.source, s.indicator_code, s.region, s.last_date)
"""


def list_rate_series(conn) -> list[tuple]:
    """Every series with stored rates: source, indicator_code, region, indicator_type, measure,
    frequency, the source's unit for the raw value, first and last observation dates."""
    with conn.cursor() as cur:
        cur.execute(f"{_RATE_SERIES_SELECT} ORDER BY s.source, s.indicator_code, s.region")
        return cur.fetchall()


def get_rate_series_info(conn, source: str, indicator_code: str, region: str) -> tuple | None:
    """One series' row, in list_rate_series' column order, or None if it has no stored rates."""
    with conn.cursor() as cur:
        cur.execute(
            f"{_RATE_SERIES_SELECT} "
            "WHERE s.source = %s AND s.indicator_code = %s AND s.region = %s",
            (source, indicator_code, region),
        )
        return cur.fetchone()


def get_rate_observations(
    conn, source: str, indicator_code: str, region: str, start: date, end: date
) -> list[tuple]:
    """(observation_date, rate_value) of one series in [start, end], both ends inclusive, oldest
    first."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT observation_date, rate_value
            FROM macro_indicator_rates
            WHERE source = %s AND indicator_code = %s AND region = %s
              AND observation_date BETWEEN %s AND %s
            ORDER BY observation_date
            """,
            (source, indicator_code, region, start, end),
        )
        return cur.fetchall()


# Deliberately not market_data/repository.py's _cast_value + parallel-lists shape: that helper
# exists to int-cast the `volume` column, a per-column-type need neither raw_macro_indicators nor
# macro_indicator_rates has, so indexing the row dict directly (bounds: column -> limit) is the
# simpler, complete version here rather than carrying an unused cast step. Still the same
# guarded-COPY *pattern* as market_data/returns/fx -- a shared helper for that pattern belongs in
# shared/db/connection.py, but consolidating all five call sites is its own change, out of scope
# for this one.
def _first_out_of_range(bounds: dict[str, int], row) -> tuple[str, object] | None:
    for column, bound in bounds.items():
        value = row[column]
        if value is not None and not pd.isna(value) and abs(value) >= bound:
            return column, value
    return None
