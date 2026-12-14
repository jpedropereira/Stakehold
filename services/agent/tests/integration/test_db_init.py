"""`agent db init` against a real app-postgres: the DDL applies, reruns cleanly, and the database
enforces docs/schema.md's constraints itself. Rows here are written as the superuser, which skips
RLS, so each test isolates a constraint rather than a policy (test_row_level_security.py)."""

import json
import os
import uuid

import psycopg
import pytest
from agent import cli
from agent.db import init as db_init
from psycopg import errors

pytestmark = pytest.mark.integration

USER = uuid.UUID("00000000-0000-4000-8000-0000000000aa")


def _conversation(cur, user=USER):
    cur.execute(
        "INSERT INTO conversations (user_id, persona) VALUES (%s, 'pedro') RETURNING id", (user,)
    )
    return cur.fetchone()[0]


def _message(cur, conversation_id, seq, role="user", run_id=None, content=None):
    cur.execute(
        "INSERT INTO messages (conversation_id, seq, role, content, content_version, run_id) "
        "VALUES (%s, %s, %s, %s, 1, %s) RETURNING id",
        (
            conversation_id,
            seq,
            role,
            json.dumps([{"type": "text", "text": "hi"}] if content is None else content),
            run_id,
        ),
    )
    return cur.fetchone()[0]


def _run(cur, conversation_id, user_message_id, **columns):
    names = ["conversation_id", "user_message_id", *columns]
    cur.execute(
        f"INSERT INTO runs ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))}) "
        "RETURNING id",
        (conversation_id, user_message_id, *columns.values()),
    )
    return cur.fetchone()[0]


def _model_call(cur, run_id, **overrides):
    columns = {
        "run_id": run_id,
        "user_id": USER,
        "step": 1,
        "attempt": 1,
        "catalogue_model_id": "claude-sonnet",
        "provider_model": "claude-sonnet-5-5",
        "cost_usd": "0.0123",
        "pricing_version": "2026-11",
        "status": "ok",
        "latency_ms": 900,
        "started_at": "2026-11-30T10:00:00Z",
        "finished_at": "2026-11-30T10:00:01Z",
        **overrides,
    }
    cur.execute(
        f"INSERT INTO model_calls ({', '.join(columns)}) "
        f"VALUES ({', '.join(['%s'] * len(columns))})",
        tuple(columns.values()),
    )


def _violates(pg_connect, error, write):
    with pg_connect() as conn, conn.cursor() as cur:
        with pytest.raises(error):
            write(cur)


def test_a_rerun_creates_nothing_and_says_so(capsys):
    # clean_tables already ran db init once.
    capsys.readouterr()

    assert cli.main(["db", "init"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "role and schema 'agent' already present",
        "all 7 tables already present",
        "cross-user role 'agent_cross_user' already present",
    ]
    assert db_init.run_db_init()["status"] == "nothing_to_do"


def test_the_tables_belong_to_agent_with_row_level_security_forced(pg_connect):
    with pg_connect() as conn:
        rows = conn.execute(
            "SELECT c.relname, pg_get_userbyid(c.relowner), c.relrowsecurity, "
            "c.relforcerowsecurity "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'agent' AND c.relkind = 'r' ORDER BY c.relname"
        ).fetchall()

    assert rows == [
        (table, "agent", True, True)
        for table in sorted(
            [
                "conversations",
                "messages",
                "runs",
                "model_calls",
                "consent_changes",
                "pedro_model_preferences",
                "pedro_preferences",
            ]
        )
    ]


def test_history_cut_seq_starts_null_and_cant_be_negative(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        cur.execute("SELECT history_cut_seq FROM conversations WHERE id = %s", (conversation_id,))
        assert cur.fetchone() == (None,)
        conn.commit()

    _violates(
        pg_connect,
        errors.CheckViolation,
        lambda cur: cur.execute(
            "UPDATE conversations SET history_cut_seq = -1 WHERE id = %s", (conversation_id,)
        ),
    )


def test_history_reasoning_from_seq_starts_null_and_cant_be_negative(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        cur.execute(
            "SELECT history_reasoning_from_seq FROM conversations WHERE id = %s",
            (conversation_id,),
        )
        assert cur.fetchone() == (None,)
        conn.commit()

    _violates(
        pg_connect,
        errors.CheckViolation,
        lambda cur: cur.execute(
            "UPDATE conversations SET history_reasoning_from_seq = -1 WHERE id = %s",
            (conversation_id,),
        ),
    )


def test_a_rerun_adds_the_reasoning_boundary_to_a_database_from_before_it(pg_connect, capsys):
    # A database initialised before PD-35 has conversations without the column.
    with pg_connect() as conn:
        conn.execute("ALTER TABLE conversations DROP COLUMN history_reasoning_from_seq")
        conn.commit()
    capsys.readouterr()

    assert cli.main(["db", "init"]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "role and schema 'agent' already present",
        "all 7 tables already present",
        "1 column(s) added: conversations.history_reasoning_from_seq",
        "cross-user role 'agent_cross_user' already present",
    ]

    with pg_connect() as conn:
        row = conn.execute(
            "SELECT data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'agent' AND table_name = 'conversations' "
            "AND column_name = 'history_reasoning_from_seq'"
        ).fetchone()
    assert row == ("integer", "YES")
    _violates(
        pg_connect,
        errors.CheckViolation,
        lambda cur: cur.execute(
            "UPDATE conversations SET history_reasoning_from_seq = -1 WHERE id = %s",
            (_conversation(cur),),
        ),
    )


def test_a_rerun_that_adds_a_column_returns_ok(pg_connect):
    with pg_connect() as conn:
        conn.execute("ALTER TABLE conversations DROP COLUMN history_reasoning_from_seq")
        conn.commit()

    result = db_init.run_db_init()

    assert result["status"] == "ok"
    assert result["columns_added"] == ["conversations.history_reasoning_from_seq"]
    assert db_init.run_db_init()["columns_added"] == []


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda cur, c: _message(cur, c, 0, role="system"), id="unknown role"),
        pytest.param(lambda cur, c: _message(cur, c, -1), id="negative seq"),
        pytest.param(lambda cur, c: _message(cur, c, 0, content={"type": "text"}), id="not array"),
        pytest.param(lambda cur, c: _message(cur, c, 0, role="assistant"), id="assistant no run"),
    ],
)
def test_messages_refuse_rows_outside_the_schema(pg_connect, write):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        with pytest.raises(errors.CheckViolation):
            write(cur, conversation_id)


def test_a_user_message_cant_name_a_run(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        run_id = _run(cur, conversation_id, _message(cur, conversation_id, 0))
        with pytest.raises(errors.CheckViolation):
            _message(cur, conversation_id, 1, role="user", run_id=run_id)


def test_two_messages_cant_share_a_seq(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        _message(cur, conversation_id, 0)
        with pytest.raises(errors.UniqueViolation):
            _message(cur, conversation_id, 0)


def test_a_message_cant_name_a_run_that_doesnt_exist(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        with pytest.raises(errors.ForeignKeyViolation):
            _message(cur, conversation_id, 0, role="assistant", run_id=999_999)


def test_one_running_run_per_conversation(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        _run(cur, conversation_id, _message(cur, conversation_id, 0))
        second = _message(cur, conversation_id, 1)
        with pytest.raises(errors.UniqueViolation):
            _run(cur, conversation_id, second)


def test_a_finished_run_doesnt_block_the_next(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        first = _run(cur, conversation_id, _message(cur, conversation_id, 0))
        cur.execute(
            "UPDATE runs SET status = 'completed', outcome = 'answered', finished_at = now() "
            "WHERE id = %s",
            (first,),
        )
        _run(cur, conversation_id, _message(cur, conversation_id, 1))


@pytest.mark.parametrize(
    "columns",
    [
        {"status": "done"},
        {"status": "completed"},  # no outcome or finished_at
        {"outcome": "answered"},  # running, with an outcome
        {"trace_id": b"\x00" * 8},
    ],
)
def test_runs_refuse_an_inconsistent_status(pg_connect, columns):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        with pytest.raises(errors.CheckViolation):
            _run(cur, conversation_id, _message(cur, conversation_id, 0), **columns)


@pytest.mark.parametrize(
    "overrides",
    [
        {"step": 0},
        {"attempt": 0},
        {"input_tokens": -1},
        {"cache_write_tokens": 10, "cache_write_1h_tokens": 11},
        {"cost_usd": "-0.01"},
        {"status": "partial"},
        {"latency_ms": -5},
        {"span_id": b"\x01" * 16},
    ],
)
def test_model_calls_refuse_rows_outside_the_schema(pg_connect, overrides):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        run_id = _run(cur, conversation_id, _message(cur, conversation_id, 0))
        with pytest.raises(errors.CheckViolation):
            _model_call(cur, run_id, **overrides)


def test_model_calls_keep_an_exact_cost_and_one_row_per_attempt(pg_connect):
    with pg_connect() as conn, conn.cursor() as cur:
        conversation_id = _conversation(cur)
        run_id = _run(cur, conversation_id, _message(cur, conversation_id, 0))
        _model_call(cur, run_id, cost_usd="0.000001234567891234")
        cur.execute("SELECT cost_usd::text FROM model_calls WHERE run_id = %s", (run_id,))
        assert cur.fetchone() == ("0.000001234567891234",)
        with pytest.raises(errors.UniqueViolation):
            _model_call(cur, run_id)


def test_consent_changes_take_only_the_three_policies(pg_connect):
    _violates(
        pg_connect,
        errors.CheckViolation,
        lambda cur: cur.execute(
            "INSERT INTO consent_changes (user_id, policy, text_version) VALUES (%s, 'yes', 'v1')",
            (USER,),
        ),
    )


def test_the_cross_user_role_reads_runs_and_model_calls_and_closes_runs_only(pg_connect):
    with pg_connect() as conn:

        def table(privilege, name):
            return conn.execute(
                "SELECT has_table_privilege('agent_cross_user', %s, %s)",
                (f"agent.{name}", privilege),
            ).fetchone()[0]

        def column(name, privilege):
            return conn.execute(
                "SELECT has_column_privilege('agent_cross_user', 'agent.runs', %s, %s)",
                (name, privilege),
            ).fetchone()[0]

        bypass = conn.execute(
            "SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = 'agent_cross_user'"
        ).fetchone()

        assert bypass == (True, False)
        assert table("SELECT", "runs") and table("SELECT", "model_calls")
        for name in ("conversations", "messages", "consent_changes"):
            assert not table("SELECT", name)
        for privilege in ("INSERT", "DELETE", "TRUNCATE"):
            assert not any(table(privilege, t) for t in ("runs", "model_calls"))
        assert not table("UPDATE", "model_calls")
        assert all(column(c, "UPDATE") for c in ("status", "outcome", "finished_at"))
        assert not any(column(c, "UPDATE") for c in ("trace_id", "conversation_id", "page_context"))


def test_the_agent_role_holds_no_elevated_rights(pg_connect):
    with pg_connect() as conn:
        assert conn.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'agent'"
        ).fetchone() == (False, False)


def test_db_init_refuses_to_connect_as_a_role_named_anything_but_agent(monkeypatch, capsys):
    url = (
        "postgresql://portfolio:test-throwaway@localhost:55435/app_test"  # pragma: allowlist secret
    )
    monkeypatch.setenv("AGENT_DATABASE_URL", url)

    assert cli.main(["db", "init"]) == 1
    assert "must be 'agent'" in capsys.readouterr().err


def test_psycopg_sees_the_schema_through_the_agent_role():
    # The role's "$user" search_path entry is what lets schema.sql use unqualified names.
    with psycopg.connect(os.environ["AGENT_DATABASE_URL"]) as conn:
        assert conn.execute("SELECT current_schema()").fetchone() == ("agent",)


async def _probe(pool):
    from agent.api.routes import _SCHEMA_PROBE

    async with pool.connection() as conn:
        cur = await conn.execute(_SCHEMA_PROBE)
        return await cur.fetchone()


@pytest.mark.anyio
async def test_the_health_probe_finds_the_schema_and_every_table(pool):
    assert await _probe(pool) == (
        "agent",
        "conversations",
        "messages",
        "runs",
        "model_calls",
        "consent_changes",
        "pedro_model_preferences",
        "pedro_preferences",
    )


def test_db_init_adds_preferences_to_a_database_from_before_pd34(pg_connect):
    with pg_connect() as conn:
        conn.execute("DROP TABLE pedro_model_preferences")
    assert cli.main(["db", "init"]) == 0
    with pg_connect() as conn:
        assert conn.execute("SELECT count(*) FROM pedro_model_preferences").fetchone() == (0,)
    assert db_init.run_db_init()["status"] == "nothing_to_do"
