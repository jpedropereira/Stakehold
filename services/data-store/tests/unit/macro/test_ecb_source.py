from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from data_store.config_loader import load_macro_series
from data_store.pipeline import MACRO_INDICATOR_SOURCES

CSV = "TIME_PERIOD,OBS_VALUE\n2024-01-05,-0.5\n2024-01-08,\n2024-01-09,1.25\n"


def response(status=200, body=CSV):
    result = requests.Response()
    result.status_code = status
    result._content = body.encode()
    return result


@pytest.fixture
def specs():
    catalogue = load_macro_series(Path(__file__).parents[3] / "config/macro_series.yaml.example")
    return [s for s in catalogue if s.source == "ecb" and s.enabled]


def test_daily_ecb_series_use_portal_keys_and_preserve_gaps(specs):
    session = Mock()
    session.get.return_value = response()
    rows = MACRO_INDICATOR_SOURCES["ecb"](session=session).fetch(specs)
    expected = {
        "DFR": ("FM/D.U2.EUR.4F.KR.DFR.LEV", "policy_rate"),
        "AAA_2Y": ("YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y", "yield"),
        "AAA_10Y": ("YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y", "yield"),
    }
    assert set(rows.indicator_code) == set(expected)
    for spec, call in zip(specs, session.get.call_args_list, strict=True):
        key, category = expected[spec.indicator_code]
        assert call.args[0] == f"https://data-api.ecb.europa.eu/service/data/{key}"
        assert call.kwargs["params"] == {"format": "csvdata", "detail": "dataonly"}
        series = rows[rows.indicator_code == spec.indicator_code]
        assert list(series.observation_date) == [date(2024, 1, 5), date(2024, 1, 9)]
        assert list(series.value) == [-0.5, 1.25]
        assert set(series.indicator_type) == {category}
    assert set(rows.frequency) == {"daily"}
    assert set(rows.unit) == {"percent"}
    assert set(rows.region) == {"EA"}


@pytest.mark.parametrize("status", [429, 503])
def test_transient_failures_are_retried(specs, status, monkeypatch):
    monkeypatch.setattr("data_store.provider_retry.time.sleep", lambda _: None)
    session = Mock()
    session.get.side_effect = [response(status), response()]
    assert len(MACRO_INDICATOR_SOURCES["ecb"](session=session).fetch(specs[:1])) == 2
    assert session.get.call_count == 2


@pytest.mark.parametrize(
    "bad",
    [
        response(404),
        response(body=""),
        response(body="bad csv"),
        response(body="TIME_PERIOD,OBS_VALUE\n,1\n"),
    ],
)
def test_missing_or_invalid_series_does_not_cost_the_next_one(specs, bad):
    session = Mock()
    session.get.side_effect = [bad, response()]
    result = MACRO_INDICATOR_SOURCES["ecb"](session=session).fetch(specs[:2])
    assert session.get.call_count == 2
    assert set(result.indicator_code) == {specs[1].indicator_code}
