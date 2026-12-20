from datetime import date
from decimal import Decimal

import data_store.read_flows as read_flows
import pytest

# As the repository returns them: source, code, region, category, measure, frequency, the
# source's unit, first date, last date.
CPI = (
    "fred",
    "CPIAUCSL",
    "US",
    "inflation",
    "yoy_pct",
    "monthly",
    "Index 1982-1984=100",
    date(1948, 1, 1),
    date(2024, 3, 1),
)
ESI = (
    "eurostat",
    "ei_bssi_m_r2",
    "EA",
    "sentiment",
    "index",
    "monthly",
    "Index 2000-2020=100",
    date(1985, 1, 1),
    date(2024, 3, 1),
)
CPI_INFO = {
    "source": "fred",
    "code": "CPIAUCSL",
    "region": "US",
    "category": "inflation",
    "measure": "yoy_pct",
    "frequency": "monthly",
    "unit": "percent",
    "first_date": date(1948, 1, 1),
    "last_date": date(2024, 3, 1),
}


class FakeMacroRepo:
    def __init__(self, series=(), observations=()):
        self._series = list(series)
        self._observations = list(observations)

    def list_rate_series(self, conn):
        return self._series

    def get_rate_series_info(self, conn, source, code, region):
        return next((s for s in self._series if s[:3] == (source, code, region)), None)

    def get_rate_observations(self, conn, source, code, region, start, end):
        return [(d, value) for d, value in self._observations if start <= d <= end]


@pytest.fixture
def stored(monkeypatch, caplog):
    caplog.set_level("INFO")

    def store(series=(), observations=()):
        monkeypatch.setattr(read_flows, "macro_repository", FakeMacroRepo(series, observations))

    return store


def test_the_list_describes_each_series_in_the_unit_it_is_served_in(stored, caplog):
    stored([ESI, CPI])

    series = read_flows.macro_series_list(None)["series"]

    assert series[1] == CPI_INFO
    assert (series[0]["code"], series[0]["unit"]) == ("ei_bssi_m_r2", "Index 2000-2020=100")
    assert "2 series" in caplog.text


def test_an_empty_table_is_an_empty_list_and_a_warning(stored, caplog):
    stored()

    assert read_flows.macro_series_list(None) == {"series": []}
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "calculate-macro-indicator-rates" in caplog.text


def test_a_series_carries_its_description_and_the_points_in_range(stored, caplog):
    stored(
        [CPI],
        [(date(2024, 1, 1), Decimal("3.1")), (date(2024, 2, 1), Decimal("3.2"))],
    )

    result = read_flows.macro_series(
        None, "fred", "CPIAUCSL", "US", date(2024, 2, 1), date(2024, 12, 31)
    )

    assert result == {
        **CPI_INFO,
        "points": [{"date": date(2024, 2, 1), "value": Decimal("3.2")}],
    }
    assert "1 point(s)" in caplog.text


def test_an_empty_range_keeps_the_whole_series_coverage(stored, caplog):
    stored([CPI], [(date(2024, 1, 1), Decimal("3.1"))])

    result = read_flows.macro_series(
        None, "fred", "CPIAUCSL", "US", date(1930, 1, 1), date(1930, 12, 31)
    )

    assert result == {**CPI_INFO, "points": []}
    assert "no observations in range" in caplog.text
    assert all(r.levelname == "INFO" for r in caplog.records)


@pytest.mark.parametrize(
    "key",
    [("ecb", "CPIAUCSL", "US"), ("fred", "TYPO", "US"), ("fred", "CPIAUCSL", "EA")],
    ids=["source", "code", "region"],
)
def test_a_key_that_matches_no_series_raises(stored, caplog, key):
    stored([CPI])

    with pytest.raises(read_flows.MacroSeriesNotFound):
        read_flows.macro_series(None, *key, date(2024, 1, 1), date(2024, 12, 31))

    assert any(r.levelname == "WARNING" for r in caplog.records)
