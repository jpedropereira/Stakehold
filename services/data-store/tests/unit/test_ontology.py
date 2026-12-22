"""Offline competency questions and validation for the KG-1 ontology release."""

from decimal import Decimal
from pathlib import Path

import pytest
from pyshacl import validate
from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, XSD

ROOT = Path(__file__).resolve().parents[2] / "ontology" / "ttl"
EXTENSIONS = ROOT / "extensions"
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


@pytest.fixture(scope="module")
def extended_vocabulary(vocabulary):
    return vocabulary + load_graph(EXTENSIONS.glob("*.ttl"))


@pytest.fixture(scope="module")
def extended_shapes(shapes):
    return shapes + load_graph((EXTENSIONS / "shapes").glob("*.ttl"))


@pytest.fixture
def extended_example(example, extended_vocabulary):
    return example + extended_vocabulary + load_graph((EXTENSIONS / "examples").glob("*.ttl"))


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


def test_versioned_modules(vocabulary, extended_vocabulary):
    assert len(set(vocabulary.subjects(RDF.type, OWL.Ontology))) == 10
    modules = set(extended_vocabulary.subjects(RDF.type, OWL.Ontology))
    assert len(modules) == 13  # core plus two domain extensions and their alignment module
    for module in modules:
        assert str(extended_vocabulary.value(module, OWL.versionInfo)) == "0.1.0"
        assert "/0.1.0/" in str(extended_vocabulary.value(module, OWL.versionIRI))
    assert list(vocabulary.triples((None, KG.alignedWith, None)))


def test_example_conforms(example, shapes):
    assert_valid(example, shapes)


def test_extensions_conform_independently_of_core(example, extended_example, extended_shapes):
    assert (KG.Bond, RDF.type, OWL.Class) in example
    assert (KG.CreditDefaultSwap, RDF.type, OWL.Class) not in example
    assert (KG.CouponType, RDF.type, OWL.Class) not in example
    assert (KG.CorporateGroup, RDF.type, OWL.Class) not in example
    assert (KG.CreditDefaultSwap, RDF.type, OWL.Class) in extended_example
    assert_valid(extended_example, extended_shapes)


@pytest.mark.parametrize(
    "module,fixture_name",
    [
        ("fixed-income", "synthetic-fixed-income"),
        ("corporate-structure", "synthetic-corporate-structure"),
    ],
)
def test_each_extension_loads_with_core(example, shapes, module, fixture_name):
    paths = [EXTENSIONS / f"{module}.ttl"]
    if module == "fixed-income":
        paths.append(EXTENSIONS / "alignments.ttl")
    graph = example + load_graph(paths + [EXTENSIONS / "examples" / f"{fixture_name}.ttl"])
    extension_shapes = shapes + load_graph([EXTENSIONS / "shapes" / f"{module}.ttl"])
    assert_valid(graph, extension_shapes)


def test_core_does_not_reference_extension_terms(vocabulary, shapes, example, extended_vocabulary):
    extension_terms = set(extended_vocabulary.subjects(RDF.type, OWL.Class)) - set(
        vocabulary.subjects(RDF.type, OWL.Class)
    )
    extension_terms |= set(extended_vocabulary.subjects(RDF.type, OWL.ObjectProperty)) - set(
        vocabulary.subjects(RDF.type, OWL.ObjectProperty)
    )
    extension_terms |= set(extended_vocabulary.subjects(RDF.type, OWL.DatatypeProperty)) - set(
        vocabulary.subjects(RDF.type, OWL.DatatypeProperty)
    )
    core_terms = {term for triple in example + shapes for term in triple}
    assert extension_terms
    assert not extension_terms & core_terms


def test_bond_fund_look_through_uses_debt_issuer_identity(example):
    rows = query(
        example,
        """
        SELECT ?issuer ?weight WHERE {
          ?snapshot kg:reportedFor ex:ExampleBondFund.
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


def test_fixed_income_terms_and_reference_products(extended_example):
    example = extended_example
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


def test_bond_dates_are_validated_in_core(example, shapes):
    example.set(
        (EX.ExampleGovernmentBond, KG.maturityDate, Literal("2020-01-01", datatype=XSD.date))
    )
    assert_invalid(example, shapes, KG.DebtSecurityShape)


def test_fixed_coupon_terms_do_not_describe_floating_coupon(extended_example, extended_shapes):
    extended_example.add(
        (EX.ExampleCorporateBond, KG.fixedCouponRatePercent, Literal("2.0", datatype=XSD.decimal))
    )
    assert_invalid(extended_example, extended_shapes, KG.DebtContractTermsShape)


def test_nominal_face_amount_requires_denomination_in_extension(extended_example, extended_shapes):
    extended_example.remove((EX.ExampleGovernmentBond, KG.denominatedIn, None))
    extended_example.remove((EX.GovernmentBondCurrencyAssertion, None, None))
    assert_invalid(extended_example, extended_shapes, KG.DebtContractTermsShape)


def test_all_evidence_qualified_relationships_are_targets(vocabulary, shapes):
    sh = Namespace("http://www.w3.org/ns/shacl#")
    marked = set(vocabulary.subjects(KG.requiresAssertion, Literal(True)))
    assert set(shapes.objects(KG.SupportedRelationshipShape, sh.targetSubjectsOf)) == marked


def test_extension_evidence_qualified_relationships_are_targets(
    extended_vocabulary, extended_shapes
):
    sh = Namespace("http://www.w3.org/ns/shacl#")
    marked = set(extended_vocabulary.subjects(KG.requiresAssertion, Literal(True)))
    assert (
        set(extended_shapes.objects(KG.SupportedRelationshipShape, sh.targetSubjectsOf)) == marked
    )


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
          ex:IwdaAmsterdam kg:lists/kg:shareClassOf ?fund.
          ?snapshot kg:reportedFor ?fund; kg:reportDate "2025-01-30"^^xsd:date.
          ?line kg:inSnapshot ?snapshot; kg:heldInstrument ?security; kg:weightPercent ?weight.
          ?security kg:equityIn ?company.
        } GROUP BY ?company
        """,
    )
    assert [(company, int(classes), float(weight)) for company, classes, weight in rows] == [
        (EX.Alphabet, 2, 5.0)
    ]
    assert EX.AlphabetClassA != EX.AlphabetClassC


def test_company_exposure_and_legal_identity_use_one_organization(example):
    assert (
        set(
            query(
                example,
                """
        SELECT ?security WHERE { ?security kg:equityIn ex:Alphabet. }
        """,
            )
        )
        == {(EX.AlphabetClassA,), (EX.AlphabetClassC,)}
    )
    assert (EX.Alphabet, RDF.type, KG.Company) in example
    assert (EX.Alphabet, RDF.type, KG.LegalEntity) in example
    assert (EX.AlphabetLei, KG.identifies, EX.Alphabet) in example
    assert (EX.AlphabetCik, KG.identifies, EX.Alphabet) in example
    assert not list(example.triples((EX.AlphabetIssuer, None, None)))
    assert not list(example.triples((None, None, EX.AlphabetIssuer)))


def test_distinct_issuer_and_economic_company_are_supported_when_needed(extended_example):
    assert (EX.ExampleReceipt, KG.issuedBy, EX.ExampleIntermediary) in extended_example
    assert (EX.ExampleReceipt, KG.equityIn, EX.ExampleCorporateIssuer) in extended_example
    assert (
        EX.ExampleCorporateIssuer,
        KG.memberOfGroup,
        EX.ExampleCorporateGroup,
    ) in extended_example
    assert (EX.ExampleCorporateGroup, RDF.type, KG.CorporateGroup) in extended_example


def test_group_membership_requires_a_distinct_entity(extended_example, extended_shapes):
    extended_example.set((EX.ExampleCorporateIssuer, KG.memberOfGroup, EX.ExampleCorporateIssuer))
    assert_invalid(extended_example, extended_shapes, KG.CorporateGroupMembershipShape)


def test_combined_direct_and_overlapping_fund_exposure(example):
    rows = query(
        example,
        """
        SELECT ?listing ?company (SUM(?weight) AS ?total)
        WHERE {
          VALUES ?listing { ex:IwdaAmsterdam ex:ExampleOverlapListing }
          ?listing kg:lists ?class.
          ?class kg:shareClassOf? ?scope.
          ?snapshot kg:reportedFor ?scope; kg:reportDate "2025-01-30"^^xsd:date.
          ?line kg:inSnapshot ?snapshot; kg:heldInstrument/kg:equityIn ?company;
                kg:weightPercent ?weight.
        } GROUP BY ?listing ?company
        """,
    )
    weights = {(listing, company): total.toPython() for listing, company, total in rows}
    assert weights == {
        (EX.IwdaAmsterdam, EX.Alphabet): Decimal("5.0"),
        (EX.ExampleOverlapListing, EX.Alphabet): Decimal("4.0"),
    }
    direct_company = query(example, "SELECT ?c WHERE { ex:GooglListing kg:lists/kg:equityIn ?c. }")[
        0
    ][0]
    assert direct_company == EX.Alphabet
    # Synthetic portfolio: 60% IWDA, 30% other fund, 10% direct Alphabet.
    # The ontology supplies constituent weights; portfolio owns the arithmetic.
    exposure = sum(
        weights[(listing, direct_company)] * allocation
        for listing, allocation in (
            (EX.IwdaAmsterdam, Decimal("0.60")),
            (EX.ExampleOverlapListing, Decimal("0.30")),
        )
    ) + Decimal("10")
    assert exposure == Decimal("14.2")


def test_fund_snapshots_preserve_historical_weights(example):
    rows = query(
        example,
        """
        SELECT ?date (SUM(?weight) AS ?total) WHERE {
          ?snapshot kg:reportedFor ex:WorldFund; kg:reportDate ?date.
          ?line kg:inSnapshot ?snapshot; kg:heldInstrument/kg:equityIn ex:Alphabet;
                kg:weightPercent ?weight.
        } GROUP BY ?date
        """,
    )
    assert {str(date): total.toPython() for date, total in rows} == {
        "2025-01-15": Decimal("4.0"),
        "2025-01-30": Decimal("5.0"),
    }


def test_provider_classification_is_attached_to_the_holding_observation(example):
    assert (EX.AlphabetALine, KG.reportedCountry, EX.UnitedStates) in example
    assert (EX.AlphabetALine, KG.reportedIndustry, EX.ExampleProviderSector) in example
    assert (EX.Alphabet, KG.classifiedAs, EX.ComputerServices) in example
    assert (EX.Alphabet, KG.classifiedAs, EX.ExampleProviderSector) not in example
    assert (EX.Alphabet, KG.domiciledIn, EX.UnitedStates) in example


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
    assert (EX.AlphabetName, KG.aliasOf, EX.Alphabet) in example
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
          ex:Alphabet kg:domiciledIn ?area.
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
