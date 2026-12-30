"""One-off KG-1 coverage audit over a locally authorized iShares holdings CSV.

Only ticker, venue/currency and instrument category are submitted to OpenFIGI when --resolve
is passed. The cache and source file belong outside Git; stdout contains aggregate counts only.
This research utility does not publish identities, ingest holdings or access Stakehold databases.
"""

import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import requests

# Candidate ISO MIC mappings for the venues present in the 2026-12-17 export, checked against
# OpenFIGI's accepted MIC list. They are separate from yfinance's provider-specific suffixes.
MIC = {
    "New York Stock Exchange Inc.": "XNYS",
    "Tokyo Stock Exchange": "XTKS",
    "Toronto Stock Exchange": "XTSE",
    "London Stock Exchange": "XLON",
    "Nyse Euronext - Euronext Paris": "XPAR",
    "Xetra": "XETR",
    "Deutsche Boerse Xetra": "XETR",
    "Asx - All Markets": "XASX",
    "SIX Swiss Exchange": "XSWX",
    "Nasdaq Omx Nordic": "XSTO",
    "Euronext Amsterdam": "XAMS",
    "Borsa Italiana": "XMIL",
    "Bolsa De Madrid": "XMAD",
    "Hong Kong Exchanges And Clearing Ltd": "XHKG",
    "Omx Nordic Exchange Copenhagen A/S": "XCSE",
    "Tel Aviv Stock Exchange": "XTAE",
    "Singapore Exchange": "XSES",
    "Nyse Euronext - Euronext Brussels": "XBRU",
    "Nasdaq Omx Helsinki Ltd.": "XHEL",
    "Oslo Bors Asa": "XOSL",
    "Wiener Boerse Ag": "XWBO",
    "Irish Stock Exchange - All Market": "XDUB",
    "New Zealand Exchange Ltd": "XNZE",
    "Nyse Euronext - Euronext Lisbon": "XLIS",
    "Cboe BZX": "BATS",
}
REQUIRED_COLUMNS = {"Ticker", "Name", "Asset Class", "Exchange", "Market Currency", "Weight (%)"}
ALPHABET_LINES = {("GOOGL", "ALPHABET CLASS A"), ("GOOG", "ALPHABET CLASS C")}


def load_snapshot(path: Path) -> tuple[str | None, list[str], list[dict]]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    header = next((i for i, line in enumerate(lines) if line.startswith("Ticker,")), None)
    if header is None:
        raise ValueError("Could not find holdings header starting with Ticker,")
    report_date = None
    for preamble in csv.reader(lines[:header]):
        if len(preamble) > 1 and preamble[0] == "Fund Holdings as of":
            report_date = preamble[1]
    reader = csv.DictReader(lines[header:])
    columns = reader.fieldnames or []
    if not REQUIRED_COLUMNS.issubset(columns):
        raise ValueError(f"Missing required columns: {sorted(REQUIRED_COLUMNS - set(columns))}")
    rows = list(reader)
    if any(None in row or any(row[key] is None for key in REQUIRED_COLUMNS) for row in rows):
        raise ValueError("Incomplete or malformed holdings row")
    return report_date, columns, rows


def mapping_job(row: dict) -> dict | None:
    ticker, venue, currency = (
        row[key].strip() for key in ("Ticker", "Exchange", "Market Currency")
    )
    if row["Asset Class"] != "Equity" or ticker in {"", "-"}:
        return None
    if venue == "NASDAQ":
        # XNAS returned no matches even for GOOGL/AAPL; the US composite yields candidates at
        # security grain, with no assertion that a particular trading venue was confirmed.
        scope = {"exchCode": "US"}
    elif venue in MIC:
        scope = {"micCode": MIC[venue]}
    else:
        return None
    if venue == "London Stock Exchange" and currency == "GBP":
        currency = "GBp"  # OpenFIGI quote-unit difference, verified against SHEL.
    return {
        "idType": "TICKER",
        "idValue": ticker,
        "marketSecDes": "Equity",
        "currency": currency,
        **scope,
    }


def job_key(job: dict) -> str:
    return json.dumps(job, sort_keys=True)


def resolve_missing(jobs: list[dict | None], cache: dict, path: Path) -> None:
    unique = {job_key(job): job for job in jobs if job is not None}
    remaining = [(key, job) for key, job in unique.items() if key not in cache]
    with requests.Session() as session:
        for start in range(0, len(remaining), 10):
            batch = remaining[start : start + 10]  # public, keyless request limit
            for attempt in range(3):
                try:
                    response = session.post(
                        "https://api.openfigi.com/v3/mapping",
                        json=[job for _, job in batch],
                        timeout=(10, 30),
                    )
                    if response.status_code == 429:
                        time.sleep(int(response.headers.get("retry-after", "60")) + 1)
                        continue
                    if response.status_code >= 500:
                        time.sleep(2**attempt)
                        continue
                    response.raise_for_status()
                    result = response.json()
                    if not isinstance(result, list) or len(result) != len(batch):
                        raise ValueError("OpenFIGI response count does not match request")
                    cache.update({key: value for (key, _), value in zip(batch, result)})
                    path.write_text(json.dumps(cache))
                    if response.headers.get("ratelimit-remaining") == "0":
                        time.sleep(int(response.headers.get("ratelimit-reset", "60")) + 1)
                    break
                except requests.RequestException:
                    if attempt == 2:
                        raise
                    time.sleep(2**attempt)
            else:
                raise RuntimeError(
                    "OpenFIGI batch failed after three attempts; cache retains completed jobs"
                )
            print(f"Mapped {len(cache)} of {len(unique)} unique jobs", file=sys.stderr)


def normalized_name(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())


def outcome(row: dict, job: dict | None, cache: dict) -> str:
    if row["Asset Class"] != "Equity":
        return "non_equity"
    if job is None:
        return "unmapped_input"
    result = cache.get(job_key(job))
    if result is None:
        return "not_queried"
    if "error" in result:
        return "provider_error"
    data = result.get("data", [])
    if not data:
        return "no_match"
    # A null share-class FIGI is no candidate, so it neither adds ambiguity nor counts as one.
    share_classes = {candidate.get("shareClassFIGI") for candidate in data} - {None}
    if not share_classes:
        return "no_share_class"
    if len(share_classes) > 1:
        return "ambiguous"
    if any(
        normalized_name(candidate.get("name") or "") == normalized_name(row["Name"])
        and candidate.get("ticker") == row["Ticker"]
        for candidate in data
        if candidate.get("shareClassFIGI") is not None
    ):
        return "unique_name_agrees"
    return "unique_other"


def totals(rows: list[dict]) -> dict:
    weights = [
        Decimal(row["Weight (%)"].replace(",", ""))
        for row in rows
        if row["Weight (%)"].strip() not in {"", "-"}
    ]
    if any(not weight.is_finite() for weight in weights):
        raise ValueError("Non-finite reported weight")
    return {
        "lines": len(rows),
        "signed_weight": str(sum(weights, Decimal(0))),
        "absolute_weight": str(sum(map(abs, weights), Decimal(0))),
        "missing_weight": len(rows) - len(weights),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="locally authorized holdings CSV")
    parser.add_argument("--cache", type=Path, required=True, help="private mapping response cache")
    parser.add_argument(
        "--resolve", action="store_true", help="query OpenFIGI for missing ticker jobs"
    )
    args = parser.parse_args()
    report_date, columns, rows = load_snapshot(args.csv)
    jobs = [mapping_job(row) for row in rows]
    cache = json.loads(args.cache.read_text()) if args.cache.exists() else {}
    if args.resolve:
        resolve_missing(jobs, cache, args.cache)
    buckets = defaultdict(list)
    for row, job in zip(rows, jobs):
        buckets[outcome(row, job, cache)].append(row)
    buckets["all"] = rows
    buckets["equity"] = [row for row in rows if row["Asset Class"] == "Equity"]
    # These are the two manually inspected public issuer examples. They remain a sample;
    # simply finding the same names in a different report does not verify contemporaneous identity.
    buckets["alphabet_sample"] = [
        row
        for row in buckets["equity"]
        if (row["Ticker"], row["Name"]) in ALPHABET_LINES and row["Exchange"] == "NASDAQ"
    ]
    print(
        json.dumps(
            {
                "report_date": report_date,
                "columns": columns,
                "unique_mapping_jobs": len({job_key(job) for job in jobs if job is not None}),
                "coverage": {key: totals(bucket) for key, bucket in buckets.items()},
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
