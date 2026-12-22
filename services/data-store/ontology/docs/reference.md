# Financial ontology reference

**Version 0.1.0**

This guide explains the vocabulary used by Stakehold's knowledge graph in everyday financial
terms. It covers every node type, relationship, literal property and named value defined in the
ontology. The [Turtle definitions](../README.md#vocabulary-and-identity) contain the formal vocabulary,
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
The share class belongs to a fund, and the fund has its investment portfolio.

```mermaid
flowchart LR
    A[IWDA.AS listing] -->|lists| S[IWDA share class]
    L[IWDA.L listing] -->|lists| S
    A -->|onVenue| AMS[Euronext Amsterdam]
    A -->|tradingCurrency| EUR[EUR]
    L -->|onVenue| LSE[London Stock Exchange]
    L -->|tradingCurrency| USD[USD]
    S -->|shareClassOf| F[Fund]
    F -->|hasPortfolio| P[Fund portfolio]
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
| `kg:FundPortfolio` | The underlying investment portfolio belonging to a fund. | The MSCI World fund's holdings portfolio |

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
| `kg:hasPortfolio` | Fund → FundPortfolio | Connects the fund to its investment portfolio. |
| `kg:baseCurrency` | Fund → Currency | Currency in which the fund expresses its base valuation. |
| `kg:hedgedToCurrency` | FundShareClass → Currency | Identifies the currency to which that particular class is hedged, when evidenced. |
| `kg:contractOf` | FuturesContract → FuturesProduct | Connects an individual dated contract to its product. Exactly one per validated futures contract. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:contractMonth` | FuturesContract | Year and month | Delivery/contract month, e.g. `2027-02`. Required. |
| `kg:expirationDate` | FuturesContract | Date | Contract expiration date, when evidenced. Optional. |

### Fixed-income instruments and related products

Formal vocabulary in [fixed-income.ttl](../ttl/fixed-income.ttl).

A bond is a debt security. Its issuer promises repayment according to the contractual terms, which
can include periodic coupons, a maturity date, a currency and guarantees. The ontology also
covers bonds with floating, zero or inflation-linked coupons or principal, short-term securities,
securitized debt, fixed-income funds and common interest-rate and credit derivatives.
[TreasuryDirect's marketable securities reference](https://www.treasurydirect.gov/marketable-securities/)
and [Investor.gov's guide to bonds](https://www.investor.gov/introduction-investing/investing-basics/investment-products/bonds-or-fixed-income-products/bonds)
describe examples of these distinctions.

```mermaid
flowchart LR
    B[Bond] -->|issuedBy| I[Legal issuer]
    I -->|representsSovereign| C[Country]
    B -->|denominatedIn| EUR[EUR]
    B -->|couponType| T[Fixed coupon]
    B -->|fixedCouponRatePercent| R[3.5%]
    B -->|maturityDate| D[2035-01-15]
    BF[Bond future contract] -->|eligibleDeliverable| B
    FR[Floating-rate bond] -->|couponBenchmark| BR[Interest rate benchmark]
    RF[Rate-benchmark future] -->|settlementBenchmark| BR
```

The diagram illustrates the synthetic government-bond and futures terms. `representsSovereign`
applies to a sovereign issuer. Corporate debt issuer context can be reached through `issuedBy` and
`legalEntityOf`, preserving the difference between equity ownership and creditor exposure.

#### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:Bond` | A DebtSecurity with contractual repayment terms and applicable interest provisions. The general class covers bonds and notes. | A fixed-rate ten-year note |
| `kg:GovernmentBond` | A Bond issued by a government authority. | A government bond |
| `kg:SovereignBond` | A GovernmentBond issued by a central government or its authorized sovereign issuer. | Government treasury bond |
| `kg:MunicipalBond` | A GovernmentBond issued by a local or regional government authority. | A municipal revenue bond |
| `kg:CorporateBond` | A Bond issued by a corporation. | A corporate fixed-rate or floating-rate note |
| `kg:SupranationalBond` | A Bond issued by a supranational institution. | A development bank bond |
| `kg:InflationLinkedBond` | A Bond with principal or interest adjusted using an inflation index. Can also be classified as a SovereignBond or another issuer-based type. | TIPS |
| `kg:MoneyMarketSecurity` | A negotiable short-term DebtSecurity. | Treasury bill, commercial paper |
| `kg:TreasuryBill` | A MoneyMarketSecurity issued as a short-term sovereign treasury obligation. | A six-month T-bill |
| `kg:CommercialPaper` | A MoneyMarketSecurity issued for short-term financing. | A 90-day corporate note |
| `kg:AssetBackedSecurity` | A DebtSecurity with cash flows supported by a pool of financial assets. | A security backed by auto loans |
| `kg:MortgageBackedSecurity` | A mortgage-backed type of AssetBackedSecurity. | A security backed by a mortgage pool |
| `kg:SovereignIssuer` | A LegalEntity acting in the issuance of sovereign debt. | A treasury department |
| `kg:BondFund` | A Fund with an investment mandate focused on bonds. | A government-bond ETF or corporate-bond mutual fund |
| `kg:MoneyMarketFund` | A Fund focused on liquid short-term instruments. | A short-term liquidity fund |
| `kg:BondFuture` | A FuturesContract referencing debt securities. | A government-bond futures contract |
| `kg:InterestRateFuture` | A FuturesContract directly referencing an interest rate benchmark. | A dated SOFR futures contract |
| `kg:InterestRateSwap` | A Derivative exchanging interest payment streams. | A fixed-versus-floating rate swap |
| `kg:CreditDefaultSwap` | A Derivative transferring specified credit-event risk of a reference entity or obligation. | Single-name corporate CDS |
| `kg:ReferenceIndex` | A specified index or benchmark used in financial terms. | A contractual inflation index or reference rate |
| `kg:InterestRateBenchmark` | A ReferenceIndex defining a reference interest rate. | SOFR |
| `kg:InflationIndex` | A ReferenceIndex defining a price or inflation index. | The CPI-U index used in US TIPS terms |
| `kg:CouponType` | The type of named values identifying a debt security's coupon structure. | FixedCoupon |

A BondFund uses the existing FundShareClass, Listing, FundPortfolio and HoldingLine classes to
represent share classes, tradable listings and constituent debt holdings. Fund classification
and exchange trading therefore apply independently. A debt instrument can be held through a fund
or directly, including instruments traded over the counter. Eligible delivery securities for a
BondFuture identify a contractual delivery set and have no allocation weight on that relationship.

#### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:representsSovereign` | SovereignIssuer → Country | The sovereign country on whose behalf debt is issued. |
| `kg:denominatedIn` | DebtSecurity → Currency | Currency of contractual principal, independent of the listing quote currency. Optional, at most one. |
| `kg:guaranteedBy` | DebtSecurity → LegalEntity | A legal entity undertaking an evidenced contractual guarantee. |
| `kg:couponType` | DebtSecurity → CouponType | The contractual coupon structure when known. Optional, at most one. |
| `kg:couponBenchmark` | DebtSecurity → ReferenceIndex | Index or benchmark used to determine coupon payments. |
| `kg:principalIndex` | DebtSecurity → ReferenceIndex | Index used to adjust contractual principal, e.g. inflation-linked principal. |
| `kg:eligibleDeliverable` | BondFuture → Bond | A particular bond eligible for delivery according to the contract terms. Membership may change and is qualified by evidence and dates. |
| `kg:settlementBenchmark` | InterestRateFuture → InterestRateBenchmark | Interest rate benchmark used for settlement of the dated futures contract. |
| `kg:swapReferenceRate` | InterestRateSwap → InterestRateBenchmark | A benchmark referenced by an interest payment stream under the swap. |
| `kg:creditReferenceEntity` | CreditDefaultSwap → LegalEntity | The legal entity whose credit event is referenced by the contract. |
| `kg:creditReferenceObligation` | CreditDefaultSwap → DebtSecurity | A particular debt obligation referenced by the contract. |

The general `kg:issuedBy`, `kg:contractOf`, `kg:shareClassOf` and `kg:hasPortfolio` relationships
also apply to the appropriate fixed-income instruments and funds. The new fixed-income edges
require accepted qualified assertions like the other factual relationships.

#### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:issueDate` | DebtSecurity | Date | Original issue date, when evidenced. |
| `kg:maturityDate` | DebtSecurity | Date | Scheduled final maturity under the contract, e.g. January 15, 2035. Optional, including perpetual securities. |
| `kg:faceAmount` | DebtSecurity | Decimal | Nominal principal per specified security unit in its denomination currency, e.g. 1,000 EUR. Requires denomination when present. |
| `kg:fixedCouponRatePercent` | DebtSecurity | Decimal | Annual contractual static coupon rate in percentage points, e.g. `3.5` for a 3.5% fixed coupon. A known zero coupon has value `0.0`. |
| `kg:couponSpreadBasisPoints` | DebtSecurity | Decimal | Signed contractual margin over an applicable benchmark, e.g. `120.0` means 1.20 percentage points above the benchmark. |
| `kg:couponPaymentsPerYear` | DebtSecurity | Positive integer | Number of scheduled payments in a year for a regular coupon schedule, e.g. `2` for semiannual coupons. |

All contractual terms are optional at the vocabulary's current validation stage. If present,
maturity must be on or after issue date and a face amount must be positive. A fixed coupon rate,
when supplied alongside an explicit coupon type, must match a FixedCoupon or ZeroCoupon structure.
Floating-rate reset observations, market yield and duration are time-dependent quantities outside
the scope of these static contractual values. Later source work can define dated observations and
more detailed cash-flow, credit-rating and securitization terms when they are needed.

#### Coupon types

These named individuals of `kg:CouponType` identify the contractual coupon structure.

| Value | Meaning |
| --- | --- |
| `kg:FixedCoupon` | A fixed contractual coupon rate. |
| `kg:FloatingCoupon` | A coupon that adjusts based on the applicable contractual benchmark or formula. |
| `kg:ZeroCoupon` | Securities with no periodic interest coupon. |
| `kg:OtherCoupon` | Another or mixed coupon structure, such as a step-up coupon or conditional interest terms. |

Absence of the property indicates unknown coupon structure. OtherCoupon records a known structure
that falls outside the first three choices. The two cases have different meanings.

The [synthetic fixed-income example](../ttl/examples/synthetic-fixed-income.ttl) demonstrates a 60% sovereign
bond and 40% floating-rate corporate bond fund snapshot. It also shows an eligible bond for a bond
future, a settlement benchmark for a rate future, a swap reference rate and a credit-reference
obligation. These are invented examples to validate the vocabulary for future use. Data-source
selection and production ingestion for fixed-income instruments will be evaluated separately.


## 2. Holdings and weights

Formal vocabulary in [holdings.ttl](../ttl/holdings.ttl).

This is the part of the ontology used to understand how much of a fund is invested in particular
instruments and economic companies. Each provider report creates a dated snapshot. Each reported
row creates a holding line, with its own weight and resolution status.

```mermaid
flowchart TD
    S[Holding snapshot] -->|reportedFor| P[Fund portfolio]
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
| `kg:HoldingSnapshot` | A provider's holdings report for a given portfolio or share class, with retrieval and report dates. | A report dated January 30 |
| `kg:HoldingLine` | An individual row of the provider's report. It may represent a security, cash, FX or another holding. | Alphabet Class A reported at 3% |
| `kg:ResolutionStatus` | The type of the named statuses used to indicate whether a holding's canonical instrument identity was established. | Resolved |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:reportedFor` | HoldingSnapshot → FundPortfolio or FundShareClass | The scope actually covered by the provider's report. Required, exactly one. |
| `kg:inSnapshot` | HoldingLine → HoldingSnapshot | Connects a row to its report. Required, exactly one. |
| `kg:heldInstrument` | HoldingLine → FinancialInstrument | The canonical instrument identified for the row. Exactly one on resolved lines. |
| `kg:resolutionStatus` | HoldingLine → ResolutionStatus | The current outcome of instrument identity resolution. Required, exactly one. |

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
the original observations and can help establish canonical relationships later.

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

Separate legal identity from the economic company used to calculate investment concentration.
For example, Alphabet's Class A and Class C equity securities refer to one legal issuer, Alphabet
Inc., and one economic company, Alphabet. An investment fund and an ETC have their own legal
issuers.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:LegalEntity` | A juridical organization that can issue securities, manage funds or participate in accounting relationships. | Alphabet Inc., iShares III plc |
| `kg:EconomicCompany` | The business or evidenced corporate group that represents economic-company exposure. | Alphabet |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:issuedBy` | Security → LegalEntity | The legal entity that issues the security. |
| `kg:managedBy` | Fund → LegalEntity | The organization entrusted with fund management. |
| `kg:equityIn` | EquitySecurity → EconomicCompany | Links an equity security to the business represented for economic exposure. |
| `kg:legalEntityOf` | LegalEntity → EconomicCompany | Connects a legal entity to an economic-company grouping, where that grouping is supported by evidence. |
| `kg:accountingParent` | LegalEntity → LegalEntity | Identifies a direct accounting consolidating parent in the relevant source. |

Labels and identifiers are documented in [identity and evidence](#8-identity-and-evidence).
The core organization vocabulary uses them to attach company names, LEIs and CIKs.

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
| `kg:domiciledIn` | LegalEntity → Country | Legal domicile or incorporation jurisdiction expressed at country level. |
| `kg:headquarteredIn` | EconomicCompany → Country | Location of the company's headquarters. |
| `kg:operatesIn` | EconomicCompany → GeographicArea | Evidence of company operations in an area. |
| `kg:hasMemberCountry` | EconomicArea → Country | Membership in the specified economic-area composition. |
| `kg:revenueGeography` | EconomicCompany → GeographicArea | Identifies an area for which the company reports revenue. |

For example, iShares Physical Metals plc is domiciled in Ireland, which belongs to EA20. This path
allows a reader to find euro-area indicators as economic context. Quantified revenue exposure would
require a further reported quantity model. The current relationship describes the geography only.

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
| `kg:classifiedAs` | EconomicCompany → Industry | A sourced industry classification for the economic company. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:schemeVersion` | ClassificationScheme | Text | Version of the taxonomy, e.g. `Rev. 4`. Required. |
| `kg:classificationCode` | Industry | Text | Code within the taxonomy, e.g. `2610`. Required. |

The provider sector label on a holdings line can coexist with a sourced standardized industry
classification. The [source audit](source-audit.md#classification-and-economic-relationships)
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
| `kg:roleContext` | RelationshipAssertion | Text | Conditions or scope of a commodity use or role. Required on `producesCommodity`, `consumesCommodity` and `hasEconomicRole` assertions. For example, monetary gold held under the control of a monetary authority. |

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
    L[Legal issuer] -->|domiciledIn| US[United States]
    CPI[US CPI series] -->|geographicScope| US
    CPI -->|measuresConcept| I[Inflation]
    M[Cost-of-capital mechanism] -->|mechanismDriver| R[Policy rate concept]
    M -->|mechanismTarget| B[Financing-dependent businesses]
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
| `kg:mechanismDriver` | EconomicMechanism → Resource | The economic driver or condition in the hypothesis, e.g. policy rates. Exactly one IRI. |
| `kg:mechanismTarget` | EconomicMechanism → Resource | The subject potentially affected by the mechanism, e.g. financing-dependent businesses. Exactly one IRI. |

The driver and target can refer to an appropriate existing ontology node or other named resource.
The mechanism node carries the source, description and context; its edges identify the endpoints
of the hypothesis.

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
Use qualified claims to preserve any changes in assignment over time.

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:scheme` | Identifier → IdentifierScheme | Which identification system the code belongs to. Required, exactly one. |
| `kg:identifies` | Identifier → Resource | Assigns the identifier to the relevant instrument, listing, legal entity or other resource. The scheme determines the appropriate identity grain. |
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
FinancialInstrument, Security, Listing, lists, FundPortfolio, FundShareClass, FuturesContract
and ISIN. Fixed-income alignments additionally cover Bond, GovernmentBond, CorporateBond, MunicipalBond, InflationLinkedBond, CommercialPaper, MortgageBackedSecurity, BondFuture and InterestRateFuture. Those correspondences help maintain compatible terminology and ontology design.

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
  relationships, fixed-income fund exposures and rate and credit derivatives.
- [Synthetic holdings](../ttl/examples/synthetic-holdings.ttl) illustrates the report and line structure,
  including the 5% Alphabet example, unresolved weight and candidate matches.
- The [architecture and design overview](../README.md) explains the overall ontology, competency
  questions and process for validating extensions.
