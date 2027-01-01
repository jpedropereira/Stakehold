"""Read the user's accounts and their contribution history for the CT-1 calculator."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from portfolio.accounts import repository as accounts_repository
from portfolio.contributions.base import (
    ContributionSource,
    ContributionSummary,
    MonthlyContribution,
)
from portfolio.contributions.calculator import calculate_contributions
from portfolio.transactions import repository as transactions_repository


@dataclass(frozen=True)
class LabeledContributionEvent:
    date: date
    account_label: str
    amount_eur: Decimal
    source: ContributionSource


@dataclass(frozen=True)
class ContributionsResult:
    monthly: list[MonthlyContribution]
    events: list[LabeledContributionEvent]
    summary: ContributionSummary


def list_contributions(conn, *, user_id: UUID, today: date) -> ContributionsResult:
    """Calculate across all owned accounts, using their complete relevant transaction history."""
    accounts = accounts_repository.list_by_user(conn, user_id)
    labels = {account.id: account.account_label for account in accounts}
    grouped = transactions_repository.list_by_accounts(
        conn, list(labels), transaction_types=("DEPOSIT", "WITHDRAWAL", "BUY", "SELL")
    )
    transactions = [txn for account_id in labels for txn in grouped.get(account_id, [])]
    events, monthly, summary = calculate_contributions(transactions, today=today)
    return ContributionsResult(
        monthly=monthly,
        events=[
            LabeledContributionEvent(
                event.date, labels[event.account_id], event.amount_eur, event.source
            )
            for event in events
        ],
        summary=summary,
    )
