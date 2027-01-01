import pytest
from agent.clients.fake import FakePortfolioClient
from agent.clients.portfolio import PortfolioBadResponse, PortfolioUnavailable
from agent.tools.backtest import GetBacktest
from agent.tools.base import ToolContext
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size
from pydantic import ValidationError

pytestmark = pytest.mark.anyio

PERIODS = ["1M", "3M", "6M", "1Y", "2Y", "5Y", "Max"]


def on_page(tool_ctx: ToolContext, page_context) -> ToolContext:
    return ToolContext(user_id=tool_ctx.user_id, token=tool_ctx.token, page_context=page_context)


async def run(payloads, ctx, *, backtest=None, holdings_mix=None):
    client = FakePortfolioClient(
        holdings_mix=payloads.holdings_mix() if holdings_mix is None else holdings_mix,
        backtest=payloads.backtest() if backtest is None else backtest,
    )
    result = await GetBacktest(client).run(ctx, GetBacktest.input_model())
    return result, client


def test_it_takes_no_arguments_so_no_mix_can_come_from_the_model():
    with pytest.raises(ValidationError):
        GetBacktest.input_model(mix={"AAA": 1})


async def test_with_no_page_mix_the_holdings_mix_is_backtested(payloads, tool_ctx):
    result, client = await run(payloads, tool_ctx)

    assert result.ok
    assert [c[0] for c in client.calls] == ["/holdings/mix", "/labs/backtest"]
    assert client.calls[1][3] == {
        "assets": [
            {"ticker": "VWCE.DE", "weight": "0.7000"},
            {"ticker": "AGGH.L", "weight": "0.3000"},
        ],
        "period": "1M",
        "rebalance": "none",
    }
    assert result.content["mix_source"] == "holdings"
    assert result.content["rebalance"] == "none"


async def test_on_labs_the_pages_mix_and_rebalance_are_backtested(payloads, tool_ctx):
    ctx = on_page(
        tool_ctx,
        {"route": "/labs", "params": {"rebalance": "quarterly"}, "mix": {"AAA": 60.0, "BBB": 40.0}},
    )

    result, client = await run(payloads, ctx)

    # The holdings mix isn't read at all.
    assert [c[0] for c in client.calls] == ["/labs/backtest"]
    assert client.calls[0][3] == {
        "assets": [{"ticker": "AAA", "weight": "60.0"}, {"ticker": "BBB", "weight": "40.0"}],
        "period": "1M",
        "rebalance": "quarterly",
    }
    assert result.content["mix_source"] == "page"
    assert result.content["rebalance"] == "quarterly"


@pytest.mark.parametrize(
    "page",
    [
        {"route": "/labs"},
        {"route": "/portfolio", "mix": {"AAA": 1.0}},
        {"route": "/portfolio", "params": {"rebalance": "monthly"}},
        None,
    ],
)
async def test_without_a_labs_mix_the_holdings_mix_is_used(page, payloads, tool_ctx):
    result, client = await run(payloads, on_page(tool_ctx, page))

    assert result.content["mix_source"] == "holdings"
    assert client.calls[-1][3]["rebalance"] == "none"


async def test_labs_default_view_backtests_the_holdings_with_the_pages_rebalance(
    payloads, tool_ctx
):
    """Labs with no edited mix backtests the holdings, rebalanced as `?rebalance=` says."""
    ctx = on_page(tool_ctx, {"route": "/labs", "params": {"rebalance": "monthly"}})

    result, client = await run(payloads, ctx)

    assert [c[0] for c in client.calls] == ["/holdings/mix", "/labs/backtest"]
    assert client.calls[1][3]["rebalance"] == "monthly"
    assert result.content["mix_source"] == "holdings"
    assert result.content["rebalance"] == "monthly"


@pytest.mark.parametrize(
    "page",
    [
        {"route": "/labs", "params": {"rebalance": "daily"}, "mix": {"AAA": 1.0}},
        {"route": "/labs", "params": {"rebalance": "daily"}},
    ],
)
async def test_an_unknown_rebalance_on_the_page_falls_back_to_none(page, payloads, tool_ctx):
    result, client = await run(payloads, on_page(tool_ctx, page))

    assert client.calls[-1][3]["rebalance"] == "none"
    assert result.content["rebalance"] == "none"


async def test_an_empty_labs_mix_is_not_backtested_and_holdings_are_not_used(payloads, tool_ctx):
    """An empty page mix is Labs showing no backtest: every row cleared, or an edit with errors
    and no earlier mix. Pedro says so rather than answering about the holdings."""
    ctx = on_page(tool_ctx, {"route": "/labs", "params": {"rebalance": "monthly"}, "mix": {}})

    result, client = await run(payloads, ctx)

    assert result.ok
    assert client.calls == []
    assert result.content == {
        "measured": False,
        "code": "empty_page_mix",
        "mix_source": "page",
        "rebalance": "monthly",
    }


def test_the_description_explains_the_empty_page_mix_code():
    assert "empty_page_mix" in GetBacktest.description


async def test_the_return_table_is_columns_and_rows_mix_first(payloads, tool_ctx):
    backtest = payloads.backtest(
        assets=[
            payloads.backtest_row("VWCE.DE", "0.7"),
            payloads.backtest_row(
                "AGGH.L",
                "0.3",
                Max=payloads.period_return("0.1200", start="2020-01-02", end="2026-11-27"),
                **{"5Y": payloads.period_return(None, start="2021-11-26", end="2026-11-27")},
            ),
        ]
    )

    result, _ = await run(payloads, tool_ctx, backtest=backtest)

    table = result.content["returns"]
    assert table["columns"] == ["ticker", "weight", *PERIODS]
    # Weights and returns in percent, at portfolio's precision: 0.0500 is "5.00".
    assert table["rows"][0] == [None, "100", *["5.00"] * 7]
    assert table["rows"][1] == ["VWCE.DE", "70", *["5.00"] * 7]
    assert table["rows"][2] == ["AGGH.L", "30", *["5.00"] * 5, None, "12.00"]
    assert table["omitted"] == 0
    assert result.content["end_date"] == "2026-11-27"


async def test_each_period_states_its_dates_and_what_it_does_not_cover(payloads, tool_ctx):
    backtest = payloads.backtest(
        assets=[
            payloads.backtest_row(
                "AGGH.L",
                "1",
                Max=payloads.period_return("0.1200", start="2020-01-02"),
                **{"5Y": payloads.period_return(None, start="2021-11-26")},
            )
        ],
    )
    backtest["mix"]["periods"]["5Y"] = payloads.period_return(
        "0.2000", start="2021-11-26", left_out=["AGGH.L"]
    )

    result, _ = await run(payloads, tool_ctx, backtest=backtest)

    periods = result.content["periods"]
    assert list(periods) == PERIODS
    assert periods["5Y"] == {
        "start": "2021-11-26",
        "end": "2026-11-27",
        "not_covered": ["AGGH.L"],
        "mix_left_out": ["AGGH.L"],
    }
    assert periods["1Y"] == {"start": "2025-11-27", "end": "2026-11-27"}
    # An asset measured from another day than the mix says so, so its return isn't read over
    # the mix's dates.
    assert periods["Max"] == {
        "start": "2025-11-27",
        "end": "2026-11-27",
        "asset_starts": {"AGGH.L": "2020-01-02"},
    }


async def test_statuses_are_codes_and_nothing_is_untrusted(payloads, tool_ctx):
    backtest = payloads.backtest(
        statuses=[
            payloads.asset_status("VWCE.DE"),
            payloads.asset_status("AGGH.L"),
            payloads.asset_status("ZZZ", "no_fx_rate", "no FX rate"),
        ]
    )

    result, _ = await run(payloads, tool_ctx, backtest=backtest)

    assert result.content["not_included"] == [{"ticker": "ZZZ", "code": "no_fx_rate"}]
    assert result.untrusted_paths == ()
    assert "growth" not in result.content and "risk" not in result.content


async def test_the_holdings_mix_exclusions_are_stated(payloads, tool_ctx):
    mix = payloads.holdings_mix(excluded=[("ZZFUND", "unpriced")])

    result, _ = await run(payloads, tool_ctx, holdings_mix=mix)

    assert result.content["left_out_of_mix"] == [{"ticker": "ZZFUND", "code": "unpriced"}]


async def test_an_empty_holdings_mix_is_not_sent(payloads, tool_ctx):
    result, client = await run(payloads, tool_ctx, holdings_mix=payloads.holdings_mix(assets=[]))

    assert result.ok
    assert [c[0] for c in client.calls] == ["/holdings/mix"]
    assert result.content == {
        "measured": False,
        "code": "no_priced_holdings",
        "left_out_of_mix": [],
    }


async def test_nothing_measurable_is_a_result_not_a_failure(payloads, tool_ctx):
    backtest = payloads.backtest(
        assets=[],
        statuses=[payloads.asset_status("VWCE.DE", "not_tracked", "not tracked")],
        mix=None,
        end_date=None,
    )

    result, _ = await run(payloads, tool_ctx, backtest=backtest)

    assert result.ok
    assert result.content["measured"] is False
    assert result.content["code"] == "nothing_measurable"
    assert result.content["not_included"] == [{"ticker": "VWCE.DE", "code": "not_tracked"}]


@pytest.mark.parametrize(
    ("route", "error", "code"),
    [
        ("holdings_mix", PortfolioUnavailable("/holdings/mix: down"), "portfolio_unavailable"),
        ("backtest", PortfolioBadResponse("/labs/backtest: shape"), "bad_response"),
    ],
)
async def test_a_failed_call_fails_the_tool(route, error, code, payloads, tool_ctx):
    result, _ = await run(payloads, tool_ctx, **{route: error})

    assert result.error == code


async def test_fifty_assets_fit_under_the_cap(payloads, tool_ctx):
    rows = [
        payloads.backtest_row(
            f"T{i:02d}.EXCHNG",
            "0.02",
            **{p: payloads.period_return("-0.123456789012") for p in PERIODS},
        )
        for i in range(50)
    ]

    result, _ = await run(payloads, tool_ctx, backtest=payloads.backtest(assets=rows))

    assert len(result.content["returns"]["rows"]) == 51
    assert result.truncated is False
    assert serialized_size(result.content) <= RESULT_CAP_BYTES


async def test_past_the_cap_asset_rows_are_dropped_but_never_the_mix(payloads, tool_ctx):
    rows = [
        payloads.backtest_row(
            f"T{i:03d}.EXCHNG",
            "0.002",
            **{p: payloads.period_return("-0.123456789012") for p in PERIODS},
        )
        for i in range(400)
    ]

    result, _ = await run(payloads, tool_ctx, backtest=payloads.backtest(assets=rows))

    table = result.content["returns"]
    assert result.truncated is True
    assert table["rows"][0][0] is None
    assert table["omitted"] == 400 - (len(table["rows"]) - 1)
    assert serialized_size(result.content) <= RESULT_CAP_BYTES
