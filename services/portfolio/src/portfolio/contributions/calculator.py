"""Calculate portfolio contributions from the frozen EUR amounts in the transaction log."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date
from decimal import ROUND_HALF_UP, Decimal
from operator import itemgetter

from portfolio.contributions.base import (
    ContributionEvent,
    ContributionSource,
    ContributionSummary,
    MonthlyContribution,
)
from portfolio.transactions.base import CanonicalTransaction

_LEDGER_TYPES = {"DEPOSIT", "WITHDRAWAL"}
_TRADE_TYPES = {"BUY", "SELL"}
_CONTRIBUTION_TYPES = _LEDGER_TYPES | _TRADE_TYPES
_ZERO = Decimal("0")
_EUR_QUANTUM = Decimal("0.0001")


def calculate_contributions(
    transactions: Sequence[CanonicalTransaction], *, today: date
) -> tuple[list[ContributionEvent], list[MonthlyContribution], ContributionSummary]:
    """Return events and monthly buckets oldest first, and a summary through the UTC date today.

    Pass the complete transaction history for one user's accounts. Ledger rows through today
    select the source per account, including zero-amount rows. Monthly totals include all signed
    events. The activity count, gaps, and last contribution measure positive events.
    """
    eligible = []
    ledger_accounts = set()
    for transaction in transactions:
        if transaction.transaction_type not in _CONTRIBUTION_TYPES:
            continue
        timestamp = transaction.trade_datetime.astimezone(UTC)
        if timestamp.date() > today:
            continue
        eligible.append(
            (timestamp, transaction.account_id, transaction.broker_transaction_ref, transaction)
        )
        if transaction.transaction_type in _LEDGER_TYPES:
            ledger_accounts.add(transaction.account_id)

    events = []
    net_by_month: dict[date, Decimal] = defaultdict(Decimal)
    positive_months = set()
    last_contribution = None
    for timestamp, account_id, _, transaction in sorted(eligible, key=itemgetter(0, 1, 2)):
        uses_ledger = account_id in ledger_accounts
        if uses_ledger != (transaction.transaction_type in _LEDGER_TYPES):
            continue
        if not transaction.eur_amount:
            continue
        amount = transaction.eur_amount if uses_ledger else -transaction.eur_amount
        source = ContributionSource.DEPOSITS if uses_ledger else ContributionSource.NET_TRADES
        event = ContributionEvent(account_id, timestamp.date(), amount, source)
        events.append(event)

        month = event.date.replace(day=1)
        net_by_month[month] += amount
        if amount > 0:
            positive_months.add(month)
            last_contribution = event

    if not events:
        return [], [], ContributionSummary(_ZERO, _ZERO, 0, 0, None, None)

    monthly = []
    gap = longest_gap = 0
    month = events[0].date.replace(day=1)
    final_month = today.replace(day=1)
    while True:
        monthly.append(MonthlyContribution(month, net_by_month.get(month, _ZERO)))
        gap = 0 if month in positive_months else gap + 1
        longest_gap = max(longest_gap, gap)
        if month == final_month:
            break
        month = (
            date(month.year + 1, 1, 1)
            if month.month == 12
            else month.replace(month=month.month + 1)
        )

    total = sum((bucket.net_eur for bucket in monthly), _ZERO)
    average = (total / len(monthly)).quantize(_EUR_QUANTUM, rounding=ROUND_HALF_UP)
    summary = ContributionSummary(
        total_net_eur=total,
        average_per_month_eur=average,
        months_with_contribution=len(positive_months),
        longest_gap_months=longest_gap,
        last_contribution_date=last_contribution.date if last_contribution else None,
        last_contribution_amount_eur=last_contribution.amount_eur if last_contribution else None,
    )
    return events, monthly, summary
