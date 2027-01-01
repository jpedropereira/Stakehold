"""The KG-2 Neo4j mapping covers ontology 0.1.0 and agrees with its domains, ranges and shapes.

The mapping (`ontology/neo4j/mapping.yaml`) is the machine-readable half of
`docs/graph-schema.md`. These checks fail when the ontology gains a term the mapping doesn't
place, or when the mapping contradicts the vocabulary it claims to store.
"""

import re
from pathlib import Path

import pytest
import yaml
from data_store.pipeline import HOLDINGS_SOURCES
from rdflib import BNode, Graph, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import OWL, RDF, RDFS, SH, XSD

SERVICE = Path(__file__).resolve().parents[2]
ONTOLOGY = SERVICE / "ontology" / "ttl"
MAPPING = SERVICE / "ontology" / "neo4j" / "mapping.yaml"
GRAPH_SCHEMA_DOC = SERVICE / "docs" / "graph-schema.md"
KG = Namespace("https://github.com/jpedropereira/Stakehold/ontology#")

# Contested predicates, from the KG-1 source audit's open decisions: candidates, disputes or
# several dated claims must sit side by side, so each claim is a node.
ASSERTION_NODE_PREDICATES = {
    "kg:heldInstrument",
    "kg:identifies",
    "kg:aliasOf",
    "kg:equityIn",
    "kg:issuedBy",
    "kg:classifiedAs",
    "kg:correspondsToIndustry",
}

NEO4J_TYPE_OF_XSD = {
    XSD.string: "STRING",
    XSD.anyURI: "STRING",
    XSD.decimal: "STRING",
    XSD.gYearMonth: "STRING",
    XSD.date: "DATE",
    XSD.dateTime: "ZONED DATETIME",
    XSD.boolean: "BOOLEAN",
}

PASCAL_CASE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
UPPER_SNAKE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
CAMEL_CASE = re.compile(r"^[a-z][A-Za-z0-9]*$")


def load_graph(paths):
    graph = Graph()
    for path in sorted(paths):
        graph.parse(path, format="turtle")
    return graph


def curie(term):
    return str(term).replace(str(KG), "kg:")


def is_kg(term):
    return isinstance(term, URIRef) and str(term).startswith(str(KG))


@pytest.fixture(scope="module")
def vocabulary():
    return load_graph(ONTOLOGY.glob("*.ttl"))


@pytest.fixture(scope="module")
def shapes():
    return load_graph((ONTOLOGY / "shapes").glob("*.ttl"))


@pytest.fixture(scope="module")
def mapping():
    with MAPPING.open() as handle:
        return yaml.safe_load(handle)


def kg_subjects(vocabulary, rdf_type):
    return {s for s in vocabulary.subjects(RDF.type, rdf_type) if is_kg(s)}


def classes(vocabulary):
    return kg_subjects(vocabulary, OWL.Class)


def individuals(vocabulary):
    return {
        member
        for cls in classes(vocabulary)
        for member in vocabulary.subjects(RDF.type, cls)
        if is_kg(member)
    }


def kg_parents(vocabulary, cls):
    return {parent for parent in vocabulary.objects(cls, RDFS.subClassOf) if is_kg(parent)}


def kg_ancestors(vocabulary, cls):
    found, pending = set(), [cls]
    while pending:
        for parent in kg_parents(vocabulary, pending.pop()):
            if parent not in found:
                found.add(parent)
                pending.append(parent)
    return found


def class_members(vocabulary, node):
    """The classes a domain or range names: one class, or an owl:unionOf list."""
    if isinstance(node, BNode):
        union = vocabulary.value(node, OWL.unionOf)
        return set(Collection(vocabulary, union))
    return {node}


def single(vocabulary, subject, predicate):
    values = list(vocabulary.objects(subject, predicate))
    assert len(values) <= 1, f"{curie(subject)} has several {predicate}"
    return values[0] if values else None


def label_of(mapping, term):
    entry = mapping["labels"].get(curie(term))
    assert entry is not None, f"{curie(term)} is used as a domain or range but has no label"
    return entry["label"]


def all_labels(mapping):
    return {entry["label"] for entry in mapping["labels"].values()} | set(
        mapping["graph_only_labels"]
    )


def label_chain(vocabulary, mapping, label):
    """A label and the labels of its ontology ancestors, which every such node also carries."""
    for term, entry in mapping["labels"].items():
        if entry["label"] == label:
            cls = URIRef(str(KG) + term.removeprefix("kg:"))
            return {label} | {label_of(mapping, a) for a in kg_ancestors(vocabulary, cls)}
    return {label}


def node_properties(mapping):
    """Every (label, property) the mapping places on nodes, with its entry."""
    placed = {}
    for term, entry in mapping["properties"].items():
        for label in entry["on"]:
            placed[(label, entry["name"])] = {**entry, "term": term}
    for entry in mapping["graph_only_properties"]:
        placed[(entry["on"], entry["name"])] = entry
    for term, entry in mapping["enums"].items():
        placed[(entry["on"], entry["property"])] = {
            "type": "STRING",
            "required": True,
            "term": term,
        }
    for entry in mapping["standard"].values():
        if "property" in entry:
            for label in entry["on"]:
                placed[(label, entry["property"])] = entry
    return placed


# Coverage


def test_every_ontology_term_is_mapped_or_excluded(vocabulary, mapping):
    ontology_terms = {
        curie(term)
        for term in classes(vocabulary)
        | kg_subjects(vocabulary, OWL.ObjectProperty)
        | kg_subjects(vocabulary, OWL.DatatypeProperty)
        | kg_subjects(vocabulary, OWL.AnnotationProperty)
        | individuals(vocabulary)
    }
    mapped = (
        set(mapping["labels"])
        | set(mapping["enums"])
        | {value for enum in mapping["enums"].values() for value in enum["values"]}
        | set(mapping["relationships"])
        | set(mapping["properties"])
        | set(mapping["excluded"])
    )
    assert sorted(ontology_terms - mapped) == [], "ontology terms with no mapping"
    assert sorted(mapped - ontology_terms) == [], "mapped terms the ontology doesn't define"


def test_every_exclusion_gives_a_reason(mapping):
    for term, reason in mapping["excluded"].items():
        assert isinstance(reason, str) and reason.strip(), f"{term} is excluded without a reason"


def test_mapping_names_the_ontology_version_it_maps(vocabulary, mapping):
    versions = {str(v) for v in vocabulary.objects(None, OWL.versionInfo)}
    assert versions == {mapping["ontology_version"]}


# Labels


def test_every_class_is_a_label_or_an_enum(vocabulary, mapping):
    for cls in classes(vocabulary):
        in_labels = curie(cls) in mapping["labels"]
        in_enums = curie(cls) in mapping["enums"]
        assert in_labels != in_enums, f"{curie(cls)} must be exactly one of a label or an enum"


def test_labels_are_pascal_case_and_distinct(mapping):
    labels = [entry["label"] for entry in mapping["labels"].values()]
    labels += list(mapping["graph_only_labels"])
    assert len(labels) == len(set(labels)), "two terms share a label"
    for label in labels:
        assert PASCAL_CASE.match(label), f"label {label} is not PascalCase"


def test_a_labelled_class_has_labelled_ancestors(vocabulary, mapping):
    for term in mapping["labels"]:
        cls = URIRef(str(KG) + term.removeprefix("kg:"))
        for ancestor in kg_ancestors(vocabulary, cls):
            assert (
                curie(ancestor) in mapping["labels"]
            ), f"{term}'s ancestor {curie(ancestor)} has no label, so the node can't carry it"


def test_graph_only_labels_give_a_reason(mapping):
    for label, entry in mapping["graph_only_labels"].items():
        assert entry["reason"].strip(), f"graph-only label {label} has no reason"


# Relationships


def test_object_properties_map_to_a_relationship_or_an_enum(vocabulary, mapping):
    types = []
    for prop in kg_subjects(vocabulary, OWL.ObjectProperty):
        entry = mapping["relationships"].get(curie(prop))
        assert entry is not None, f"{curie(prop)} has no relationship mapping"
        if "enum" in entry:
            range_class = single(vocabulary, prop, RDFS.range)
            assert entry["enum"] == curie(range_class), f"{curie(prop)} names the wrong enum"
            assert mapping["enums"][entry["enum"]]["on"] == label_of(
                mapping, single(vocabulary, prop, RDFS.domain)
            ), f"{curie(prop)}'s enum property sits on a label other than its domain"
        else:
            assert UPPER_SNAKE.match(entry["type"]), f"{entry['type']} is not UPPER_SNAKE"
            types.append(entry["type"])
    types += [e["type"] for e in mapping["standard"].values() if "property" not in e]
    assert len(types) == len(set(types)), "two predicates share a relationship type"


def test_relationship_endpoints_match_domain_and_range(vocabulary, mapping):
    for prop in kg_subjects(vocabulary, OWL.ObjectProperty):
        entry = mapping["relationships"][curie(prop)]
        if "enum" in entry:
            continue
        domain = single(vocabulary, prop, RDFS.domain)
        expected_from = {label_of(mapping, c) for c in class_members(vocabulary, domain)}
        assert set(entry["from"]) == expected_from, f"{curie(prop)}'s from labels"
        range_ = single(vocabulary, prop, RDFS.range)
        if range_ is None:
            assert entry["to"] == "any", f"{curie(prop)} has no range, so its target is any"
        else:
            expected_to = {label_of(mapping, c) for c in class_members(vocabulary, range_)}
            assert set(entry["to"]) == expected_to, f"{curie(prop)}'s to labels"


def test_assertion_mode_follows_requires_assertion(vocabulary, mapping):
    for prop in kg_subjects(vocabulary, OWL.ObjectProperty):
        entry = mapping["relationships"][curie(prop)]
        requires = bool(list(vocabulary.objects(prop, KG.requiresAssertion)))
        if requires:
            assert entry.get("assertion") in {"node", "edge"}, f"{curie(prop)} needs a mode"
        else:
            assert "assertion" not in entry, f"{curie(prop)} isn't a sourced claim"


def test_contested_predicates_keep_every_claim_as_a_node(mapping):
    for term in ASSERTION_NODE_PREDICATES:
        assert mapping["relationships"][term]["assertion"] == "node", term


def test_factual_edges_carry_the_assertion_qualifiers(vocabulary, mapping):
    qualifiers = {
        mapping["properties"][curie(p)]["name"]
        for p in kg_subjects(vocabulary, OWL.DatatypeProperty)
        if curie(p) in mapping["properties"]
        and "Assertion" in mapping["properties"][curie(p)]["on"]
    }
    edge = mapping["factual_edge_properties"]
    for mode in ("node", "edge"):
        names = set(edge[mode])
        assert "assertionUid" in names, f"{mode}-mode edges must name their assertion"
        assert qualifiers <= names, f"{mode}-mode edges lack {sorted(qualifiers - names)}"
    # An edge-mode claim has no assertion node, so the edge itself holds status and evidence.
    assert {"status", "evidenceUids"} <= set(edge["edge"])


def test_assertions_reference_subject_object_and_evidence(mapping):
    standard = mapping["standard"]
    assert standard["rdf:subject"]["from"] == ["Assertion"]
    assert standard["rdf:object"]["from"] == ["Assertion"]
    assert standard["rdf:predicate"]["on"] == ["Assertion"]
    assert standard["prov:wasDerivedFrom"]["to"] == ["Evidence"]


# Properties


def test_datatype_properties_sit_on_their_domain_with_a_matching_type(vocabulary, mapping):
    for prop in kg_subjects(vocabulary, OWL.DatatypeProperty):
        entry = mapping["properties"].get(curie(prop))
        assert entry is not None, f"{curie(prop)} has no property mapping"
        assert CAMEL_CASE.match(entry["name"]), f"{entry['name']} is not camelCase"
        domain = single(vocabulary, prop, RDFS.domain)
        if domain is not None:
            assert entry["on"] == [label_of(mapping, domain)], f"{curie(prop)} is on {entry['on']}"
        range_ = single(vocabulary, prop, RDFS.range)
        assert entry["type"] == NEO4J_TYPE_OF_XSD[range_], f"{curie(prop)} type {entry['type']}"


def test_properties_required_by_the_shapes_are_required(vocabulary, shapes, mapping):
    placed = node_properties(mapping)
    checked = 0
    for shape in shapes.subjects(SH.targetClass, None):
        label = label_of(mapping, single(shapes, shape, SH.targetClass))
        for constraint in shapes.objects(shape, SH.property):
            path = single(shapes, constraint, SH.path)
            minimum = single(shapes, constraint, SH.minCount)
            term = curie(path)
            if minimum is None or int(minimum) < 1:
                continue
            if term in mapping["properties"]:
                name = mapping["properties"][term]["name"]
            elif term in mapping["relationships"] and "enum" in mapping["relationships"][term]:
                name = mapping["enums"][mapping["relationships"][term]["enum"]]["property"]
            else:
                continue
            assert placed[(label, name)]["required"], f"{label}.{name} is required by {term}"
            checked += 1
    assert checked > 10, "no required properties were checked"


def test_neo4j_types_are_ones_cypher_knows(mapping):
    known = set(NEO4J_TYPE_OF_XSD.values()) | {"INTEGER", "LIST<STRING NOT NULL>"}
    for key, entry in node_properties(mapping).items():
        assert entry["type"] in known, f"{key} has unknown type {entry['type']}"


# Provider provenance


def reported_line_properties(mapping):
    return {
        entry["name"]
        for entry in mapping["properties"].values()
        if entry["on"] == ["HoldingLine"] and entry["name"].startswith("reported")
    }


def test_every_provider_states_where_each_reported_field_comes_from(mapping):
    assert set(mapping["provider_fields"]) == set(HOLDINGS_SOURCES)
    for provider, fields in mapping["provider_fields"].items():
        assert set(fields) == reported_line_properties(mapping), provider
        for name, entry in fields.items():
            assert entry["origin"] in {"reported", "normalized", "inferred"}, (provider, name)


def test_an_inferred_value_has_its_own_property_or_is_left_out(mapping):
    placed = node_properties(mapping)
    for provider, fields in mapping["provider_fields"].items():
        for name, entry in fields.items():
            if entry["origin"] != "inferred":
                assert "publish_as" not in entry, f"{provider} {name} is published as itself"
                continue
            target = entry["publish_as"]
            if target is not None:
                assert target.startswith("inferred"), f"{provider} {name} poses as {target}"
                assert ("HoldingLine", target) in placed, target


def test_vanguard_does_not_report_an_exchange_or_currency(mapping):
    """`vanguard_mapping.MARKETS` derives both from the listing country."""
    vanguard = mapping["provider_fields"]["vanguard"]
    assert vanguard["reportedExchange"]["origin"] == "inferred"
    assert vanguard["reportedCurrency"]["origin"] == "inferred"


def test_reported_edges_name_the_field_that_must_not_be_inferred(mapping):
    edges = {
        entry["type"]: entry.get("source_field")
        for entry in mapping["relationships"].values()
        if entry.get("type", "").startswith("REPORTED_") and entry["from"] == ["HoldingLine"]
    }
    assert edges == {
        "REPORTED_COUNTRY": "reportedLocation",
        "REPORTED_INDUSTRY": "reportedSector",
        "REPORTED_MARKET_CURRENCY": "reportedCurrency",
    }


def test_each_observation_keeps_its_date_on_its_evidence(mapping):
    assert mapping["properties"]["kg:observationDate"]["on"] == ["Assertion", "Evidence"]


# Keys and constraints


def test_every_label_has_a_key_on_itself_or_an_ancestor(vocabulary, mapping):
    keyed = {entry["label"]: entry["key"] for entry in mapping["labels"].values() if "key" in entry}
    keyed |= {label: entry["key"] for label, entry in mapping["graph_only_labels"].items()}
    placed = node_properties(mapping)
    for label in all_labels(mapping):
        owners = [owner for owner in label_chain(vocabulary, mapping, label) if owner in keyed]
        assert len(owners) == 1, f"{label} needs exactly one keyed label in its chain: {owners}"
        for name in keyed[owners[0]]:
            assert (owners[0], name) in placed, f"{owners[0]} key {name} isn't a property"
            assert placed[(owners[0], name)]["required"], f"{owners[0]}.{name} key is optional"


def test_each_key_has_exactly_one_uniqueness_constraint(mapping):
    keys = {(e["label"], tuple(e["key"])) for e in mapping["labels"].values() if "key" in e}
    keys |= {(label, tuple(e["key"])) for label, e in mapping["graph_only_labels"].items()}
    constraints = [(c["label"], tuple(c["properties"])) for c in mapping["constraints"]]
    assert sorted(constraints) == sorted(keys), "constraints and keys differ"
    for constraint in mapping["constraints"]:
        props = ", ".join(f"n.{p}" for p in constraint["properties"])
        props = f"({props})" if len(constraint["properties"]) > 1 else props
        expected = (
            f"CREATE CONSTRAINT {constraint['name']} IF NOT EXISTS "
            f"FOR (n:{constraint['label']}) REQUIRE {props} IS UNIQUE"
        )
        assert constraint["cypher"] == expected, constraint["name"]


def test_indexes_target_placed_properties(mapping):
    placed = node_properties(mapping)
    for index in mapping["indexes"]:
        for name in index["properties"]:
            assert (index["label"], name) in placed, f"index {index['name']} on {name}"
        props = ", ".join(f"n.{p}" for p in index["properties"])
        assert index["cypher"] == (
            f"CREATE INDEX {index['name']} IF NOT EXISTS FOR (n:{index['label']}) ON ({props})"
        ), index["name"]


# The proposal document


def test_the_proposal_names_every_label_and_relationship_type(mapping):
    text = GRAPH_SCHEMA_DOC.read_text()
    names = all_labels(mapping)
    names |= {e["type"] for e in mapping["relationships"].values() if "type" in e}
    names |= {e["type"] for e in mapping["standard"].values() if "property" not in e}
    missing = sorted(name for name in names if f"`{name}`" not in text)
    assert missing == [], "graph-schema.md doesn't mention these"
