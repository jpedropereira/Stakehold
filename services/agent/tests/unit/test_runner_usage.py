import logging
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from agent.models.port import ProviderUnavailable
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import (
    AttemptStatus,
    Stop,
    StopReason,
    TextDelta,
    ToolCall,
    Usage,
    UsageReport,
)
from agent.runtime import events as ev

pytestmark = pytest.mark.anyio


async def test_each_attempt_is_recorded_retries_included(harness):
    failed = Usage(input_tokens=50)
    ok = Usage(input_tokens=50, output_tokens=10)
    model = ScriptedChatModel(
        [
            [
                UsageReport(attempt=1, status=AttemptStatus.ERROR, usage=failed),
                TextDelta("Hello"),
                Stop(StopReason.END_TURN),
                UsageReport(attempt=2, status=AttemptStatus.OK, usage=ok),
            ]
        ]
    )
    h = harness(model)

    events = await h.run()

    assert [(r.attempt, r.status) for r in h.records] == [
        (1, AttemptStatus.ERROR),
        (2, AttemptStatus.OK),
    ]
    assert [r.stop_reason for r in h.records] == [None, StopReason.END_TURN]
    assert events[-1].usage == failed + ok


async def test_a_record_carries_what_model_calls_holds(harness, sentinels):
    usage = Usage(input_tokens=10, output_tokens=2, cache_write_tokens=4, cache_write_1h_tokens=1)

    await (h := harness(ScriptedChatModel([answer("hi", usage)]))).run()

    (record,) = h.records
    assert record.run_id == 42
    assert record.user_id == sentinels["user_id"]
    assert record.step == 1
    assert record.attempt == 1
    assert record.catalogue_model_id == "anthropic:test-model"
    assert record.provider_model == "test-model"
    assert record.usage == usage
    # 10*3 + 2*15 + 3*3.75 + 1*6 = 77.25, per million tokens.
    assert record.cost_usd == Decimal("0.00007725")
    assert record.pricing_version == "test-1"
    assert record.started_at == record.finished_at == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert record.latency_ms >= 0
    assert record.trace_id is None and record.span_id is None  # no tracer configured


async def test_steps_are_numbered_from_one(harness, fake_tool):
    model = ScriptedChatModel([tool_step(ToolCall("c1", "get_risk", {})), answer("ok")])

    await (h := harness(model, tools=[fake_tool("get_risk")])).run()

    assert [r.step for r in h.records] == [1, 2]


async def test_failed_attempts_before_an_outage_are_recorded(harness):
    model = ScriptedChatModel(
        [
            [
                UsageReport(attempt=1, status=AttemptStatus.ERROR, usage=Usage()),
                UsageReport(attempt=2, status=AttemptStatus.ERROR, usage=Usage()),
                ProviderUnavailable("overloaded"),
            ]
        ]
    )

    await (h := harness(model)).run()

    assert [(r.attempt, r.status) for r in h.records] == [
        (1, AttemptStatus.ERROR),
        (2, AttemptStatus.ERROR),
    ]


async def test_an_attempt_that_failed_before_reporting_is_recorded_with_zeros(harness):
    await (h := harness(ScriptedChatModel([[ProviderUnavailable("connect")]]))).run()

    (record,) = h.records
    assert record.status is AttemptStatus.ERROR
    assert record.usage == Usage()
    assert record.attempt == 1


async def test_a_cut_off_attempt_records_the_last_usage_it_saw(harness):
    seen = Usage(input_tokens=30, output_tokens=5)
    model = ScriptedChatModel(
        [
            [
                UsageReport(attempt=1, status=AttemptStatus.OK, usage=Usage(30), final=False),
                TextDelta("Your port"),
                UsageReport(attempt=1, status=AttemptStatus.OK, usage=seen, final=False),
                ProviderUnavailable("stream dropped"),
            ]
        ]
    )

    await (h := harness(model)).run()

    (record,) = h.records
    assert record.status is AttemptStatus.ERROR
    assert record.usage == seen


async def test_a_recorder_failure_does_not_fail_the_run(harness, failing_recorder, caplog):
    h = harness(ScriptedChatModel([answer("hi")]), recorder=failing_recorder)
    h.recorder.records = []

    events = await h.run()

    assert isinstance(events[-1], ev.RunCompleted)
    warning = [r for r in caplog.records if "usage_record_failed" in r.getMessage()]
    assert warning and warning[0].levelno == logging.WARNING
    assert "run=42" in warning[0].getMessage()


async def test_closing_the_stream_mid_answer_records_the_attempt_as_aborted(harness, caplog):
    caplog.set_level(logging.INFO)
    seen = Usage(input_tokens=30)
    model = ScriptedChatModel(
        [
            [
                UsageReport(attempt=1, status=AttemptStatus.OK, usage=seen, final=False),
                TextDelta("Your port"),
                TextDelta("folio holds"),
                Stop(StopReason.END_TURN),
                UsageReport(attempt=1, status=AttemptStatus.OK, usage=Usage(30, 9)),
            ]
        ]
    )
    h = harness(model)

    stream = h.runner.run(h.turn, h.ctx)
    async for event in stream:
        if isinstance(event, ev.TextDelta):
            break
    await stream.aclose()

    (record,) = h.records
    assert record.status is AttemptStatus.ABORTED
    assert record.usage == seen
    assert "outcome=aborted" in caplog.text
