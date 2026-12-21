import anyio
import pytest
from agent.clients.fake import FakePortfolioClient
from agent.clients.portfolio import (
    PortfolioBadResponse,
    PortfolioRejected,
    PortfolioUnavailable,
)
from agent.personas.spec import LoopPolicy
from agent.tools import risk as risk_module
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size
from agent.tools.risk import SECTION_TIMEOUT_SECONDS, GetRisk
from pydantic import ValidationError

pytestmark = pytest.mark.anyio


def client_for(payloads, *, ex_post=None, holdings_mix=None, ex_ante=None):
    return FakePortfolioClient(
        ex_post=payloads.ex_post() if ex_post is None else ex_post,
        holdings_mix=payloads.holdings_mix() if holdings_mix is None else holdings_mix,
        ex_ante=payloads.ex_ante() if ex_ante is None else ex_ante,
    )


async def run(payload, tool_ctx, payloads, **routes):
    client = client_for(payloads, ex_post=payload, **routes)
    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())
    return result, client


async def test_each_standard_window_has_its_figures(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx, payloads)

    assert result.ok
    assert not result.partial
    windows = result.content["ex_post"]["windows"]
    assert [w["label"] for w in windows] == ["1Y", "3Y", "5Y", "10Y", "Max"]
    three_years = windows[1]
    assert three_years["start"] == "2023-11-30"
    assert three_years["covered"] is True
    # portfolio sends 0.12: a fraction, given here in percent.
    assert three_years["figures"]["volatility"] == {"value": 12.0, "n_obs": 750}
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

    result, _ = await run(payload, tool_ctx, payloads)

    (window,) = result.content["ex_post"]["windows"]
    assert window["covered"] is False
    assert window["figures"]["sharpe"] == {
        "value": None,
        "n_obs": 750,
        "flags": ["insufficient_history"],
        "reason": "window not covered",
    }


async def test_a_sharpe_keeps_its_standard_error(payloads, tool_ctx):
    payload = payloads.ex_post([payloads.window(sharpe=payloads.figure(0.8, standard_error=0.3))])

    result, _ = await run(payload, tool_ctx, payloads)

    assert result.content["ex_post"]["windows"][0]["figures"]["sharpe"]["standard_error"] == 0.3


_PERCENT_FIGURES = (
    "cumulative_return",
    "cagr",
    "volatility",
    "downside_deviation",
    "max_drawdown",
    "var_95",
    "cvar_95",
    "var_99",
    "cvar_99",
)
_PLAIN_FIGURES = ("sharpe", "sortino", "calmar")


async def test_returns_and_risk_are_in_percent_and_ratios_stay_plain(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post([payloads.window()]), tool_ctx, payloads)

    (window,) = result.content["ex_post"]["windows"]
    for name in _PERCENT_FIGURES:
        assert window["figures"][name]["value"] == 12.0, name
    for name in _PLAIN_FIGURES:
        assert window["figures"][name]["value"] == 0.12, name
    relative = window["relative"]
    assert relative["tracking_error"]["value"] == 90.0
    for name in ("beta", "correlation", "information_ratio"):
        assert relative[name]["value"] == 0.9, name


async def test_a_percent_figures_standard_error_is_in_percent_too(payloads, tool_ctx):
    volatility = payloads.figure(0.2, standard_error=0.0123456789)
    payload = payloads.ex_post([payloads.window(volatility=volatility)])

    result, _ = await run(payload, tool_ctx, payloads)

    figure = result.content["ex_post"]["windows"][0]["figures"]["volatility"]
    assert figure["value"] == 20.0
    assert figure["standard_error"] == 1.23456789


async def test_the_benchmark_and_risk_free_status_are_stated(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx, payloads)

    assert result.content["ex_post"]["benchmark"] == {
        "ticker": "VWCE.DE",
        "available": True,
        "reason": None,
        "first_date": "2019-07-25",
    }
    assert result.content["ex_post"]["rf_available"] is True
    assert result.content["ex_post"]["base_date"] == "2019-03-01"
    assert result.content["ex_post"]["end_date"] == "2026-11-27"


async def test_the_rolling_series_and_regimes_are_left_out(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx, payloads)

    assert "rolling" not in result.content["ex_post"]
    assert "regimes" not in result.content["ex_post"]
    assert serialized_size(result.content) <= RESULT_CAP_BYTES


async def test_excluded_holdings_are_sent_as_codes_and_nothing_is_untrusted(payloads, tool_ctx):
    payload = payloads.ex_post(excluded=[payloads.excluded("AAA", "no_history")])

    result, _ = await run(payload, tool_ctx, payloads)

    assert result.content["ex_post"]["excluded"] == [{"ticker": "AAA", "code": "no_history"}]
    assert result.content["ex_post"]["n_excluded"] == 1
    assert result.untrusted_paths == ()


async def test_nothing_to_measure_is_a_result_not_a_failure(payloads, tool_ctx):
    payload = payloads.ex_post([])
    payload.update({"base_date": None, "end_date": None, "rolling": None, "regimes": None})

    result, _ = await run(payload, tool_ctx, payloads)

    assert result.ok
    assert result.content["ex_post"]["windows"] == []


async def test_graders_get_the_whole_response(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx, payloads)

    assert len(result.data["ex_post"]["windows"]) == 5
    assert len(result.data["holdings_mix"]["assets"]) == 2
    assert result.data["ex_ante"]["sigma_p"]["value"] == 0.118


# --- ex-ante for the holdings mix (PD-31) ---


def test_the_window_is_portfolios_standard_window_enum_three_years_by_default():
    assert GetRisk.input_model().window == "3Y"
    assert GetRisk.input_model(window="10Y").window == "10Y"
    with pytest.raises(ValidationError):
        GetRisk.input_model(window="2Y")
    with pytest.raises(ValidationError):
        GetRisk.input_model(mix={"AAA": 1})


async def test_ex_ante_is_measured_on_portfolios_holdings_mix_over_the_window(payloads, tool_ctx):
    client = client_for(payloads)

    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model(window="5Y"))

    assert result.ok
    paths = [call[0] for call in client.calls]
    assert sorted(paths) == ["/holdings/mix", "/risk/ex-ante", "/risk/ex-post"]
    assert paths.index("/holdings/mix") < paths.index("/risk/ex-ante")
    (ex_ante_call,) = [c for c in client.calls if c[0] == "/risk/ex-ante"]
    assert ex_ante_call[3] == {
        "assets": [
            {"ticker": "VWCE.DE", "weight": "0.7000"},
            {"ticker": "AGGH.L", "weight": "0.3000"},
        ],
        "window": "5Y",
    }


async def test_the_ex_ante_section_has_the_figures_pedro_describes(payloads, tool_ctx):
    result, _ = await run(payloads.ex_post(), tool_ctx, payloads)

    ex_ante = result.content["ex_ante"]
    assert ex_ante["measured"] is True
    assert ex_ante["mix"] == "the current holdings, weighted by market value"
    assert ex_ante["window"] == {
        "label": "3Y",
        "requested_start": "2023-11-27",
        "start": "2023-11-24",
        "end": "2026-11-27",
        "limited_by": [],
    }
    assert ex_ante["volatility"] == {"value": 11.8, "n_obs": 156}
    assert ex_ante["diversification_ratio"] == {"value": 1.21, "n_obs": 156}
    assert ex_ante["effective_n"] == 1.7
    assert ex_ante["constant_weight"]["figures"]["sharpe"] == {"value": 0.12, "n_obs": 750}
    assert ex_ante["holdings"]["columns"] == [
        "ticker",
        "weight",
        "volatility",
        "mcr",
        "pcr",
        "corr_with_portfolio",
    ]
    assert ex_ante["holdings"]["rows"] == [
        # Weight, volatility, mcr and pcr in percent; the correlation stays a plain number.
        ["VWCE.DE", 70.0, 15.0, 11.0, 64.0, 0.93],
        ["AGGH.L", 30.0, 15.0, 11.0, 64.0, 0.93],
    ]
    assert ex_ante["holdings"]["omitted"] == 0
    assert ex_ante["not_included"] == []
    assert ex_ante["left_out_of_mix"] == []
    # The matrix, the rolling series, the FX split and the regimes are charts.
    for chart in ("correlation", "rolling", "rolling_correlation", "fx_decomposition", "regimes"):
        assert chart not in ex_ante
    assert result.untrusted_paths == ()


async def test_assets_left_out_are_codes_from_both_the_mix_and_ex_ante(payloads, tool_ctx):
    ex_ante = payloads.ex_ante(
        holdings=[payloads.ex_ante_holding("VWCE.DE", 1.0)],
        statuses=[
            payloads.asset_status("VWCE.DE"),
            payloads.asset_status("AGGH.L", "no_history", "only 30 weeks of history"),
        ],
    )
    mix = payloads.holdings_mix(excluded=[("ZZFUND", "unpriced"), ("ODD", "something new")])

    result, _ = await run(payloads.ex_post(), tool_ctx, payloads, ex_ante=ex_ante, holdings_mix=mix)

    section = result.content["ex_ante"]
    assert section["not_included"] == [{"ticker": "AGGH.L", "code": "no_history"}]
    assert section["left_out_of_mix"] == [
        {"ticker": "ZZFUND", "code": "unpriced"},
        {"ticker": "ODD", "code": "other"},
    ]


async def test_an_empty_mix_is_not_sent_and_ex_ante_says_why(payloads, tool_ctx):
    mix = payloads.holdings_mix(assets=[], excluded=[("ZZFUND", "unpriced")])

    result, client = await run(payloads.ex_post(), tool_ctx, payloads, holdings_mix=mix)

    assert result.ok
    assert "/risk/ex-ante" not in [c[0] for c in client.calls]
    assert result.content["ex_ante"] == {
        "measured": False,
        "code": "no_priced_holdings",
        "left_out_of_mix": [{"ticker": "ZZFUND", "code": "unpriced"}],
    }


async def test_ex_ante_with_nothing_measurable_is_a_result_not_a_failure(payloads, tool_ctx):
    ex_ante = payloads.ex_ante(
        holdings=None,
        statuses=[payloads.asset_status("VWCE.DE", "not_tracked", "not tracked")],
        window=None,
        sigma_p=None,
        diversification_ratio=None,
        effective_n=None,
        constant_weight=None,
    )
    ex_ante["holdings"] = None

    result, _ = await run(payloads.ex_post(), tool_ctx, payloads, ex_ante=ex_ante)

    assert result.ok
    section = result.content["ex_ante"]
    assert section["measured"] is False
    assert section["code"] == "nothing_measurable"
    assert section["not_included"] == [{"ticker": "VWCE.DE", "code": "not_tracked"}]


UNAVAILABLE = {
    "error": "portfolio_unavailable",
    "message": "The portfolio service couldn't be reached, so this data isn't available right now.",
}


async def test_ex_post_failing_keeps_ex_ante_and_says_which_section_failed(payloads, tool_ctx):
    # Pedro answers from what loaded and says what didn't (prompt, "A tool fails").
    client = client_for(payloads, ex_post=PortfolioUnavailable("/risk/ex-post: down"))

    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.ok
    assert result.partial
    assert result.content["ex_post"] == UNAVAILABLE
    assert result.content["ex_ante"]["measured"] is True
    assert result.data["ex_post"] is None
    assert result.data["ex_ante"] is not None


@pytest.mark.parametrize("route", ["holdings_mix", "ex_ante"])
async def test_ex_ante_failing_keeps_ex_post_and_says_which_section_failed(
    route, payloads, tool_ctx
):
    client = client_for(payloads, **{route: PortfolioUnavailable(f"/{route}: down")})

    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.ok
    assert result.partial
    assert result.content["ex_ante"] == UNAVAILABLE
    assert len(result.content["ex_post"]["windows"]) == 5
    assert result.data["ex_ante"] is None


async def test_both_sections_failing_fails_the_tool(payloads, tool_ctx):
    client = client_for(
        payloads,
        ex_post=PortfolioRejected("/risk/ex-post: 403"),
        ex_ante=PortfolioUnavailable("/risk/ex-ante: down"),
    )

    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    # Ex-post's error, whichever call finished first.
    assert result.error == "not_authorized"


async def test_a_bad_ex_ante_response_is_that_sections_bad_response(payloads, tool_ctx):
    client = client_for(payloads, ex_ante=PortfolioBadResponse("/risk/ex-ante: shape"))

    result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.ok
    assert result.content["ex_ante"]["error"] == "bad_response"


TIMED_OUT = {
    "error": "timeout",
    "message": (
        "The portfolio service didn't answer in time, so this data isn't available right now."
    ),
}


def stalling(client, *methods):
    """`client` with `methods` that never answer, as a stalled request to portfolio."""

    async def never(*args, **kwargs):
        await anyio.sleep_forever()

    for method in methods:
        setattr(client, method, never)
    return client


@pytest.fixture
def short_sections(monkeypatch):
    monkeypatch.setattr(risk_module, "SECTION_TIMEOUT_SECONDS", 0.05)


def test_a_section_runs_out_of_time_before_the_runner_cancels_the_tool():
    """The runner cancels a tool past its timeout and the tool returns nothing, so a section
    must give up first, leaving time to return the other section's figures."""
    assert SECTION_TIMEOUT_SECONDS <= LoopPolicy().tool_timeout_seconds - 5


@pytest.mark.parametrize("method", ["get_holdings_mix", "get_ex_ante_risk"])
async def test_a_stalled_ex_ante_keeps_ex_post(method, payloads, tool_ctx, short_sections):
    client = stalling(client_for(payloads), method)

    with anyio.fail_after(5):
        result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.ok
    assert result.content["ex_ante"] == TIMED_OUT
    assert len(result.content["ex_post"]["windows"]) == 5
    assert result.data["ex_ante"] is None


async def test_a_stalled_ex_post_keeps_ex_ante(payloads, tool_ctx, short_sections):
    client = stalling(client_for(payloads), "get_ex_post_risk")

    with anyio.fail_after(5):
        result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.ok
    assert result.content["ex_post"] == TIMED_OUT
    assert result.content["ex_ante"]["measured"] is True


async def test_both_sections_stalled_fails_the_tool_as_a_timeout(
    payloads, tool_ctx, short_sections
):
    client = stalling(client_for(payloads), "get_ex_post_risk", "get_ex_ante_risk")

    with anyio.fail_after(5):
        result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.error == "timeout"


async def test_one_stalled_and_one_failed_fails_the_tool_with_ex_posts_error(
    payloads, tool_ctx, short_sections
):
    client = stalling(
        client_for(payloads, ex_ante=PortfolioUnavailable("/risk/ex-ante: down")),
        "get_ex_post_risk",
    )

    with anyio.fail_after(5):
        result = await GetRisk(client).run(tool_ctx, GetRisk.input_model())

    assert result.error == "timeout"


async def test_an_unexpected_error_is_raised_as_itself_not_as_a_group(payloads, tool_ctx):
    # The runner logs the exception's type: a group would hide which error it was.
    client = client_for(payloads, ex_ante=RuntimeError("bug"))

    with pytest.raises(RuntimeError, match="bug"):
        await GetRisk(client).run(tool_ctx, GetRisk.input_model())


async def test_fifty_holdings_fit_under_the_cap_with_every_window(payloads, tool_ctx):
    tickers = [f"T{i:02d}.EXCHNG" for i in range(50)]
    mix = payloads.holdings_mix(assets=[(t, "0.0200") for t in tickers])
    ex_ante = payloads.ex_ante(
        holdings=[
            payloads.ex_ante_holding(
                t,
                0.0123456789,
                volatility=0.123456789,
                mcr=0.123456789,
                pcr=0.0123456789,
                corr_with_portfolio=0.123456789,
            )
            for t in tickers
        ]
    )

    result, _ = await run(payloads.ex_post(), tool_ctx, payloads, ex_ante=ex_ante, holdings_mix=mix)

    assert len(result.content["ex_ante"]["holdings"]["rows"]) == 50
    assert result.truncated is False
    assert serialized_size(result.content) <= RESULT_CAP_BYTES


async def test_holdings_past_the_cap_are_dropped_lightest_first_and_said(payloads, tool_ctx):
    tickers = [f"T{i:03d}.EXCHNG" for i in range(400)]
    ex_ante = payloads.ex_ante(
        holdings=[payloads.ex_ante_holding(t, 0.5 - i / 1000) for i, t in enumerate(tickers)]
    )

    result, _ = await run(payloads.ex_post(), tool_ctx, payloads, ex_ante=ex_ante)

    holdings = result.content["ex_ante"]["holdings"]
    assert result.truncated is True
    assert holdings["rows"][0][0] == "T000.EXCHNG"
    assert holdings["omitted"] == 400 - len(holdings["rows"])
    assert serialized_size(result.content) <= RESULT_CAP_BYTES
