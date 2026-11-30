import pytest
from agent.clients.fake import FakePortfolioClient
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size
from agent.tools.risk import GetRisk

pytestmark = pytest.mark.anyio


async def run(payload, tool_ctx):
    client = FakePortfolioClient(ex_post=payload)
    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())
    return result, client


async def test_each_standard_window_has_its_figures(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx)

    assert result.ok
    windows = result.content["windows"]
    assert [w["label"] for w in windows] == ["1Y", "3Y", "5Y", "10Y", "Max"]
    three_years = windows[1]
    assert three_years["start"] == "2023-11-30"
    assert three_years["covered"] is True
    assert three_years["figures"]["volatility"] == {"value": 0.12, "n_obs": 750}
    assert set(three_years["figures"]) == {
        "cumulative_return",
        "cagr",
        "volatility",
        "downside_deviation",
        "sharpe",
        "sortino",
        "max_drawdown",
        "calmar",
        "var_95",
        "cvar_95",
        "var_99",
        "cvar_99",
    }
    assert three_years["drawdown"] == {
        "peak_date": "2025-02-14",
        "trough_date": "2025-04-08",
        "recovery_date": None,
        "max_days_under_water": 120,
    }
    assert three_years["relative"]["beta"] == {"value": 0.9, "n_obs": 156}


async def test_a_greyed_figure_keeps_its_reason_and_flags(payloads, tool_ctx):
    greyed = payloads.figure(None, reason="window not covered", flags=["insufficient_history"])
    payload = payloads.ex_post([payloads.window("10Y", covered=False, sharpe=greyed)])

    result, _ = await run(payload, tool_ctx)

    (window,) = result.content["windows"]
    assert window["covered"] is False
    assert window["figures"]["sharpe"] == {
        "value": None,
        "n_obs": 750,
        "flags": ["insufficient_history"],
        "reason": "window not covered",
    }


async def test_a_sharpe_keeps_its_standard_error(payloads, tool_ctx):
    payload = payloads.ex_post([payloads.window(sharpe=payloads.figure(0.8, standard_error=0.3))])

    result, _ = await run(payload, tool_ctx)

    assert result.content["windows"][0]["figures"]["sharpe"]["standard_error"] == 0.3


async def test_the_benchmark_and_risk_free_status_are_stated(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx)

    assert result.content["benchmark"] == {
        "ticker": "VWCE.DE",
        "available": True,
        "reason": None,
        "first_date": "2019-07-25",
    }
    assert result.content["rf_available"] is True
    assert result.content["base_date"] == "2019-03-01"
    assert result.content["end_date"] == "2026-11-27"


async def test_the_rolling_series_and_regimes_are_left_out(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx)

    assert "rolling" not in result.content
    assert "regimes" not in result.content
    assert serialized_size(result.content) <= RESULT_CAP_BYTES


async def test_excluded_holdings_are_sent_as_codes_and_nothing_is_untrusted(payloads, tool_ctx):
    payload = payloads.ex_post(excluded=[payloads.excluded("AAA", "no_history")])

    result, _ = await run(payload, tool_ctx)

    assert result.content["excluded"] == [{"ticker": "AAA", "code": "no_history"}]
    assert result.content["n_excluded"] == 1
    assert result.untrusted_paths == ()


async def test_nothing_to_measure_is_a_result_not_a_failure(payloads, tool_ctx):
    payload = payloads.ex_post([])
    payload.update({"base_date": None, "end_date": None, "rolling": None, "regimes": None})

    result, _ = await run(payload, tool_ctx)

    assert result.ok
    assert result.content["windows"] == []


async def test_graders_get_the_whole_response(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx)

    assert len(result.data["windows"]) == 5
