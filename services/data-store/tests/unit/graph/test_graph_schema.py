from pathlib import Path

import pytest
from data_store.graph.schema import (
    GraphSchemaError,
    SchemaObject,
    load_graph_schema,
    schema_drift,
)

MAPPING = Path(__file__).resolve().parents[3] / "ontology" / "neo4j" / "mapping.yaml"


def constraint(name="fund_key", label="Fund", properties=("uid",)):
    return SchemaObject("constraint", name, label, tuple(properties), "CREATE CONSTRAINT ...")


def index(name="snapshot_fund", label="HoldingSnapshot", properties=("fundKey",)):
    return SchemaObject("index", name, label, tuple(properties), "CREATE INDEX ...")


def test_loads_the_approved_constraints_and_indexes():
    schema = load_graph_schema(MAPPING)

    kinds = [item.kind for item in schema]
    assert kinds.count("constraint") == 23
    assert kinds.count("index") == 3
    fund = next(item for item in schema if item.name == "fund_key")
    assert (fund.label, fund.properties) == ("Fund", ("uid",))
    assert fund.cypher.startswith("CREATE CONSTRAINT fund_key IF NOT EXISTS")


def test_refuses_a_mapping_with_no_constraints(tmp_path):
    empty = tmp_path / "mapping.yaml"
    empty.write_text("constraints: []\nindexes: []\n")

    with pytest.raises(GraphSchemaError, match="no constraints"):
        load_graph_schema(empty)


def test_a_missing_mapping_names_the_file(tmp_path):
    with pytest.raises(GraphSchemaError, match="absent.yaml"):
        load_graph_schema(tmp_path / "absent.yaml")


def test_objects_not_created_yet_are_not_drift():
    assert schema_drift([constraint(), index()], []) == []


def test_matching_objects_are_not_drift_whatever_their_cypher():
    existing = SchemaObject("constraint", "fund_key", "Fund", ("uid",), "")

    assert schema_drift([constraint()], [existing]) == []


@pytest.mark.parametrize(
    "existing",
    [constraint(properties=("wrong",)), constraint(label="Listing"), index(name="fund_key")],
)
def test_the_same_name_with_another_definition_is_drift(existing):
    [problem] = schema_drift([constraint()], [existing])

    assert "fund_key" in problem


def test_a_constraint_outside_the_schema_is_drift():
    """It could reject writes the approved schema allows."""
    [problem] = schema_drift([constraint()], [constraint(), constraint(name="stray")])

    assert "stray" in problem


def test_a_stray_constraint_of_another_type_is_drift_too():
    stray = SchemaObject("relationship_uniqueness constraint", "stray", "LISTS", ("uid",), "")

    [problem] = schema_drift([constraint()], [stray])

    assert "stray" in problem


def test_an_index_outside_the_schema_is_not_drift():
    """It changes no result, and someone exploring the graph may want one."""
    assert schema_drift([constraint()], [index(name="mine")]) == []
