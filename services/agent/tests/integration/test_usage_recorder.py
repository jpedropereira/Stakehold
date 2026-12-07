"""The Postgres `UsageRecorder`: one `model_calls` row per attempt, written as it finishes, in its
own transaction (.claude/rules/consumption.md, docs/observability.md "Recording consumption")."""

import logging
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from agent.models.types import AttemptStatus, StopReason, Usage
from agent.observability.postgres_usage import PostgresUsageRecorder
from agent.observability.usage import UsageRecord

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

STARTED = datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
FINISHED = datetime(2026, 11, 30, 10, 0, 2, tzinfo=UTC)


def _record(run_id, user_id, **overrides):
    fields = dict(
        run_id=run_id,
        user_id=user_id,
        step=1,
        attempt=1,
        catalogue_model_id="claude-sonnet",
        provider_model="claude-sonnet-5-5",
        usage=Usage(
            input_tokens=1200,
            output_tokens=340,
            cache_read_tokens=8000,
            cache_write_tokens=500,
            cache_write_1h_tokens=200,
        ),
        cost_usd=Decimal("0.012345678901234567"),
        pricing_version="2026-11",
        status=AttemptStatus.OK,
        stop_reason=StopReason.END_TURN,
        latency_ms=2000,
        started_at=STARTED,
        finished_at=FINISHED,
        trace_id=bytes(range(16)),
        span_id=bytes(range(8)),
    )
    return UsageRecord(**(fields | overrides))


@pytest.fixture
async def run_id(conversations, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    return (await conversations.start_run(alice, conversation.id, user_message="hi")).run_id


async def test_an_attempt_is_written_with_every_field_model_calls_holds(
    pool, pg_connect, run_id, alice
):
    await PostgresUsageRecorder(pool).record(_record(run_id, alice))

    with pg_connect() as conn:
        rows = conn.execute(
            "SELECT run_id, user_id, trace_id, span_id, step, attempt, catalogue_model_id, "
            "provider_model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, "
            "cache_write_1h_tokens, cost_usd, pricing_version, status, stop_reason, latency_ms, "
            "started_at, finished_at FROM model_calls"
        ).fetchall()
    assert rows == [
        (
            run_id,
            alice,
            bytes(range(16)),
            bytes(range(8)),
            1,
            1,
            "claude-sonnet",
            "claude-sonnet-5-5",
            1200,
            340,
            8000,
            500,
            200,
            Decimal("0.012345678901234567"),
            "2026-11",
            "ok",
            "end_turn",
            2000,
            STARTED,
            FINISHED,
        )
    ]


async def test_failed_and_aborted_attempts_are_recorded_too(pool, pg_connect, run_id, alice):
    recorder = PostgresUsageRecorder(pool)
    await recorder.record(_record(run_id, alice, status=AttemptStatus.ERROR, stop_reason=None))
    await recorder.record(
        _record(
            run_id,
            alice,
            attempt=2,
            status=AttemptStatus.ABORTED,
            stop_reason=None,
            trace_id=None,
            span_id=None,
        )
    )

    with pg_connect() as conn:
        assert conn.execute(
            "SELECT attempt, status, stop_reason, trace_id FROM model_calls ORDER BY attempt"
        ).fetchall() == [(1, "error", None, bytes(range(16))), (2, "aborted", None, None)]


async def test_each_attempt_commits_on_its_own(pool, pg_connect, run_id, alice):
    # A crash later in the run must not lose calls already paid for.
    recorder = PostgresUsageRecorder(pool)
    await recorder.record(_record(run_id, alice))
    with pg_connect() as conn:
        assert conn.execute("SELECT count(*) FROM model_calls").fetchone() == (1,)


async def test_a_failed_write_is_logged_and_never_raised(pool, run_id, alice, bob, caplog):
    caplog.set_level(logging.WARNING, logger="agent")
    recorder = PostgresUsageRecorder(pool)

    # bob can't record spend against alice's run: RLS refuses the row.
    await recorder.record(_record(run_id, bob))

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert f"run={run_id}" in message and "step=1" in message and "attempt=1" in message


async def test_the_recorder_writes_nothing_it_was_not_given(pool, pg_connect, run_id, alice):
    recorder = PostgresUsageRecorder(pool)
    await recorder.record(_record(run_id, alice, step=1))
    await recorder.record(_record(run_id, alice, step=2))

    with pg_connect() as conn:
        assert conn.execute("SELECT step FROM model_calls ORDER BY step").fetchall() == [
            (1,),
            (2,),
        ]


@pytest.mark.parametrize("group", ["day", "user", "conversation", "run"])
async def test_usage_cli_rolls_up_recorded_attempts(
    pool, conversations, run_id, alice, bob, capsys, group
):
    import csv
    from io import StringIO

    from agent.cli import main

    recorder = PostgresUsageRecorder(pool)
    await recorder.record(_record(run_id, alice, status=AttemptStatus.ERROR, stop_reason=None))
    await recorder.record(
        _record(
            run_id,
            alice,
            attempt=2,
            status=AttemptStatus.ABORTED,
            stop_reason=None,
            pricing_version="2026-12",
            started_at=FINISHED,
            finished_at=datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC),
        )
    )
    await recorder.record(
        _record(run_id, alice, attempt=3, finished_at=datetime(2026, 12, 1, tzinfo=UTC))
    )
    other = await conversations.create_conversation(bob, persona="pedro")
    other_run = await conversations.start_run(bob, other.id, user_message="hi")
    await recorder.record(_record(other_run.run_id, bob, usage=Usage(), cost_usd=Decimal("0")))
    capsys.readouterr()

    args = [
        "usage",
        "--since",
        "2026-11-30",
        "--until",
        "2026-11-30",
        "--by",
        group,
        "--format",
        "csv",
    ]
    assert main(args + ["--user", str(alice)]) == 0
    output = capsys.readouterr()
    [row] = list(csv.DictReader(StringIO(output.out)))
    assert row["runs"] == "1"
    assert row["model_calls"] == row["failed_or_aborted_calls"] == "2"
    assert row["input_tokens"] == "2400"
    assert row["output_tokens"] == "680"
    assert row["cache_read_tokens"] == "16000"
    assert row["cache_write_tokens"] == "1000"
    assert row["cost_usd"] == "0.024691357802469134"
    assert row["cache_efficiency"] == "0.824742"
    assert "2026-11, 2026-12" in output.err
    if group == "run":
        assert row["run"] == str(run_id)
        assert row["outcome"] == ""

    assert main(args + ["--user", str(bob)]) == 0
    [row] = list(csv.DictReader(StringIO(capsys.readouterr().out)))
    assert Decimal(row["cost_usd"]) == Decimal(row["cache_efficiency"]) == 0


async def test_usage_cli_reports_empty_windows(capsys):
    from agent.cli import main

    capsys.readouterr()
    assert main(["usage", "--since", "2026-11-30", "--until", "2026-11-30"]) == 0
    output = capsys.readouterr()
    assert not output.out
    assert "no model calls between" in output.err
