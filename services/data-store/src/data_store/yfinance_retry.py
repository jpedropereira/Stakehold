"""How both yfinance sources (prices and FX) fetch many keys from a provider that sometimes
stops answering: which errors are worth retrying, and the loop that retries them."""

import logging
import random
import threading
import time
from collections.abc import Callable, Hashable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from yfinance.exceptions import YFRateLimitError, YFTickerMissingError

logger = logging.getLogger(__name__)

# The pauses between rounds once the provider has stopped answering. After a burst of requests
# Yahoo refuses everything for minutes, and about 30 quiet seconds wasn't always enough to clear
# it. These are estimates from the daily runs' logs, not a documented limit.
RATE_LIMIT_WAITS = (60.0, 120.0, 240.0)

# This many keys in a row with no answer means the provider has stopped answering, so the round
# ends. A few in a row can be chance; spending every remaining key's retries on a block (or on a
# host without DNS) only costs time and prolongs the block.
_BLOCKED_AFTER = 10

_TRANSIENT_MARKERS = (
    "timed out",
    "timeout",
    "connection aborted",
    "connection reset",
    "remote disconnected",
    "temporarily unavailable",
    "try again",
    "429",
    "too many requests",
    "rate limit",
    # urllib3/requests and curl_cffi phrasing for a connection that never got established.
    # These are the most common real-world failures and none of the markers above match them.
    "max retries exceeded",
    "could not resolve host",
    "couldn't connect to server",
    "failed to connect",
)


def _is_transient(exc: Exception) -> bool:
    # OSError, not (TimeoutError, ConnectionError): neither requests' nor curl_cffi's
    # ConnectionError subclasses the *builtin* one -- both go
    # ConnectionError -> RequestException -> OSError -- so an isinstance check against the
    # builtin silently misses the exact failures yfinance raises through (verified against the
    # installed requests/curl_cffi). Everything reaching here came out of a network call, so
    # OSError is the right breadth; genuine programming errors (ValueError, KeyError, TypeError)
    # aren't OSErrors and still fall through to the marker check, which won't match them either.
    if isinstance(exc, OSError):
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _TRANSIENT_MARKERS)


def _is_missing_symbol(exc: Exception) -> bool:
    """The provider answered, and said this symbol doesn't exist: an HTTP 404 (an unknown or
    long-delisted symbol, verified in TK-0) or yfinance's YFTickerMissingError family. Check
    this before _is_transient where the difference matters -- a 404 is an OSError, so
    _is_transient alone counts it as a network failure."""
    if isinstance(exc, YFTickerMissingError):
        return True
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 404


def _is_unreachable(exc: Exception) -> bool:
    """The provider didn't answer (a network failure, a timeout, rate limiting), as opposed to
    answering that it has nothing for this symbol."""
    return _is_transient(exc) and not _is_missing_symbol(exc)


def _is_rate_limit(exc: Exception) -> bool:
    if isinstance(exc, YFRateLimitError):
        return True
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) == 429


@dataclass
class FetchOutcome[K: Hashable, V]:
    """Every key asked for is in exactly one of `values`, `unreachable` and `errored`."""

    # What fetch_one returned. None when the provider answered that it has nothing for the key.
    values: dict[K, V | None] = field(default_factory=dict)
    unreachable: set[K] = field(default_factory=set)  # the provider never answered
    errored: set[K] = field(default_factory=set)  # an unexpected error, which isn't retried
    waited_seconds: float = 0.0  # spent in pauses between rounds


class _Round[K: Hashable, V]:
    """One pass over the keys still without an answer. Ends early once the provider stops
    answering: the keys not tried yet are then left without a request."""

    def __init__(
        self,
        outcome: FetchOutcome[K, V],
        fetch_one: Callable[[K], V | None],
        describe: Callable[[K], str],
        max_retries: int,
        backoff_base_seconds: float,
    ):
        self._outcome = outcome
        self._fetch_one = fetch_one
        self._describe = describe
        self._max_retries = max_retries
        self._backoff_base_seconds = backoff_base_seconds
        self._lock = threading.Lock()
        self._unanswered_in_a_row = 0
        self.blocked = threading.Event()
        self.rate_limited = False

    def run(self, keys: list[K], max_workers: int) -> None:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(keys))) as pool:
            list(pool.map(self._fetch, keys))

    def _fetch(self, key: K) -> None:
        """One key's short retries. Never raises for a provider failure, so one bad key can't
        cost the ones fetched alongside it. A key left without an answer stays out of the
        outcome's `values` and `errored`."""
        name = self._describe(key)
        for attempt in range(1, self._max_retries + 1):
            if self.blocked.is_set():
                return
            try:
                value = self._fetch_one(key)
            except Exception as e:
                if _is_missing_symbol(e):
                    logger.warning("yfinance: no data for %s: %s", name, e)
                    self._answered(key, None)
                    return
                if not _is_unreachable(e):
                    logger.warning("yfinance: %s failed, skipping: %s", name, e, exc_info=True)
                    with self._lock:
                        self._outcome.errored.add(key)
                        self._unanswered_in_a_row = 0
                    return
                if attempt == self._max_retries:
                    # No traceback: there can be thousands of these, and it is always the same.
                    logger.warning(
                        "yfinance: no answer for %s after %d attempt(s): %s", name, attempt, e
                    )
                    self._unanswered(e)
                    return
                sleep_seconds = self._backoff_base_seconds * (2 ** (attempt - 1))
                sleep_seconds += random.uniform(0, 0.25)
                logger.warning(
                    "yfinance transient error on attempt %d/%d for %s: %s. Retrying in %.2fs.",
                    attempt,
                    self._max_retries,
                    name,
                    e,
                    sleep_seconds,
                )
                time.sleep(sleep_seconds)
            else:
                self._answered(key, value)
                return

    def _answered(self, key: K, value: V | None) -> None:
        with self._lock:
            self._outcome.values[key] = value
            self._unanswered_in_a_row = 0

    def _unanswered(self, exc: Exception) -> None:
        with self._lock:
            self.rate_limited = self.rate_limited or _is_rate_limit(exc)
            self._unanswered_in_a_row += 1
            if self._unanswered_in_a_row >= _BLOCKED_AFTER:
                self.blocked.set()


def fetch_each[K: Hashable, V](
    keys: Iterable[K],
    fetch_one: Callable[[K], V | None],
    *,
    describe: Callable[[K], str],
    max_retries: int,
    backoff_base_seconds: float,
    max_workers: int,
    wait_budget_seconds: float,
) -> FetchOutcome[K, V]:
    """Calls fetch_one for every key, retrying the ones the provider doesn't answer for.

    Each key gets max_retries attempts a second or two apart, which covers a dropped connection.
    A rate limit outlasts that, so when one is hit, or the provider stops answering altogether,
    everything still unanswered is tried again in a new round after a pause. The pauses follow
    RATE_LIMIT_WAITS, start over after a round that got answers, and never add up to more than
    wait_budget_seconds. A budget of 0 means a single round.
    """
    outcome: FetchOutcome[K, V] = FetchOutcome()
    remaining = list(dict.fromkeys(keys))
    total = len(remaining)
    fruitless_rounds = 0
    while remaining:
        answered_before = len(outcome.values)
        current = _Round(outcome, fetch_one, describe, max_retries, backoff_base_seconds)
        current.run(remaining, max_workers)
        remaining = [k for k in remaining if k not in outcome.values and k not in outcome.errored]
        if not remaining or not (current.rate_limited or current.blocked.is_set()):
            break

        fruitless_rounds = 0 if len(outcome.values) > answered_before else fruitless_rounds + 1
        wait = min(
            RATE_LIMIT_WAITS[min(fruitless_rounds, len(RATE_LIMIT_WAITS) - 1)],
            wait_budget_seconds - outcome.waited_seconds,
        )
        if wait < RATE_LIMIT_WAITS[0]:
            break
        logger.warning(
            "yfinance: stopped answering with %d of %d still to fetch. Trying them again in "
            "%.0fs (waited %.0fs of at most %.0fs so far).",
            len(remaining),
            total,
            wait,
            outcome.waited_seconds,
            wait_budget_seconds,
        )
        time.sleep(wait)
        outcome.waited_seconds += wait

    outcome.unreachable = set(remaining)
    return outcome
