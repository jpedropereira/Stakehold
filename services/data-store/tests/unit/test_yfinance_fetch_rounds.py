"""The fetch loop both yfinance sources share: short retries per key, and rounds with a pause
between them when the provider stops answering altogether.

After a burst of requests Yahoo refuses everything for minutes, so retrying each ticker for a few
seconds only spends its attempts inside the block: on 2027-01-01 that gave up on 2,040 tickers.
"""

import logging

import pytest
from data_store import yfinance_retry
from data_store.yfinance_retry import RATE_LIMIT_WAITS, fetch_each
from yfinance.exceptions import YFPricesMissingError, YFRateLimitError


class Provider:
    """Answers `allowance` requests, then rate-limits all of them until the next long pause."""

    def __init__(self, allowance, *, blocked_pauses=0):
        self.allowance = allowance
        self.left = allowance
        self.blocked_pauses = blocked_pauses  # pauses that don't clear the block
        self.calls = []
        self.pauses = []

    def fetch(self, key):
        self.calls.append(key)
        if self.left <= 0:
            raise YFRateLimitError()
        self.left -= 1
        return f"rows for {key}"

    def sleep(self, seconds):
        if seconds < RATE_LIMIT_WAITS[0]:
            return  # a per-key backoff, too short to clear a block
        self.pauses.append(seconds)
        if self.blocked_pauses:
            self.blocked_pauses -= 1
        else:
            self.left = self.allowance


def run(monkeypatch, provider, keys, *, budget=0.0, fetch=None, sleep=None, max_workers=1):
    monkeypatch.setattr(yfinance_retry.time, "sleep", sleep or provider.sleep)
    return fetch_each(
        keys,
        fetch or provider.fetch,
        describe=str,
        max_retries=3,
        backoff_base_seconds=1.0,
        max_workers=max_workers,
        wait_budget_seconds=budget,
    )


KEYS = [f"T{i:03d}" for i in range(100)]


def test_a_rate_limited_round_is_continued_after_a_pause(monkeypatch):
    provider = Provider(allowance=40)

    outcome = run(monkeypatch, provider, KEYS, budget=900)

    assert set(outcome.values) == set(KEYS)
    assert outcome.unreachable == set()
    # Three rounds: each recovers, so the pause stays at its shortest.
    assert provider.pauses == [RATE_LIMIT_WAITS[0]] * 2
    assert outcome.waited_seconds == sum(provider.pauses)


def test_a_key_that_was_answered_is_not_fetched_again_in_a_later_round(monkeypatch):
    provider = Provider(allowance=40)

    run(monkeypatch, provider, KEYS, budget=900)

    assert all(provider.calls.count(key) == 1 for key in KEYS[:40])


def test_a_blocked_round_stops_early_instead_of_trying_every_key(monkeypatch):
    provider = Provider(allowance=0)

    outcome = run(monkeypatch, provider, KEYS)

    assert outcome.unreachable == set(KEYS)
    assert len(set(provider.calls)) < 20


def test_pauses_grow_while_nothing_gets_through_and_reset_after_progress(monkeypatch):
    provider = Provider(allowance=60, blocked_pauses=2)

    outcome = run(monkeypatch, provider, [*KEYS, *(f"U{i}" for i in range(50))], budget=900)

    first, second, third = RATE_LIMIT_WAITS
    assert provider.pauses == [first, second, third, first]
    assert outcome.unreachable == set()


def test_waiting_never_exceeds_the_budget(monkeypatch):
    provider = Provider(allowance=0)

    outcome = run(monkeypatch, provider, KEYS, budget=200)

    assert sum(provider.pauses) <= 200
    assert outcome.waited_seconds == sum(provider.pauses)
    assert outcome.unreachable == set(KEYS)


def test_without_a_budget_nothing_waits(monkeypatch):
    provider = Provider(allowance=40)

    outcome = run(monkeypatch, provider, KEYS)

    assert provider.pauses == []
    assert len(outcome.values) == 40
    assert outcome.unreachable == set(KEYS[40:])


@pytest.mark.parametrize("answer", [None, YFPricesMissingError("$0429.HK", "")])
def test_having_no_prices_is_an_answer_and_is_never_retried(monkeypatch, answer):
    # A market holiday or a delisted symbol. The symbol contains "429" on purpose: matching the
    # error's text alone would take it for a rate limit.
    calls = []

    def fetch(key):
        calls.append(key)
        if isinstance(answer, Exception):
            raise answer
        return answer

    outcome = run(monkeypatch, Provider(0), ["0429.HK"], budget=900, fetch=fetch)

    assert calls == ["0429.HK"]
    assert outcome.values == {"0429.HK": None}
    assert outcome.unreachable == outcome.errored == set()


def test_an_isolated_connection_failure_gets_short_retries_but_no_pause(monkeypatch):
    provider = Provider(allowance=100)

    def fetch(key):
        if key == "BAD":
            provider.calls.append(key)
            raise TimeoutError("timed out")
        return provider.fetch(key)

    outcome = run(monkeypatch, provider, ["A", "BAD", "B"], budget=900, fetch=fetch)

    assert provider.calls.count("BAD") == 3
    assert provider.pauses == []
    assert outcome.unreachable == {"BAD"}
    assert set(outcome.values) == {"A", "B"}


def test_an_outage_is_paused_like_a_rate_limit(monkeypatch):
    # No DNS: without stopping early, thousands of keys would each spend their retries on it.
    state = {"down": True}
    calls = []

    def fetch(key):
        calls.append(key)
        if state["down"]:
            raise OSError("Could not resolve host: query2.finance.yahoo.com")
        return key

    def sleep(seconds):
        if seconds >= RATE_LIMIT_WAITS[0]:
            state["down"] = False

    outcome = run(monkeypatch, None, KEYS, budget=900, fetch=fetch, sleep=sleep)

    assert set(outcome.values) == set(KEYS)
    assert len(calls) < 2 * len(KEYS)


def test_an_unexpected_error_is_reported_once_and_apart_from_an_unreachable_key(monkeypatch):
    calls = []

    def fetch(key):
        calls.append(key)
        raise KeyError("Adj Close")

    outcome = run(monkeypatch, Provider(0), ["ODD"], budget=900, fetch=fetch)

    assert calls == ["ODD"]
    assert outcome.errored == {"ODD"}
    assert outcome.unreachable == set()


def test_a_pause_is_logged_with_how_many_keys_are_left(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    run(monkeypatch, Provider(allowance=40), KEYS, budget=900)

    assert "60 of 100" in caplog.text


def test_a_rate_limited_key_is_logged_without_a_traceback(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    run(monkeypatch, Provider(allowance=0), ["AAPL"])

    assert "AAPL" in caplog.text
    assert "Traceback" not in caplog.text


def test_every_key_is_accounted_for_with_several_workers(monkeypatch):
    provider = Provider(allowance=40)

    outcome = run(monkeypatch, provider, KEYS, budget=900, max_workers=10)

    assert set(outcome.values) | outcome.unreachable == set(KEYS)
    assert outcome.unreachable == set()
