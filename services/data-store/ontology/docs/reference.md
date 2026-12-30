# Financial ontology reference

**Version 0.1.0**

This guide explains the vocabulary used by Stakehold's knowledge graph in everyday financial
terms. It covers every node type, relationship, literal property and named value. The
[Turtle definitions](../README.md#core-vocabulary) contain the formal vocabulary,
and the [source audit](source-audit.md) records the available data and evidence.

## How to read the ontology

- A **node** represents something identifiable, such as a security, a company, a fund report or an
  identifier. A class describes the type of that node, such as `kg:Listing`.
- A **relationship** connects two nodes. Its direction matters. For example, a listing `kg:lists`
  a security.
- A **literal property** stores a value on a node, such as a date, number, name or text description.
- A **qualified assertion** records the source evidence, status and applicable dates of a factual
  relationship.

The `kg:` prefix refers to Stakehold's vocabulary. The `ex:` prefix identifies the individuals in
our example graphs. Class names and named values use PascalCase, while property names use camelCase.

In the tables below, an arrow (`→`) shows the direction of a relationship. Names in the node-type
columns use the same `kg:` namespace. Required and optional counts describe the current SHACL
validation rules where those rules specify them. Further persistence constraints are part of KG-2.

## 1. Financial instruments

Formal vocabulary in [instruments.ttl](../ttl/instruments.ttl).

An investment has several levels of identity. For example, IWDA trades on multiple exchanges, with
separate listing currencies, while each of those listings references the same fund share class.
The share class belongs to a fund. Holdings reports can cover the fund or a particular share class.

```mermaid
flowchart LR
    A[IWDA.AS listing] -->|lists| S[IWDA share class]
    L[IWDA.L listing] -->|lists| S
    A -->|onVenue| AMS[Euronext Amsterdam]
    A -->|tradingCurrency| EUR[EUR]
    L -->|onVenue| LSE[London Stock Exchange]
    L -->|tradingCurrency| USD[USD]
    S -->|shareClassOf| F[Fund]
```

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:FinancialInstrument` | A financial instrument that can be held or traded. Parent class for securities and derivatives. | A share, ETC or futures contract |
| `kg:Security` | A security issued under financial terms. A type of FinancialInstrument. | Alphabet Class A share |
| `kg:EquitySecurity` | A Security representing equity in a company. | Alphabet Class A or Class C |
| `kg:DebtSecurity` | A Security representing a debt obligation. | A secured debt instrument |
| `kg:FundShareClass` | A Security identifying a particular class of shares in a fund. | IWDA's USD accumulating share class |
| `kg:ExchangeTradedCommodity` | A Security that provides commodity exposure under its product terms. | iShares Physical Gold ETC |
| `kg:Derivative` | A FinancialInstrument whose contractual value depends on an underlying asset or reference. | A futures contract |
| `kg:FuturesContract` | A Derivative identifying a specific dated futures contract. | COMEX gold, February 2027 |
| `kg:FuturesProduct` | The product specification under which dated futures contracts trade. | GC gold futures product |
| `kg:Listing` | A tradable line of an instrument on a particular venue, in a particular quote currency. | IWDA.AS or IWDA.L |
| `kg:TradingVenue` | A market or exchange where instruments are traded. | London Stock Exchange |
| `kg:Currency` | A monetary currency used for trading, valuation or hedging. | EUR, USD |
| `kg:Fund` | An investment fund or subfund to which share classes belong. | iShares Core MSCI World subfund |
| `kg:Index` | A published market index that a fund tracks or a derivative references. Not an instrument. | MSCI World Index (Net) |

A FuturesProduct can have many dated FuturesContract instances. A Security can have many Listing
instances. A Gold ETC can be typed both ExchangeTradedCommodity and DebtSecurity when its legal
product structure supports both classifications.

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:lists` | Listing → FinancialInstrument | Identifies the instrument being traded. Exactly one instrument per validated listing. |
| `kg:onVenue` | Listing → TradingVenue | Exchange or venue of a listing. Exactly one per validated listing. |
| `kg:tradingCurrency` | Listing → Currency | Currency in which the listing is quoted. Exactly one per validated listing. |
| `kg:shareClassOf` | FundShareClass → Fund | Identifies the fund to which the share class belongs. |
| `kg:baseCurrency` | Fund → Currency | Currency in which the fund expresses its base valuation. |
| `kg:hedgedToCurrency` | FundShareClass → Currency | Identifies the currency to which that particular class is hedged, when evidenced. |
| `kg:referenceCurrency` | FinancialInstrument → Currency | Currency in which the instrument's value is referenced, independent of a listing's quote currency. A gold ETC traded in EUR is referenced in USD. |
| `kg:tracksIndex` | Fund → Index | The index the fund is managed to track, e.g. IWDA's fund tracks the MSCI World Index (Net). The label names the exact variant the source gives: net and gross return versions are different series. |
| `kg:underlyingIndex` | Derivative → Index | The index a derivative references, e.g. an equity index future. A validated futures contract has an underlying commodity or an underlying index. |
| `kg:contractOf` | FuturesContract → FuturesProduct | Connects an individual dated contract to its product. Exactly one per validated futures contract. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:contractMonth` | FuturesContract | Year and month | Delivery/contract month, e.g. `2027-02`. Required. |
| `kg:expirationDate` | FuturesContract | Date | Contract expiration date, when evidenced. Optional. |

### Basic fixed income

Formal vocabulary in [fixed-income.ttl](../ttl/fixed-income.ttl).

Bonds and money-market securities use the same instrument, issuer and dated holdings model as
equities. The core captures common debt types, principal currency, maturity and issue dates.
A sovereign issuer connects government debt to the relevant country.

#### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:Bond` | A DebtSecurity with contractual repayment terms and applicable interest provisions. The general class covers bonds and notes. | A fixed-rate ten-year note |
| `kg:GovernmentBond` | A Bond issued by a government authority. | A government bond |
| `kg:CorporateBond` | A Bond issued by a corporation. | A corporate fixed-rate or floating-rate note |
| `kg:MoneyMarketSecurity` | A negotiable short-term DebtSecurity. | Treasury bill, commercial paper |
| `kg:SovereignIssuer` | A LegalEntity acting in the issuance of sovereign debt. | A treasury department |
| `kg:BondFund` | A Fund with an investment mandate focused on bonds. | A government-bond ETF or corporate-bond mutual fund |
| `kg:MoneyMarketFund` | A Fund focused on liquid short-term instruments. | A short-term liquidity fund |

#### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:representsSovereign` | SovereignIssuer → Country | The sovereign country on whose behalf debt is issued. |
| `kg:denominatedIn` | DebtSecurity → Currency | Currency of contractual principal, independent of the listing quote currency. Optional, at most one. |

#### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:issueDate` | DebtSecurity | Date | Original issue date, when evidenced. |
| `kg:maturityDate` | DebtSecurity | Date | Scheduled final maturity under the contract, e.g. January 15, 2035. Optional, including perpetual securities. |

A BondFund or MoneyMarketFund uses FundShareClass, Listing, HoldingSnapshot and HoldingLine.
Debt holdings use `issuedBy` to identify creditor exposure. For a corporate issuer that is
also a company, use that same organization identity. Contractual dates and denomination are
optional, and maturity must be on or after issue date when both are supplied.

The [synthetic basic fixed-income example](../ttl/examples/synthetic-fixed-income.ttl)
illustrates a 60/40 government and corporate bond fund. Coupon structures, guarantees,
securitized debt and rate or credit derivatives are not part of 0.1.0. See
[the README](../README.md#examples-and-validation) for where the draft is kept.

## 2. Holdings and weights

Formal vocabulary in [holdings.ttl](../ttl/holdings.ttl).

This is the part of the ontology used to understand how much of a fund is invested in particular
instruments and economic companies. Each provider report creates a dated snapshot. Each reported
row creates a holding line, with its own weight and resolution status.

```mermaid
flowchart TD
    S[Holding snapshot] -->|reportedFor| F[Fund]
    A[Holding line A] -->|inSnapshot| S
    B[Holding line C] -->|inSnapshot| S
    A -->|heldInstrument| EA[Alphabet Class A]
    B -->|heldInstrument| EC[Alphabet Class C]
    A -->|weightPercent| AW[3.0%]
    B -->|weightPercent| BW[2.0%]
    EA -->|equityIn| C[Alphabet company]
    EC -->|equityIn| C
```

In this synthetic example, Alphabet represents **5% of the fund** (3% + 2%). The source percentages
are stored on `HoldingLine` nodes. Portfolio calculates the combined company weight using the
`heldInstrument` and `equityIn` relationships and the applicable snapshot. It also accounts for
unresolved holdings and the reported total when calculating normalized exposures.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:HoldingSnapshot` | A provider's holdings report for a given fund or share class, with retrieval and report dates. | A report dated January 30 |
| `kg:HoldingLine` | An individual row of the provider's report. It may represent a security, cash, FX or another holding. | Alphabet Class A reported at 3% |
| `kg:ResolutionStatus` | The type of the named statuses used to indicate whether a holding's canonical instrument identity was established. | Resolved |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:reportedFor` | HoldingSnapshot → Fund or FundShareClass | The scope actually covered by the provider's report. Required, exactly one. |
| `kg:inSnapshot` | HoldingLine → HoldingSnapshot | Connects a row to its report. Required, exactly one. |
| `kg:heldInstrument` | HoldingLine → FinancialInstrument | The canonical instrument identified for the row. Exactly one on resolved lines. |
| `kg:resolutionStatus` | HoldingLine → ResolutionStatus | The current outcome of instrument identity resolution. Required, exactly one. |
| `kg:reportedCountry` | HoldingLine → Country | Optional evidenced mapping of the provider's country classification of the line. |
| `kg:reportedIndustry` | HoldingLine → Industry | Optional evidenced mapping of the provider's sector or industry label to a particular scheme and version. |
| `kg:reportedMarketCurrency` | HoldingLine → Currency | Optional evidenced mapping of the provider's market currency. A proxy for currency exposure, not where revenue is earned. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:reportDate` | HoldingSnapshot | Date | Date represented by the provider's holdings report, e.g. January 30. Optional if the provider date is unknown. |
| `kg:scrapeDate` | HoldingSnapshot | Date | Date data-store retrieved the report, e.g. January 31. Required. |
| `kg:ingestedAt` | HoldingSnapshot | Date and time | Timestamp when the snapshot entered the data store. Optional. |
| `kg:lineReference` | HoldingLine | Text | Source row identifier, e.g. `1`. Required and unique within the snapshot. |
| `kg:weightPercent` | HoldingLine | Decimal | Reported percentage points of the report scope. `3.0` means 3%, and `-2.0` means −2%. Optional when the weight is missing. |
| `kg:reportedTicker` | HoldingLine | Text | Ticker exactly as supplied by the provider, e.g. `GOOGL`. |
| `kg:reportedName` | HoldingLine | Text | Holding name supplied by the provider. |
| `kg:reportedAssetClass` | HoldingLine | Text | Provider category, e.g. `Equity`, `Cash`, `FX` or `Futures`. Required. |
| `kg:reportedLocation` | HoldingLine | Text | Geographical label from the provider under that provider's definition. |
| `kg:reportedSector` | HoldingLine | Text | Provider's sector description under that provider's classification convention. |
| `kg:reportedExchange` | HoldingLine | Text | Provider's exchange description for that line. |
| `kg:reportedCurrency` | HoldingLine | Text | Market currency as reported by the provider. |

A missing weight represents unknown data. Signed source weights are retained, and the report date
must be on or before its scrape date when both are available. Line-level provider fields preserve
the original observations. The optional country and industry edges represent the provider's
classification of the holding line. Company domicile and industry require their own evidence.
A directly held stock has no holding line of its own. It takes the `reportedCountry` of a fund
line resolved to the same company, from the latest snapshot that has one, and its country is
"unknown" otherwise. Domicile is never used as a fallback.
Multiple reports retain their separate weights and scope. A scope has **one report per date**:
its report date, or its scrape date when the provider gives none. Re-scraping a report whose date
hasn't changed must update that snapshot, not add a second one. A share-class report and its
fund's report can't share a date either, so an exposure query that follows `shareClassOf?` never
adds the two together. Two share classes of one fund can each report on the same date, because
their holdings can differ (a hedged class holds currency forwards, for example). Validation
enforces all three rules. The synthetic holdings example also
shows an older report with 4% Alphabet and another fund with 4% Alphabet.

### Resolution statuses

These are named individuals of `kg:ResolutionStatus`. A holding line points to one of them using
`kg:resolutionStatus`.

| Status | Meaning | Example |
| --- | --- | --- |
| `kg:Resolved` | A canonical instrument identity has been accepted. | Verified GOOGL security |
| `kg:Ambiguous` | Multiple plausible instrument identities need review. | Two different securities match the reported symbol |
| `kg:Unresolved` | A reliable instrument identity has yet to be established. | An unidentified equity row |
| `kg:NotApplicable` | Canonical financial-instrument identity does not apply to the line. | A cash balance |

An ambiguous line can have multiple candidate relationship assertions. It gains a direct
`heldInstrument` edge after a candidate is accepted. Unresolved or ambiguous weights remain
available for coverage calculations.

## 3. Organizations and companies

Formal vocabulary in [organizations.ttl](../ttl/organizations.ttl).

Alphabet Class A and Class C both point to the same Alphabet Inc. node. It has both Company
and LegalEntity types, so it can also carry its verified LEI, CIK and domicile. A separate legal
issuer is useful for instruments where the issuer and underlying exposure differ, including
an ETC or certain depositary receipts.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:Organization` | A canonical organization identity that can play business and legal roles. | Alphabet Inc. |
| `kg:LegalEntity` | An organization with a legal identity, identifiable where possible by a legal registry identifier. | Alphabet Inc., iShares III plc |
| `kg:Company` | A business used as an economic exposure target. | Alphabet Inc. |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:issuedBy` | Security → LegalEntity | The legal entity that issues the security. |
| `kg:equityIn` | EquitySecurity → Company | Links an equity security to the business represented for economic exposure. |

The same organization node can serve both roles. Labels and identifiers are documented in
[identity and evidence](#8-identity-and-evidence). Corporate-group, accounting parent and
management relationships are not part of 0.1.0.

## 4. Geography

Formal vocabulary in [geography.ttl](../ttl/geography.ttl).

A business may be domiciled in one country, headquartered elsewhere and earn revenue in many
other markets. These geographical relationships have distinct meanings. Listing currency is also
independent of them.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:GeographicArea` | A general geographical or statistical scope. Parent class for countries and economic areas. | United States or EA20 |
| `kg:Country` | A country, as a specific type of GeographicArea. | Ireland, United States |
| `kg:EconomicArea` | A defined economic or statistical grouping, as a type of GeographicArea. | Euro area with the fixed 20-country composition (EA20) |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:domiciledIn` | LegalEntity → Country | Legal domicile or incorporation jurisdiction expressed at country level. A legal fact, not exposure geography. |
| `kg:headquarteredIn` | Company → Country | Location of the company's headquarters. |
| `kg:operatesIn` | Company → GeographicArea | Evidence of company operations in an area. |
| `kg:hasMemberCountry` | EconomicArea → Country | Membership in the specified economic-area composition. |
| `kg:revenueGeography` | Company → GeographicArea | Identifies an area for which the company reports revenue. |

**Exposure geography** is where an investment's economic exposure lies: a holding line's
`reportedCountry`, or a company's `operatesIn` and `revenueGeography`. Macro series and economic
mechanisms are reached only through exposure geography. Legal domicile is not: iShares Physical
Metals plc is domiciled in Ireland, which belongs to EA20, but its gold ETC is not exposed to the
euro area. Quantified revenue exposure would require a further reported quantity model. The
current relationships describe the geography only.

## 5. Industries and classification

Formal vocabulary in [industries.ttl](../ttl/industries.ttl).

Different classification systems can assign different industries to the same company. An industry
node carries its scheme, version and code so the meaning is precise.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:ClassificationScheme` | A particular version of an economic activity or industry taxonomy. | ISIC Rev. 4, SEC SIC |
| `kg:Industry` | An industry or activity concept within a particular taxonomy version. | ISIC 2610, electronic components and boards manufacturing |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:classificationScheme` | Industry → ClassificationScheme | Identifies the scheme that defines the industry. Required, exactly one. |
| `kg:broaderIndustry` | Industry → Industry | Connects a detailed industry to a broader category in the same scheme version. |
| `kg:correspondsToIndustry` | Industry → Industry | A reviewed crosswalk to a concept in a different scheme covering the same or an overlapping activity. Its assertion's `kg:roleContext` states whether the match is exact or partial. Validation rejects a crosswalk within one scheme. |
| `kg:classifiedAs` | Company → Industry | A sourced industry classification for the economic company. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:schemeVersion` | ClassificationScheme | Text | Version of the taxonomy, e.g. `Rev. 4`. Required. |
| `kg:classificationCode` | Industry | Text | Code within the taxonomy, e.g. `2610`. Required. |

The provider sector label on a holdings line can coexist with a sourced standardized industry
classification. A company classified in one scheme reaches commodity facts recorded in another
only through `correspondsToIndustry`. For example, SEC SIC 3672 (printed circuit boards) corresponds
partially to ISIC Rev. 4 class 2610, which consumes gold. The [source audit](source-audit.md#classification-and-economic-relationships)
discusses the available schemes and their applicability.

## 6. Commodities and economic uses

Formal vocabulary in [commodities.ttl](../ttl/commodities.ttl).

A commodity can have a contractual relationship to a security or derivative, and real-economy
relationships to the industries that produce or use it.

```mermaid
flowchart LR
    G[Gold ETC] -->|underlyingCommodity| C[Gold]
    F[Gold futures contract] -->|underlyingCommodity| C
    P[Precious-metal refining] -->|producesCommodity| C
    E[Electronics manufacturing] -->|consumesCommodity| C
    C -->|hasEconomicRole| R[Monetary reserve asset]
```

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:Commodity` | A commodity that can be produced, consumed or referenced by an instrument. | Gold, silver, oil |
| `kg:EconomicRole` | An economic function or usage of a commodity in a specified context. | Monetary reserve asset |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:underlyingCommodity` | FinancialInstrument → Commodity | Identifies the commodity underlying or directly referenced by the investment. |
| `kg:producesCommodity` | Industry → Commodity | An industry produces or refines the commodity. |
| `kg:consumesCommodity` | Industry → Commodity | An industry uses the commodity as an input. |
| `kg:hasEconomicRole` | Commodity → EconomicRole | Identifies an economic function the commodity plays in the qualifying context. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:roleContext` | RelationshipAssertion | Text | Conditions or scope of a commodity use, role or industry crosswalk. Required on `producesCommodity`, `consumesCommodity`, `hasEconomicRole` and `correspondsToIndustry` assertions. For example, monetary gold held under the control of a monetary authority. |

Direct investment exposure and industrial-use relationships serve different analytical purposes.
The ETC can give portfolio commodity exposure. A company classified in a gold-consuming industry
can be considered in a qualitative economic explanation, with materiality and quantity to be
investigated using additional evidence.

## 7. Macroeconomic context and mechanisms

Formal vocabulary in [macro.ttl](../ttl/macro.ttl).

The graph can connect geographical exposure to economic indicators already available from the
existing data store. It can also describe potential economic mechanisms with their source evidence
and conditions.

```mermaid
flowchart LR
    L[Holding line] -->|reportedCountry| US[United States]
    CPI[US CPI series] -->|geographicScope| US
    CPI -->|measuresConcept| I[Inflation]
    M[Cost-of-capital mechanism] -->|mechanismDriver| R[Policy rate concept]
    M -->|mechanismTarget| EA[Euro area EA20]
    EA -->|hasMemberCountry| IE[Ireland]
    L2[Holding line] -->|reportedCountry| IE
```

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:IndicatorConcept` | The general economic phenomenon being measured. | Inflation, unemployment, policy rate |
| `kg:MacroIndicatorSeries` | A particular data-store series identity with a fixed provider and geographical slice. | FRED CPIAUCSL for the United States |
| `kg:EconomicMechanism` | A sourced qualitative hypothesis describing an economic channel between a driver and target. | Higher rates can raise borrowing costs and reduce investment |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:geographicScope` | MacroIndicatorSeries → GeographicArea | The geography measured by the series. Exactly one per validated series. |
| `kg:measuresConcept` | MacroIndicatorSeries → IndicatorConcept | The general phenomenon measured. Exactly one per validated series. |
| `kg:mechanismDriver` | EconomicMechanism → IndicatorConcept or Commodity | The economic driver or condition in the hypothesis, e.g. policy rates. Exactly one. |
| `kg:mechanismTarget` | EconomicMechanism → Industry, GeographicArea or Commodity | What the mechanism may affect, e.g. euro-area businesses. Exactly one. |

The target is limited to concepts a holding can reach, through exposure geography, industry
classification or commodity underlyings, so a mechanism can be related to a portfolio. The
mechanism node carries the source, description and context. Its edges identify the endpoints of
the hypothesis.

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:dataProvider` | MacroIndicatorSeries | Text | Data-store source, e.g. `fred` or `eurostat`. Required. |
| `kg:indicatorCode` | MacroIndicatorSeries | Text | Stable identifier in the data-store macro catalogue, e.g. `CPIAUCSL`. Required. |
| `kg:providerRegion` | MacroIndicatorSeries | Text | Region as identified in data-store, e.g. `US` or `EA`. Required. |
| `kg:providerSeriesCode` | MacroIndicatorSeries | Text | Provider's original series or dataset identifier. Required. |
| `kg:providerSlice` | MacroIndicatorSeries | Text | Selected provider dimensions, e.g. `geo=EA20;unit=RCH_A;coicop=CP00`. |
| `kg:measure` | MacroIndicatorSeries | Text | Type of served value, one of `yoy_pct` (year-over-year percentage change), `level_pct` (percentage level) or `index` (index level). Required. |
| `kg:frequency` | MacroIndicatorSeries | Text | Observation frequency, e.g. `monthly` or `quarterly`. Required. |
| `kg:unit` | MacroIndicatorSeries | Text | Unit as returned by the data-store API, e.g. `percent`. Required. |
| `kg:mechanismContext` | EconomicMechanism | Text | Conditions and limits of the hypothesis, e.g. depends on bank lending rates and company financing needs. Required. |
| `kg:mechanismDescription` | EconomicMechanism | Text | Natural-language description of the potential causal channel and effect. Required. |

The combination of `dataProvider`, `indicatorCode` and `providerRegion` identifies a series.
The existing macro data store contains its observation values. The graph provides the connections
needed to discover the series. Economic mechanisms express qualitative judgments and retain their
supporting evidence and uncertainty. Quantitative portfolio sensitivity is a separate calculation.

## 8. Identity and evidence

Formal vocabulary in [identity.ttl](../ttl/identity.ttl).

Identity allows the same security to be recognized across providers and listings. Evidence makes
financial facts and their sources inspectable, and assertion statuses allow candidate or disputed
relationships to remain available for review.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:Identifier` | An identifier in a particular scheme and scope. | ISIN `IE00B4L5Y983` in global scope |
| `kg:IdentifierScheme` | The naming or identification system to which the identifier belongs. | ISIN, LEI, venue-level FIGI |
| `kg:NameAlias` | A name used for an entity in a defined source or context. | `Alphabet Inc.` as an SEC registrant name |
| `kg:Evidence` | A source document, API response or expressly identified synthetic fixture supporting a claim. | The iShares product page inspected on December 20, 2026 |
| `kg:RelationshipAssertion` | A qualified subject–predicate–object claim with a status, evidence and applicable dates. | A claim that IWDA.AS lists the IWDA share class |
| `kg:AssertionStatus` | The type of the named statuses indicating the review state of a relationship assertion. | Accepted |

An identical name can apply to multiple entities. The scheme, value and scope together identify
an Identifier node. An accepted assignment connects that identifier to the appropriate entity.
Use qualified claims to preserve any changes in assignment over time. An identifier identifies
**at most one entity at a time**: two accepted `identifies` links from one identifier must have
effective periods that don't overlap, and a missing date counts as unbounded. So two undated links
are invalid, which keeps a join through an LEI from merging two issuers, while a ticker reused by
a different security after a dated end stays valid. An identifier with only candidate links, such
as a bare ticker matching two share classes, has no accepted link at all and remains valid.

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:scheme` | Identifier → IdentifierScheme | Which identification system the code belongs to. Required, exactly one. |
| `kg:identifies` | Identifier → Resource | Assigns the identifier to the relevant instrument, listing, legal entity or other resource. The scheme determines the appropriate identity grain. At most one entity at a time. |
| `kg:aliasOf` | NameAlias → Resource | Establishes a sourced name association with an entity. |
| `kg:assertionStatus` | RelationshipAssertion → AssertionStatus | Indicates the review outcome of a specific claim. Required, exactly one. |

The vocabulary uses a few standard RDF and provenance relationships for assertions as well. They
are documented in [standard vocabulary](#9-standard-rdf-owl-and-provenance-vocabulary).

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:identifierValue` | Identifier | Text | The assigned code, e.g. `IE00B4L5Y983`. Required. |
| `kg:identifierScope` | Identifier | Text | Namespace or provider/venue qualifier, e.g. `global` or `issuer-published RIC`. Required. |
| `kg:aliasText` | NameAlias | Text | The alternate name as used by the source, e.g. `Alphabet Inc.`. Required. |
| `kg:aliasScope` | NameAlias | Text | Where the name is used, e.g. `SEC registrant name`. Required. |
| `kg:sourceURL` | Evidence | URI | Location of the source document, endpoint or fixture. Required. |
| `kg:sourceLocator` | Evidence | Text | Specific section, request, row reference or fixture location within the source. Required. |
| `kg:retrievedOn` | Evidence | Date | Date the evidence was retrieved. Required. |
| `kg:synthetic` | Evidence | Boolean | `true` for deliberately invented test evidence, `false` for actual sources. Required. |
| `kg:effectiveFrom` | RelationshipAssertion | Date | First day the relationship is known to apply, inclusive. Optional. |
| `kg:effectiveUntil` | RelationshipAssertion | Date | First day the relationship ceases to apply, exclusive. Optional. |
| `kg:observationDate` | Resource, used on RelationshipAssertion | Date | Date or period start described by the underlying source, when known. Optional on an assertion. |

The observation date describes the underlying event or period. The retrieval date records when the
source became available to the system. Effective dates describe when the relationship applies.
Missing effective dates represent unknown validity boundaries, and historical queries use available
qualified evidence to determine applicability.

### Identifier schemes

These are named individuals of `kg:IdentifierScheme`.

| Scheme | Identifies | Example or scope |
| --- | --- | --- |
| `kg:ISIN` | Financial instrument, such as a security or share class | `IE00B4L5Y983` |
| `kg:LEI` | Legal entity | `5493006MHB84DD0ZWV18` (Alphabet Inc.) |
| `kg:FIGI` | Venue-level instrument or dated contract identity | Amsterdam IWDA `BBG000P71QK5` |
| `kg:CompositeFIGI` | An instrument grouping within a market | FIGI composite grouping across venues |
| `kg:ShareClassFIGI` | Security/share-class identity | IWDA `BBG001T5K109` |
| `kg:ProviderTicker` | Provider- or venue-scoped trading symbol | `IWDA.AS` in its issuer-published RIC scope |
| `kg:MIC` | Trading venue | `XAMS` for Euronext Amsterdam |
| `kg:CIK` | SEC filer identity, used here for legal entities | `0001652044` (Alphabet Inc.) |
| `kg:ISO3166Alpha2` | Country | `IE` for Ireland |

### Assertion statuses

These are named individuals of `kg:AssertionStatus` and describe individual claims. For example,
a holding could be ambiguous because it has two candidate identity claims.

| Status | Meaning |
| --- | --- |
| `kg:Accepted` | The relationship is sufficiently evidenced and available as a direct factual edge. |
| `kg:Candidate` | A plausible relationship awaiting sufficient confirmation. |
| `kg:Disputed` | Evidence contradicts the relationship or its interpretation and review is needed. |
| `kg:Rejected` | A claim reviewed and rejected as an appropriate relationship. |

Each assertion records one subject, one predicate, one object and one status with at least one
evidence record. Accepting a claim allows the corresponding direct edge to be traversed. Claims
in other statuses remain available as qualified records. Multiple sources can support or dispute
one relationship independently.

### Example of a qualified relationship

The direct relationship connects the Amsterdam listing to the fund share class. Its assertion
provides the associated evidence and effective date.

```mermaid
flowchart LR
    A[IWDA.AS listing] -->|lists| S[IWDA share class]
    Q[Relationship assertion] -->|rdf:subject| A
    Q -->|rdf:predicate| P[kg:lists]
    Q -->|rdf:object| S
    Q -->|assertionStatus| V[Accepted]
    Q -->|prov:wasDerivedFrom| E[Product page evidence]
    Q -->|effectiveFrom| D[2009-10-13]
```

```turtle
ex:IwdaAmsterdam kg:lists ex:IwdaShareClass .

ex:IwdaAmsterdamLists
    a kg:RelationshipAssertion ;
    rdf:subject ex:IwdaAmsterdam ;
    rdf:predicate kg:lists ;
    rdf:object ex:IwdaShareClass ;
    kg:assertionStatus kg:Accepted ;
    prov:wasDerivedFrom ex:IwdaProductEvidence ;
    kg:effectiveFrom "2009-10-13"^^xsd:date .
```

### Ontology annotation properties

These properties describe the vocabulary itself.

| Property | On term | Meaning |
| --- | --- | --- |
| `kg:requiresAssertion` | Factual object property | A `true` marker indicating that a direct edge must be supported by an accepted qualified assertion. |
| `kg:alignedWith` | Local class, property or identifier scheme | A conceptual alignment to an external ontology term, understood as a correspondence when reviewing the definitions. |

All factual properties marked `requiresAssertion` are checked by the SHACL relationship and
assertion shapes. The [FIBO alignment file](../ttl/alignments.ttl) maps the 2026Q3 reference terms for
FinancialInstrument, Security, Listing, lists, FundShareClass, FuturesContract, ISIN, Bond,
GovernmentBond and CorporateBond.

## 9. Standard RDF, OWL and provenance vocabulary

Stakehold uses some standard terms alongside its custom `kg:` terms. These explain how the Turtle
files express node types, property definitions and sourced claims.

| Term | Where used | Meaning |
| --- | --- | --- |
| `a` (`rdf:type`) | Any typed node or vocabulary term | Declares that a node belongs to a class, or that a vocabulary term is an OWL class or property. |
| `rdfs:label` | Vocabulary terms and example nodes | The readable display name of the node or term. `@en` marks an English label. |
| `rdfs:comment` | Vocabulary terms | A human-readable definition or explanation. |
| `rdfs:subClassOf` | Classes | Indicates that every instance of the first class is also an instance of the parent class. |
| `rdfs:domain` | Properties | Declares the expected class at the subject end of a property. |
| `rdfs:range` | Properties | Declares the expected class or literal type at the object end. |
| `owl:disjointWith` | Classes | Declares that the classes cannot share an instance. A name alias and a formal identifier are disjoint, for example. |
| `owl:unionOf` | Class expressions | Allows a relationship target to be a member of one of the specified classes. |
| `owl:Class` | Node-type definitions | Defines a class of individuals. |
| `owl:ObjectProperty` | Relationship definitions | Defines a property that connects resources. |
| `owl:DatatypeProperty` | Value-property definitions | Defines a property that connects a resource to a literal value. |
| `owl:AnnotationProperty` | Vocabulary metadata | Defines an annotation for describing a term. |
| `owl:Ontology` | Module headers | Identifies an ontology module. |
| `owl:versionIRI` | Module headers | Identifies the particular ontology release. |
| `owl:versionInfo` | Module headers | Readable version, currently `0.1.0`. |
| `dct:source` | Alignment ontology | References the versioned external source used for alignments. |
| `rdf:Statement` | RelationshipAssertion superclass | Standard RDF type for a qualified statement describing a triple. |
| `rdf:subject` | RelationshipAssertion | Resource at the start of the relationship, required exactly once. |
| `rdf:predicate` | RelationshipAssertion | Property defining the relationship, required exactly once. |
| `rdf:object` | RelationshipAssertion | Resource at the end of the relationship, required exactly once. |
| `prov:Entity` | Evidence, RelationshipAssertion, HoldingSnapshot, HoldingLine and EconomicMechanism superclasses | Standard provenance type representing identifiable information or other entities. |
| `prov:wasDerivedFrom` | Assertions, snapshots, holdings lines, mechanisms and sourced example nodes | Connects a node to evidence supporting it. Required at least once for assertions, snapshots, holding lines and mechanisms. |

The literal types include `xsd:string` (text), `xsd:decimal` (exact decimal numbers), `xsd:date`
(calendar date), `xsd:dateTime` (timestamp), `xsd:gYearMonth` (year and month), `xsd:positiveInteger` (positive whole number), `xsd:boolean` (true
or false) and `xsd:anyURI` (URI). The `^^` syntax declares a literal's datatype, such as
`"2009-10-13"^^xsd:date`.

The [SHACL shapes](../ttl/shapes/validation.ttl) are the executable validation rules. They specify required
values, allowed classes and statuses, property counts, consistency of dates, and the requirement
that factual relationships have matching accepted assertions. These rules complement OWL's class
and property vocabulary.

## 10. Try the example graphs

- [Instruments and economy](../ttl/examples/instruments-and-economy.ttl) contains the sourced IWDA,
  Alphabet, gold ETC, gold futures, classification, geographical and economic context examples.
- [Synthetic fixed income](../ttl/examples/synthetic-fixed-income.ttl) illustrates bond terms, issuer
  relationships and fixed-income fund exposures.
- [Synthetic holdings](../ttl/examples/synthetic-holdings.ttl) illustrates the report and line structure,
  including the 5% Alphabet example, unresolved weight, candidate matches, an industry crosswalk to
  gold and an equity index future.
- The [architecture and design overview](../README.md) explains the overall ontology, the competency
  questions and their tests, and the process for adding a relationship.

## 11. Known limitations

- A holding line carries only `weightPercent`. The export's market value and notional value are
  not modelled, so a derivative line's exposure is its reported weight, not its notional. This is
  negligible for IWDA's four futures lines, but not for funds that use derivatives heavily.
  Revisit in KG-5.
- `kg:Fund` is not a legal entity, so a fund's domicile, which is relevant to withholding tax, is
  reached through its share class: `issuedBy` → `domiciledIn`.
- A direct stock's country depends on some fund holding the same company. A stock no fund holds
  has an "unknown" country.
- `correspondsToIndustry` assertions need a reviewed source. The example crosswalk is synthetic.
