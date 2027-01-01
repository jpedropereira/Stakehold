"""What the chat panel shows for a run's ending, its tool status and its suggestions
(chat-ui.md, "States"; PD-25). Pure: the same ending reads the same whether it arrives live on
the stream or from agent's record when the conversation is reloaded."""

import pytest
from web.agent_client.base import (
    BudgetExceeded,
    ConsentRequired,
    ModelUnavailable,
    NoPermittedModel,
    ProviderConsentRequired,
    RunCompleted,
    RunFailed,
    Turn,
)
from web.pedro_view import (
    Ending,
    ending_from_event,
    ending_from_turn,
    interrupted,
    suggestions_for,
    tool_failed_label,
    tool_label,
)


def _turn(status, outcome, reply="Some text", incomplete=False) -> Turn:
    return Turn(text="q", status=status, outcome=outcome, reply=reply, incomplete=incomplete)


# --- endings from agent's record -------------------------------------------------------------


@pytest.mark.parametrize(
    "status, outcome, incomplete, expected",
    [
        ("completed", "answered", False, Ending("answered", incomplete=False)),
        ("completed", "answered", True, Ending("answered", incomplete=True)),
        ("completed", "budget_exceeded:steps", False, Ending("budget", incomplete=False)),
        ("completed", "budget_exceeded:output_tokens", True, Ending("budget", incomplete=True)),
        ("completed", "consent_required", False, Ending("consent", incomplete=False)),
        ("completed", "no_permitted_model", False, Ending("consent", incomplete=False)),
        ("failed", "aborted", True, Ending("answered", incomplete=True)),
        ("failed", "provider_unavailable", True, Ending("provider", incomplete=True)),
        ("failed", "error:RuntimeError", False, Ending("failed", incomplete=False)),
        ("running", None, False, Ending("running", incomplete=False)),
        (None, None, False, Ending("failed", incomplete=False)),
    ],
)
def test_a_recorded_turn_reads_as_its_ending(status, outcome, incomplete, expected):
    assert ending_from_turn(_turn(status, outcome, incomplete=incomplete)) == expected


def test_an_aborted_turn_with_no_text_is_still_marked_incomplete():
    """Stop pressed before any text: the turn says so rather than showing nothing."""
    ending = ending_from_turn(_turn("failed", "aborted", reply=None, incomplete=False))

    assert ending == Ending("answered", incomplete=True)


# --- endings from the live stream ------------------------------------------------------------


@pytest.mark.parametrize(
    "event, expected",
    [
        (RunCompleted(incomplete=False), Ending("answered", incomplete=False)),
        (RunCompleted(incomplete=True), Ending("answered", incomplete=True)),
        # The steps budget's last call has no tools, so the answer is whole; a token, cost or
        # time budget can cut it short.
        (BudgetExceeded("steps"), Ending("budget", incomplete=False)),
        (BudgetExceeded("output_tokens"), Ending("budget", incomplete=True)),
        (BudgetExceeded("wall_clock"), Ending("budget", incomplete=True)),
        (RunFailed("provider_unavailable"), Ending("provider", incomplete=True)),
        (RunFailed("error:Boom"), Ending("failed", incomplete=True)),
        (ConsentRequired(), Ending("consent", incomplete=False)),
        (NoPermittedModel("local_only"), Ending("consent", incomplete=False)),
    ],
)
def test_a_terminal_event_reads_as_its_ending(event, expected):
    assert ending_from_event(event) == expected


def test_a_dropped_or_stopped_stream_is_an_incomplete_answer():
    assert interrupted() == Ending("answered", incomplete=True)


def test_a_failure_with_no_text_is_not_marked_incomplete():
    """ "Incomplete" is about text the user can see; with none, the banner says it all."""
    assert ending_from_event(RunFailed("error:Boom"), has_text=False) == Ending(
        "failed", incomplete=False
    )


# --- tool status -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, label",
    [
        ("get_performance", "Reading your returns…"),
        ("get_risk", "Reading your risk figures…"),
        ("get_concentration", "Reading what your funds hold…"),
        ("get_backtest", "Running the backtest…"),
        ("get_something_new", "Looking something up…"),
    ],
)
def test_each_tool_has_a_plain_label(name, label):
    assert tool_label(name) == label


@pytest.mark.parametrize(
    "name, label",
    [
        ("get_risk", "Couldn't read your risk figures."),
        ("get_performance", "Couldn't read your returns."),
        ("get_something_new", "Couldn't look that up."),
    ],
)
def test_a_failed_tool_says_what_couldnt_be_read(name, label):
    assert tool_failed_label(name) == label


# --- suggestions -----------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["/", "/portfolio"])
def test_overview_and_portfolio_suggest_performance_and_holdings(route):
    assert suggestions_for(route) == (
        "How has my portfolio done?",
        "What are my largest holdings?",
    )


def test_risk_pages_suggest_risk_questions():
    assert suggestions_for("/risk/ex-ante") == (
        "What does my volatility figure mean?",
        "How risky is my portfolio?",
    )


def test_labs_suggests_asking_about_the_mix_first():
    """Pedro backtests the page's mix, or the holdings when it shows the default (PD-31)."""
    assert suggestions_for("/labs") == (
        "How would this mix have done?",
        "How has my portfolio done?",
    )


@pytest.mark.parametrize("route", ["/accounts", "/glossary", "/tickers/new", None])
def test_other_pages_get_overviews_suggestions(route):
    assert suggestions_for(route) == suggestions_for("/")


@pytest.mark.parametrize(
    ("event", "outcome"),
    [
        (ModelUnavailable(), "model_unavailable"),
        (ProviderConsentRequired(), "provider_consent_required"),
    ],
)
def test_model_refusals_have_the_same_live_and_persisted_ending(event, outcome):
    expected = Ending(outcome)
    assert ending_from_event(event, has_text=False) == expected
    assert ending_from_turn(_turn("completed", outcome)) == expected
