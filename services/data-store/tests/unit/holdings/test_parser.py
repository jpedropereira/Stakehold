import pandas as pd
import pytest
from data_store.holdings.parser import (
    ParseError,
    fetch_holdings_csv,
    parse_holdings_csv,
)

PREAMBLE = 'Fund Holdings as of,"13/Aug/2026"\n\n'
CSV_TABLE = (
    "Ticker,Name,Weight (%)\n" '"AAPL","APPLE INC","5.12"\n' '"MSFT","MICROSOFT CORP","4.87"\n'
)


def test_extracts_table_after_preamble():
    content = PREAMBLE + CSV_TABLE

    df = parse_holdings_csv(content)

    assert list(df.columns) == ["ticker", "name", "weight (%)"]
    assert df["ticker"].tolist() == ["AAPL", "MSFT"]


def test_lowercases_column_names():
    content = PREAMBLE + 'Ticker,Asset Class\n"AAPL","Equity"\n'

    df = parse_holdings_csv(content)

    assert "asset class" in df.columns
    assert "Asset Class" not in df.columns


def test_raises_when_header_row_not_found():
    with pytest.raises(ParseError, match="header row"):
        parse_holdings_csv("Some unexpected content\nwithout a holdings table\n")


def test_fetch_holdings_csv_parses_response_text(monkeypatch):
    content = PREAMBLE + CSV_TABLE

    class FakeResponse:
        text = content
        encoding = None

        def raise_for_status(self):
            pass

    captured_url = {}

    def fake_get(url, **kwargs):
        captured_url["url"] = url
        return FakeResponse()

    monkeypatch.setattr("data_store.holdings.parser.requests.get", fake_get)

    df = fetch_holdings_csv("https://example.com/holdings.csv")

    assert captured_url["url"] == "https://example.com/holdings.csv"
    assert isinstance(df, pd.DataFrame)
    assert df["ticker"].tolist() == ["AAPL", "MSFT"]


def test_fetch_holdings_csv_propagates_http_errors(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            raise RuntimeError("404 Not Found")

    monkeypatch.setattr(
        "data_store.holdings.parser.requests.get", lambda url, **kwargs: FakeResponse()
    )

    with pytest.raises(RuntimeError, match="404"):
        fetch_holdings_csv("https://example.com/holdings.csv")


def test_fetch_holdings_csv_sets_a_timeout(monkeypatch):
    # Without one, a server that accepts the connection then stalls blocks forever -- and this
    # runs as an Airflow task, so "forever" means a slot held with no failure and no retry.
    class FakeResponse:
        text = PREAMBLE + CSV_TABLE
        encoding = None

        def raise_for_status(self):
            pass

    captured = {}

    def fake_get(url, **kwargs):
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr("data_store.holdings.parser.requests.get", fake_get)

    fetch_holdings_csv("https://example.com/holdings.csv")

    assert captured.get("timeout") is not None


def test_preserves_numeric_identifiers_and_reports_source_date():
    df = parse_holdings_csv(
        PREAMBLE + "Ticker,Name,Weight (%)\n"
        '"005930","Example Korea","99.0"\n'
        '"000660","Example Korea II","1.0"\n'
    )

    assert df["ticker"].tolist() == ["005930", "000660"]
    assert df.attrs["report_date"] == "13/Aug/2026"


def test_rejects_an_empty_holdings_table():
    with pytest.raises(ParseError, match="empty"):
        parse_holdings_csv(PREAMBLE + "Ticker,Name,Weight (%)\n")


def test_preserves_na_as_a_legitimate_ticker_and_blank_as_missing():
    df = parse_holdings_csv(PREAMBLE + "Ticker,Name,Weight (%)\nNA,Example bank,0.06\n,Cash,0.01\n")
    assert df["ticker"].iloc[0] == "NA"
    assert pd.isna(df["ticker"].iloc[1])
