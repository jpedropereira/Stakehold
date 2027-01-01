from datetime import UTC, date, datetime, timedelta

import pytest
from agent.clients.fake import FakePortfolioClient
from agent.tools import performance
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size
from agent.tools.performance import GetPerformance
from pydantic import ValidationError

pytestmark = pytest.mark.anyio


def daily(first: date, days: int) -> list[str]:
    return [(first + timedelta(days=n)).isoformat() for n in range(days)]


async def run(tool_ctx, *, returns, twr, **args):
    client = FakePortfolioClient(returns=returns, twr=twr)
    tool = GetPerformance(client)
    result = await tool.run(tool_ctx, tool.input_model(**args))
    return result, client


def column(section, name):
    index = section["columns"].index(name)
    return [row[index] for row in section["rows"]]


async def test_the_value_series_is_reduced_to_month_ends_plus_the_first_point(payloads, tool_ctx):
    days = ["2026-01-05", "2026-01-20", "2026-01-30", "2026-02-10", "2026-02-27", "2026-03-04"]

    result, _ = await run(tool_ctx, returns=payloads.returns(days), twr=payloads.twr(days))

    series = result.content["value_series"]
    assert column(series, "date") == ["2026-01-05", "2026-01-30", "2026-02-27", "2026-03-04"]
    assert column(series, "market_value_eur") == ["1000.00"] * 4
    assert series["points_in_period"] == 6


async def test_the_return_column_is_in_percent_and_the_twr_growth_stays_a_factor(
    payloads, tool_ctx
):
    days = ["2026-01-05", "2026-01-30"]

    result, _ = await run(tool_ctx, returns=payloads.returns(days), twr=payloads.twr(days))

    # portfolio sends 0.1111 and a growth factor of 1.0500.
    assert column(result.content["value_series"], "total_return_pct") == ["11.11"] * 2
    assert column(result.content["twr"], "twr_growth") == ["1.0500"] * 2


async def test_the_twr_is_reduced_the_same_way_and_says_it_covers_the_whole_history(
    payloads, tool_ctx
):
    days = ["2026-01-05", "2026-01-20", "2026-01-30", "2026-02-10"]

    result, _ = await run(
        tool_ctx, returns=payloads.returns(days), twr=payloads.twr(days), start=date(2026, 1, 20)
    )

    twr = result.content["twr"]
    assert twr["period"] == "whole history"
    assert twr["base_date"] == "2026-01-05"
    assert column(twr, "date") == ["2026-01-05", "2026-01-30", "2026-02-10"]
    assert column(twr, "twr_growth") == ["1.0500"] * 3
    assert twr["n_gaps"] == 0


async def test_start_and_end_go_to_the_value_series(payloads, tool_ctx):
    _, client = await run(
        tool_ctx,
        returns=payloads.returns(),
        twr=payloads.twr(),
        start=date(2026, 1, 1),
        end=date(2026, 2, 1),
    )

    calls = dict((path, params) for path, _, params, _ in client.calls)
    assert calls["/returns/portfolio"] == {"start": "2026-01-01", "end": "2026-02-01"}
    assert calls["/returns/portfolio/twr"] == {}


async def test_a_long_history_keeps_the_latest_sixty_points(payloads, tool_ctx):
    days = daily(date(2015, 1, 1), 365 * 10)

    result, _ = await run(tool_ctx, returns=payloads.returns(days), twr=payloads.twr(days))

    series = result.content["value_series"]
    assert len(series["rows"]) == 60
    assert column(series, "date")[-1] == days[-1]
    assert series["omitted"] > 0
    assert len(result.content["twr"]["rows"]) == 60
    assert serialized_size(result.content) <= RESULT_CAP_BYTES


async def test_excluded_holdings_are_sent_as_codes_not_text(payloads, tool_ctx):
    excluded = [
        payloads.excluded("AAA", "not_tracked"),
        payloads.excluded("BBB", "no_fx_rate"),
        payloads.excluded("CCC", "something portfolio added later"),
    ]

    result, _ = await run(tool_ctx, returns=payloads.returns(), twr=payloads.twr(excluded=excluded))

    assert result.content["twr"]["excluded"] == [
        {"ticker": "AAA", "code": "not_tracked"},
        {"ticker": "BBB", "code": "no_fx_rate"},
        {"ticker": "CCC", "code": "other"},
    ]
    assert "reason" not in str(result.content["twr"]["excluded"])
    assert result.untrusted_paths == ()


async def test_an_empty_history_is_a_result_not_a_failure(payloads, tool_ctx):
    result, _ = await run(tool_ctx, returns=payloads.returns([]), twr=payloads.twr([]))

    assert result.ok
    assert result.content["value_series"]["rows"] == []
    assert result.content["twr"]["base_date"] is None


async def test_graders_get_both_whole_responses(payloads, tool_ctx):
    days = daily(date(2020, 1, 1), 400)

    result, _ = await run(tool_ctx, returns=payloads.returns(days), twr=payloads.twr(days))

    assert len(result.data["value_series"]["series"]) == 400
    assert len(result.data["twr"]["points"]) == 400


def test_end_before_start_is_refused():
    with pytest.raises(ValidationError):
        GetPerformance.input_model(start=date(2026, 3, 1), end=date(2026, 2, 1))


@pytest.mark.parametrize("field", ["start", "end"])
def test_a_date_in_the_future_is_refused(field):
    with pytest.raises(ValidationError):
        GetPerformance.input_model(**{field: date(2999, 1, 1)})


class _ClockAt:
    """Stands in for the module's `datetime`, with `now` fixed."""

    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self, tz=None):
        return self._moment.astimezone(tz)


@pytest.mark.parametrize("field", ["start", "end"])
def test_today_for_a_user_ahead_of_utc_is_accepted(field, monkeypatch):
    # 23:30 UTC on 1 July is already 2 July in Lisbon (UTC+1) and everywhere east of it.
    monkeypatch.setattr(performance, "datetime", _ClockAt(datetime(2026, 7, 1, 23, 30, tzinfo=UTC)))

    args = GetPerformance.input_model(**{field: date(2026, 7, 2)})

    assert getattr(args, field) == date(2026, 7, 2)


@pytest.mark.parametrize("field", ["start", "end"])
def test_a_date_after_today_everywhere_is_refused(field, monkeypatch):
    monkeypatch.setattr(performance, "datetime", _ClockAt(datetime(2026, 7, 1, 23, 30, tzinfo=UTC)))

    with pytest.raises(ValidationError):
        GetPerformance.input_model(**{field: date(2026, 7, 3)})


def test_an_extra_argument_is_refused():
    with pytest.raises(ValidationError):
        GetPerformance.input_model.model_validate({"benchmark": "SPY"})


def test_dates_are_optional():
    args = GetPerformance.input_model.model_validate({})

    assert args.start is None and args.end is None


# A clock the tool is built with: the eval harness freezes it, so a case can say what "today" is.
FROZEN = datetime(2026, 10, 30, 23, 30, tzinfo=UTC)  # already 31 October east of UTC+0:30


def test_a_tool_built_with_a_clock_takes_today_from_it():
    tool = GetPerformance(FakePortfolioClient(), now=lambda: FROZEN)

    assert tool.input_model(end=date(2026, 10, 31)).end == date(2026, 10, 31)
    # 23:30 UTC plus the furthest offset (UTC+14) is 31 October everywhere, so 1 November isn't.
    with pytest.raises(ValidationError):
        tool.input_model(end=date(2026, 11, 1))


def test_the_clock_decides_even_when_the_real_date_is_later():
    tool = GetPerformance(FakePortfolioClient(), now=lambda: FROZEN)

    with pytest.raises(ValidationError):
        tool.input_model.model_validate({"start": "2026-11-05"})


def test_a_clock_leaves_the_schema_the_model_sees_unchanged():
    tool = GetPerformance(FakePortfolioClient(), now=lambda: FROZEN)

    assert tool.input_model.model_json_schema() == GetPerformance.input_model.model_json_schema()


def test_the_read_tools_pass_their_clock_to_get_performance():
    from agent.tools.portfolio_read import portfolio_read_tools

    tools = {t.name: t for t in portfolio_read_tools(FakePortfolioClient(), now=lambda: FROZEN)}

    with pytest.raises(ValidationError):
        tools["get_performance"].input_model(end=date(2026, 11, 1))
