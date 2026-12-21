"""The JSON primitives every portfolio_client parser checks values with: a real boolean, an
integer, a number, a date, a list of tickers. Lifted out of http_client.py with the risk parsers
(risk_parsing.py) when it neared the repo's 64KB limit (RK-29). Private to the package: the
leading underscores stay, so the names read as they did in http_client.py.

Also holds the parser for portfolio's contributions response (CT-3), which is built from these
primitives and kept out of http_client.py for the same size reason."""

from datetime import date
from decimal import Decimal, InvalidOperation

from web.portfolio_client.base import (
    CONTRIBUTION_SOURCES,
    ContributionEvent,
    Contributions,
    ContributionSummary,
    MonthlyContribution,
)
from web.portfolio_client.errors import PortfolioUnavailable


def _opt_decimal(value) -> Decimal | None:
    return None if value is None else Decimal(value)


def _bool(item: dict, key: str) -> bool:
    """A flag that must be a real JSON boolean. A string "false" is truthy, and misreading
    `priced` would show a partial sum as the holding's value."""
    value = item[key]
    if not isinstance(value, bool):
        raise TypeError(f"{key} is not a boolean")
    return value


def _opt_date(value) -> date | None:
    return None if value is None else date.fromisoformat(value)


def _int(item: dict, key: str) -> int:
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{key} is not an integer")
    return value


def _tickers(item: dict, key: str) -> tuple[str, ...]:
    """A required list of tickers. portfolio always sends `left_out`, so a missing key is a
    contract break: reading it as "none left out" would let the mix's figure pass for every
    asset's."""
    value = item[key]
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise TypeError(f"{key} is not a list of tickers")
    return tuple(value)


def _float(value, key: str) -> float:
    """A JSON number. A bool is an int to Python, and a string would format as a figure, so
    both are refused rather than shown as 1.00 or passed through."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{key} is not a number")
    return float(value)


def _opt_float(value, key: str) -> float | None:
    return None if value is None else _float(value, key)


def _opt_bool(item: dict, key: str) -> bool | None:
    return None if item[key] is None else _bool(item, key)


def _str(item: dict, key: str) -> str:
    value = item[key]
    if not isinstance(value, str):
        raise TypeError(f"{key} is not a string")
    return value


def _contribution_source(item: dict) -> str:
    """One of CONTRIBUTION_SOURCES. An unknown source is a contract break, not a label to show:
    a page would otherwise have no wording for where the figure came from."""
    value = item["source"]
    if value not in CONTRIBUTION_SOURCES:
        raise ValueError(f"unknown contribution source {value!r}")
    return value


def _contributions(body: dict) -> Contributions:
    """portfolio's ContributionsResponse. Raises PortfolioUnavailable on a malformed body."""
    try:
        summary = body["summary"]
        return Contributions(
            monthly=tuple(
                MonthlyContribution(
                    month=date.fromisoformat(item["month"]),
                    net_eur=Decimal(item["net_eur"]),
                )
                for item in body["monthly"]
            ),
            events=tuple(
                ContributionEvent(
                    date=date.fromisoformat(item["date"]),
                    account_label=_str(item, "account_label"),
                    amount_eur=Decimal(item["amount_eur"]),
                    source=_contribution_source(item),
                )
                for item in body["events"]
            ),
            summary=ContributionSummary(
                total_net_eur=Decimal(summary["total_net_eur"]),
                average_per_month_eur=Decimal(summary["average_per_month_eur"]),
                months_with_contribution=_int(summary, "months_with_contribution"),
                longest_gap_months=_int(summary, "longest_gap_months"),
                last_contribution_date=_opt_date(summary["last_contribution_date"]),
                last_contribution_amount_eur=_opt_decimal(summary["last_contribution_amount_eur"]),
            ),
        )
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise PortfolioUnavailable(f"malformed portfolio response: {exc}") from exc
