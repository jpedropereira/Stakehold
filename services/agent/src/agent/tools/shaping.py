"""What the read tools share: turning `portfolio`'s figures into content, failures into results,
and dropping rows to stay under the size cap.

See docs/tools-and-loop.md, "Result shaping and size caps" and "Untrusted fields".
"""

import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any

from agent.clients.portfolio import (
    AssetStatus,
    ExcludedHolding,
    HoldingsMix,
    PortfolioBadResponse,
    PortfolioError,
    PortfolioRejected,
    PortfolioUnavailable,
)
from agent.tools.base import ToolResult, labelled_content
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size

logger = logging.getLogger("agent.tools")

# Said once per result, so the model reads every figure the same way. `portfolio` sends shares,
# weights, returns and risk figures as fractions; the tools send them in percent (`percent`), so
# the model never has to convert one, and can't misread 0.0024 as 2.4% (PD-41).
UNITS = {
    "money": "EUR",
    "percent": (
        "weights, shares, coverage, returns, volatility, drawdowns, VaR, CVaR, tracking error, "
        "mcr and pcr are in percent: 67.48 is 67.48%"
    ),
    "plain": (
        "sharpe, sortino, calmar, beta, correlation, corr_with_portfolio, information_ratio, "
        "diversification_ratio, herfindahl, effective_n and twr_growth are plain numbers, "
        "not percentages"
    ),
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


# --- slice 2 (PD-31): more of portfolio's fixed sets, as codes ---


class AssetStatusCode(StrEnum):
    """Whether `portfolio` could measure an asset of a mix (ex-ante, look-through, backtest)."""

    INCLUDED = "included"
    EXCLUDED = "excluded"
    NOT_TRACKED = "not_tracked"
    NO_HISTORY = "no_history"
    NO_FX_RATE = "no_fx_rate"
    FAILED = "failed"
    OTHER = "other"


class MixExclusionCode(StrEnum):
    """Why `portfolio` left a holding out of the holdings mix."""

    UNPRICED = "unpriced"
    NON_POSITIVE_WEIGHT = "non_positive_weight"
    OVER_CAP = "over_cap"
    OTHER = "other"


class AssetKindCode(StrEnum):
    """How look-through treated a held asset."""

    LOOK_THROUGH = "look_through"
    DIRECT = "direct"
    COMMODITY = "commodity"
    UNMAPPED = "unmapped"
    OTHER = "other"


class BucketKindCode(StrEnum):
    """What a look-through bucket is: a provider's label, or one portfolio made up."""

    KNOWN = "known"
    UNKNOWN = "unknown"
    UNMAPPED = "unmapped"
    OTHER = "other"


class LookThroughNoteCode(StrEnum):
    """Why an unmapped asset wasn't looked through. `portfolio` writes these as fixed sentences
    (look_through/flows.py), so they're sent as codes and need no label."""

    NO_HOLDINGS_DATA = "no_holdings_data"
    NEVER_INGESTED = "never_ingested"
    NO_SNAPSHOT = "no_snapshot"
    SNAPSHOT_UNAVAILABLE = "snapshot_unavailable"
    UNKNOWN_ETC = "unknown_etc"
    OTHER = "other"


_NOTES = {
    "no holdings data for this ETF": LookThroughNoteCode.NO_HOLDINGS_DATA,
    "holdings never ingested": LookThroughNoteCode.NEVER_INGESTED,
    "no holdings snapshot": LookThroughNoteCode.NO_SNAPSHOT,
    "holdings unavailable: couldn't reach data-store": LookThroughNoteCode.SNAPSHOT_UNAVAILABLE,
    "ETC not in portfolio's instrument table": LookThroughNoteCode.UNKNOWN_ETC,
}


class ConcentrationReasonCode(StrEnum):
    """Why a concentration has no Herfindahl index or effective number. `portfolio` writes it as
    a fixed sentence (look_through/calculator.py), so it's sent as a code, as a note is."""

    NOTHING_KNOWN = "nothing_known"
    OTHER = "other"


_CONCENTRATION_REASONS = {
    "no known exposure: every holding is unmapped or unknown": (
        ConcentrationReasonCode.NOTHING_KNOWN
    ),
}


def concentration_reason_code(reason: str | None) -> ConcentrationReasonCode | None:
    if reason is None:
        return None
    return _CONCENTRATION_REASONS.get(reason, ConcentrationReasonCode.OTHER)


def code[E: StrEnum](codes: type[E], value: str) -> E:
    """`value` as a member of the closed set `codes`, or its `other` member, so a value
    `portfolio` adds later never passes through as text."""
    try:
        return codes(value)
    except ValueError:
        return codes("other")


def note_code(note: str | None) -> LookThroughNoteCode | None:
    if note is None:
        return None
    return _NOTES.get(note, LookThroughNoteCode.OTHER)


ASSET_STATUS_DOC = (
    "Each asset's status is a code: included, excluded (left out on request), not_tracked (no "
    "market data for it), no_history (too little price history), no_fx_rate (no exchange rate "
    "for its currency), failed (its data couldn't be fetched) or other."
)
MIX_EXCLUSION_DOC = (
    "Holdings left out of the mix have a code: unpriced (no current price), non_positive_weight "
    "(no value to weigh), over_cap (beyond the 50 heaviest) or other."
)


def left_out_of_mix(mix: HoldingsMix) -> list[dict[str, str]]:
    return [
        {"ticker": e.ticker, "code": code(MixExclusionCode, e.reason).value} for e in mix.excluded
    ]


def not_included(statuses: Iterable[AssetStatus]) -> list[dict[str, str]]:
    """The assets of a mix `portfolio` couldn't measure, by code. Included ones go unlisted: the
    figures already name them."""
    return [
        {"ticker": s.ticker, "code": code(AssetStatusCode, s.status).value}
        for s in statuses
        if s.status != AssetStatusCode.INCLUDED
    ]


# Why a mix-based section has no figures: the holdings mix was empty, so nothing was sent, or
# portfolio couldn't measure any asset of it.
NO_PRICED_HOLDINGS = "no_priced_holdings"
NOTHING_MEASURABLE = "nothing_measurable"

NOT_MEASURED_DOC = (
    "`measured` false means there are no figures: code no_priced_holdings (no holding has a "
    "current price, so there is no mix to measure) or nothing_measurable (no asset of the mix "
    "has the market data needed)."
)


def no_priced_holdings(mix: HoldingsMix) -> dict[str, Any]:
    return {"measured": False, "code": NO_PRICED_HOLDINGS, "left_out_of_mix": left_out_of_mix(mix)}


# --- the per-field allowlist for provider text (docs/architecture.md, "Imitation") ---

# What a short name Pedro has to say may hold: letters in any script, digits, the space, and
# . , & ' - ( ) / % :, on one line, at most 80 characters. PD-31 checked it against every
# distinct provider value in the dev data: none failed. ' , % are kept for bond and other funds
# not yet ingested, and : for the labels portfolio writes itself ("hedged: IWDA.AS").
_ALLOWED = re.compile(r"(?:[^\W_]|[ .,&'()/%:-])*")
ALLOWLIST_MAX_CHARS = 80
REMOVED_TEXT = "[text removed: unexpected characters]"


def allowlisted(value: str, *, field: str) -> str:
    """`value` if it's a short plain name, otherwise a fixed marker.

    This makes envelope-shaped text and multi-line "SYSTEM:" blocks impossible, not a short plain
    phrase that fits the rules, so the field stays labelled as untrusted too. The log line names
    the field only: the value is what may carry an instruction.
    """
    normalised = unicodedata.normalize("NFC", value)
    if len(normalised) <= ALLOWLIST_MAX_CHARS and _ALLOWED.fullmatch(normalised):
        return normalised
    logger.warning("provider_text_removed field=%s chars=%d", field, len(value))
    return REMOVED_TEXT


def jsonable(value: Any) -> Any:
    """A figure as the model sees it. A Decimal becomes its string, so `"1200.00"` stays
    `"1200.00"`: the precision `portfolio` returned, which the persona repeats as given. Always in
    plain notation: `str` would turn 0.00000012 into `"1.2E-7"`, which the persona would repeat."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return value


def percent(value: Decimal | float | None) -> str | float | None:
    """A fraction `portfolio` sent, in percent, at the precision it was sent: the decimal point
    moves two places and nothing is rounded. A Decimal stays a string, as `jsonable` gives it
    (0.0500 is `"5.00"`). A float goes through its shortest repr, so 0.0123456789 gives
    1.23456789 rather than float multiplication's 1.2345678900000001."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value.scaleb(2), "f")
    return float(Decimal(repr(value)).scaleb(2))


# The model is told what failed in words it can repeat; the route and portfolio's status code go
# to the client's log line, not to the model.
_FAILURES: Mapping[type[Exception], tuple[str, str]] = {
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
    # A section of a result that ran out of time (get_risk), named as the runner names a tool
    # that did.
    TimeoutError: (
        "timeout",
        "The portfolio service didn't answer in time, so this data isn't available right now.",
    ),
}


def _code_and_message(error: PortfolioError | TimeoutError) -> tuple[str, str]:
    for kind, (code, message) in _FAILURES.items():
        if isinstance(error, kind):
            return code, message
    return "portfolio_error", "Reading the portfolio data failed."


def failure(error: PortfolioError | TimeoutError) -> ToolResult:
    return ToolResult.failure(*_code_and_message(error))


def section_failure(error: PortfolioError | TimeoutError) -> dict[str, str]:
    """One section of a result that failed while the rest loaded: the same code and message a
    failed tool sends, in place of that section's figures."""
    code, message = _code_and_message(error)
    return {"error": code, "message": message}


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
