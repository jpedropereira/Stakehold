# Optional ontology extensions

**Version 0.1.0**

The [core vocabulary](reference.md) supports the first portfolio look-through questions.
These additional concepts are available for product-specific and corporate-structure queries.
Each module can be loaded independently alongside the core vocabulary and shapes.

| Module | Vocabulary | Validation | Example |
| --- | --- | --- | --- |
| Corporate structure | [Turtle](../ttl/extensions/corporate-structure.ttl) | [SHACL](../ttl/extensions/shapes/corporate-structure.ttl) | [Synthetic corporate structure](../ttl/extensions/examples/synthetic-corporate-structure.ttl) |
| Fixed-income contracts | [Turtle](../ttl/extensions/fixed-income.ttl) | [SHACL](../ttl/extensions/shapes/fixed-income.ttl) | [Synthetic fixed income](../ttl/extensions/examples/synthetic-fixed-income.ttl) |

The examples build on the core example graphs. The optional fixed-income module also has
[FIBO crosswalks](../ttl/extensions/alignments.ttl). All sourced factual edges require accepted
qualified assertions using the core evidence vocabulary.

## Corporate structure

Use one organization identity for each real organization. A company can also be the legal
entity that issues its shares. Distinct nodes are appropriate when evidence describes genuinely
different organizations or a separately identified business group. For example, a depositary
receipt can have an intermediary as its legal issuer and another company as its equity exposure.

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:CorporateGroup` | A separately evidenced economic group of organizations, a type of Company. | A group containing several legal entities |

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:memberOfGroup` | LegalEntity → CorporateGroup | Identifies a legal entity belonging to a distinct evidenced economic group. |
| `kg:accountingParent` | LegalEntity → LegalEntity | Identifies the direct accounting consolidating parent in the relevant source. |
| `kg:managedBy` | Fund → LegalEntity | Identifies the organization entrusted with fund management. |

```mermaid
flowchart LR
    R[Example depositary receipt] -->|issuedBy| D[Example intermediary]
    R -->|equityIn| C[Example company]
    C -->|memberOfGroup| G[Example corporate group]
```

All names in this example are synthetic. Portfolio can use the underlying company to aggregate
equity exposure. The issuer path provides legal context for the instrument. Group membership
supports additional aggregation when the question and evidence justify it.

## Fixed-income contracts

These definitions extend the core DebtSecurity, Bond, MoneyMarketSecurity, Derivative and
FuturesContract classes with contractual details. Refer to the
[source audit](source-audit.md#fixed-income-vocabulary-extension--21-december-2026) for the
financial references and source limitations.

### Node types

| Class | Meaning | Example |
| --- | --- | --- |
| `kg:SovereignBond` | A GovernmentBond issued by a central government or its authorized sovereign issuer. | Government treasury bond |
| `kg:MunicipalBond` | A GovernmentBond issued by a local or regional government authority. | A municipal revenue bond |
| `kg:SupranationalBond` | A Bond issued by a supranational institution. | A development bank bond |
| `kg:InflationLinkedBond` | A Bond with principal or interest adjusted using an inflation index. Can also be classified as a SovereignBond or another issuer-based type. | TIPS |
| `kg:TreasuryBill` | A MoneyMarketSecurity issued as a short-term sovereign treasury obligation. | A six-month T-bill |
| `kg:CommercialPaper` | A MoneyMarketSecurity issued for short-term financing. | A 90-day corporate note |
| `kg:AssetBackedSecurity` | A DebtSecurity with cash flows supported by a pool of financial assets. | A security backed by auto loans |
| `kg:MortgageBackedSecurity` | A mortgage-backed type of AssetBackedSecurity. | A security backed by a mortgage pool |
| `kg:BondFuture` | A FuturesContract referencing debt securities. | A government-bond futures contract |
| `kg:InterestRateFuture` | A FuturesContract directly referencing an interest rate benchmark. | A dated SOFR futures contract |
| `kg:InterestRateSwap` | A Derivative exchanging interest payment streams. | A fixed-versus-floating rate swap |
| `kg:CreditDefaultSwap` | A Derivative transferring specified credit-event risk of a reference entity or obligation. | Single-name corporate CDS |
| `kg:ReferenceIndex` | A specified index or benchmark used in financial terms. | A contractual inflation index or reference rate |
| `kg:InterestRateBenchmark` | A ReferenceIndex defining a reference interest rate. | SOFR |
| `kg:InflationIndex` | A ReferenceIndex defining a price or inflation index. | The CPI-U index used in US TIPS terms |
| `kg:CouponType` | The type of named values identifying a debt security's coupon structure. | FixedCoupon |

### Relationships

| Property | From → To | Meaning |
| --- | --- | --- |
| `kg:guaranteedBy` | DebtSecurity → LegalEntity | A legal entity undertaking an evidenced contractual guarantee. |
| `kg:couponType` | DebtSecurity → CouponType | The contractual coupon structure when known. Optional, at most one. |
| `kg:couponBenchmark` | DebtSecurity → ReferenceIndex | Index or benchmark used to determine coupon payments. |
| `kg:principalIndex` | DebtSecurity → ReferenceIndex | Index used to adjust contractual principal, e.g. inflation-linked principal. |
| `kg:eligibleDeliverable` | BondFuture → Bond | A particular bond eligible for delivery according to the contract terms. Membership may change and is qualified by evidence and dates. |
| `kg:settlementBenchmark` | InterestRateFuture → InterestRateBenchmark | Interest rate benchmark used for settlement of the dated futures contract. |
| `kg:swapReferenceRate` | InterestRateSwap → InterestRateBenchmark | A benchmark referenced by an interest payment stream under the swap. |
| `kg:creditReferenceEntity` | CreditDefaultSwap → LegalEntity | The legal entity whose credit event is referenced by the contract. |
| `kg:creditReferenceObligation` | CreditDefaultSwap → DebtSecurity | A particular debt obligation referenced by the contract. |

### Literal properties

| Property | On node | Value type | Meaning and example |
| --- | --- | --- | --- |
| `kg:faceAmount` | DebtSecurity | Decimal | Nominal principal per specified security unit in its denomination currency, e.g. 1,000 EUR. Requires denomination when present. |
| `kg:fixedCouponRatePercent` | DebtSecurity | Decimal | Annual contractual static coupon rate in percentage points, e.g. `3.5` for a 3.5% fixed coupon. A known zero coupon has value `0.0`. |
| `kg:couponSpreadBasisPoints` | DebtSecurity | Decimal | Signed contractual margin over an applicable benchmark, e.g. `120.0` means 1.20 percentage points above the benchmark. |
| `kg:couponPaymentsPerYear` | DebtSecurity | Positive integer | Number of scheduled payments in a year for a regular coupon schedule, e.g. `2` for semiannual coupons. |

### Coupon types

These named individuals of `kg:CouponType` identify the contractual coupon structure.

| Value | Meaning |
| --- | --- |
| `kg:FixedCoupon` | A fixed contractual coupon rate. |
| `kg:FloatingCoupon` | A coupon that adjusts based on the applicable contractual benchmark or formula. |
| `kg:ZeroCoupon` | Securities with no periodic interest coupon. |
| `kg:OtherCoupon` | Another or mixed coupon structure, such as a step-up coupon or conditional interest terms. |

Absence of the property indicates unknown coupon structure. OtherCoupon records a known structure
that falls outside the first three choices. The two cases have different meanings.

Contract terms are optional when unknown. A nominal face amount must be positive and requires
a denomination currency. A supplied fixed coupon rate must be compatible with the specified
coupon type, and an explicit zero coupon rate must be zero. Market yield, duration and
floating-rate resets require dated observations. A bond future's eligible delivery set describes
contractual eligibility without implying a holding allocation.

The [extended synthetic fixture](../ttl/extensions/examples/synthetic-fixed-income.ttl) adds
coupon terms to the core bond examples and shows eligible bond delivery, rate-future settlement
benchmarks, a rate swap and a credit-reference obligation. All instances are invented for
validation. Future ingestion will require appropriate source selection and evidence.
