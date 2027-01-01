import pytest
from agent.clients.fake import FakePortfolioClient
from agent.tools.base import labelled_content
from agent.tools.holdings import GetHoldings
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size

pytestmark = pytest.mark.anyio


def shown_size(result):
    """The size the model is shown, untrusted fields labelled: what the runner's cap measures."""
    return serialized_size(
        labelled_content(result.content, result.untrusted_paths, GetHoldings.name)
    )


async def run(payload, tool_ctx):
    client = FakePortfolioClient(holdings=payload)
    result = await GetHoldings(client).run(tool_ctx, GetHoldings.input_model())
    return result, client


async def test_holdings_keep_amounts_as_sent_and_give_returns_in_percent(payloads, tool_ctx):
    result, _ = await run(payloads.holdings(), tool_ctx)

    assert result.ok
    (holding,) = result.content["holdings"]
    assert holding["ticker"] == "VWCE.DE"
    assert holding["market_value_eur"] == "1200.00"
    # portfolio sends 0.2123: a fraction, given here in percent at the same precision.
    assert holding["total_return_pct"] == "21.23"
    assert holding["account_label"] == "Main broker"
    assert "accounts" not in holding
    # The totals' date, so not repeated on the holding.
    assert "price_date" not in holding
    assert result.content["totals"]["price_date"] == "2026-11-27"
    assert result.content["totals"]["market_value_eur"] == "1200.00"
    assert result.content["omitted"] == 0


async def test_the_account_labels_are_listed_as_untrusted(payloads, tool_ctx):
    result, _ = await run(payloads.holdings(), tool_ctx)

    assert result.untrusted_paths == (
        "holdings[].account_label",
        "holdings[].accounts[].account_label",
    )


async def test_a_holding_in_several_accounts_shows_the_split(payloads, tool_ctx):
    accounts = [
        payloads.account(account_label="Broker A", quantity="4", market_value_eur="480.00"),
        payloads.account(account_label="Broker B", quantity="6", market_value_eur="720.00"),
    ]

    result, _ = await run(payloads.holdings([payloads.holding(accounts=accounts)]), tool_ctx)

    (holding,) = result.content["holdings"]
    assert "account_label" not in holding
    assert holding["accounts"] == [
        {"account_label": "Broker A", "quantity": "4", "market_value_eur": "480.00"},
        {"account_label": "Broker B", "quantity": "6", "market_value_eur": "720.00"},
    ]


async def test_a_holding_priced_on_another_day_gives_its_own_date(payloads, tool_ctx):
    payload = payloads.holdings([payloads.holding(price_date="2026-11-20")])

    result, _ = await run(payload, tool_ctx)

    assert result.content["holdings"][0]["price_date"] == "2026-11-20"


async def test_an_unpriced_holding_has_null_values(payloads, tool_ctx):
    result, _ = await run(payloads.holdings([payloads.holding("NEW", None)]), tool_ctx)

    (holding,) = result.content["holdings"]
    assert holding["market_value_eur"] is None
    assert holding["total_return_pct"] is None
    # Given as null, so it isn't read as priced on the totals' date.
    assert holding["price_date"] is None


async def test_holdings_are_ordered_by_market_value_with_unpriced_ones_last(payloads, tool_ctx):
    payload = payloads.holdings(
        [
            payloads.holding("SMALL", "10.00"),
            payloads.holding("UNPRICED", None),
            payloads.holding("BIG", "5000.00"),
            payloads.holding("MID", "900.50"),
        ]
    )

    result, _ = await run(payload, tool_ctx)

    assert [h["ticker"] for h in result.content["holdings"]] == [
        "BIG",
        "MID",
        "SMALL",
        "UNPRICED",
    ]


async def test_at_most_fifty_holdings_are_shown_and_the_rest_are_counted(payloads, tool_ctx):
    # Realistic sizes: fifty of these must fit under the cap, or the cap and not the limit of
    # fifty would decide how many a user sees.
    payload = payloads.holdings(
        [
            payloads.holding(
                f"TICKER{i:02d}.DE",
                f"{100000 - i}.00",
                accounts=[payloads.account(account_label=f"Brokerage account {i}")],
            )
            for i in range(60)
        ]
    )

    result, _ = await run(payload, tool_ctx)

    assert len(result.content["holdings"]) == 50
    assert result.content["holdings"][-1]["ticker"] == "TICKER49.DE"
    assert result.content["count"] == 60
    assert result.content["omitted"] == 10
    assert result.truncated is False
    assert shown_size(result) <= RESULT_CAP_BYTES


async def test_holdings_past_the_size_cap_are_dropped_from_the_end(payloads, tool_ctx):
    label = "L" * 120
    accounts = [payloads.account(account_label=f"{label}{n}") for n in range(8)]
    payload = payloads.holdings(
        [payloads.holding(f"T{i:02d}", f"{1000 - i}.00", accounts=accounts) for i in range(40)]
    )

    result, _ = await run(payload, tool_ctx)

    assert result.ok
    assert result.truncated is True
    assert shown_size(result) <= RESULT_CAP_BYTES
    shown = len(result.content["holdings"])
    assert 0 < shown < 40
    assert result.content["omitted"] == 40 - shown
    assert result.content["holdings"][0]["ticker"] == "T00"


async def test_rows_are_dropped_to_fit_the_labelled_size_not_the_raw_one(payloads, tool_ctx):
    # Short labels in many accounts: each label's provenance outweighs the label itself, so the
    # raw content fits long before the labelled one does.
    accounts = [payloads.account(account_label=f"A{n}") for n in range(12)]
    payload = payloads.holdings(
        [payloads.holding(f"T{i:02d}", f"{1000 - i}.00", accounts=accounts) for i in range(50)]
    )

    result, _ = await run(payload, tool_ctx)

    assert result.truncated is True
    assert shown_size(result) <= RESULT_CAP_BYTES
    assert serialized_size(result.content) < RESULT_CAP_BYTES * 0.8


async def test_an_empty_portfolio_is_a_result_not_a_failure(payloads, tool_ctx):
    result, _ = await run(payloads.holdings([], totals=None), tool_ctx)

    assert result.ok
    assert result.content["holdings"] == []
    assert result.content["totals"] is None
    assert result.content["count"] == 0


async def test_graders_get_the_whole_response(payloads, tool_ctx):
    payload = payloads.holdings([payloads.holding(f"T{i:02d}", "1.00") for i in range(55)])

    result, _ = await run(payload, tool_ctx)

    assert len(result.data["holdings"]) == 55


async def test_the_token_comes_from_the_tool_context(payloads, tool_ctx):
    _, client = await run(payloads.holdings(), tool_ctx)

    assert client.calls == [("/holdings", tool_ctx.token.get_secret_value(), {}, None)]
