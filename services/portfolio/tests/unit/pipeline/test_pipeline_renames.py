"""pipeline.rename_account against the in-memory repository fakes in conftest.py: the account
lookup is the isolation chokepoint, the new label gets the same checks as a new account's, and
a rename that can't happen (taken label, vanished account) is an error, never a quiet success.
Transactions and snapshots reference the account by id, so nothing but the account row changes;
the integration suite checks that against real tables."""

import uuid

import psycopg.errors
import pytest
from portfolio import pipeline
from portfolio.errors import AccountLabelConflict, AccountNotFound, InvalidAccountLabel


def _seed_account(accounts_repo, *, user_id, label="m", broker="acme"):
    accounts_repo.insert_account(None, user_id=user_id, broker=broker, account_label=label)
    return accounts_repo.get_by_label(None, user_id=user_id, account_label=label)


def test_rename_account_changes_the_label_in_one_transaction(repos, conn):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    account = _seed_account(accounts_repo, user_id=user_id, label="old")

    renamed = pipeline.rename_account(
        conn, user_id=user_id, account_label="old", new_account_label="new"
    )

    assert renamed == 1
    assert accounts_repo.get_by_label(None, user_id=user_id, account_label="old") is None
    moved = accounts_repo.get_by_label(None, user_id=user_id, account_label="new")
    assert (moved.id, moved.broker) == (account.id, "acme")
    assert conn.commits == 1


def test_rename_account_strips_surrounding_whitespace_from_the_new_label(repos, conn):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=user_id, label="old")

    pipeline.rename_account(conn, user_id=user_id, account_label="old", new_account_label=" new ")

    assert accounts_repo.get_by_label(None, user_id=user_id, account_label="new") is not None


def test_rename_account_to_its_own_label_does_nothing(repos, conn):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=user_id, label="same")

    renamed = pipeline.rename_account(
        conn, user_id=user_id, account_label="same", new_account_label=" same "
    )

    assert renamed == 0
    assert conn.commits == 0


@pytest.mark.parametrize("label", ["", "   ", "x" * 101])
def test_rename_account_rejects_a_blank_or_too_long_label(repos, conn, label):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=user_id, label="old")

    with pytest.raises(InvalidAccountLabel):
        pipeline.rename_account(conn, user_id=user_id, account_label="old", new_account_label=label)

    assert accounts_repo.get_by_label(None, user_id=user_id, account_label="old") is not None
    assert conn.commits == 0


@pytest.mark.parametrize("other_broker", ["acme", "globex"])
def test_rename_account_rejects_a_label_another_of_the_users_accounts_has(
    repos, conn, other_broker
):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=user_id, label="old")
    _seed_account(accounts_repo, user_id=user_id, label="taken", broker=other_broker)

    with pytest.raises(AccountLabelConflict):
        pipeline.rename_account(
            conn, user_id=user_id, account_label="old", new_account_label="taken"
        )

    assert accounts_repo.get_by_label(None, user_id=user_id, account_label="old") is not None
    assert conn.commits == 0


def test_rename_account_allows_a_label_another_user_has(repos, conn):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=uuid.uuid4(), label="taken")
    _seed_account(accounts_repo, user_id=user_id, label="old")

    renamed = pipeline.rename_account(
        conn, user_id=user_id, account_label="old", new_account_label="taken"
    )

    assert renamed == 1


def test_rename_account_raises_for_an_unknown_label(repos, conn):
    with pytest.raises(AccountNotFound):
        pipeline.rename_account(
            conn, user_id=uuid.uuid4(), account_label="nope", new_account_label="new"
        )

    assert conn.commits == 0


def test_rename_account_cannot_reach_another_users_account(repos, conn):
    accounts_repo, _, _ = repos
    owner = uuid.uuid4()
    _seed_account(accounts_repo, user_id=owner, label="old")

    with pytest.raises(AccountNotFound):
        pipeline.rename_account(
            conn, user_id=uuid.uuid4(), account_label="old", new_account_label="new"
        )

    assert accounts_repo.get_by_label(None, user_id=owner, account_label="old") is not None


def test_rename_account_reports_a_label_taken_concurrently_as_a_conflict(repos, conn, monkeypatch):
    """Another request took the label between the check and the UPDATE: the unique index
    refuses the UPDATE, and the caller hears a conflict rather than a database error."""
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=user_id, label="old")

    def raced(conn, **kw):
        raise psycopg.errors.UniqueViolation("duplicate key value")

    monkeypatch.setattr(accounts_repo, "rename_account", raced)

    with pytest.raises(AccountLabelConflict):
        pipeline.rename_account(conn, user_id=user_id, account_label="old", new_account_label="new")

    assert (conn.commits, conn.rollbacks) == (0, 1)


def test_rename_account_raises_if_the_account_vanished_before_the_update(repos, conn, monkeypatch):
    accounts_repo, _, _ = repos
    user_id = uuid.uuid4()
    _seed_account(accounts_repo, user_id=user_id, label="old")
    monkeypatch.setattr(accounts_repo, "rename_account", lambda conn, **kw: 0)

    with pytest.raises(AccountNotFound):
        pipeline.rename_account(conn, user_id=user_id, account_label="old", new_account_label="new")

    assert conn.commits == 0
