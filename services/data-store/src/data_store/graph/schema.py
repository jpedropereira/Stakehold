"""Applies the approved Neo4j constraints and indexes, and refuses a graph that differs.

`ontology/neo4j/mapping.yaml` is the source, so the schema the owner approved is the one that
runs. Every statement says `IF NOT EXISTS`, which Neo4j honours by *name or definition*: it
reports success for a constraint called `fund_key` on the wrong property. So what exists is
compared with the mapping, before anything is created and again afterwards.
"""

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml
from neo4j import Driver

logger = logging.getLogger(__name__)

_INDEX_BUILD_TIMEOUT_SECONDS = 60


class GraphSchemaError(Exception):
    """The mapping can't be used, or the graph's schema isn't the approved one."""


@dataclass(frozen=True)
class SchemaObject:
    kind: str  # "constraint" (always uniqueness: all Neo4j Community has) or "index"
    name: str
    label: str
    properties: tuple[str, ...]
    cypher: str

    def describe(self) -> str:
        return f"{self.kind} {self.name} on {self.label}({', '.join(self.properties)})"


def load_graph_schema(path: Path) -> list[SchemaObject]:
    try:
        mapping = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as error:
        raise GraphSchemaError(f"Can't read the graph mapping {path}: {error}") from error
    schema = [
        SchemaObject(kind, item["name"], item["label"], tuple(item["properties"]), item["cypher"])
        for kind, section in (("constraint", "constraints"), ("index", "indexes"))
        for item in mapping[section]
    ]
    if not any(item.kind == "constraint" for item in schema):
        raise GraphSchemaError(f"The graph mapping {path} has no constraints")
    return schema


def schema_drift(approved: list[SchemaObject], existing: list[SchemaObject]) -> list[str]:
    """How the graph contradicts the approved schema. Something not created yet isn't drift.

    An unknown constraint is, since it could reject writes the schema allows. An unknown index
    isn't: it changes no result.
    """
    by_name = {item.name: item for item in approved}
    problems = []
    for found in existing:
        wanted = by_name.get(found.name)
        if wanted is None:
            if found.kind.endswith("constraint"):
                problems.append(f"{found.describe()} isn't in the approved schema")
        elif (found.kind, found.label, found.properties) != (
            wanted.kind,
            wanted.label,
            wanted.properties,
        ):
            problems.append(f"found {found.describe()}, expected {wanted.describe()}")
    return problems


def apply_graph_schema(driver: Driver, database: str, approved: list[SchemaObject]) -> int:
    """Create whatever is missing and return how many. Raises GraphSchemaError, having created
    nothing, if what exists contradicts the approved schema."""
    existing = _existing(driver, database)
    _refuse_drift(approved, existing)
    present = {item.name for item in existing}
    missing = [item for item in approved if item.name not in present]
    for item in missing:
        driver.execute_query(item.cypher, database_=database)
        logger.info("graph init: created %s.", item.describe())
    driver.execute_query(
        "CALL db.awaitIndexes($seconds)", seconds=_INDEX_BUILD_TIMEOUT_SECONDS, database_=database
    )

    existing = _existing(driver, database)
    _refuse_drift(approved, existing)
    absent = [
        item.describe() for item in approved if item.name not in {found.name for found in existing}
    ]
    if absent:
        raise GraphSchemaError(
            "Neo4j accepted these but they don't exist, so the same definition is probably "
            f"there under another name: {'; '.join(absent)}"
        )
    return len(missing)


def _refuse_drift(approved: list[SchemaObject], existing: list[SchemaObject]) -> None:
    problems = schema_drift(approved, existing)
    if problems:
        raise GraphSchemaError(
            "The graph's schema isn't the approved one: "
            f"{'; '.join(problems)}. Neo4j only holds a projection, so the fix is to rebuild it "
            '(see docs/deployment.md, "Neo4j").'
        )


def _existing(driver: Driver, database: str) -> list[SchemaObject]:
    constraints, _, _ = driver.execute_query(
        "SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties", database_=database
    )
    # Leaves out the indexes that belong to a constraint, and Neo4j's own label lookup indexes.
    indexes, _, _ = driver.execute_query(
        "SHOW INDEXES YIELD name, type, labelsOrTypes, properties, owningConstraint "
        "WHERE owningConstraint IS NULL AND type <> 'LOOKUP' "
        "RETURN name, type, labelsOrTypes, properties",
        database_=database,
    )
    return [
        SchemaObject(
            # A type other than the one we create never matches, so it shows up as drift.
            kind if row["type"] == expected else f"{row['type'].lower()} {kind}",
            row["name"],
            "|".join(row["labelsOrTypes"]),
            tuple(row["properties"] or ()),
            "",
        )
        for kind, expected, rows in (
            ("constraint", "UNIQUENESS", constraints),
            ("index", "RANGE", indexes),
        )
        for row in rows
    ]
