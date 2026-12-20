"""The Contributions page (CT-5): what it shows of portfolio's GET /contributions.

Pure, like portfolio_view.py: api/contributions.py fetches, this decides what is shown.
- The tiles carry portfolio's summary as it is; this adds only the months it covers (one
  monthly row per calendar month from the first event to now), so "months with a
  contribution" reads as N of M.
- The list is newest first, like the transactions log. Portfolio sends it oldest first.
- The accounts whose figures are estimated from net trades, each once and sorted, for the
  page's note. Portfolio picks the source per account, so every event of one account shares it.
- The monthly chart's data island (CT-6, static/contributions_chart.js): each month's net and
  the running total, summed here in Decimal so the line ends on the exact total.

Amounts stay signed Decimals; the template formats them, never as a gain or a loss.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from web.portfolio_client.base import Contributions, MonthlyContribution

SOURCE_LABELS = {"DEPOSITS": "Deposits", "NET_TRADES": "Net trades"}


@dataclass(frozen=True)
class ContributionTiles:
    total_net_eur: Decimal
    average_per_month_eur: Decimal
    months_with_contribution: int
    months_total: int
    longest_gap: str
    last_date: date | None
    last_amount_eur: Decimal | None


@dataclass(frozen=True)
class ContributionRow:
    date: date
    account_label: str
    amount_eur: Decimal
    source_label: str


@dataclass(frozen=True)
class ContributionsView:
    tiles: ContributionTiles
    rows: tuple[ContributionRow, ...]
    fallback_accounts: tuple[str, ...]
    empty: bool
    # build_contributions_chart_payload's island; None when there's nothing to chart.
    chart: dict | None


def gap_label(months: int) -> str:
    """The longest run of months with no contribution, in words."""
    if months == 0:
        return "None"
    return "1 month" if months == 1 else f"{months} months"


def build_contributions_chart_payload(monthly: Sequence[MonthlyContribution]) -> dict:
    """The chart's data island: one entry per calendar month, oldest first, as portfolio sends
    them, months with no contribution included. Floats, because this is JSON for a canvas; the
    running total is summed in Decimal first, so float error never accumulates along the line."""
    running = Decimal("0")
    cumulative = []
    for entry in monthly:
        running += entry.net_eur
        cumulative.append(float(running))
    return {
        "months": [entry.month.strftime("%Y-%m") for entry in monthly],
        "net_eur": [float(entry.net_eur) for entry in monthly],
        "cumulative_eur": cumulative,
    }


def build_contributions_view(contributions: Contributions) -> ContributionsView:
    summary = contributions.summary
    tiles = ContributionTiles(
        total_net_eur=summary.total_net_eur,
        average_per_month_eur=summary.average_per_month_eur,
        months_with_contribution=summary.months_with_contribution,
        months_total=len(contributions.monthly),
        longest_gap=gap_label(summary.longest_gap_months),
        last_date=summary.last_contribution_date,
        last_amount_eur=summary.last_contribution_amount_eur,
    )
    rows = tuple(
        ContributionRow(
            date=event.date,
            account_label=event.account_label,
            amount_eur=event.amount_eur,
            source_label=SOURCE_LABELS[event.source],
        )
        for event in reversed(contributions.events)
    )
    fallback = sorted({e.account_label for e in contributions.events if e.source == "NET_TRADES"})
    empty = not contributions.events
    return ContributionsView(
        tiles=tiles,
        rows=rows,
        fallback_accounts=tuple(fallback),
        empty=empty,
        chart=None if empty else build_contributions_chart_payload(contributions.monthly),
    )
