# Stakehold financial ontology 0.1.0

The knowledge graph describes public financial instruments and economic relationships for
Stakehold's portfolio look-through and Pedro. The core vocabulary is driven by the questions
below. The [source audit](docs/source-audit.md) records the available evidence and the first
implementation slice. Version 0.1.0 is the initial vocabulary from KG-1. The
[graph schema](../docs/graph-schema.md) proposes how Neo4j and Postgres store it, and
[`neo4j/mapping.yaml`](neo4j/mapping.yaml) places every term.

## Questions the core answers

Each question has a graph path and an offline test in
[`test_ontology.py`](../tests/unit/test_ontology.py) that answers it on the example graphs. The
last column names the downstream task whose "Done when" depends on it. A test checks that every
test named here exists.

| Portfolio question | Graph path | Test | Used by |
| --- | --- | --- | --- |
| What companies am I exposed to? | listing → share class → fund ← snapshot ← line → `heldInstrument` → `equityIn` company | `test_dated_holdings_aggregate_distinct_equity_classes` | KG-9 |
| How concentrated is my portfolio, and where do my funds overlap? | dated line weights per company, across funds and direct holdings | `test_combined_direct_and_overlapping_fund_exposure` | KG-9; KG-10 shared issuer exposure |
| How have a fund's holdings changed? | snapshots by `reportDate` | `test_fund_snapshots_preserve_historical_weights` | KG-9 |
| Where am I invested? | line `reportedCountry`; a direct stock uses a fund line on the same company | `test_direct_stock_country_comes_from_a_fund_line_on_the_same_company` | KG-9 |
| In which industries am I invested? | line `reportedIndustry`; company `classifiedAs` | `test_provider_classification_is_attached_to_the_holding_observation` | KG-9 |
| Which currencies am I exposed to? | line `reportedMarketCurrency`; listing `tradingCurrency`; instrument `referenceCurrency` | `test_currency_of_holdings_and_of_an_etc` | KG-9 |
| What does this fund track? | fund `tracksIndex`; futures contract `underlyingIndex` | `test_fund_index_and_index_future_underlying` | KG-10 explaining IWDA |
| Which commodities am I exposed to directly? | instrument `underlyingCommodity` | `test_commodity_paths_and_roles` | KG-9; KG-10 explaining an ETC |
| Which commodities do my companies depend on? | company `classifiedAs` → `correspondsToIndustry` → `consumesCommodity` | `test_holding_reaches_commodity_through_an_industry_crosswalk` | KG-10 indirect commodity dependency |
| Which macro series describe where I'm exposed? | exposure geography → series `geographicScope`, never legal domicile | `test_macro_series_follow_exposure_geography`, `test_issuer_domicile_is_not_exposure_geography` | KG-7; KG-10 |
| Which economic developments could matter to me? | exposure geography or industry → `EconomicMechanism` target | `test_mechanisms_are_reachable_from_holdings` | KG-10 |
| What is missing or uncertain? | resolution statuses and candidate assertions, with their weight | `test_ambiguous_and_unknown_holdings_preserve_weight` | KG-9; KG-10 incomplete data |

## Directory layout

```text
ontology/
├── README.md
├── ttl/                  Core OWL/Turtle vocabulary modules
│   ├── examples/         Core example graphs
│   └── shapes/           Core SHACL validation shapes
├── neo4j/                Proposed mapping of every term to Neo4j
├── docs/                 Human-readable vocabulary and source audit
└── scripts/              Reproducible research utilities
```

The [core reference](docs/reference.md) explains every term.

## Core vocabulary

| Module | Purpose |
| --- | --- |
| [Identity](ttl/identity.ttl) | Scoped identifiers, name aliases, evidence, dates and resolution of claims |
| [Instruments](ttl/instruments.ttl) | Listings, trading venues, currencies, securities, funds, share classes, indexes and futures |
| [Organizations](ttl/organizations.ttl) | One organization identity with company and legal-entity classifications |
| [Holdings](ttl/holdings.ttl) | Dated fund or share-class reports, constituent rows and weights |
| [Industries](ttl/industries.ttl) | Versioned classification schemes, industry assignments and cross-scheme crosswalks |
| [Geography](ttl/geography.ttl) | Countries, statistical areas, geographical company facts and area membership |
| [Commodities](ttl/commodities.ttl) | Commodity underlyings, industrial production/use and economic roles |
| [Macro](ttl/macro.ttl) | Indicator concepts, stored series scope and qualitative economic mechanisms |
| [Basic fixed income](ttl/fixed-income.ttl) | Bonds, money-market securities and funds, sovereign issuers, denomination and maturity |
| [Alignments](ttl/alignments.ttl) | Selected conceptual crosswalks to FIBO 2026Q3 |

Load `ttl/*.ttl` for the core vocabulary, `ttl/shapes/*.ttl` for its validation constraints and
`ttl/examples/*.ttl` for the examples.
The term namespace is `https://github.com/jpedropereira/Stakehold/ontology#` with separate module
and version IRIs under `ontology/` and `ontology/0.1.0/`. Example instance IRIs use
`ontology/example#`. Local files are authoritative and the FIBO crosswalks are annotations.

### Which listing refers to the same investment?

```mermaid
flowchart LR
    A[IWDA.AS listing, EUR] -->|lists| S[IWDA USD accumulating share class]
    L[IWDA.L listing, USD] -->|lists| S
    S -->|shareClassOf| F[MSCI World fund]
```

A listing has its venue and trading currency. The share class identifies the security and links
to its fund. A holdings report references its actual scope using `reportedFor`, either the fund
or a particular share class. This lets several share classes share a fund's report and also
supports providers that report at share-class scope.

### How much exposure do I have to a company?

```mermaid
flowchart TD
    H[Holdings snapshot] -->|reportedFor| F[MSCI World fund]
    X[Holding line A, weightPercent 3.0] -->|inSnapshot| H
    Y[Holding line C, weightPercent 2.0] -->|inSnapshot| H
    X -->|heldInstrument| EA[Alphabet Class A]
    Y -->|heldInstrument| EC[Alphabet Class C]
    D[GOOGL listing] -->|lists| EA
    EA -->|equityIn| C[Alphabet Inc.]
    EC -->|equityIn| C
```

The displayed weights are synthetic. Portfolio adds the 3% and 2% constituent weights to get 5%
in Alphabet, then applies the user's fund allocation and any direct Alphabet investment. The
same company identity can be reached through other funds. Alphabet Inc. is a single organization
with both `Company` and `LegalEntity` types, so it can also carry its verified LEI and CIK.
`equityIn` expresses the business underlying an equity security, and `issuedBy` expresses legal
issuance where needed for the question, such as a bond or an ETC. These roles can refer to
separate organizations when the evidence establishes distinct entities. The optional corporate
structure vocabulary covers that grouping case.

Snapshots preserve `reportDate` when known, `scrapeDate` and optional `ingestedAt`. Existing
PostgreSQL `etf_holdings.as_of_date` is the scrape date. Each holding line has a source reference,
raw source attributes, resolution status, and a signed decimal `weightPercent` when supplied.
Cash, FX, unidentified constituents and ambiguous candidates remain in the report. An absent
weight means missing data. Portfolio owns normalization, aggregation and overlap calculations.

### What economic context is relevant?

```mermaid
flowchart LR
    L[Alphabet Class A line] -->|reportedCountry| US[United States]
    CPI[US CPI series] -->|geographicScope| US
    AL[Alphabet Inc.] -->|classifiedAs| SIC[SEC SIC industry]
```

Macro series are found through **exposure geography**: a holding line's `reportedCountry`, or a
company's `operatesIn` and `revenueGeography`. Legal domicile (`domiciledIn`) is a legal fact and
never a route to macro context: the gold ETC's issuer is Irish, but the ETC is not exposed to the
euro area. A direct stock takes its country from a fund line resolved to the same company, and is
"unknown" without one, as in today's look-through.

Provider-reported country and sector belong to the holding observation. Preserve its original
`reportedLocation` and `reportedSector` and optionally link them to canonical `reportedCountry`
and `reportedIndustry` when evidenced. Verified company domicile, economic activities and
industry assignments have their own relations. Classification scheme and version determine
comparability across providers. Macro series link to the geography they measure and reference
the existing data-store series `(source, indicator_code, region)`.

```mermaid
flowchart LR
    E[Gold ETC] -->|underlyingCommodity| G[Gold]
    F[Gold futures contract] -->|underlyingCommodity| G
    P[Precious-metal refining] -->|producesCommodity| G
    CO[Electronics company] -->|classifiedAs| SIC[SEC SIC 3672]
    SIC -->|correspondsToIndustry| C[ISIC 2610 electronics manufacturing]
    C -->|consumesCommodity| G
    G -->|hasEconomicRole| R[Monetary reserves]
```

An instrument's commodity exposure can participate in portfolio weights. Industrial-use links
provide qualitative context with the applicable evidence and conditions. A company classified in
one scheme reaches commodity facts recorded in another only through a reviewed
`correspondsToIndustry` crosswalk, whose assertion states whether the match is exact or partial.
An `EconomicMechanism` records a conditional hypothesis, for example a euro-area policy-rate
increase raising euro-area businesses' borrowing costs. Its target is an industry, area or
commodity, so it can be reached from holdings. Quantitative sensitivities require evidence and
calculations beyond these relationships.

## Identity, dates and evidence

Every source-backed object property marked `kg:requiresAssertion true` is accompanied by a named
`RelationshipAssertion` with subject, predicate, object, status and at least one evidence record.
Accepted claims expose a direct edge. Other statuses retain identity candidates, disputes and
rejected claims for review. Evidence records identify the source, locator and retrieval date,
and assertions carry effective and observation dates when known. An accepted historical claim is
qualified by its date bounds. This supports reliable graph reads without guessing historical facts.

Identifiers retain scheme, value and scope. Names alone are candidate evidence. Distinct listing,
composite and share-class FIGIs preserve their identity grains. LEI and CIK assignments target a
verified legal identity, which can also be the company's economic exposure node. Preserve partial
identity coverage explicitly. The source audit found single security candidates covering **96.18%**
of IWDA's reported equity weight. Verified issuer evidence remains a lower bound of 3.48% of equity
weight, illustrating the importance of continuing the identity-resolution work.

The core diagrams show the financial relationships used in the questions. The accompanying
Turtle fixtures include the evidence and qualified assertions that support those relationships.

## Examples and validation

- [Sourced instruments and economy](ttl/examples/instruments-and-economy.ttl) demonstrates IWDA,
  Alphabet, a gold ETC, a dated gold future, and industry and macro relationships.
- [Synthetic holdings](ttl/examples/synthetic-holdings.ttl) demonstrates multiple dated reports,
  overlapping fund exposure, an ambiguous line, unresolved weight, provider classifications, an
  industry crosswalk to a commodity and an equity index future.
- [Synthetic basic fixed income](ttl/examples/synthetic-fixed-income.ttl) demonstrates a 60/40
  sovereign/corporate bond fund and basic debt terms using invented data.

The offline SPARQL tests verify the core competency questions, including the synthetic 14.2%
Alphabet exposure from 60% invested in IWDA, 30% in a second fund and 10% held directly. SHACL
checks evidence, valid relationship endpoints, report scope, dates, status and required types.

```bash
uv sync --frozen --all-extras --dev
uv run --frozen --all-extras pytest services/data-store/tests/unit/test_ontology.py services/data-store/tests/unit/test_ontology_audit.py
```

For a new relationship, identify the question it answers, define its meaning and evidence, add
a positive and negative fixture, and update the reference and validation rules. Maintain stable
term IRIs for unchanged concepts and version future releases. The approved core is the basis for
the KG-2 persistence proposal.

Detailed fixed-income contracts and corporate-group structure were drafted but answer none of the
questions above, so they are not part of 0.1.0. The draft is kept on the
[`kg-ontology-extensions`](https://github.com/jpedropereira/Stakehold/tree/kg-ontology-extensions/services/data-store/ontology/ttl/extensions)
branch, to bring back when a question needs it.
