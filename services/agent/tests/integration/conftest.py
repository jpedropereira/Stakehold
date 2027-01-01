import os
import uuid

import psycopg
import pytest
from agent import cli
from agent.consent.service import ConsentService
from agent.conversations.service import ConversationService
from shared.db import aio

# AGENT_DATABASE_URL and AGENT_CROSS_USER_DATABASE_URL come from the repo-root conftest.py (the
# disposable test databases in docker-compose.test.yml), which refuses to start an integration
# run against anything else. Never load this service's own dotenv file here: it points at the dev
# stack, and the fixture below truncates every agent table.

TABLES = (
    "model_calls",
    "runs",
    "messages",
    "conversations",
    "consent_changes",
    "pedro_model_preferences",
    "pedro_preferences",
)


def connect():
    """The test server's superuser, on agent's schema. A superuser skips row-level security, so
    this connection stands in for "what is in the database". The code under test still goes
    through RLS, as the `agent` role."""
    return psycopg.connect(
        os.environ["APP_POSTGRES_ADMIN_DATABASE_URL"], options="-c search_path=agent"
    )


@pytest.fixture(autouse=True)
def clean_tables():
    """Every test under tests/integration/ starts from an initialized, empty schema."""
    assert cli.main(["db", "init"]) == 0
    with connect() as conn:
        conn.execute(f"TRUNCATE {', '.join(TABLES)} CASCADE")
        conn.commit()
    yield


@pytest.fixture
def pg_connect():
    """The `connect` factory, injected so test modules can reach it."""
    return connect


@pytest.fixture
async def pool():
    """agent-api's own pool: the `agent` role, under row-level security."""
    pool = aio.connection_pool(os.environ["AGENT_DATABASE_URL"], min_size=1, max_size=4)
    await pool.open(wait=True)
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
def conversations(pool):
    return ConversationService(pool)


@pytest.fixture
def consent(pool):
    return ConsentService(pool)


@pytest.fixture
def alice():
    return uuid.UUID("00000000-0000-4000-8000-00000000a11c")


@pytest.fixture
def bob():
    return uuid.UUID("00000000-0000-4000-8000-000000000b0b")
