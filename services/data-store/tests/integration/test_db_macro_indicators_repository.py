import os
from dataclasses import replace
from datetime import date
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from data_store.config_loader import load_macro_series
from data_store.macro.calculator import compute_indicator_rates
from data_store.macro.repository import (
    _RATE_COLUMNS,
    _RAW_COLUMNS,
    get_raw_indicators,
    save_macro_indicator_rates,
    save_raw_macro_indicators,
)
from data_store.macro.series import (
    SOURCE_REPORTED,
    YOY_PCT_CHANGE,
    MacroSeriesConfig,
    SeriesTreatment,
)
from data_store.pipeline import calculate_macro_indicator_rates, ingest_macro_indicators
from shared.db.connection import apply_schema

pytestmark = pytest.mark.integration

SCHEMA_PATH = Path(__file__).parents[2] / "src" / "data_store" / "db" / "schema.sql"


_open_connections = []


def _open():
    conn = psycopg.connect(os.environ["DATABASE_URL"])
    _open_connections.append(conn)
    return conn


def _connect():
    conn = _open()
    apply_schema(conn, SCHEMA_PATH)
    return conn


def make_raw_df(rows):
    return pd.DataFrame(rows, columns=_RAW_COLUMNS)


@pytest.fixture(autouse=True)
def clean_tables():
    def _delete():
        conn = _connect()
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM raw_macro_indicators WHERE indicator_code = %s OR region = %s",
                ("TEST", "TEST"),
            )
            cur.execute("DELETE FROM macro_indicator_rates WHERE region = %s", ("TEST",))
        conn.commit()
        conn.close()

    _delete()
    yield
    # A test that failed before closing its connection would hold its locks, and the migration
    # test's DROP TABLE would then wait on them forever instead of the run reporting the failure.
    while _open_connections:
        _open_connections.pop().close()
    _delete()


def test_save_raw_macro_indicators_inserts_new_rows():
    conn = _connect()
    df = make_raw_df(
        [["fred", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 300.1, "Index"]]
    )

    saved = save_raw_macro_indicators(conn, df)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT value, unit FROM raw_macro_indicators "
            "WHERE source = %s AND indicator_code = %s AND region = %s AND observation_date = %s",
            ("fred", "TEST", "TEST", date(2024, 1, 1)),
        )
        value, unit = cur.fetchone()

    assert saved.rows == 1
    assert saved.series == {("fred", "TEST", "TEST")}
    assert float(value) == 300.1
    assert unit == "Index"
    conn.close()


def test_save_raw_macro_indicators_upserts_on_rerun_with_a_restated_value():
    conn = _connect()
    original = make_raw_df(
        [["fred", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 300.1, "Index"]]
    )
    restated = make_raw_df(
        [["fred", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 300.5, "Index"]]
    )

    save_raw_macro_indicators(conn, original)
    save_raw_macro_indicators(conn, restated)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT value FROM raw_macro_indicators "
            "WHERE source = %s AND indicator_code = %s AND region = %s AND observation_date = %s",
            ("fred", "TEST", "TEST", date(2024, 1, 1)),
        )
        (value,) = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*) FROM raw_macro_indicators WHERE indicator_code = %s", ("TEST",)
        )
        (total,) = cur.fetchone()

    assert float(value) == 300.5
    assert total == 1  # overwritten in place, not duplicated
    conn.close()


def test_save_raw_macro_indicators_keeps_distinct_sources_independent():
    conn = _connect()
    fred_row = make_raw_df(
        [["fred", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 300.1, "Index"]]
    )
    eurostat_row = make_raw_df(
        [["eurostat", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 2.8, "Rate"]]
    )

    save_raw_macro_indicators(conn, fred_row)
    save_raw_macro_indicators(conn, eurostat_row)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM raw_macro_indicators WHERE indicator_code = %s", ("TEST",)
        )
        (total,) = cur.fetchone()

    assert total == 2
    conn.close()


def test_get_raw_indicators_returns_every_stored_row():
    conn = _connect()
    save_raw_macro_indicators(
        conn,
        make_raw_df(
            [
                ["fred", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 300.1, "Index"],
                ["fred", "TEST", "TEST", date(2024, 2, 1), "inflation", "monthly", 300.5, "Index"],
            ]
        ),
    )

    result = get_raw_indicators(conn)
    test_rows = result[result["indicator_code"] == "TEST"]

    assert len(test_rows) == 2
    conn.close()


def test_calculate_macro_indicator_rates_round_trip_against_a_live_database():
    # Full pipeline: land raw rows, read them back, compute rates, save them, read the result --
    # exercises the real NUMERIC(18,8)/COPY path the unit tests' fake cursor can't.
    conn = _connect()
    rows = [
        ["eurostat", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 2.8, "Rate"],
        ["eurostat", "TEST", "TEST", date(2024, 2, 1), "inflation", "monthly", 2.6, "Rate"],
    ]
    save_raw_macro_indicators(conn, make_raw_df(rows))

    raw = get_raw_indicators(conn)
    rates = compute_indicator_rates(
        raw[raw["indicator_code"] == "TEST"],
        {("eurostat", "TEST"): SeriesTreatment("yoy_pct", SOURCE_REPORTED)},
    )
    saved = save_macro_indicator_rates(conn, rates)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT rate_value, calculation_method FROM macro_indicator_rates "
            "WHERE region = %s AND observation_date = %s",
            ("TEST", date(2024, 1, 1)),
        )
        rate_value, calculation_method = cur.fetchone()

    assert saved.rows == 2
    assert float(rate_value) == 2.8
    assert calculation_method == "source_reported"
    conn.close()


def test_save_macro_indicator_rates_restates_a_row_and_bumps_calculated_at():
    conn = _connect()
    first = pd.DataFrame(
        [
            [
                "eurostat",
                "TEST",
                "TEST",
                "inflation",
                "yoy_pct",
                date(2024, 1, 1),
                "monthly",
                2.8,
                "source_reported",
            ]
        ],
        columns=_RATE_COLUMNS,
    )
    second = first.copy()
    second["rate_value"] = 3.1

    save_macro_indicator_rates(conn, first)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT calculated_at FROM macro_indicator_rates "
            "WHERE region = %s AND observation_date = %s",
            ("TEST", date(2024, 1, 1)),
        )
        (first_calculated_at,) = cur.fetchone()

    save_macro_indicator_rates(conn, second)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT rate_value, calculated_at FROM macro_indicator_rates "
            "WHERE region = %s AND observation_date = %s",
            ("TEST", date(2024, 1, 1)),
        )
        rate_value, second_calculated_at = cur.fetchone()

    assert float(rate_value) == 3.1
    assert second_calculated_at >= first_calculated_at
    conn.close()


def test_two_series_of_one_type_in_one_region_are_both_stored():
    conn = _connect()
    rows = []
    for code, base in (("TEST", 100.0), ("TEST_CORE", 200.0)):
        rows += [
            ["fred", code, "TEST", date(2023, m, 1), "inflation", "monthly", base + m, "Index"]
            for m in range(1, 13)
        ]
        rows.append(
            ["fred", code, "TEST", date(2024, 1, 1), "inflation", "monthly", base * 1.1, "Index"]
        )
    save_raw_macro_indicators(conn, make_raw_df(rows))

    raw = get_raw_indicators(conn)
    rates = compute_indicator_rates(
        raw[raw["region"] == "TEST"],
        {
            ("fred", "TEST"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
            ("fred", "TEST_CORE"): SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
        },
    )
    saved = save_macro_indicator_rates(conn, rates)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT indicator_code, measure, rate_value FROM macro_indicator_rates "
            "WHERE region = %s ORDER BY indicator_code",
            ("TEST",),
        )
        stored = cur.fetchall()

    assert saved.rows == 2
    assert [(code, measure) for code, measure, _ in stored] == [
        ("TEST", "yoy_pct"),
        ("TEST_CORE", "yoy_pct"),
    ]
    assert float(stored[0][2]) == pytest.approx((110.0 / 101.0 - 1) * 100)
    assert float(stored[1][2]) == pytest.approx((220.0 / 201.0 - 1) * 100)
    conn.close()


def _rate_columns(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = 'macro_indicator_rates'"
        )
        return {name for (name,) in cur.fetchall()}


def test_applying_the_schema_rebuilds_a_rates_table_without_series_identity():
    # A database created before MC-1 has the old table, keyed by indicator_type. The schema
    # drops it and creates the new one; calculate-macro-indicator-rates then refills it.
    conn = _open()
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS macro_indicator_rates")
        cur.execute("""
            CREATE TABLE macro_indicator_rates (
                source              VARCHAR(20)    NOT NULL,
                region              VARCHAR(10)    NOT NULL,
                indicator_type      VARCHAR(20)    NOT NULL,
                observation_date    DATE           NOT NULL,
                frequency           VARCHAR(10)    NOT NULL,
                rate_value          NUMERIC(18,8)  NOT NULL,
                calculation_method  VARCHAR(30)    NOT NULL,
                calculated_at       TIMESTAMPTZ    NOT NULL DEFAULT now(),
                PRIMARY KEY (source, region, indicator_type, observation_date)
            )
            """)
        cur.execute("""
            INSERT INTO macro_indicator_rates (source, region, indicator_type, observation_date,
                                               frequency, rate_value, calculation_method)
            VALUES ('eurostat', 'TEST', 'inflation', '2024-01-01', 'monthly', 2.8,
                    'source_reported')
            """)
    conn.commit()

    apply_schema(conn, SCHEMA_PATH)

    assert {"indicator_code", "measure"} <= _rate_columns(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM macro_indicator_rates")
        assert cur.fetchone() == (0,)
    conn.close()


def test_applying_the_schema_again_keeps_rates_already_written():
    conn = _connect()
    rate = pd.DataFrame(
        [
            [
                "eurostat",
                "TEST",
                "TEST",
                "inflation",
                "yoy_pct",
                date(2024, 1, 1),
                "monthly",
                2.8,
                "source_reported",
            ]
        ],
        columns=_RATE_COLUMNS,
    )
    save_macro_indicator_rates(conn, rate)

    apply_schema(conn, SCHEMA_PATH)

    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM macro_indicator_rates WHERE region = %s", ("TEST",))
        assert cur.fetchone() == (1,)
    conn.close()


def test_changing_a_series_calculation_method_leaves_no_rows_from_the_old_one():
    # Passed through, the series has a rate for all 13 months. As a YoY change its first 12 have
    # none, and they must not survive from the earlier run labelled with the old measure.
    conn = _connect()
    rows = [
        ["fred", "TEST", "TEST", date(2023, m, 1), "inflation", "monthly", 100.0 + m, "Index"]
        for m in range(1, 13)
    ] + [["fred", "TEST", "TEST", date(2024, 1, 1), "inflation", "monthly", 110.0, "Index"]]
    save_raw_macro_indicators(conn, make_raw_df(rows))
    raw = get_raw_indicators(conn)
    raw = raw[raw["region"] == "TEST"]

    for treatment in (
        SeriesTreatment("index", SOURCE_REPORTED),
        SeriesTreatment("yoy_pct", YOY_PCT_CHANGE),
    ):
        rates = compute_indicator_rates(raw, {("fred", "TEST"): treatment})
        save_macro_indicator_rates(conn, rates)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT observation_date, measure, calculation_method FROM macro_indicator_rates "
            "WHERE region = %s",
            ("TEST",),
        )
        assert cur.fetchall() == [(date(2024, 1, 1), "yoy_pct", "yoy_pct_change")]
    conn.close()


def test_a_failed_save_keeps_the_rates_already_stored():
    conn = _connect()
    row = ["eurostat", "TEST", "TEST", "inflation", "yoy_pct", date(2024, 1, 1), "monthly", 2.8]
    good = pd.DataFrame([[*row, "source_reported"]], columns=_RATE_COLUMNS)
    save_macro_indicator_rates(conn, good)

    # The same key twice breaks the primary key after the old rows have been deleted.
    with pytest.raises(psycopg.errors.UniqueViolation):
        save_macro_indicator_rates(conn, pd.concat([good, good]))

    with conn.cursor() as cur:
        cur.execute("SELECT rate_value FROM macro_indicator_rates WHERE region = %s", ("TEST",))
        assert [float(value) for (value,) in cur.fetchall()] == [2.8]
    conn.close()


def test_catalogue_ingest_and_calculate_round_trip(monkeypatch):
    catalogue = load_macro_series(
        Path(__file__).resolve().parents[2] / "config/macro_series.yaml.example"
    )
    catalogue = [s for s in catalogue if s.frequency != "daily"]

    # A fresh install never ingests the disabled entries (prc_hicp_manr, frozen by Eurostat), so
    # they have no rows to calculate; only the enabled series make the round trip.
    ingested = [s for s in catalogue if s.enabled]

    class FakeFred:
        def __init__(self, *, api_key):
            pass

        def get_series(self, code):
            if code == "GDPC1":
                dates = pd.date_range("2023-01-01", periods=5, freq="QS")
                return pd.Series([100.0] * 4 + [110.0], index=dates)
            dates = pd.date_range("2023-01-01", periods=13, freq="MS")
            return (
                pd.Series([100.0] * 12 + [110.0], index=dates)
                if code != "UNRATE"
                else pd.Series([4.2] * 13, index=dates)
            )

    def fake_eurostat(code, *, flags, filter_pars):
        metadata = {key: values[0] for key, values in filter_pars.items() if key != "geo"}
        period = "2024-Q1" if code == "namq_10_gdp" else "2024-01"
        value = 3.1 if filter_pars.get("coicop18") == ["TOT_X_NRG_FOOD"] else 2.5
        return pd.DataFrame(
            [{**metadata, "geo\\TIME_PERIOD": filter_pars["geo"][0], period: value}]
        )

    monkeypatch.setattr("data_store.macro.fred_source.Fred", FakeFred)
    monkeypatch.setattr("data_store.macro.eurostat_source.eurostat.get_data_df", fake_eurostat)
    conn = _connect()
    # The disposable database fixture also has tests that rebuild the entire rates table.
    # Remove just these catalogue identities on exit so subsequent tests see their own data.
    try:
        for _ in range(2):
            ingest = ingest_macro_indicators(conn, fred_api_key="test-key", series=catalogue)
            assert ingest["status"] == "ok"
            assert ingest["rows_saved"] == 89
            calculated = calculate_macro_indicator_rates(conn, series=catalogue)
            assert calculated["status"] == "ok"
            assert calculated["series_total"] == len(ingested)
            assert calculated["rows_saved"] == 25
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT source, indicator_code, region, measure, rate_value "
                    "FROM macro_indicator_rates WHERE observation_date = %s",
                    (date(2024, 1, 1),),
                )
                rows = {
                    (source, code, region): (measure, float(value))
                    for source, code, region, measure, value in cur.fetchall()
                }
            assert set(rows) == {(s.source, s.indicator_code, s.region) for s in ingested}
            for spec in ingested:
                measure, value = rows[(spec.source, spec.indicator_code, spec.region)]
                assert measure == spec.measure
                expected = (
                    4.2
                    if spec.indicator_code == "UNRATE"
                    else (2.5 if spec.source == "eurostat" else 10.0)
                )
                if spec.indicator_code == "prc_hicp_minr_core":
                    expected = 3.1
                assert value == pytest.approx(expected)
            # Headline and core HICP share a dataset and are stored side by side.
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT indicator_code, value FROM raw_macro_indicators "
                    "WHERE source = %s AND region = %s AND observation_date = %s "
                    "AND indicator_code IN (%s, %s)",
                    ("eurostat", "EA", date(2024, 1, 1), "prc_hicp_minr", "prc_hicp_minr_core"),
                )
                raw_rows = {code: float(value) for code, value in cur.fetchall()}
            assert raw_rows == {"prc_hicp_minr": 2.5, "prc_hicp_minr_core": 3.1}

        # Pause Eurostat ingestion after both sources have historical data. Existing rates
        # must still survive a complete monthly rebuild and remain successful.
        us_only = [
            replace(spec, enabled=False) if spec.source == "eurostat" else spec
            for spec in catalogue
        ]

        def unexpected_eurostat(*args, **kwargs):
            pytest.fail("disabled Eurostat series was fetched")

        monkeypatch.setattr(
            "data_store.macro.eurostat_source.eurostat.get_data_df", unexpected_eurostat
        )
        ingest = ingest_macro_indicators(conn, fred_api_key="test-key", series=us_only)
        assert ingest["status"] == "ok"
        assert ingest["series_total"] == 7
        assert ingest["series_failed"] == 0
        assert ingest["rows_saved"] == 83
        calculated = calculate_macro_indicator_rates(conn, series=us_only)
        assert calculated["status"] == "ok"
        assert calculated["series_total"] == len(ingested)
        assert calculated["rows_saved"] == 25
        with conn.cursor() as cur:
            cur.execute(
                "SELECT source, indicator_code, region, measure, rate_value "
                "FROM macro_indicator_rates WHERE observation_date = %s",
                (date(2024, 1, 1),),
            )
            after_disable = {
                (source, code, region): (measure, float(value))
                for source, code, region, measure, value in cur.fetchall()
            }
        assert after_disable == rows
    finally:
        with conn.cursor() as cur:
            for spec in catalogue:
                identity = (spec.source, spec.indicator_code, spec.region)
                cur.execute(
                    "DELETE FROM macro_indicator_rates "
                    "WHERE source = %s AND indicator_code = %s AND region = %s",
                    identity,
                )
                cur.execute(
                    "DELETE FROM raw_macro_indicators "
                    "WHERE source = %s AND indicator_code = %s AND region = %s",
                    identity,
                )
        conn.commit()
        conn.close()


def test_moving_a_series_from_ea20_to_ea21_under_its_code_leaves_no_ea20_rows(monkeypatch):
    """The EA alias moved from Eurostat's EA20 to EA21 under the same indicator codes. That is
    safe only because EA21 restates every date EA20 had and both tables overwrite by identity
    and date: after one re-ingest and rebuild, no EA20 figure may survive in either table."""
    ea20 = MacroSeriesConfig(
        source="eurostat",
        source_code="prc_hicp_minr",
        indicator_code="TEST",
        region="TEST",
        indicator_type="inflation",
        frequency="monthly",
        measure="yoy_pct",
        calculation_method=SOURCE_REPORTED,
        unit="Annual rate of change (HICP, all-items, ECOICOP ver. 2)",
        filters={"geo": ["EA20"], "unit": ["RCH_A"], "coicop18": ["TOTAL"]},
    )
    ea21 = replace(ea20, filters=dict(ea20.filters, geo=["EA21"]))
    by_geo = {
        "EA20": {"2024-01": 2.0, "2024-02": 2.1, "2024-03": 2.2},
        "EA21": {"2024-01": 2.1, "2024-02": 2.1, "2024-03": 2.3},
    }

    def fake_eurostat(code, *, flags, filter_pars):
        geo = filter_pars["geo"][0]
        metadata = {key: values[0] for key, values in filter_pars.items() if key != "geo"}
        return pd.DataFrame([{**metadata, "geo\\TIME_PERIOD": geo, **by_geo[geo]}])

    monkeypatch.setattr("data_store.macro.eurostat_source.eurostat.get_data_df", fake_eurostat)
    conn = _connect()
    for spec in (ea20, ea21):
        assert ingest_macro_indicators(conn, fred_api_key=None, series=[spec])["rows_saved"] == 3
        calculate_macro_indicator_rates(conn, series=[spec])

    expected = {date(2024, 1, 1): 2.1, date(2024, 2, 1): 2.1, date(2024, 3, 1): 2.3}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT observation_date, value FROM raw_macro_indicators "
            "WHERE source = 'eurostat' AND indicator_code = 'TEST' AND region = 'TEST'"
        )
        raw = {day: float(value) for day, value in cur.fetchall()}
        cur.execute(
            "SELECT observation_date, rate_value FROM macro_indicator_rates "
            "WHERE source = 'eurostat' AND indicator_code = 'TEST' AND region = 'TEST'"
        )
        rates = {day: float(value) for day, value in cur.fetchall()}
    conn.close()
    assert raw == expected
    assert rates == expected


def test_daily_and_monthly_rates_survive_serialized_rebuilds(monkeypatch):
    from data_store import pipeline, read_flows

    conn = _connect()
    other = _open()
    catalogue = load_macro_series(Path(__file__).parents[2] / "config/macro_series.yaml.example")
    specs = [replace(s, region="TEST") for s in catalogue if s.indicator_code in {"DFR", "UNRATE"}]
    save_raw_macro_indicators(
        conn,
        make_raw_df(
            [
                ["fred", "UNRATE", "TEST", date(2024, 1, 1), "labour", "monthly", 4, "percent"],
                *[
                    [
                        "ecb",
                        "DFR",
                        "TEST",
                        date(2024, 1, day),
                        "policy_rate",
                        "daily",
                        -0.5,
                        "percent",
                    ]
                    for day in (5, 2, 3)
                ],
            ]
        ),
    )

    def compute_while_another_rebuild_attempts_to_start(raw, treatments):
        patch.setattr(pipeline, "compute_indicator_rates", compute_indicator_rates)
        other.execute("SET LOCAL lock_timeout = '250ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            calculate_macro_indicator_rates(other, series=specs)
        other.rollback()
        return compute_indicator_rates(raw, treatments)

    with monkeypatch.context() as patch:
        patch.setattr(
            pipeline, "compute_indicator_rates", compute_while_another_rebuild_attempts_to_start
        )
        calculate_macro_indicator_rates(conn, series=specs)
    other.execute("SET LOCAL lock_timeout = '2s'")
    calculate_macro_indicator_rates(other, series=specs)
    info = read_flows.macro_series_list(other)["series"]
    assert {(s["code"], s["frequency"]) for s in info if s["region"] == "TEST"} == {
        ("DFR", "daily"),
        ("UNRATE", "monthly"),
    }
    result = read_flows.macro_series(
        other, "ecb", "DFR", "TEST", date(2024, 1, 2), date(2024, 1, 4)
    )
    assert result["points"] == [{"date": date(2024, 1, d), "value": -0.5} for d in (2, 3)]
