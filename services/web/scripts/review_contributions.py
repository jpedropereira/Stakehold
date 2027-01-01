"""The Contributions page's review data (CT-6), split out of review_fakes.py to keep it under the
repo's 64KB file limit. Eighteen months to `today` across the review's two accounts:
- `main` has a cash ledger (DEPOSITS);
- `pension` has only trades, so its figures are estimated (NET_TRADES) and the page's note shows.

The months include ones with nothing, so the chart has gaps between bars, and one where a
withdrawal outweighs the deposits, so a bar falls below zero and the running total dips.
The monthly rows and the summary are derived from the events, so the page's figures agree.
"""

from datetime import date
from decimal import Decimal

# (months before `today`'s month, day, account, amount, source). Month 0 is today's month.
_EVENTS = (
    (17, 3, "main", "1000.00", "DEPOSITS"),
    (16, 3, "main", "250.00", "DEPOSITS"),
    (15, 3, "main", "250.00", "DEPOSITS"),
    (14, 12, "pension", "400.00", "NET_TRADES"),
    (12, 3, "main", "300.00", "DEPOSITS"),
    (11, 3, "main", "300.00", "DEPOSITS"),
    (11, 20, "main", "-900.00", "DEPOSITS"),
    (10, 3, "main", "300.00", "DEPOSITS"),
    (9, 15, "pension", "150.00", "NET_TRADES"),
    (6, 3, "main", "500.00", "DEPOSITS"),
    (5, 3, "main", "350.00", "DEPOSITS"),
    (4, 3, "main", "350.00", "DEPOSITS"),
    (4, 18, "pension", "-75.50", "NET_TRADES"),
    (3, 3, "main", "350.00", "DEPOSITS"),
    (2, 3, "main", "350.00", "DEPOSITS"),
    (1, 3, "main", "400.00", "DEPOSITS"),
    (0, 3, "main", "400.00", "DEPOSITS"),
)


def _month_start(today: date, back: int) -> date:
    index = today.year * 12 + today.month - 1 - back
    return date(index // 12, index % 12 + 1, 1)


def review_contributions(today: date):
    """portfolio's GET /contributions for the review user, as web's client returns it."""
    from web.portfolio_client.base import (
        ContributionEvent,
        Contributions,
        ContributionSummary,
        MonthlyContribution,
    )

    events = tuple(
        ContributionEvent(
            date=_month_start(today, back).replace(day=day),
            account_label=account,
            amount_eur=Decimal(amount),
            source=source,
        )
        for back, day, account, amount, source in _EVENTS
    )
    months = [_month_start(today, back) for back in range(17, -1, -1)]
    nets = {
        month: sum((e.amount_eur for e in events if e.date.replace(day=1) == month), Decimal("0"))
        for month in months
    }
    monthly = tuple(MonthlyContribution(month=m, net_eur=nets[m]) for m in months)

    active = [m for m in months if nets[m] > 0]
    longest = run = 0
    for month in months:
        run = 0 if nets[month] > 0 else run + 1
        longest = max(longest, run)
    total = sum(nets.values(), Decimal("0"))
    last = events[-1]
    summary = ContributionSummary(
        total_net_eur=total,
        average_per_month_eur=(total / len(months)).quantize(Decimal("0.01")),
        months_with_contribution=len(active),
        longest_gap_months=longest,
        last_contribution_date=last.date,
        last_contribution_amount_eur=last.amount_eur,
    )
    return Contributions(monthly=monthly, events=events, summary=summary)
