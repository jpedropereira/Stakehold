"""Opens data-store's connection to Neo4j, the knowledge graph's projection.

Only graph jobs come through here. Nothing that reads or writes Postgres may depend on it, so
prices, holdings and portfolio keep working when Neo4j is down or not configured.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from data_store.settings import Settings, SettingsError
from neo4j import Driver, GraphDatabase
from neo4j.exceptions import AuthError, DriverError, Neo4jError

_CONNECTION_TIMEOUT_SECONDS = 10


class GraphConnectionError(Exception):
    """Neo4j couldn't be used as configured. The message never includes the password."""


@contextmanager
def open_graph_driver(settings: Settings) -> Iterator[Driver]:
    """A driver whose server, credentials and database have all been checked, closed on exit.

    Checked up front because the driver connects lazily: a wrong password would otherwise
    surface in the middle of whatever the caller does first.
    """
    for name, value in (
        ("DATA_STORE_GRAPH_URI", settings.graph_uri),
        ("DATA_STORE_GRAPH_PASSWORD", settings.graph_password),
    ):
        if not value:
            raise SettingsError(f"{name} is not set, and the knowledge graph needs it")

    with GraphDatabase.driver(
        settings.graph_uri,
        auth=(settings.graph_user, settings.graph_password),
        connection_timeout=_CONNECTION_TIMEOUT_SECONDS,
    ) as driver:
        where = f"Neo4j at {settings.graph_uri}"
        try:
            driver.verify_connectivity()
            # A session of our own: execute_query would retry a database that isn't there.
            with driver.session(database=settings.graph_database) as session:
                session.run("RETURN 1").consume()
        except AuthError as error:
            raise GraphConnectionError(
                f"{where} refused user {settings.graph_user!r}. Neo4j only takes its password "
                "from the environment when its volume is first created, so changing "
                "DATA_STORE_GRAPH_PASSWORD later has no effect on the server."
            ) from error
        except Neo4jError as error:
            raise GraphConnectionError(
                f"{where} can't open database {settings.graph_database!r}: {error.code}"
            ) from error
        except DriverError as error:
            raise GraphConnectionError(f"{where} can't be reached: {error}") from error
        yield driver
