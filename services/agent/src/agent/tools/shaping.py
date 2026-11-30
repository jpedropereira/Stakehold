"""What the read tools share: turning `portfolio`'s figures into content, failures into results,
and dropping rows to stay under the size cap.

See docs/tools-and-loop.md, "Result shaping and size caps" and "Untrusted fields".
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any

from agent.clients.portfolio import (
    ExcludedHolding,
    PortfolioBadResponse,
    PortfolioError,
    PortfolioRejected,
    PortfolioUnavailable,
)
from agent.tools.base import ToolResult, labelled_content
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size

# Said once per result, so the model reads every figure the same way.
UNITS = {
    "money": "EUR",
    "returns_and_risk": "fractions: 0.1 is 10%",
}


class ExclusionCode(StrEnum):
    """Why `portfolio` left a held ticker out of the TWR, as a code from a closed set.

    `portfolio` also sends a `reason`, its own wording of the same status. It's dropped: a code
    carries no text, so it can't carry an instruction, and needs no untrusted label
    (docs/architecture.md, "Imitation"). A status `portfolio` adds later becomes `OTHER` rather
    than passing through as text.
    """

    NOT_TRACKED = "not_tracked"
    NO_HISTORY = "no_history"
    NO_FX_RATE = "no_fx_rate"
    FAILED = "failed"
    OTHER = "other"


# For the tool descriptions, so the model knows what each code means.
EXCLUSION_CODES_DOC = (
    "Each excluded holding has a code: not_tracked (no market data for it), no_history (too "
    "little price history yet), no_fx_rate (no exchange rate for its currency), failed (its "
    "data couldn't be fetched) or other."
)


def exclusion_code(status: str) -> ExclusionCode:
    try:
        return ExclusionCode(status)
    except ValueError:
        return ExclusionCode.OTHER


def excluded(holdings: Iterable[ExcludedHolding]) -> list[dict[str, str]]:
    return [{"ticker": h.ticker, "code": exclusion_code(h.status).value} for h in holdings]


def jsonable(value: Any) -> Any:
    """A figure as the model sees it. A Decimal becomes its string, so `"1200.00"` stays
    `"1200.00"`: the precision `portfolio` returned, which the persona repeats as given. Always in
    plain notation: `str` would turn 0.00000012 into `"1.2E-7"`, which the persona would repeat."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return value


# The model is told what failed in words it can repeat; the route and portfolio's status code go
# to the client's log line, not to the model.
_FAILURES: Mapping[type[PortfolioError], tuple[str, str]] = {
    PortfolioUnavailable: (
        "portfolio_unavailable",
        "The portfolio service couldn't be reached, so this data isn't available right now.",
    ),
    PortfolioRejected: (
        "not_authorized",
        "The portfolio service refused the request for this user's data.",
    ),
    PortfolioBadResponse: (
        "bad_response",
        "The portfolio service answered with data in an unexpected form.",
    ),
}


def failure(error: PortfolioError) -> ToolResult:
    for kind, (code, message) in _FAILURES.items():
        if isinstance(error, kind):
            return ToolResult.failure(code, message)
    return ToolResult.failure("portfolio_error", "Reading the portfolio data failed.")


def fit(
    build: Callable[[int], Mapping[str, Any]],
    rows: int,
    *,
    tool: str,
    untrusted_paths: Sequence[str],
) -> tuple[Mapping[str, Any], bool]:
    """Build content with as many of `rows` as fit under the size cap.

    `build(n)` makes the content with the first `n` rows (the tool decides which rows come first,
    so which are dropped). Returns the content and whether any row was dropped. The size is
    measured with `untrusted_paths` labelled, as the runner's backstop measures it: each label
    adds its provenance, which on many short labels is more than the content. Content over the cap
    with no rows left is returned as it is, for the runner's backstop to fail.
    """

    def fits(content: Mapping[str, Any]) -> bool:
        labelled = labelled_content(content, untrusted_paths, tool)
        return serialized_size(labelled) <= RESULT_CAP_BYTES

    content = build(rows)
    if rows == 0 or fits(content):
        return content, False
    # Fewest rows dropped that fit: the size grows with n, so search on it.
    low, high = 0, rows - 1
    while low < high:
        middle = (low + high + 1) // 2
        if fits(build(middle)):
            low = middle
        else:
            high = middle - 1
    return build(low), True


def month_ends[T](points: Sequence[T], day: Callable[[T], date]) -> list[T]:
    """The first point, then the last point of each calendar month (which includes the last
    point). `points` are in date order, as `portfolio` returns them."""

    def month(point: T) -> tuple[int, int]:
        return day(point).year, day(point).month

    return [
        point
        for i, point in enumerate(points)
        if i == 0 or i + 1 == len(points) or month(points[i + 1]) != month(point)
    ]
