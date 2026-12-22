import csv
from io import StringIO

import pandas as pd
import requests


class ParseError(Exception):
    """Raised when the holdings CSV table can't be located or parsed from the response text."""


# (connect, read). The read budget is generous because the holdings export is a multi-MB CSV
# generated on demand, but it must be finite: this runs as an Airflow task, so an untimed stall
# holds an executor slot indefinitely without ever failing or retrying.
_REQUEST_TIMEOUT = (10, 120)


def fetch_holdings_csv(csv_url: str) -> pd.DataFrame:
    response = requests.get(csv_url, timeout=_REQUEST_TIMEOUT)
    response.raise_for_status()
    response.encoding = "utf-8"
    return parse_holdings_csv(response.text)


def parse_holdings_csv(content: str) -> pd.DataFrame:
    """The export has a short preamble (fund name / as-of date) before the actual holdings
    table, so the table is located by finding the header row itself (starting with
    "Ticker,") rather than assuming a fixed number of lines to skip.
    """
    lines = content.lstrip("\ufeff").splitlines()
    header_idx = next(
        (i for i, line in enumerate(lines) if line.strip().lower().startswith("ticker,")),
        None,
    )
    if header_idx is None:
        raise ParseError(
            "Could not locate the holdings table header row (starting with 'Ticker,'); "
            "the export format may have changed."
        )

    data_segment = "\n".join(lines[header_idx:])
    # Preserve raw identifiers, including numeric Korean tickers with leading zeros and
    # the Canadian listing NA (which pandas otherwise interprets as missing).
    # A converter on the first column leaves the numeric and metadata parsing unchanged.
    df = pd.read_csv(StringIO(data_segment), converters={0: lambda ticker: ticker or None})
    df.columns = [str(c).strip().lower() for c in df.columns]
    if df.empty:
        raise ParseError("Holdings CSV has an empty holdings table")
    for row in csv.reader(lines[:header_idx]):
        if len(row) >= 2 and row[0].strip().lower() == "fund holdings as of":
            df.attrs["report_date"] = row[1].strip()
            break
    return df
