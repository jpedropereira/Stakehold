from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from agent.cli import main
from agent.observability import usage_report, usage_rollup_service
from agent.observability.usage_rollup import RollupRow, UsageRollup


def test_default_window_includes_current_utc_day():
    assert usage_report.report_window(None, None, today=date(2026, 12, 1)) == (
        datetime(2026, 11, 25, tzinfo=UTC),
        datetime(2026, 12, 2, tzinfo=UTC),
    )


def test_until_is_inclusive_and_can_anchor_the_default_window():
    assert usage_report.report_window(None, date(2026, 11, 30), today=date(2026, 12, 7)) == (
        datetime(2026, 11, 24, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["--user", "bad"],
        ["--since", "20261201"],
        ["--since", "2026-12-02", "--until", "2026-12-01"],
    ],
)
def test_invalid_arguments_are_reported(arguments, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["usage", *arguments])
    assert exc.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_database_failure_does_not_expose_driver_details(monkeypatch, capsys):
    from types import SimpleNamespace

    from psycopg import OperationalError

    def connection_pool(_url):
        raise OperationalError("private connection details")

    monkeypatch.setattr(
        usage_report, "load_settings", lambda: SimpleNamespace(cross_user_database_url="configured")
    )
    monkeypatch.setattr(usage_rollup_service, "connection_pool", connection_pool)
    assert main(["usage", "--format", "csv"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "database report failed (OperationalError)" in output.err
    assert "private connection details" not in output.err


def test_a_future_since_without_until_names_today_not_a_flag_never_given():
    with pytest.raises(ValueError) as exc:
        usage_report.report_window(date(2027, 1, 1), None, today=date(2026, 12, 7))

    assert "--until" not in str(exc.value)
    assert "today (UTC)" in str(exc.value)


def test_a_since_after_until_still_names_until():
    with pytest.raises(ValueError, match="--until"):
        usage_report.report_window(date(2026, 12, 2), date(2026, 12, 1), today=date(2026, 12, 7))


def _rollup(*, outcome=None):
    row = RollupRow(
        key="2026-12-01",
        runs=1,
        model_calls=2,
        failed_or_aborted_calls=0,
        input_tokens=10,
        output_tokens=5,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_usd=Decimal("0.000100"),
        cache_efficiency=Decimal("0"),
        outcome=outcome,
        catalogue_model_id=None,
    )
    return UsageRollup(rows=(row,), pricing_versions=("2026-11-01",))


def _stub_rollup(monkeypatch, rollup):
    from types import SimpleNamespace

    calls = []

    def read_rollup(url, group, user, start, end):
        calls.append((url, group, user, start, end))
        return rollup

    monkeypatch.setattr(
        usage_report, "load_settings", lambda: SimpleNamespace(cross_user_database_url="configured")
    )
    monkeypatch.setattr(usage_report, "read_rollup", read_rollup)
    return calls


def test_by_day_says_a_run_spanning_midnight_counts_on_each_day(monkeypatch, capsys):
    _stub_rollup(monkeypatch, _rollup())

    assert main(["usage", "--by", "day", "--format", "csv"]) == 0

    output = capsys.readouterr()
    assert output.out.splitlines() == [
        "day,runs,model_calls,failed_or_aborted_calls,input_tokens,output_tokens,"
        "cache_read_tokens,cache_write_tokens,cost_usd,cache_efficiency",
        "2026-12-01,1,2,0,10,5,0,0,0.000100,0",
    ]
    assert "counts on each UTC day it has calls" in output.err
    assert "2026-11-01" in output.err


def test_by_run_adds_outcome_and_model_and_drops_the_day_note(monkeypatch, capsys):
    calls = _stub_rollup(monkeypatch, _rollup())

    assert main(["usage", "--by", "run", "--format", "csv"]) == 0

    output = capsys.readouterr()
    header, row = output.out.splitlines()
    assert header.endswith(",cache_efficiency,outcome,catalogue_model_id")
    # A run still running has no outcome yet: an empty cell, not "None".
    assert row.endswith(",0,,")
    assert "counts on each UTC day" not in output.err
    assert calls[0][:3] == ("configured", "run", None)
