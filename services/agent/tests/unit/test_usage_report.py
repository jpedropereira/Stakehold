from datetime import UTC, date, datetime

import pytest
from agent.cli import main
from agent.observability import usage_report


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
    monkeypatch.setattr(usage_report, "connection_pool", connection_pool)
    assert main(["usage", "--format", "csv"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "database report failed (OperationalError)" in output.err
    assert "private connection details" not in output.err
