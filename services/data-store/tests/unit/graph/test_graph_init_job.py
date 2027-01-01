import logging
from contextlib import contextmanager

import pytest
from data_store import cli, jobs
from data_store.graph.connection import open_graph_driver
from data_store.graph.schema import GraphSchemaError
from data_store.settings import SettingsError, load_settings


@pytest.fixture
def graph_env(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/db")
    monkeypatch.setenv("DATA_STORE_GRAPH_URI", "bolt://localhost:7687")
    monkeypatch.setenv("DATA_STORE_GRAPH_PASSWORD", "graph-password")
    monkeypatch.delenv("DATA_STORE_GRAPH_DATABASE", raising=False)
    monkeypatch.delenv("DATA_STORE_GRAPH_USER", raising=False)


def fake_graph(monkeypatch, apply):
    @contextmanager
    def driver(_settings):
        yield "driver"

    monkeypatch.setattr(jobs, "open_graph_driver", driver)
    monkeypatch.setattr(jobs, "apply_graph_schema", apply)


def test_settings_read_the_graph_connection(graph_env):
    settings = load_settings()

    assert settings.graph_uri == "bolt://localhost:7687"
    assert settings.graph_user == "neo4j"
    assert settings.graph_database == "neo4j"
    assert settings.graph_password == "graph-password"  # pragma: allowlist secret
    assert "graph-password" not in repr(settings)


def test_settings_load_without_a_graph(graph_env, monkeypatch):
    """Everything that reads Postgres must keep working with no Neo4j configured."""
    monkeypatch.delenv("DATA_STORE_GRAPH_URI")
    monkeypatch.delenv("DATA_STORE_GRAPH_PASSWORD")

    settings = load_settings()

    assert settings.graph_uri is None
    assert settings.graph_password is None


@pytest.mark.parametrize("missing", ["DATA_STORE_GRAPH_URI", "DATA_STORE_GRAPH_PASSWORD"])
def test_opening_the_graph_names_the_missing_setting(graph_env, monkeypatch, missing):
    monkeypatch.delenv(missing)

    with pytest.raises(SettingsError, match=missing):
        with open_graph_driver(load_settings()):
            pass


def test_graph_init_reports_what_it_created(graph_env, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    fake_graph(monkeypatch, lambda driver, database, schema: len(schema))

    assert cli.main(["graph", "init"]) == 0

    assert "created 26 of 26" in caplog.text


def test_graph_init_says_when_there_was_nothing_to_do(graph_env, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    fake_graph(monkeypatch, lambda driver, database, schema: 0)

    result = jobs.run_graph_init()

    assert result["status"] == "nothing_to_do"
    assert "nothing to do" in caplog.text


def test_graph_init_does_not_hide_drift(graph_env, monkeypatch):
    def drifted(driver, database, schema):
        raise GraphSchemaError("fund_key differs")

    fake_graph(monkeypatch, drifted)

    with pytest.raises(GraphSchemaError, match="fund_key"):
        cli.main(["graph", "init"])
