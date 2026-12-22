"""The KG-1 coverage audit is reproducible with a local CSV and mocked mapping cache."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "ontology" / "scripts" / "audit_iwda.py"


def test_audit_distinguishes_candidate_coverage_and_non_equity(tmp_path):
    csv_path = tmp_path / "sample.csv"
    csv_path.write_text(
        'Fund Holdings as of,"17/Dec/2026"\n\n'
        "Ticker,Name,Asset Class,Exchange,Market Currency,Weight (%)\n"
        "AAA,Example Inc,Equity,NASDAQ,USD,50.00\n"
        "BBB,Other Inc,Equity,London Stock Exchange,GBP,10.00\n"
        "CCC,Unresolved,Equity,NO MARKET (E.G. UNLISTED),USD,35.00\n"
        "USD,Cash,Cash,-,USD,5.00\n"
        "DDD,Future,Futures,-,USD,-2.00\n"
        "EEE,No Weight,Equity,NASDAQ,USD,\n"
    )
    cache = tmp_path / "cache.json"
    job = {
        "idType": "TICKER",
        "idValue": "AAA",
        "marketSecDes": "Equity",
        "currency": "USD",
        "exchCode": "US",
    }
    other = {
        "idType": "TICKER",
        "idValue": "BBB",
        "marketSecDes": "Equity",
        "currency": "GBp",
        "micCode": "XLON",
    }
    cache.write_text(
        json.dumps(
            {
                json.dumps(job, sort_keys=True): {
                    "data": [
                        {"shareClassFIGI": "EXAMPLEA", "ticker": "AAA", "name": "EXAMPLE INC"},
                        {"shareClassFIGI": "EXAMPLEA", "ticker": "AAA", "name": "EXAMPLE INC"},
                    ]
                },
                json.dumps(other, sort_keys=True): {
                    "data": [
                        {"shareClassFIGI": "OTHER1", "ticker": "BBB", "name": "Other Inc"},
                        {"shareClassFIGI": "OTHER2", "ticker": "BBB", "name": "Other Inc"},
                    ]
                },
            }
        )
    )
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(csv_path), "--cache", str(cache)],
        check=True,
        text=True,
        capture_output=True,
    )
    report = json.loads(result.stdout)
    assert report["report_date"] == "17/Dec/2026"
    assert report["coverage"]["unique_name_agrees"] == {
        "lines": 1,
        "signed_weight": "50.00",
        "absolute_weight": "50.00",
        "missing_weight": 0,
    }
    assert report["coverage"]["ambiguous"]["lines"] == 1
    assert report["coverage"]["unmapped_input"]["lines"] == 1
    assert report["coverage"]["not_queried"]["missing_weight"] == 1
    assert report["coverage"]["non_equity"]["absolute_weight"] == "7.00"
    assert report["coverage"]["all"]["absolute_weight"] == "102.00"


def test_audit_rejects_unrecognized_export(tmp_path):
    csv_path = tmp_path / "invalid.csv"
    csv_path.write_text("Not a holdings export\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(csv_path), "--cache", str(tmp_path / "cache.json")],
        text=True,
        capture_output=True,
    )
    assert result.returncode != 0
    assert "holdings header" in result.stderr
