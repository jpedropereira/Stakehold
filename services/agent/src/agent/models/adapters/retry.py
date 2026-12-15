"""Backoff shared by adapters that report every attempt on the model port."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

    def delay(self, attempt: int, retry_after: float, jitter: float) -> float:
        backoff = self.base_delay * 2 ** (attempt - 1) * (0.5 + 0.5 * jitter)
        return min(max(backoff, retry_after), self.max_delay)
