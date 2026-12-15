"""Contribution events and summaries derived from canonical transactions."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum


class ContributionSource(StrEnum):
    DEPOSITS = "DEPOSITS"
    NET_TRADES = "NET_TRADES"


@dataclass(frozen=True)
class ContributionEvent:
    account_id: int
    date: date
    amount_eur: Decimal
    source: ContributionSource


@dataclass(frozen=True)
class MonthlyContribution:
    month: date
    net_eur: Decimal


@dataclass(frozen=True)
class ContributionSummary:
    total_net_eur: Decimal
    average_per_month_eur: Decimal
    months_with_contribution: int
    longest_gap_months: int
    last_contribution_date: date | None
    last_contribution_amount_eur: Decimal | None
