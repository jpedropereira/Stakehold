"""Consent as an append-only log (docs/schema.md, `consent_changes`): the current policy is the
user's latest row, and a user with none has the default, `off`."""

import pytest
from agent.consent.domain import Policy

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_a_user_who_never_chose_has_no_consent_row(consent, alice):
    assert await consent.current(alice) is None
    assert await consent.current_policy(alice) is Policy.OFF


async def test_a_recorded_choice_becomes_the_current_one(consent, alice):
    change = await consent.record_change(alice, Policy.CLOUD_ALLOWED, text_version="2026-11-v1")

    assert change.user_id == alice
    assert change.policy is Policy.CLOUD_ALLOWED
    assert change.text_version == "2026-11-v1"
    assert await consent.current(alice) == change
    assert await consent.current_policy(alice) is Policy.CLOUD_ALLOWED


async def test_the_latest_change_wins_and_earlier_ones_are_kept(consent, pg_connect, alice):
    await consent.record_change(alice, Policy.CLOUD_ALLOWED, text_version="v1")
    latest = await consent.record_change(alice, Policy.LOCAL_ONLY, text_version="v1")

    assert await consent.current(alice) == latest
    with pg_connect() as conn:
        assert conn.execute(
            "SELECT policy FROM consent_changes WHERE user_id = %s ORDER BY id", (alice,)
        ).fetchall() == [("cloud_allowed",), ("local_only",)]


async def test_changes_in_the_same_instant_are_ordered_by_id(consent, pg_connect, alice):
    first = await consent.record_change(alice, Policy.CLOUD_ALLOWED, text_version="v1")
    second = await consent.record_change(alice, Policy.OFF, text_version="v1")
    with pg_connect() as conn:
        conn.execute(
            "UPDATE consent_changes SET set_at = %s WHERE id IN (%s, %s)",
            (first.set_at, first.id, second.id),
        )
        conn.commit()

    assert (await consent.current(alice)).id == second.id


async def test_one_users_choice_is_not_anothers(consent, alice, bob):
    await consent.record_change(alice, Policy.CLOUD_ALLOWED, text_version="v1")

    assert await consent.current(bob) is None


@pytest.mark.parametrize("text_version", ["", "v" * 51])
async def test_a_text_version_that_cant_be_stored_is_refused(consent, alice, text_version):
    with pytest.raises(ValueError):
        await consent.record_change(alice, Policy.OFF, text_version=text_version)
