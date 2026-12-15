"""Backoff shared by adapters that report every attempt on the model port."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    """Bound retries within the turn's wall-clock budget, 120 seconds by default.

    The default delay cap is eight seconds. A longer server retry hint ends retries,
    since retrying before the requested wait can incur another failed, billable attempt.
    Each attempt is recorded separately.
    """

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

    def delay(self, attempt: int, retry_after: float, jitter: float) -> float:
        backoff = self.base_delay * 2 ** (attempt - 1) * (0.5 + 0.5 * jitter)
        return min(max(backoff, retry_after), self.max_delay)
