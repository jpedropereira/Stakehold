"""Offline competency questions and validation for the KG-1 ontology release."""

from pathlib import Path

import pytest
from pyshacl import validate
from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, XSD

ROOT = Path(__file__).resolve().parents[2] / "ontology" / "ttl"
KG = Namespace("https://github.com/jpedropereira/Stakehold/ontology#")
EX = Namespace("https://github.com/jpedropereira/Stakehold/ontology/example#")
PROV = Namespace("http://www.w3.org/ns/prov#")


def load_graph(paths):
    graph = Graph()
    for path in sorted(paths):
        graph.parse(path, format="turtle")
    return graph


@pytest.fixture(scope="module")
def vocabulary():
    return load_graph(ROOT.glob("*.ttl"))


@pytest.fixture(scope="module")
def shapes():
    return load_graph((ROOT / "shapes").glob("*.ttl"))


@pytest.fixture
def example(vocabulary):
    return vocabulary + load_graph((ROOT / "examples").glob("*.ttl"))


def query(graph, sparql):
    return list(graph.query(sparql, initNs={"kg": KG, "ex": EX, "prov": PROV, "rdf": RDF}))


def assert_valid(graph, shapes):
    conforms, _, report = validate(graph, shacl_graph=shapes, inference="none")
    assert conforms, report


def assert_invalid(graph, shapes, expected_shape):
    conforms, results, report = validate(graph, shacl_graph=shapes, inference="none")
    assert not conforms, report
    assert expected_shape in set(
        results.objects(None, Namespace("http://www.w3.org/ns/shacl#").sourceShape)
    ), report


def test_versioned_modules(vocabulary):
    modules = set(vocabulary.subjects(RDF.type, OWL.Ontology))
    assert len(modules) == 10  # nine domain modules and the FIBO alignment module
    for module in modules:
        assert str(vocabulary.value(module, OWL.versionInfo)) == "0.1.0"
        assert "/0.1.0/" in str(vocabulary.value(module, OWL.versionIRI))
    assert list(vocabulary.triples((None, KG.alignedWith, None)))


def test_example_conforms(example, shapes):
    assert_valid(example, shapes)


def test_bond_fund_look_through_uses_debt_issuer_identity(example):
    rows = query(
        example,
        """
        SELECT ?issuer ?weight WHERE {
          ex:ExampleBondFund kg:hasPortfolio ?portfolio.
          ?snapshot kg:reportedFor ?portfolio.
          ?line kg:inSnapshot ?snapshot; kg:heldInstrument ?bond;
                kg:weightPercent ?weight.
          ?bond a/rdfs:subClassOf* kg:Bond; kg:issuedBy ?issuer.
        }
        """,
    )
    assert {issuer: float(weight) for issuer, weight in rows} == {
        EX.ExampleSovereignIssuer: 60.0,
        EX.ExampleCorporateIssuer: 40.0,
    }


def test_fixed_income_terms_and_reference_products(example):
    rows = query(
        example,
        """
        SELECT ?currency ?coupon ?maturity WHERE {
          ex:ExampleGovernmentBond kg:denominatedIn ?currency;
              kg:fixedCouponRatePercent ?coupon; kg:maturityDate ?maturity.
        }
        """,
    )
    assert [(currency, float(coupon), str(maturity)) for currency, coupon, maturity in rows] == [
        (EX.EUR, 3.5, "2035-01-15")
    ]
    assert (EX.ExampleCorporateBond, KG.couponBenchmark, EX.ExampleRate) in example
    assert (EX.ExampleBondFuture, KG.eligibleDeliverable, EX.ExampleGovernmentBond) in example
    assert (EX.ExampleRateFuture, KG.settlementBenchmark, EX.ExampleRate) in example
    assert example.value(EX.GoldEtc, KG.maturityDate) is None


def test_bond_dates_and_face_amount_are_validated(example, shapes):
    example.set(
        (EX.ExampleGovernmentBond, KG.maturityDate, Literal("2020-01-01", datatype=XSD.date))
    )
    assert_invalid(example, shapes, KG.DebtSecurityShape)


def test_fixed_coupon_terms_do_not_describe_floating_coupon(example, shapes):
    example.add(
        (EX.ExampleCorporateBond, KG.fixedCouponRatePercent, Literal("2.0", datatype=XSD.decimal))
    )
    assert_invalid(example, shapes, KG.DebtSecurityShape)


def test_all_evidence_qualified_relationships_are_targets(vocabulary, shapes):
    sh = Namespace("http://www.w3.org/ns/shacl#")
    marked = set(vocabulary.subjects(KG.requiresAssertion, Literal(True)))
    assert set(shapes.objects(KG.SupportedRelationshipShape, sh.targetSubjectsOf)) == marked


def test_listings_share_one_security_but_keep_their_own_currency(example):
    rows = query(
        example,
        """
        SELECT ?listing ?currency WHERE {
            ?listing kg:lists ex:IwdaShareClass; kg:tradingCurrency ?currency.
        }
        """,
    )
    assert set(rows) == {(EX.IwdaAmsterdam, EX.EUR), (EX.IwdaLondon, EX.USD)}


def test_dated_holdings_aggregate_distinct_equity_classes(example):
    rows = query(
        example,
        """
        SELECT ?company (COUNT(DISTINCT ?security) AS ?classes) (SUM(?weight) AS ?total)
        WHERE {
          ex:IwdaAmsterdam kg:lists/kg:shareClassOf/kg:hasPortfolio ?portfolio.
          ?snapshot kg:reportedFor ?portfolio; kg:reportDate "2025-01-30"^^xsd:date.
          ?line kg:inSnapshot ?snapshot; kg:heldInstrument ?security; kg:weightPercent ?weight.
          ?security kg:equityIn ?company.
        } GROUP BY ?company
        """,
    )
    assert [(company, int(classes), float(weight)) for company, classes, weight in rows] == [
        (EX.Alphabet, 2, 5.0)
    ]
    assert EX.AlphabetClassA != EX.AlphabetClassC


def test_issuer_identity_and_economic_company_are_distinct(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?security WHERE { ?security kg:issuedBy ex:AlphabetIssuer; kg:equityIn ex:Alphabet. }
        """,
            )
        )
        == {(EX.AlphabetClassA,), (EX.AlphabetClassC,)}
    )


def test_direct_stock_and_name_alias_resolve_at_correct_grain(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?company WHERE { ex:GooglListing kg:lists/kg:equityIn ?company. }
        """,
            )
        )
        == {(EX.Alphabet,)}
    )
    assert (EX.AlphabetName, KG.aliasOf, EX.AlphabetIssuer) in example
    assert (EX.AlphabetName, RDF.type, KG.Identifier) not in example


def test_commodity_paths_and_roles(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?instrument WHERE { ?instrument kg:underlyingCommodity ex:Gold. }
        """,
            )
        )
        == {(EX.GoldEtc,), (EX.GoldFuture,)}
    )
    assert (
        set(
            query(
                example,
                """
        SELECT ?industry WHERE { ?industry kg:consumesCommodity ex:Gold. }
        """,
            )
        )
        == {(EX.ElectronicsManufacturing,)}
    )
    assert (EX.Gold, KG.hasEconomicRole, EX.ReserveAsset) in example
    assert (
        set(
            query(
                example,
                """
        SELECT ?producer WHERE { ?producer kg:producesCommodity ex:Gold. }
        """,
            )
        )
        == {(EX.PreciousMetalRefining,)}
    )
    assert example.value(EX.GoldFuture, KG.contractMonth) == Literal(
        "2027-02", datatype=XSD.gYearMonth
    )


def test_macro_scope_and_company_geography(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?series ?code WHERE {
          ex:AlphabetIssuer kg:domiciledIn ?area.
          ?series kg:geographicScope ?area; kg:indicatorCode ?code.
        }
        """,
            )
        )
        == {(EX.UsCpi, Literal("CPIAUCSL"))}
    )
    assert (EX.EaHicp, KG.geographicScope, EX.EuroArea20) in example
    assert (
        set(
            query(
                example,
                """
        SELECT ?series WHERE {
          ex:GoldEtc kg:issuedBy/kg:domiciledIn ?country.
          ?series kg:geographicScope/kg:hasMemberCountry ?country.
        }
        """,
            )
        )
        == {(EX.EaHicp,)}
    )
    assert (EX.EuroArea20, RDF.type, KG.Country) not in example


def test_ambiguous_and_unknown_holdings_preserve_weight(example):
    rows = query(
        example,
        """
        SELECT ?status (SUM(?w) AS ?weight) WHERE {
          ?line kg:inSnapshot ex:SyntheticSnapshot; kg:resolutionStatus ?status;
                kg:weightPercent ?w.
          FILTER NOT EXISTS { ?line kg:heldInstrument ?instrument }
        } GROUP BY ?status
        """,
    )
    assert {status: float(weight) for status, weight in rows} == {
        KG.Ambiguous: 1.0,
        KG.Unresolved: 92.0,
        KG.NotApplicable: 2.0,
    }
    assert (
        len(
            query(
                example,
                """
        SELECT ?candidate WHERE {
          ?claim rdf:subject ex:AmbiguousLine; rdf:predicate kg:heldInstrument;
                 rdf:object ?candidate; kg:assertionStatus kg:Candidate.
        }
        """,
            )
        )
        == 2
    )


def test_evidence_and_dates_are_queryable(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?from ?evidence WHERE {
          ?claim rdf:subject ex:IwdaAmsterdam; rdf:predicate kg:lists;
                 rdf:object ex:IwdaShareClass; kg:effectiveFrom ?from;
                 kg:assertionStatus kg:Accepted; prov:wasDerivedFrom ?evidence.
        }
        """,
            )
        )
        == {(Literal("2009-10-13", datatype=XSD.date), EX.IwdaProductEvidence)}
    )
    assert example.value(EX.LegacySnapshot, KG.reportDate) is None
    assert example.value(EX.LegacySnapshot, KG.scrapeDate) == Literal(
        "2024-12-31", datatype=XSD.date
    )
    assert example.value(EX.SyntheticSnapshot, KG.reportDate) != example.value(
        EX.SyntheticSnapshot, KG.scrapeDate
    )


def test_hypothesis_is_queryable_without_a_quantitative_claim(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?driver ?target WHERE {
          ?mechanism a kg:EconomicMechanism; kg:mechanismDriver ?driver;
                     kg:mechanismTarget ?target; prov:wasDerivedFrom ?evidence.
        }
        """,
            )
        )
        == {(EX.PolicyRate, EX.CapitalIntensiveIndustry)}
    )
    assert not list(example.triples((EX.PolicyRate, None, EX.CapitalIntensiveIndustry)))


@pytest.mark.parametrize(
    "subject,predicate,value,shape",
    [
        (EX.IwdaAmsterdam, KG.lists, EX.Gold, KG.ListingInstrumentShape),
        (EX.IwdaAmsterdam, KG.lists, EX.AlphabetClassA, KG.SupportedRelationshipShape),
        (EX.AmbiguousLine, KG.heldInstrument, EX.AlphabetClassA, KG.HoldingLineShape),
        (
            EX.SyntheticSnapshot,
            KG.reportDate,
            Literal("2025-02-01", datatype=XSD.date),
            KG.SnapshotShape,
        ),
        (EX.GoldFuture, KG.contractMonth, Literal("GC=F"), KG.ContractMonthShape),
    ],
)
def test_invalid_relationships_and_values(example, shapes, subject, predicate, value, shape):
    if predicate in {KG.reportDate, KG.contractMonth}:
        example.remove((subject, predicate, None))
    example.add((subject, predicate, value))
    assert_invalid(example, shapes, shape)


def test_missing_relationship_provenance_fails(example, shapes):
    example.remove((EX.IwdaAmsterdamLists, PROV.wasDerivedFrom, None))
    assert_invalid(example, shapes, KG.AssertionEvidenceShape)


def test_candidate_cannot_be_promoted_without_accepted_assertion(example, shapes):
    example.add((EX.AmbiguousLine, KG.heldInstrument, EX.AlphabetClassA))
    assert_invalid(example, shapes, KG.SupportedRelationshipShape)


def test_candidate_must_have_valid_relationship_types(example, shapes):
    example.set((EX.AmbiguousCandidateA, RDF.object, EX.Gold))
    assert_invalid(example, shapes, KG.AssertionShape)


def test_lei_cannot_identify_a_security(example, shapes):
    example.set((EX.AlphabetLei, KG.identifies, EX.AlphabetClassA))
    example.set((EX.AlphabetLeiAssignment, RDF.object, EX.AlphabetClassA))
    assert_invalid(example, shapes, KG.IdentifierShape)
