"""`graph init` against a real Neo4j. The root conftest.py guarantees it is the disposable one."""

import dataclasses

import pytest
from data_store import cli, jobs
from data_store.graph.connection import GraphConnectionError, open_graph_driver
from data_store.graph.schema import GraphSchemaError
from data_store.settings import load_settings
from neo4j.exceptions import ConstraintError

pytestmark = pytest.mark.integration


def run(cypher, **parameters):
    settings = load_settings()
    with open_graph_driver(settings) as driver:
        records, _, _ = driver.execute_query(
            cypher, parameters_=parameters, database_=settings.graph_database
        )
        return records


@pytest.fixture(autouse=True)
def empty_graph():
    def clear():
        run("MATCH (n) DETACH DELETE n")
        for row in run("SHOW CONSTRAINTS YIELD name"):
            run(f"DROP CONSTRAINT `{row['name']}`")
        for row in run("SHOW INDEXES YIELD name, type WHERE type <> 'LOOKUP' RETURN name"):
            run(f"DROP INDEX `{row['name']}`")

    clear()
    yield
    clear()


def test_creates_the_approved_schema():
    assert cli.main(["graph", "init"]) == 0

    constraints = run("SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties")
    assert len(constraints) == 23
    assert {row["type"] for row in constraints} == {"UNIQUENESS"}
    industry = next(row for row in constraints if row["name"] == "industry_key")
    assert industry["labelsOrTypes"] == ["Industry"]
    assert industry["properties"] == ["schemeCode", "schemeVersion", "classificationCode"]
    indexes = run(
        "SHOW INDEXES YIELD type, state, owningConstraint "
        "WHERE type = 'RANGE' AND owningConstraint IS NULL RETURN state"
    )
    assert [row["state"] for row in indexes] == ["ONLINE"] * 3


def test_a_rerun_changes_nothing_and_keeps_the_data():
    assert jobs.run_graph_init()["status"] == "ok"
    run("CREATE (:Fund {uid: 'kept'})")

    assert jobs.run_graph_init()["status"] == "nothing_to_do"

    assert [row["uid"] for row in run("MATCH (f:Fund) RETURN f.uid AS uid")] == ["kept"]


def test_finishes_a_schema_left_half_applied():
    run("CREATE CONSTRAINT fund_key FOR (n:Fund) REQUIRE n.uid IS UNIQUE")

    assert jobs.run_graph_init()["created"] == 25

    assert len(run("SHOW CONSTRAINTS")) == 23


def test_the_constraints_hold():
    jobs.run_graph_init()
    run("CREATE (:Currency {code: 'EUR'})")

    with pytest.raises(ConstraintError):
        run("CREATE (:Currency {code: 'EUR'})")


def test_refuses_a_constraint_that_drifted_and_creates_nothing():
    """`IF NOT EXISTS` alone would call this a success."""
    run("CREATE CONSTRAINT fund_key FOR (n:Fund) REQUIRE n.wrong IS UNIQUE")

    with pytest.raises(GraphSchemaError, match="fund_key"):
        jobs.run_graph_init()

    assert len(run("SHOW CONSTRAINTS")) == 1


def test_refuses_the_right_constraint_under_another_name():
    run("CREATE CONSTRAINT renamed FOR (n:Fund) REQUIRE n.uid IS UNIQUE")

    with pytest.raises(GraphSchemaError, match="renamed"):
        jobs.run_graph_init()


@pytest.mark.parametrize(
    "change",
    [
        {"graph_password": "not-the-password"},  # pragma: allowlist secret
        {"graph_uri": "bolt://127.0.0.1:9"},
        {"graph_database": "no-such-database"},
    ],
)
def test_a_bad_connection_is_explained_without_the_password(change):
    settings = dataclasses.replace(load_settings(), **change)

    with pytest.raises(GraphConnectionError) as raised:
        with open_graph_driver(settings):
            pass

    assert settings.graph_password not in str(raised.value)
