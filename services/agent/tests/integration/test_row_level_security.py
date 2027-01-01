"""Row-level security as the `agent` role sees it (docs/schema.md, "Row-level security"). Each
test goes through `user_transaction`, the one way the service sets `app.user_id`, on agent-api's
own pooled connections."""

import json
import os
import uuid

import psycopg
import pytest
from agent.db.session import user_transaction
from psycopg import errors

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def _seed(pool, user):
    """A conversation with a user message, a run and a model call, written as `user`."""
    async with user_transaction(pool, user) as conn:
        cur = await conn.execute(
            "INSERT INTO conversations (user_id, persona) VALUES (%s, 'pedro') RETURNING id",
            (user,),
        )
        conversation_id = (await cur.fetchone())[0]
        cur = await conn.execute(
            "INSERT INTO messages (conversation_id, seq, role, content, content_version) "
            "VALUES (%s, 0, 'user', %s, 1) RETURNING id",
            (conversation_id, json.dumps([{"type": "text", "text": "hi"}])),
        )
        message_id = (await cur.fetchone())[0]
        cur = await conn.execute(
            "INSERT INTO runs (conversation_id, user_message_id) VALUES (%s, %s) RETURNING id",
            (conversation_id, message_id),
        )
        run_id = (await cur.fetchone())[0]
        await conn.execute(
            "INSERT INTO model_calls (run_id, user_id, step, attempt, catalogue_model_id, "
            "provider_model, cost_usd, pricing_version, status, latency_ms, started_at, "
            "finished_at) VALUES (%s, %s, 1, 1, 'm', 'm', 0, 'v', 'ok', 1, now(), now())",
            (run_id, user),
        )
        await conn.execute(
            "INSERT INTO consent_changes (user_id, policy, text_version) "
            "VALUES (%s, 'cloud_allowed', 'v1')",
            (user,),
        )
        await conn.execute(
            "INSERT INTO pedro_model_preferences (user_id, catalogue_model_id) "
            "VALUES (%s, 'm') ON CONFLICT (user_id) DO NOTHING",
            (user,),
        )
    return conversation_id, message_id, run_id


async def _count(pool, user, table):
    async with user_transaction(pool, user) as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {table}")
        return (await cur.fetchone())[0]


@pytest.mark.parametrize(
    "table",
    [
        "conversations",
        "messages",
        "runs",
        "model_calls",
        "consent_changes",
        "pedro_model_preferences",
    ],
)
async def test_a_user_sees_only_their_own_rows(pool, alice, bob, table):
    await _seed(pool, alice)
    await _seed(pool, bob)

    assert await _count(pool, alice, table) == 1
    assert await _count(pool, bob, table) == 1


@pytest.mark.parametrize(
    "table",
    [
        "conversations",
        "messages",
        "runs",
        "model_calls",
        "consent_changes",
        "pedro_model_preferences",
    ],
)
async def test_with_no_user_set_nothing_is_visible(pool, alice, table):
    await _seed(pool, alice)

    async with pool.connection() as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {table}")
        assert (await cur.fetchone())[0] == 0


async def test_a_user_cant_write_into_another_users_conversation(pool, alice, bob):
    conversation_id, message_id, run_id = await _seed(pool, alice)

    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO messages (conversation_id, seq, role, content, content_version) "
                "VALUES (%s, 1, 'user', '[]', 1)",
                (conversation_id,),
            )
    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO runs (conversation_id, user_message_id) VALUES (%s, %s)",
                (conversation_id, message_id),
            )


async def test_a_user_cant_claim_another_users_run_for_spend(pool, alice, bob):
    # model_calls checks run_id against the user's own runs, since a foreign key ignores RLS.
    _, _, run_id = await _seed(pool, alice)

    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO model_calls (run_id, user_id, step, attempt, catalogue_model_id, "
                "provider_model, cost_usd, pricing_version, status, latency_ms, started_at, "
                "finished_at) VALUES (%s, %s, 2, 1, 'm', 'm', 0, 'v', 'ok', 1, now(), now())",
                (run_id, bob),
            )


async def test_a_run_cant_answer_another_users_message(pool, alice, bob):
    # The foreign key ignores RLS, and user_message_id is UNIQUE: without the policy's check, bob
    # could claim alice's message and so block her own run from being written.
    _, alice_message_id, _ = await _seed(pool, alice)
    bob_conversation_id, _, _ = await _seed(pool, bob)

    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO runs (conversation_id, user_message_id) VALUES (%s, %s)",
                (bob_conversation_id, alice_message_id),
            )


async def test_a_run_cant_answer_a_message_from_another_of_the_users_conversations(pool, alice):
    _, first_message_id, _ = await _seed(pool, alice)
    second_conversation_id, _, _ = await _seed(pool, alice)

    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, alice) as conn:
            await conn.execute(
                "INSERT INTO runs (conversation_id, user_message_id) VALUES (%s, %s)",
                (second_conversation_id, first_message_id),
            )


async def test_a_message_cant_belong_to_another_conversations_run(pool, alice, bob):
    _, _, alice_run_id = await _seed(pool, alice)
    bob_conversation_id, _, _ = await _seed(pool, bob)
    other_conversation_id, _, _ = await _seed(pool, alice)

    for user, conversation_id in ((bob, bob_conversation_id), (alice, other_conversation_id)):
        with pytest.raises(errors.InsufficientPrivilege):
            async with user_transaction(pool, user) as conn:
                await conn.execute(
                    "INSERT INTO messages "
                    "(conversation_id, seq, role, content, content_version, run_id) "
                    "VALUES (%s, 1, 'assistant', '[]', 1, %s)",
                    (conversation_id, alice_run_id),
                )


async def test_a_message_can_belong_to_its_own_conversations_run(pool, alice):
    conversation_id, _, run_id = await _seed(pool, alice)

    async with user_transaction(pool, alice) as conn:
        await conn.execute(
            "INSERT INTO messages (conversation_id, seq, role, content, content_version, run_id) "
            "VALUES (%s, 1, 'assistant', '[]', 1, %s)",
            (conversation_id, run_id),
        )

    assert await _count(pool, alice, "messages") == 2


async def test_a_user_cant_insert_a_row_in_another_users_name(pool, alice, bob):
    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO conversations (user_id, persona) VALUES (%s, 'pedro')", (alice,)
            )
    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO consent_changes (user_id, policy, text_version) "
                "VALUES (%s, 'cloud_allowed', 'v1')",
                (alice,),
            )


async def test_a_user_cant_update_or_close_another_users_rows(pool, alice, bob):
    conversation_id, _, run_id = await _seed(pool, alice)

    async with user_transaction(pool, bob) as conn:
        cur = await conn.execute(
            "UPDATE conversations SET title = 'mine' WHERE id = %s", (conversation_id,)
        )
        assert cur.rowcount == 0
        cur = await conn.execute(
            "UPDATE runs SET status = 'failed', outcome = 'aborted', finished_at = now() "
            "WHERE id = %s",
            (run_id,),
        )
        assert cur.rowcount == 0


async def test_a_user_cant_hand_their_conversation_to_someone_else(pool, alice, bob):
    conversation_id, _, _ = await _seed(pool, alice)

    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, alice) as conn:
            await conn.execute(
                "UPDATE conversations SET user_id = %s WHERE id = %s", (bob, conversation_id)
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE messages SET content = '[]'",
        "UPDATE model_calls SET cost_usd = 0",
        "UPDATE consent_changes SET policy = 'off'",
        "DELETE FROM messages",
        "DELETE FROM model_calls",
        "DELETE FROM consent_changes",
        "DELETE FROM runs",
        "DELETE FROM conversations",
    ],
)
async def test_append_only_tables_and_deletes_match_no_rows_for_the_owner(pool, alice, statement):
    # With FORCE, a command that has no policy matches no rows, the owner's own included.
    await _seed(pool, alice)

    async with user_transaction(pool, alice) as conn:
        cur = await conn.execute(statement)
        assert cur.rowcount == 0


async def test_the_user_setting_doesnt_outlive_its_transaction(pool, alice):
    # The pool hands the same connection to the next request, which may be another user's.
    await _seed(pool, alice)

    for _ in range(3):
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT current_setting('app.user_id', true)")
            assert (await cur.fetchone())[0] in (None, "")
            cur = await conn.execute("SELECT count(*) FROM conversations")
            assert (await cur.fetchone())[0] == 0


async def test_a_failed_transaction_rolls_back_and_clears_the_user(pool, alice):
    with pytest.raises(RuntimeError):
        async with user_transaction(pool, alice) as conn:
            await conn.execute(
                "INSERT INTO conversations (user_id, persona) VALUES (%s, 'pedro')", (alice,)
            )
            raise RuntimeError("boom")

    assert await _count(pool, alice, "conversations") == 0
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT current_setting('app.user_id', true)")
        assert (await cur.fetchone())[0] in (None, "")


async def test_the_cross_user_role_sees_every_users_runs_and_spend(pool, alice, bob):
    await _seed(pool, alice)
    await _seed(pool, bob)

    with psycopg.connect(os.environ["AGENT_CROSS_USER_DATABASE_URL"]) as conn:
        assert conn.execute("SELECT count(*) FROM runs").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM model_calls").fetchone() == (2,)
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM messages")


async def test_the_cross_user_role_can_close_a_run_but_not_rewrite_it(pool, alice):
    _, _, run_id = await _seed(pool, alice)

    with psycopg.connect(os.environ["AGENT_CROSS_USER_DATABASE_URL"]) as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'failed', outcome = 'interrupted', finished_at = now() "
            "WHERE id = %s",
            (run_id,),
        )
        assert cur.rowcount == 1
        conn.commit()
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute("UPDATE runs SET page_context = '{}' WHERE id = %s", (run_id,))


async def test_preferences_cannot_be_written_for_another_user(pool, alice, bob):
    await _seed(pool, alice)
    async with user_transaction(pool, bob) as conn:
        changed = await conn.execute(
            "UPDATE pedro_model_preferences SET catalogue_model_id = 'other' WHERE user_id = %s",
            (alice,),
        )
        deleted = await conn.execute(
            "DELETE FROM pedro_model_preferences WHERE user_id = %s", (alice,)
        )
        assert changed.rowcount == deleted.rowcount == 0
    with pytest.raises(errors.InsufficientPrivilege):
        async with user_transaction(pool, bob) as conn:
            await conn.execute(
                "INSERT INTO pedro_model_preferences (user_id, catalogue_model_id) "
                "VALUES (%s, 'm')",
                (alice,),
            )


async def test_pedro_preferences_cannot_be_read_or_updated_as_another_user(pool):
    from agent.preferences.language import ReplyLanguage
    from agent.preferences.service import PreferenceService

    alice, bob = uuid.uuid4(), uuid.uuid4()
    preferences = PreferenceService(pool)
    await preferences.save(alice, ReplyLanguage.PORTUGUESE)
    async with user_transaction(pool, bob) as conn:
        result = await conn.execute(
            "SELECT reply_language FROM pedro_preferences WHERE user_id = %s", (alice,)
        )
        assert await result.fetchone() is None
        result = await conn.execute(
            "UPDATE pedro_preferences SET reply_language = 'en' WHERE user_id = %s", (alice,)
        )
        assert result.rowcount == 0
    assert await preferences.get(alice) is ReplyLanguage.PORTUGUESE
