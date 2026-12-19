"""What the chat API accepts (docs/architecture.md, "The HTTP API")."""

import pytest
from agent.api.schemas import (
    MESSAGE_MAX,
    CreateConversation,
    PageContext,
    PostMessage,
    SetConsent,
)
from agent.consent.domain import TEXT_VERSION_MAX, Policy
from pydantic import ValidationError


def test_a_message_up_to_the_cap_is_accepted():
    assert PostMessage(text="x" * MESSAGE_MAX).text == "x" * MESSAGE_MAX


def test_the_cap_is_four_thousand_characters():
    assert MESSAGE_MAX == 4000


def test_a_message_over_the_cap_is_refused():
    with pytest.raises(ValidationError):
        PostMessage(text="x" * (MESSAGE_MAX + 1))


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_an_empty_or_blank_message_is_refused(text):
    with pytest.raises(ValidationError):
        PostMessage(text=text)


def test_unknown_fields_are_refused():
    with pytest.raises(ValidationError):
        PostMessage(text="hi", user_id="someone-else")


def test_the_persona_defaults_to_pedro():
    assert CreateConversation().persona == "pedro"


def test_an_unknown_persona_is_refused():
    with pytest.raises(ValidationError):
        CreateConversation(persona="mallory")


def test_a_known_route_keeps_its_parameters_and_account_filter():
    page = PageContext(route="/risk", params={"period": "1y"}, account="ISA")

    assert page.as_context() == {"route": "/risk", "params": {"period": "1y"}, "account": "ISA"}


@pytest.mark.parametrize(
    "route, account", [("/portfolio", "ISA"), ("/accounts/holdings", "ISA"), ("/tickers", None)]
)
def test_web_pages_added_since_the_first_list_are_known(route, account):
    """PD-25: web's panel sends these pages' routes; until they were listed here they reached
    Pedro as "unknown page", account filter and all dropped."""
    page = PageContext(route=route, account=account)

    assert page.as_context()["route"] == route
    assert page.as_context().get("account") == account


@pytest.mark.parametrize("route", ["/pedro", "/admin", "javascript:alert(1)", "x" * 300])
def test_an_unknown_route_is_passed_through_as_an_unknown_page(route):
    page = PageContext(route=route, params={"anything": "here"})

    assert page.as_context() == {"route": "unknown"}


def test_the_labs_mix_is_kept():
    page = PageContext(route="/labs", mix={"VWCE.DE": 0.6, "AGGH": 0.4})

    assert page.as_context()["mix"] == {"VWCE.DE": 0.6, "AGGH": 0.4}


def test_an_empty_labs_mix_is_kept_as_empty():
    """Labs edited to no mix, or to one with errors and no earlier mix, shows no backtest: that
    isn't the default view, which sends no mix at all."""
    page = PageContext(route="/labs", mix={})

    assert page.as_context()["mix"] == {}


@pytest.mark.parametrize(
    "mix",
    [
        {"VWCE": 0},
        {"VWCE": -0.2},
        {"not a ticker!": 0.5},
        {f"T{i}": 0.01 for i in range(51)},
    ],
)
def test_a_mix_needs_tickers_positive_weights_and_at_most_fifty_assets(mix):
    with pytest.raises(ValidationError):
        PageContext(route="/labs", mix=mix)


@pytest.mark.parametrize(
    "params",
    [
        {f"k{i}": "v" for i in range(21)},
        {"Bad Key": "v"},
        {"period": "x" * 101},
        {"nested": {"a": 1}},
        # Postgres jsonb has no NaN or infinity, so they'd fail when the run is saved.
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": float("-inf")},
    ],
)
def test_parameters_are_few_short_scalars(params):
    with pytest.raises(ValidationError):
        PageContext(route="/risk", params=params)


# -- consent ------------------------------------------------------------------------------------


@pytest.mark.parametrize("policy", ["off", "local_only", "cloud_allowed"])
def test_each_policy_can_be_set(policy):
    assert SetConsent(policy=policy, text_version="consent-v1").policy == Policy(policy)


def test_an_unknown_policy_is_refused():
    with pytest.raises(ValidationError):
        SetConsent(policy="everything", text_version="consent-v1")


@pytest.mark.parametrize("text_version", ["", "x" * (TEXT_VERSION_MAX + 1)])
def test_a_text_version_must_be_one_to_fifty_characters(text_version):
    with pytest.raises(ValidationError):
        SetConsent(policy="off", text_version=text_version)


def test_a_text_version_of_fifty_characters_is_accepted():
    assert SetConsent(policy="off", text_version="x" * TEXT_VERSION_MAX)


def test_setting_consent_refuses_unknown_fields():
    with pytest.raises(ValidationError):
        SetConsent(policy="off", text_version="consent-v1", user_id="someone-else")


@pytest.mark.parametrize("ticker", ["^GSPC", "EURUSD=X", "A" * 20])
def test_a_mix_takes_every_symbol_data_store_can_track(ticker):
    page = PageContext(route="/labs", mix={ticker: 100})

    assert page.as_context()["mix"] == {ticker: 100.0}
