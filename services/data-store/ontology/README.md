# Stakehold financial ontology 0.1.0

The vocabulary describes public financial instruments and economic relationships for the data-store
knowledge graph. Its initial purpose is to support look-through exposures and sourced explanations
in portfolio and Pedro. The [source audit](docs/source-audit.md) records the evidence available for KG-1
and the first proposed ingestion slice. This is the initial vocabulary version for owner review.
The persisted Neo4j model is the separate KG-2 design, which requires schema approval.

For an explanation of every node type, relationship, property and status, see the
[human-readable ontology reference](docs/reference.md).

## Directory layout

```text
ontology/
├── README.md          Overview and links
├── ttl/               OWL/Turtle vocabulary modules
│   ├── examples/      Example instance graphs
│   └── shapes/        SHACL validation shapes
├── docs/              Human-readable reference and source audit
└── scripts/           Reproducible research utilities
```

## Vocabulary and identity

The term namespace is `https://github.com/jpedropereira/Stakehold/ontology#`. Module ontology IRIs
are under `https://github.com/jpedropereira/Stakehold/ontology/`, with immutable version IRIs under
`/0.1.0/`. Example individuals live in a separate `ontology/example#` namespace. These IRIs are
identifiers in RDF, with the repository files as the local source of truth.

| Module | Scope | Dependencies |
| --- | --- | --- |
| [Identity](ttl/identity.ttl) | Identifier schemes, name aliases, evidence, qualified assertions, statuses and dates | Core |
| [Instruments](ttl/instruments.ttl) | Listings, venues, currencies, securities, funds, portfolios, dated futures and futures products | Identity |
| [Fixed income](ttl/fixed-income.ttl) | Bonds, money-market securities, securitized debt, fixed-income funds, rate and credit derivatives, contractual debt terms and reference indices | Instruments, organizations, geography, identity |
| [Organizations](ttl/organizations.ttl) | Legal issuers, economic companies, managers and accounting parents | Identity, instruments |
| [Geography](ttl/geography.ttl) | Countries, statistical areas, domicile, headquarters, operations and revenue geography | Organizations |
| [Industries](ttl/industries.ttl) | Versioned classification schemes, hierarchy and company assignments | Organizations |
| [Commodities](ttl/commodities.ttl) | Commodity underlyings, industry production/consumption and economic roles | Instruments, industries |
| [Holdings](ttl/holdings.ttl) | Published portfolio/share-class snapshots and source lines (including unresolved and non-equity lines) | Instruments, identity |
| [Macro](ttl/macro.ttl) | Indicator concepts, data-store series identity, geographic scope and qualitative mechanisms | Geography, identity |
| [Alignments](ttl/alignments.ttl) | Selected FIBO concepts, kept outside the operational definitions | Reviewed local concepts |

Load all ten local Turtle modules together. The modular files use stable shared terms and make
no network imports. They can be inspected with an OWL-aware editor such as
[Protégé Desktop](https://protege.stanford.edu/software.php/). Alignments are annotation properties,
with the FIBO 2026Q3 version fixed in the mapping file. They convey reviewed conceptual overlap
without importing its formal restrictions into the smaller vocabulary. The source audit explains
the scope differences. Provenance uses [PROV-O](https://www.w3.org/TR/prov-o/) and qualified
statements use RDF's subject/predicate/object representation.

Each entity has a stable Stakehold URI at its own grain. Identifier assignments carry a scheme,
scope and value, e.g. a global ISIN, provider-specific ticker, or LEI. Keep venue, listing currency,
and applicable dates on the relationship/identity evidence. The same ticker can refer to distinct
securities across venues, currencies, providers and time. A name alias is deliberately a separate
kind of resource. Matching names generate candidates for review. FIGI,
composite FIGI and share-class FIGI remain distinct schemes, and a composite result is evidence
about a market grouping rather than a verified listing. A legal issuer's LEI and an economic-company
aggregation target can be related without merging them. No identifier scheme is universally complete.

### Relationship semantics

| Path direction | Meaning |
| --- | --- |
| Listing → `lists` → FinancialInstrument | The tradable line references the underlying financial instrument |
| Listing → `onVenue` / `tradingCurrency` → Venue / Currency | Trading context, independent of fund base or hedge currency |
| FundShareClass → `shareClassOf` → Fund → `hasPortfolio` → FundPortfolio | Fund investment structure, including separate currency and hedge treatment by share class |
| Security → `issuedBy` → LegalEntity | Legal issuance, including fund and ETC issuers |
| EquitySecurity → `equityIn` → EconomicCompany | Verified economic-company grouping for equity look-through |
| LegalEntity → `legalEntityOf` → EconomicCompany | Evidence of economic grouping, not a universal parent inference |
| LegalEntity → `accountingParent` → LegalEntity | Direct accounting consolidation as evidenced by the source |
| LegalEntity → `domiciledIn` → Country | Legal domicile, distinct from headquarters, operations and sales geography |
| EconomicCompany → `classifiedAs` → Industry | Sourced assignment within a particular taxonomy version |
| Industry → `producesCommodity` / `consumesCommodity` → Commodity | Qualitative industry activity with context |
| FinancialInstrument → `underlyingCommodity` → Commodity | Contractual underlying or directly referenced commodity exposure |
| Commodity → `hasEconomicRole` → EconomicRole | Contextual role, such as monetary gold in official reserves |
| FuturesContract → `contractOf` → FuturesProduct | A dated contract of a product. Continuous price-series symbols identify their provider series |
| DebtSecurity → `denominatedIn` / `couponType` → Currency / CouponType | Debt principal currency and contractual coupon structure |
| DebtSecurity → `couponBenchmark` / `principalIndex` → ReferenceIndex | Coupon determination or principal adjustment index |
| SovereignIssuer → `representsSovereign` → Country | Evidenced sovereign issuer identity |
| BondFuture → `eligibleDeliverable` → Bond | A bond eligible for delivery under the futures contract terms |
| InterestRateFuture → `settlementBenchmark` → InterestRateBenchmark | Benchmark referenced for futures settlement |
| HoldingSnapshot → `reportedFor` → FundPortfolio or FundShareClass | The scope identified by the report |
| HoldingLine → `inSnapshot` / `heldInstrument` → HoldingSnapshot / FinancialInstrument | One report line and its resolved instrument, when available |
| MacroIndicatorSeries → `geographicScope` / `measuresConcept` → GeographicArea / IndicatorConcept | Statistical scope and measured concept |

Every factual object property marked `kg:requiresAssertion true` is represented by a named
`kg:RelationshipAssertion` referring to the subject, predicate and object. An assertion has one
status (`Accepted`, `Candidate`, `Disputed`, `Rejected`) and at least one `prov:wasDerivedFrom`
evidence record. Accepted assertions also expose the corresponding direct edge for traversal.
Candidate, disputed and rejected claims remain qualified records and supply no factual edge on
their own. Conflicting sources can have distinct assertion records about the same triple. If
sources conflict about identity, retain the competing candidates and withhold the accepted
assignment until reviewed. Use explicit identifiers rather than `owl:sameAs` or a transitive name
matching rule to join entities.

An accepted edge is a convenient view over evidence, not proof of timeless validity. For historical
questions, select the qualifying assertion records by effective dates and evidence availability.
A missing date leaves historical applicability unknown. `effectiveFrom` is inclusive and
`effectiveUntil` exclusive. The evidence records identify a document/API, locator and retrieval date.
`observationDate` describes the source's observed period when supplied. Further historical version
selection, contradiction policy and publication semantics belong in KG-2.

A holdings snapshot records the provider's `reportDate` when known, mandatory `scrapeDate`,
optional `ingestedAt`, and its source. Existing PostgreSQL `etf_holdings.as_of_date` is the **scrape
date** and maps to `scrapeDate`. The lost report date remains unknown. Each line gets its own
reference within the snapshot. Its weight is signed decimal percentage points as reported.
An absent weight represents missing data. Cash, FX and other non-equity lines remain represented.
Only a `Resolved` line has a `heldInstrument`. Candidate identities of an ambiguous line remain in
assertions and non-instrument cash can be `NotApplicable`. Portfolio owns normalization and
weighted exposure calculations using facts owned by data-store.

Macro series reference the existing `(source, indicator_code, region)` identity and its fixed
provider slice. Values, their revision behavior and time-series calculations stay in the existing
macro store. Period start, release date and retrieval date differ. A fixed geography such as EA20
has its own identity independent of EA21, and scope is never inferred from listing currency.

Economic mechanisms are independent evidence-backed `EconomicMechanism` resources with a driver,
target, natural-language description and conditions. They express conditional interpretation
without creating direct causal edges, quantified sensitivity, or an arithmetic portfolio weight.
An industry that uses gold may or may not have exposure material to its financial results.

The fixed-income vocabulary extends `DebtSecurity`, `Fund` and `Derivative` with common debt and
related product types. Principal denomination, coupon terms, maturity and reference indices describe
the instrument contract. Missing terms are permitted because perpetual, zero-coupon and other
securities have different terms and source coverage varies. Debt exposure can be interpreted through
the existing `issuedBy` and `legalEntityOf` paths, and bond funds use regular holdings snapshots.
Deliverable bonds in a futures contract are eligibility facts rather than fractional fund holdings.
Market yield, duration, observed credit ratings and swap payment schedules require dated observations
or more detailed contract terms in later work. The initial vocabulary includes the extension for
review and synthetic validation ahead of future fixed-income source ingestion.

## Example graph and competency questions

The [instrument and economy example](ttl/examples/instruments-and-economy.ttl) is a small, cited
research graph. The [fixed-income example](ttl/examples/synthetic-fixed-income.ttl) illustrates sovereign
and corporate bond terms, bond-fund holdings and related derivatives using synthetic data.
The [holdings example](ttl/examples/synthetic-holdings.ttl) uses invented report lines,
weights and dates created expressly for tests. Each
example is marked with the nature of its evidence. The examples share a vocabulary and can be
loaded together for the competency questions below. The precise factual source boundaries are
recorded in the audit.

```mermaid
flowchart LR
    A[IWDA.AS] -->|lists| S[Fund share class]
    L[IWDA.L] -->|lists| S
    S -->|share class of| F[Fund]
    F -->|has portfolio| P[Fund portfolio]
    H[Dated snapshot] -->|reported for| P
    X[Holding line A] -->|in snapshot| H
    Y[Holding line C] -->|in snapshot| H
    X -->|held instrument| EA[Alphabet A]
    Y -->|held instrument| EC[Alphabet C]
    D[GOOGL listing] -->|lists| EA
    EA -->|equity in| C[Alphabet company]
    EC -->|equity in| C
    EA -->|issued by| I[Alphabet legal issuer]
    EC -->|issued by| I
    I -->|domiciled in| US[United States]
    CPI[US CPI series] -->|geographic scope| US
```

[Offline SPARQL tests](../tests/unit/test_ontology.py) implement the following questions and pin their
expected answers against the fixture.

| Question | Example answer |
| --- | --- |
| What listings refer to one share class? | IWDA.AS and IWDA.L each retain their own venue and quote currency |
| Which equity holdings and direct positions represent one company? | Distinct Alphabet Class A and C securities aggregate to Alphabet with a synthetic fund weight of 5 percentage points |
| Which legal entity issues the shares? | Both Alphabet securities share one legal issuer with distinct LEI and CIK identifiers |
| Which investment vehicles reference the same commodity? | The gold ETC and February 2027 gold futures contract reference gold |
| How are bond fund exposures resolved? | The synthetic bond fund has 60% sovereign and 40% corporate bond weight, linked to the respective issuers |
| What distinguishes fixed-income contract terms? | The synthetic sovereign bond has a 3.5% fixed coupon and January 2035 maturity. The corporate bond references a floating benchmark |
| What economic use is evidenced, and with what scope? | Refiners produce gold, electronics manufacturing uses it, and monetary authorities can hold it as reserves |
| Which series describes a geographical area? | CPIAUCSL describes the US, and the EA20 HICP scope includes Ireland |
| Which relationships were observed, and from what source? | Amsterdam listing evidence includes its effective listing date. A legacy snapshot has only a scrape date |
| What remains unresolvable? | An ambiguous 1% synthetic line retains two candidates, 92% remains unresolved, and 2% is cash |
| How can a mechanism be explained? | The cost-of-capital hypothesis links policy rates to financing-dependent businesses via qualified evidence |

## Validate and extend

From the workspace root:

```bash
uv sync --frozen --all-extras --dev
uv run --frozen --all-extras pytest services/data-store/tests/unit/test_ontology.py services/data-store/tests/unit/test_ontology_audit.py
```

RDFLib parses the local Turtle and runs the SPARQL questions. pySHACL validates the explicitly
loaded vocabulary and examples with [SHACL](https://www.w3.org/TR/shacl/) using local files. Shapes check required evidence, domain/range, qualified fact promotion,
identifier grain, snapshot dates and line identity, industry hierarchy, series scope and mechanism
structure. Invalid fixtures exercise candidate promotion, unsupported or mistyped relationships,
missing evidence, invalid dates and missing identities. SHACL tests evaluate the finite example
and ingestion contract, including record-completeness constraints beyond OWL's open-world semantics.

To extend a relationship, propose its competency question and direction, define its local term and
classes with labels and meaning, mark factual edges as requiring an assertion, update the shapes
and positive/negative fixture, and identify sources and applicable rights. Review the diff and run
the tests. Preserve stable term IRIs for unchanged concepts, bump the version and version IRIs for
a vocabulary release, and document deprecated terms and changed meanings explicitly. The source
audit is version-specific. The future Neo4j mapping will translate these semantics into storage
constraints and ingestion validation after owner approval.
