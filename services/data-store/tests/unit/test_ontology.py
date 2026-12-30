"""Offline competency questions and validation for the KG-1 ontology release."""

import re
from decimal import Decimal
from pathlib import Path

import pytest
from pyshacl import validate
from rdflib import Graph, Literal, Namespace
from rdflib.namespace import OWL, RDF, RDFS, XSD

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
    assert len(modules) == 10
    for module in modules:
        assert str(vocabulary.value(module, OWL.versionInfo)) == "0.1.0"
        assert "/0.1.0/" in str(vocabulary.value(module, OWL.versionIRI))
    assert list(vocabulary.triples((None, KG.alignedWith, None)))


def test_question_catalogue_names_existing_tests():
    readme = (ROOT.parent / "README.md").read_text()
    catalogue = readme.split("## Questions the core answers")[1].split("\n## ")[0]
    named = set(re.findall(r"`(test_\w+)`", catalogue))
    assert named
    assert named <= {name for name in globals() if name.startswith("test_")}


def test_example_conforms(example, shapes):
    assert_valid(example, shapes)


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


def test_bond_dates_are_validated_in_core(example, shapes):
    example.set(
        (EX.ExampleGovernmentBond, KG.maturityDate, Literal("2020-01-01", datatype=XSD.date))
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
        (EX.ExampleOverlapListing, EX.ExampleElectronicsCompany): Decimal("3.0"),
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


# Exposure geography: where an instrument's economic exposure lies. Legal domicile is excluded.
EXPOSURE_SERIES = """
    SELECT DISTINCT ?series WHERE {
      { ?line kg:heldInstrument $instrument; kg:reportedCountry ?country. }
      UNION
      { $instrument kg:equityIn/(kg:operatesIn|kg:revenueGeography) ?country. }
      ?series kg:geographicScope ?area.
      ?area kg:hasMemberCountry? ?country.
    }
"""


def exposure_series(graph, instrument):
    return set(query(graph, EXPOSURE_SERIES.replace("$instrument", f"<{instrument}>")))


def test_macro_series_follow_exposure_geography(example):
    assert exposure_series(example, EX.AlphabetClassA) == {(EX.UsCpi,)}
    assert exposure_series(example, EX.ExampleElectronicsShare) == {(EX.EaHicp,)}
    assert (EX.EaHicp, KG.geographicScope, EX.EuroArea20) in example
    assert (EX.EuroArea20, RDF.type, KG.Country) not in example


def test_issuer_domicile_is_not_exposure_geography(example):
    # The gold ETC's issuer is domiciled in Ireland, a euro-area member, but that is a legal fact.
    assert (EX.GoldEtcIssuer, KG.domiciledIn, EX.Ireland) in example
    assert (EX.EuroArea20, KG.hasMemberCountry, EX.Ireland) in example
    assert exposure_series(example, EX.GoldEtc) == set()


def test_direct_stock_country_comes_from_a_fund_line_on_the_same_company(example):
    rows = query(
        example,
        """
        SELECT DISTINCT ?country WHERE {
          ex:GooglListing kg:lists/kg:equityIn ?company.
          ?line kg:heldInstrument/kg:equityIn ?company; kg:reportedCountry ?country.
        }
        """,
    )
    assert set(rows) == {(EX.UnitedStates,)}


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
        == {(EX.PolicyRate, EX.EuroArea20)}
    )
    assert not list(example.triples((EX.PolicyRate, None, EX.EuroArea20)))


def test_mechanisms_are_reachable_from_holdings(example):
    rows = query(
        example,
        """
        SELECT DISTINCT ?line ?mechanism WHERE {
          ?line kg:reportedCountry ?country.
          ?mechanism a kg:EconomicMechanism; kg:mechanismTarget ?area.
          ?area kg:hasMemberCountry? ?country.
        }
        """,
    )
    assert set(rows) == {(EX.ExampleElectronicsLine, EX.CostOfCapitalMechanism)}


def test_mechanism_target_must_be_a_reachable_concept(example, shapes):
    example.add(
        (EX.UntypedTarget, RDFS.label, Literal("Businesses dependent on external financing"))
    )
    example.set((EX.CostOfCapitalMechanism, KG.mechanismTarget, EX.UntypedTarget))
    assert_invalid(example, shapes, KG.MechanismTargetShape)


def test_holding_reaches_commodity_through_an_industry_crosswalk(example):
    rows = query(
        example,
        """
        SELECT ?commodity ?evidence WHERE {
          ex:ExampleElectronicsLine kg:heldInstrument/kg:equityIn/kg:classifiedAs ?industry.
          ?industry kg:correspondsToIndustry? ?used.
          ?used kg:consumesCommodity ?commodity.
          ?claim rdf:subject ?industry; rdf:predicate kg:correspondsToIndustry;
                 rdf:object ?used; kg:assertionStatus kg:Accepted;
                 prov:wasDerivedFrom ?evidence.
        }
        """,
    )
    assert set(rows) == {(EX.Gold, EX.SyntheticEvidence)}
    assert not query(
        example,
        """
        SELECT ?commodity WHERE {
          ex:Alphabet kg:classifiedAs/kg:correspondsToIndustry?/kg:consumesCommodity ?commodity.
        }
        """,
    )


def test_industry_crosswalk_must_cross_schemes(example, shapes):
    example.add((EX.SicPrintedCircuitBoards, KG.correspondsToIndustry, EX.ComputerServices))
    claim = EX.SameSchemeCrosswalk
    for predicate, value in (
        (RDF.type, KG.RelationshipAssertion),
        (RDF.subject, EX.SicPrintedCircuitBoards),
        (RDF.predicate, KG.correspondsToIndustry),
        (RDF.object, EX.ComputerServices),
        (KG.assertionStatus, KG.Accepted),
        (PROV.wasDerivedFrom, EX.SyntheticEvidence),
        (KG.roleContext, Literal("partial")),
    ):
        example.add((claim, predicate, value))
    assert_invalid(example, shapes, KG.IndustryCrosswalkShape)


def test_industry_crosswalk_requires_a_match_context(example, shapes):
    example.remove((EX.SicToIsicElectronics, KG.roleContext, None))
    assert_invalid(example, shapes, KG.AssertionShape)


def test_currency_of_holdings_and_of_an_etc(example):
    rows = query(
        example,
        """
        SELECT ?line ?currency WHERE {
          ?line kg:inSnapshot ex:ExampleOverlapSnapshot; kg:reportedMarketCurrency ?currency.
        }
        """,
    )
    assert set(rows) == {(EX.ExampleElectronicsLine, EX.EUR)}
    rows = query(
        example,
        """
        SELECT ?trading ?reference WHERE {
          ex:GoldEtcListing kg:tradingCurrency ?trading; kg:lists/kg:referenceCurrency ?reference.
        }
        """,
    )
    assert set(rows) == {(EX.EUR, EX.USD)}


def test_fund_index_and_index_future_underlying(example):
    rows = query(
        example,
        "SELECT ?index WHERE { ex:IwdaAmsterdam kg:lists/kg:shareClassOf/kg:tracksIndex ?index. }",
    )
    assert set(rows) == {(EX.MsciWorldIndex,)}
    rows = query(
        example,
        """
        SELECT ?index ?weight WHERE {
          ?line kg:inSnapshot ex:ExampleOverlapSnapshot; kg:weightPercent ?weight;
                kg:heldInstrument/kg:underlyingIndex ?index.
        }
        """,
    )
    assert [(index, float(weight)) for index, weight in rows] == [(EX.ExampleEquityIndex, 0.5)]


def test_future_needs_a_commodity_or_index_underlying(example, shapes):
    example.remove((EX.GoldFuture, KG.underlyingCommodity, None))
    example.remove((EX.FutureUnderlying, None, None))
    assert_invalid(example, shapes, KG.FutureShape)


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


def add_accepted(graph, claim, subject, predicate, obj, effective_from=None, effective_until=None):
    graph.add((subject, predicate, obj))
    for p, value in (
        (RDF.type, KG.RelationshipAssertion),
        (RDF.subject, subject),
        (RDF.predicate, predicate),
        (RDF.object, obj),
        (KG.assertionStatus, KG.Accepted),
        (PROV.wasDerivedFrom, EX.SyntheticEvidence),
    ):
        graph.add((claim, p, value))
    if effective_from:
        graph.add((claim, KG.effectiveFrom, Literal(effective_from, datatype=XSD.date)))
    if effective_until:
        graph.add((claim, KG.effectiveUntil, Literal(effective_until, datatype=XSD.date)))


def test_identifier_cannot_identify_two_entities_at_once(example, shapes):
    # An undated second link from Alphabet's LEI would merge two issuers' exposure.
    add_accepted(example, EX.SecondLeiAssignment, EX.AlphabetLei, KG.identifies, EX.WorldFundIssuer)
    assert_invalid(example, shapes, KG.IdentifierShape)


def test_identifier_reused_in_separate_periods_is_valid(example, shapes):
    ticker = EX.ReusedTicker
    for p, value in (
        (RDF.type, KG.Identifier),
        (KG.scheme, KG.ProviderTicker),
        (KG.identifierValue, Literal("REUSE")),
        (KG.identifierScope, Literal("synthetic venue")),
    ):
        example.add((ticker, p, value))
    add_accepted(
        example, EX.ReusedFirst, ticker, KG.identifies, EX.AlphabetClassA, None, "2015-01-01"
    )
    add_accepted(
        example, EX.ReusedSecond, ticker, KG.identifies, EX.AlphabetClassC, "2015-01-01", None
    )
    assert_valid(example, shapes)
    # Overlapping by one day is two entities at once.
    example.set((EX.ReusedSecond, KG.effectiveFrom, Literal("2014-12-31", datatype=XSD.date)))
    assert_invalid(example, shapes, KG.IdentifierShape)


def add_snapshot(graph, snapshot, scope, scrape, report=None):
    graph.add((snapshot, RDF.type, KG.HoldingSnapshot))
    graph.add((snapshot, KG.reportedFor, scope))
    graph.add((snapshot, KG.scrapeDate, Literal(scrape, datatype=XSD.date)))
    graph.add((snapshot, PROV.wasDerivedFrom, EX.SyntheticEvidence))
    if report:
        graph.add((snapshot, KG.reportDate, Literal(report, datatype=XSD.date)))


@pytest.mark.parametrize(
    "scope,scrape,report",
    [
        # A re-scrape of a report whose provider date hasn't changed.
        (EX.WorldFund, "2025-02-02", "2025-01-30"),
        # A share-class report alongside its fund's report for the same date.
        (EX.IwdaShareClass, "2025-01-31", "2025-01-30"),
        # Without a report date, the scrape date identifies the report.
        (EX.WorldFund, "2024-12-31", None),
    ],
)
def test_one_report_per_fund_and_date(example, shapes, scope, scrape, report):
    add_snapshot(example, EX.DuplicateSnapshot, scope, scrape, report)
    assert_invalid(example, shapes, KG.SnapshotShape)


def test_two_share_classes_can_each_report_on_one_date(example, shapes):
    add_accepted(
        example,
        EX.SecondClassFund,
        EX.SecondOverlapShareClass,
        KG.shareClassOf,
        EX.ExampleOverlapFund,
    )
    example.add((EX.SecondOverlapShareClass, RDF.type, KG.FundShareClass))
    add_snapshot(
        example, EX.SecondClassSnapshot, EX.SecondOverlapShareClass, "2025-01-31", "2025-01-30"
    )
    assert_valid(example, shapes)
