# KG-1 source audit — 20 December 2026

Research for [KG-1](https://github.com/jpedropereira/Stakehold/issues/291), supporting the proposed
ontology version 0.1.0. Observations here are dated checks and candidate coverage, not guarantees
about a provider's future responses. All checks used public instrument identifiers and a fund's
published holdings export. No private portfolios, credentials, raw holdings dumps or full provider
responses are included in this repository.

## Instrument identity cases

### IWDA (fund, share class, listing)

The [provider product page](https://www.ishares.com/uk/professionals/en/products/251882/ishares-core-msci-world-ucits-etf)
identifies ISIN `IE00B4L5Y983`, fund base currency USD and the issuing company iShares III plc. It
lists IWDA in Amsterdam in EUR since 2009-10-13 and IWDA in London in USD since 2009-09-28, as well
as SWDA in London in GBP. The Amsterdam and London listings reference one share class with distinct price series and
quote currencies. The share-class ISIN identifies the instrument, the RIC identifies a scoped
listing, and the legal issuer has a different identity from the economic companies in the fund. Source lists SEDOL per listing, but those codes have third-party redistribution terms.

OpenFIGI `POST /v3/mapping` on 2026-12-20 returned:

| Input | Result |
| --- | --- |
| ISIN `IE00B4L5Y983`, MIC `XAMS`, EUR | One result, venue FIGI `BBG000P71QK5`, share-class FIGI `BBG001T5K109` |
| Same ISIN, MIC `XLON`, USD | Four results, one share-class FIGI `BBG001T5K109`. The `LN` result has FIGI `BBG000PH9DS6` |
| Bare ticker `IWDA` | 26 results across two different share-class FIGIs |

This supports the distinction between security and listing identity. Multiple venue FIGIs may
belong to one share class. A bare ticker can identify multiple share classes. The producer's listing
information distinguishes the named exchange trading line. Composite FIGIs group by market and
should not be used to merge individual listings. OpenFIGI supplies results, not an automatic
issuer identifier. [OpenFIGI API](https://www.openfigi.com/api/documentation),
[FIGI allocation rules](https://www.openfigi.com/assets/local/figi-allocation-rules.pdf).

### Alphabet (listed direct equity)

The [2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1652044/000165204426000018/goog-20251231.htm)
identifies GOOGL (Class A) and GOOG (Class C) traded on Nasdaq, one registrant, CIK `0001652044`,
and Delaware incorporation. Class C has different voting rights. Both are equity exposure to the
same business. OpenFIGI returned no match for either ISIN with MIC `XNAS`, whereas with `exchCode`
`US` both resolved to distinct share-class FIGIs. These results provide security-level evidence, while the filing establishes the actual exchange and listing. US composite results do not prove a specific
venue. The form also describes ticker history, demonstrating why ticker aliases need dates.

| Security | ISIN | Share-class FIGI (OpenFIGI) | GLEIF issuer LEI |
| --- | --- | --- | --- |
| Class A | `US02079K3059` | `BBG009S39JY5` | `5493006MHB84DD0ZWV18` |
| Class C | `US02079K1079` | `BBG009S3NB21` | `5493006MHB84DD0ZWV18` |

The issuer's legal identity is verified by the ISIN-to-LEI mappings and its filing. A single
Alphabet Inc. organization has both Company and LegalEntity types, allowing portfolio to sum
distinct securities' exposures and retain verified legal identifiers. SEC SIC 7370 is a
registrant-level classification from [EDGAR](https://www.sec.gov/edgar/browse/?CIK=CIK0001652044),
with scope specific to the SEC SIC scheme and the registrant.

### Gold ETC (security, issuer, commodity)

The [product page](https://www.ishares.com/uk/professionals/en/products/258441/ishares-physical-gold-etc-fund)
identifies London-listed `EGLN.L` in EUR and ISIN `IE00B4ND3602`. Its
[September 2026 KID](https://www.ishares.com/gls-download/literature/kiid/eu-priips-ishares-physical-gold-etc-ie00b4nd3602-en.pdf)
identifies the product as secured debt from iShares Physical Metals plc, linked to physical gold.
The debt issuer and gold underlying are distinct. Its legal domicile in Ireland does not constitute
Irish equity exposure, and EUR trading currency is independent of the product's USD reference
pricing. OpenFIGI returned 156 results for the ISIN with a single share-class FIGI
`BBG001V10RY3` and an ETP type. The legal instrument type is more specific than the generic
provider category, so document evidence must take precedence when the two differ. Existing
portfolio hard-coded ETC mappings provide interim consumer behavior until the product graph
can supply verified instrument facts.

### February 2027 gold future (dated contract)

OpenFIGI lookup `TICKER GCG7`, market sector `Comdty`, returned one result, `BBG01SHT7BV9`, a
physical commodity future described as February 2027, with null composite and share-class FIGI.
[CME's calendar](https://www.cmegroup.com/markets/metals/precious/gold/calendar) identifies the
individual `GCG27` contract and 24 February 2027 last trading day. Its
[contract specification](https://www.cmegroup.com/markets/metals/precious/gold/specs) establishes
product `GC`, physical gold and delivery terms. The [month codes](https://www.cmegroup.com/month-codes.html)
identify February as `G`. Model the commodity, root product and dated contract independently. A
continuous provider symbol such as `GC=F` represents a rolling price series, so it cannot identify
this particular contract. No quantitative futures contract terms or market prices are required in
KG-1's graph. Commercial reuse of CME data needs a source-specific rights decision.

## Holdings export and identity-resolution coverage

### Actual export checks

The public product page's `latest-holdings.csv` returned HTTP 400, and the existing Playwright
scraper failed to find its expected Download Holdings button on the changed page. The provider's
published document API (same family used by the existing scraper) successfully returned CSV for
both 16 and 17 December 2026 from the `get-fund-document` endpoint:

- Provider path `https://www.blackrock.com/varnish-api/uk-retail01-product-data/product-data/api/v1/get-fund-document`.
- Query parameters `appType=PRODUCT_PAGE`, `appSubType=ISHARES`, `targetSite=ishares-uk`,
  `locale=en_GB`, `portfolioId=251882`, `component=holdings`, `userType=institutional`,
  `asOfDate=20261217` (also `20261216` for the structural check).
- Both returned a preamble containing the provider holdings date and a 12-column table. The
  actual dates were 17 and 16 December, with 1,246 and 1,233 rows, respectively. Retrieval was
  20 December. No ISIN, SEDOL, CUSIP, FIGI or LEI column in either export.
- Columns were Ticker, Name, Sector, Asset Class, Market Value, Weight (%), Notional Value,
  Shares, Price, Location, Exchange and Market Currency. A raw ticker is not an immutable
  identifier. Market currency and reported location are provider metadata, not necessarily revenue
  geography or legal domicile. We did not retain any provider file in the repo.

The 17 December snapshot has 1,213 equities, 15 cash, 13 FX, four futures and one cash collateral
line. Reported weights sum to 99.95 percentage points (equity 99.65, others 0.30), with weights present on every row. Source weights remain unnormalized. Weight coverage uses the absolute sum of available
reported weights (identical to the signed sum here). Count coverage includes rows with missing
weight. Report both so a future snapshot with signed derivatives cannot hide unresolved weight
through cancellation. The report date is lost by today's parser, and the existing `as_of_date`
in `etf_holdings` is the scrape date. KG-5 must preserve both for new observations and leave
unavailable historical report dates absent. The document-link failure is a separate finding for
review of existing scraping behavior.

### Measured coverage, 17 December snapshot

The repeatable [audit utility](../scripts/audit_iwda.py) queried all eligible equity lines with the raw ticker,
venue (explicit ISO MIC or US composite fallback for Nasdaq), price currency, and `Equity` sector.
The venue mapping was compared against OpenFIGI's accepted MIC code list. The London GBP case
required `GBp`, as demonstrated by SHEL. A total of 1,211 unique jobs were submitted in batches of
10, respecting keyless API rate-limit headers. No person data, holding weights or fund name was
sent. Duplicate request keys are counted per holding line, not per API job. No retries or errors
are counted as matches. Unique candidates require a single non-null share-class FIGI across the
response. The stricter overlap check also requires exact ticker and name agreement after stripping
punctuation and case. This is evidence for review, not a rule that guarantees identity.

| Mapping outcome | Equity lines | Reported weight (percentage points) |
| --- | ---: | ---: |
| One share-class candidate with strict name/ticker agreement | 283 | 23.88 |
| One share-class candidate, but other name/ticker result | 824 | 71.96 |
| No match | 104 | 3.80 |
| Ambiguous share-class candidates | 1 | 0.01 |
| Unmapped exchange or missing scope | 1 | 0.00 |
| **Total equity** | **1,213** | **99.65** |
| Non-equity, intentionally outside this equity-resolution procedure | 33 | 0.30 |
| **All holdings** | **1,246** | **99.95** |

A single share-class candidate was available for **1,107 / 1,213 equities (91.26% of equity
lines, 96.18% of equity weight, 88.84% of all lines, 95.89% of all reported weight)**. Strict
name/ticker agreement covers 23.33% of equity lines and 23.96% of equity weight. The remaining
unique candidates need review of name variants, provider ticker spelling and security-type
semantics.

**Correction, 31 December 2026.** The table was produced before a fix to the audit utility.
The utility counted a null share-class FIGI as a second candidate, so a response with one real
FIGI and one null was reported as ambiguous. It also let a null-FIGI candidate supply the
name and ticker agreement. The cached responses were not kept, so the table was not recomputed.
The first error could only move lines into "ambiguous", and the table has one ambiguous line,
so unique coverage is at most one line and 0.01 percentage points higher than shown. The second
error could only add lines to the strict-agreement row that don't belong there. That row is
therefore at most 23.89 points (its 23.88 plus the one ambiguous line), and may be lower, until
the audit is rerun.

Even the stricter group must be checked before being automatically promoted into
canonical identity edges. No-match, ambiguous and unqueried rows stay visible. A deliberate bad
identifier returned a no-match warning. `TICKER EQT` unscoped gave 33 results across four
share-class FIGIs (including US and Swedish companies). This confirms that taking the first
response or normalizing issuer names globally is unsafe.

**Legal issuer coverage:** the two manually verified Alphabet rows represent 2 / 1,213 equities
(0.16% of equity lines, 3.48% of equity weight, 3.47 percentage points of total). This is a
verified lower bound, not an estimate of potential issuer coverage. All other 1,211 equity lines
remain unverified at legal-issuer grain in this audit. The provider export lacks ISIN. OpenFIGI mapping responses do not expose an ISIN for these ticker lookups, and GLEIF ISIN-to-LEI mapping
cannot directly consume FIGIs. The SEC's public bulk ticker/CIK/exchange file was a promising
additional source but the direct request returned HTTP 403. The source registry can be investigated
in KG-4. Use it as candidate evidence alongside filings, consistent with the SEC's stated coverage limitations.
[SEC access documentation](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).

GLEIF `GET /api/v1/lei-records?filter[isin]=…` returned one identical LEI for each Alphabet ISIN
and zero results for `IE00B4L5Y983` and `IE00B4ND3602`. Name search `Alphabet Inc.` returned five
records, only one of which exactly matched the legal name. Searches for iShares III plc and
iShares Physical Metals plc yielded subfund/product-name-related records, without an exact legal
issuer match in the returned records. Do not assign those related LEIs to the issuing companies.
The product documents establish named legal issuers even when no LEI is confirmed. GLEIF Level 2
relations are accounting consolidation evidence, not an exhaustive map of economic control. Use
actual GLEIF mapping files and direct legal evidence where available, and retain missing identifiers.
[GLEIF API](https://www.gleif.org/en/lei-data/gleif-api/),
[GLEIF access and ISIN-to-LEI mapping](https://www.gleif.org/en/lei-data/access-and-use-lei-data/).

To reproduce the coverage on an authorized local export, use a private path for the CSV and cache.
Use `--resolve` to call OpenFIGI and omit it to recompute from a previous cache.
The output contains aggregate counts and weights only.

```bash
uv run --frozen --all-extras python services/data-store/ontology/scripts/audit_iwda.py /tmp/iShares-holdings.csv --cache /tmp/iwda-figi-cache.json --resolve
```

## Classification and economic relationships

| Classification | Fit and decision |
| --- | --- |
| Provider sector labels | Useful for continuity with current portfolio look-through. Preserve source, label, date and provider scheme knowledge. Establish the scheme from source evidence. |
| [GICS](https://www.msci.com/indexes/index-resources/gics) | Investor-oriented four-level scheme with principal activity assignment. Company classifications are proprietary and require rights for the selected use. Obtain source evidence for more specific industry codes. |
| [ISIC](https://unstats.un.org/unsd/econstats/classifications/isic) | Public statistical classification by economic activity, suitable for sourced commodity-producing/consuming industries. Use versioned activity codes. Rev. 4 provides the example and Rev. 5 requires a reviewed crosswalk. Company assignments require separate evidence. |
| [SEC SIC](https://www.sec.gov/edgar/browse/?CIK=CIK0001652044) | Public registrant classifier, useful for initial US coverage. Documented provenance, with scope limited to this taxonomy and its registrants. |

Use a scheme and version on each classification, preserve the provider's sector on holdings,
and add only reviewed crosswalks. Do not choose an invented universal sector hierarchy or assign
ISIC based solely on a name. For initial graph ingestion retain current provider sectors and use
supplied SEC SIC assignments for verified US issuers. Start with ISIC Rev. 4 for the sample
commodity paths using published codes 2610 (electronics) and 2420 (precious metal production and
refining). Assess source permissions before loading a full
classification dataset. [ISIC code 261](https://unstats.un.org/unsd/classifications/Econ/Structure/Detail/en/27/261).

USGS's [2026 Gold commodity summary](https://pubs.usgs.gov/periodicals/mcs2026/mcs2026-gold.pdf)
describes gold mining and industrial applications, including electronics, jewelry and other uses.
An industry-to-commodity consumption assertion can cite an observed category and an explicit
classification crosswalk. It supports interpreting potential input exposure, while no individual
company's gold consumption is asserted. The IMF's [BPM7 chapter 6](https://www.imf.org/-/media/files/data/statistics/bpm6/draft-bpm7-wcv.pdf)
sets conditions for monetary gold as a reserve asset held under monetary-authority control. This
supports a *qualified* reserve role rather than claiming that any gold investment is an official
reserve. The ECB's [cost-of-capital discussion](https://www.ecb.europa.eu/press/key/date/2023/html/ecb.sp230712~d950906f00.en.html)
provides source evidence for a qualitative rate-to-investment hypothesis with uncertain
pass-through, magnitude and timing. None of these links supplies measured portfolio sensitivity.

For macroeconomic context, seed graph series references from the [existing catalogue](../../config/macro_series.yaml.example).
The [read API](../../docs/read-api.md) uses `(source, indicator_code, region)` and serves a measure,
frequency and unit. FRED [CPIAUCSL](https://fred.stlouisfed.org/series/CPIAUCSL) represents US CPI, from which Stakehold calculates YoY inflation. `eurostat/prc_hicp_manr?region=EA` fixes `geo=EA20`, `unit=RCH_A`,
`coicop=CP00`. The region alias `EA` must link to the fixed 20-country composition and not the
new 21-country composition from 2026. A future change to filters needs a new series code. See
[Eurostat geography definitions](https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Tutorial%3ACountry_codes_and_protocol_order).
Both series link to their measured area. The fixed EA20 composition includes Ireland, as confirmed by [Eurostat's euro-area membership glossary](https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Glossary%3AEuro_area_enlargements). Macro series are found through exposure
geography (a holding line's reported country, or a company's operations or revenue geography),
never through legal domicile: the gold ETC's Irish issuer does not make the ETC a euro-area
exposure. Even exposure geography is context, not a claim about a company's revenue, currency or
rate sensitivity. Observation dates are period starts. The current macro store restates values and retains no vintage history.

## FIBO alignment decisions

Reviewed selected terms against the [FIBO 2026Q3 release directory](https://spec.edmcouncil.org/fibo/ontology/master/2026Q3/).
FIBO's MIT-licensed definitions are useful as reference concepts. The graph requires a small
implementation-neutral ontology that can be validated locally and mapped to Neo4j in KG-2.
The mapping file contains annotations, so no remote imports or broad FIBO cardinality/inference
requirements enter Stakehold's validation contract.

| Stakehold concepts | Reference and rationale |
| --- | --- |
| FinancialInstrument, Security, FuturesContract | FIBO FinancialInstruments `FinancialInstrument`, `Security`, `Future` share the core instrument/contract distinction. Commodity futures are a specific future under FIBO CommoditiesContracts. |
| Listing, lists | FIBO SecuritiesListings `Listing`, `lists` provide explicit venue context and FIBO's richer legal and offering semantics. |
| FundShareClass | FIBO CollectiveInvestmentVehicles `FundShareClassUnit` provides a conceptual crosswalk to Stakehold's class identity. Its FundPortfolio concept was also reviewed. Stakehold reports reference the fund or share class directly. |
| ISIN scheme | FIBO SecuritiesIdentification `InternationalSecuritiesIdentificationNumber` is a conceptual alignment of the scheme to an identifier class. |
| Organization, LegalEntity, Company | FIBO financial-instrument `Issuer` is a role. Stakehold's `issuedBy` points to the underlying legal party, while `equityIn` points to the business for exposure aggregation. One organization can fill both roles. |
| Evidence, snapshots, classification, economic mechanisms | Use local vocabulary and PROV-O. Evidence date qualification and provider-specific resolution gaps are specific to this application. No need to import the FIBO dependency tree. |

## Terms and use boundaries

These are source-specific findings for subsequent ingestion and access design, not a license grant.
The small research graph cites factual examples and contains no copied holdings table, SEDOL list,
market-data stream, proprietary taxonomy or source text corpus. Review rights for actual deployed
storage, display, redistribution and external model input independently. Rights for a new use require their own source-specific assessment. Evidence metadata and provider text
are untrusted input. Pedro will receive bounded typed factual paths and qualified uncertainty from
the approved graph, subject to source terms and the existing agent consent and data-use boundaries.

| Source / terms reviewed | Storage, display and model-use finding |
| --- | --- |
| [iShares professional site terms](https://www.ishares.com/uk/professionals/en/compliance/terms-and-conditions) | Personal/internal usage and significant restrictions on copying, commercial usage, derivative works and redistribution, including separately licensed SEDOL. No inference of commercial data rights or model processing permission from CSV availability. Keep the internal-audit export outside Git and confirm rights before production graph publication/display or external model transfer. |
| [OpenFIGI terms](https://www.openfigi.com/docs/terms-of-service) and [FAQ](https://www.openfigi.com/about/faq) | MIT-licensed FIGI identifiers and associated open symbology metadata may be stored and shared under the license. Keep notices/source attribution, respect rate limits, and send only inputs one is authorized to submit. Use open identifiers and metadata in typed reads, not proprietary third-party content sourced elsewhere. |
| [GLEIF terms](https://www.gleif.org/media/pages/organizational-identity/become-an-lei-issuer/required-documents/22362a2980-1774607140/2023-07-19_ma-appendix-09a-terms-of-use-gleif-1.3final.pdf) | Public LEI data available under CC0, supporting storage, display and reuse of legal-entity data. Use minimal organization facts in model input, retain mapping source and validity dates. |
| [SEC EDGAR FAQ](https://www.sec.gov/about/webmaster-frequently-asked-questions) | Public government and filing content freely accessible and reusable per SEC FAQ. Follow fair-access limits and use sourced corporate facts, identifiers and selected classification metadata. No broad document corpus needed for model tools. |
| [GICS service terms](https://www.msci.com/documents/1296102/33489517/Analytics%2BOnline%2BServices%2BSupplement%2B-%2Bas%2Bof%2BApril%2B15%2B2025.pdf), [ISIC](https://unstats.un.org/unsd/econstats/classifications/isic), [UNdata conditions](https://data.un.org/Host.aspx?Content=UNdataUse) | GICS assignments and scheme data have licensing restrictions requiring review for commercial, display and model use. Public ISIC structure is suitable for attributed individual activity codes and research crosswalks. Confirm applicable bulk and redistribution conditions before copying classifications or sending taxonomy text to models. |
| [CME website data terms](https://www.cmegroup.com/trading/market-data-explanation-disclaimer.html) | Restrictions on market-data collection, modification, redistribution and text/data mining. Consult public contracts for research facts and obtain appropriate rights for production ingest or model use of CME data. No market data or contract table copied into fixtures. |
| [USGS copyright FAQ](https://www.usgs.gov/faqs/are-usgs-reportspublications-copyrighted) | USGS-authored research generally public domain in the US. Credit the source and check identified third-party material. Sourced, paraphrased facts appropriate for graph/read use, subject to source-specific exceptions and jurisdiction. |
| [IMF copyright and usage terms](https://www.imf.org/en/about/copyright-and-terms) | Allows limited noncommercial research uses with attribution. Different conditions apply to statistical datasets and systematic/commercial reuse. Model training expressly requires permission. Keep the small sourced paraphrase and confirm relevant rights for commercial storage/display or transfer of IMF source content to a model. |
| [FRED terms](https://fred.stlouisfed.org/legal/terms/) | Attribute FRED and underlying source. Third-party copyright varies by series. Check series notes before redistribution/processing. Store graph series identity and scope rather than copying time series or metadata descriptions wholesale. |
| [Eurostat reuse policy](https://ec.europa.eu/eurostat/help/copyright-notice) | Attributed statistical data/metadata reuse generally allowed, with exceptions for third-party content and use of marks. Indicate modifications. Suitable for typed scope facts. Verify dataset-specific terms for external model input. |
| [ECB reuse policy](https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/usage_policy.en.html) | Public ESCB statistics generally reusable with attribution and conditions on alteration and third-party data. The example uses a paraphrased research interpretation, not a statistical feed. Check document-specific rights for publishing/reusing source text or model transfer. |
| Index providers (MSCI for IWDA's benchmark) | An index's name, cited from the fund's own product page, is a fact the graph can store and display. Index constituents, weights, country and sector classifications are the provider's licensed data. The graph links a fund to its index and takes holdings from the fund's own export, never from the index. |
| [FIBO license and ontology guide](https://github.com/edmcouncil/fibo/blob/master/ONTOLOGY_GUIDE.md) | MIT-licensed ontology, reusable with copyright/license notices for copied material. Current alignment annotations link to concepts in a pinned reference release. |

## Recommended first implementation slice

1. KG-2 maps the core ontology and qualified assertions to Neo4j labels, relations, constraints and
   validity rules. Agree canonical IDs, scoped identifiers, conflict handling and snapshot
   publication with the owner before database implementation.
2. KG-4 starts with sourced IWDA Amsterdam/London share-class equivalence and named legal issuer,
   Alphabet equity classes pointing to one company with verified LEI and CIK, and the gold ETC
   legal structure. Keep
   unknown LEIs and ambiguous candidates. An industry assignment is specific to its scheme version.
3. KG-5 adds IWDA snapshot records scoped directly to the fund or share class, preserving provider
   report and retrieval dates separately. Preserve provider classifications on the holding lines.
   The 96.18% unique-candidate equity-weight result suggests broad potential, but production
   auto-acceptance requires validation and issuer reconciliation. Report both security and issuer
   coverage with unresolved holdings explicit and issuer identity based on evidence.
4. KG-6 publishes gold ETC and dated gold-future examples and qualified commodity usage/reserve roles.
   KG-7 maps the US and EA20 indicator series references. Keep time-series data in PostgreSQL.
5. KG-8/9/10 expose bounded paths with evidence and date/status through data-store, portfolio and
   Pedro. Portfolio calculates weighted user exposures and overlap. Qualitative economic paths
   are explanatory context and must not be added as quantitative weights.

### Open decisions for KG-2

These are left to the KG-2 schema proposal and its approval. KG-1 records them so they are decided
deliberately.

- **Which predicates need full assertion nodes.** In 0.1.0 every edge marked `kg:requiresAssertion`
  has a separate assertion node. Neo4j can't point a node at a relationship, so each predicate needs
  one of two mappings:
  - Evidence, status and dates as properties of the relationship. This is enough for a single
    accepted claim.
  - A separate assertion node. This is needed where candidates, disputes or several dated claims
    must sit side by side: `heldInstrument`, `identifies`, `equityIn`, `issuedBy`,
    `classifiedAs` and `correspondsToIndustry`.

  Fairly stable facts such as `onVenue`, `tradingCurrency`, `hasMemberCountry` and
  `broaderIndustry` are candidates for the lighter mapping.
- **How a direct stock's country is chosen** when several fund lines on the same company report
  different countries, or different snapshot dates.
- **Where crosswalks come from.** Reviewed published concordances, or hand review per pair, and
  how their partial matches are shown to readers.

Confidence is high for the instrument-grain distinctions and the measured candidate coverage on
this snapshot, moderate for cross-provider matching at scale, and limited for global issuer
coverage until an additional validated identity source is available. The next design should favour
qualified relationships and conservative resolution, accepting partial coverage as explicit data.

## Fixed-income vocabulary — 21 December 2026

The core includes basic bonds, money-market securities, fixed-income funds, sovereign issuers and
common debt terms, with a synthetic fixture. Detailed contract terms, specialized securities and
derivatives were drafted as an optional module. On 23 December 2026 that module, and the
corporate-structure module, were moved out of 0.1.0 because none of the ontology's questions needs
them. They are kept on the
[`kg-ontology-extensions`](https://github.com/jpedropereira/Stakehold/tree/kg-ontology-extensions/services/data-store/ontology/ttl/extensions)
branch. The measured IWDA audit and its source coverage remain specific to the equity
snapshot. The following references establish the conceptual distinctions for later fixed-income
source investigation.

- [Investor.gov's bonds FAQ](https://www.investor.gov/introduction-investing/investing-basics/investment-products/bonds-or-fixed-income-products/bonds)
  and [corporate bond guide](https://www.investor.gov/introduction-investing/investing-basics/investment-products/bonds-or-fixed-income-products)
  distinguish issuers, principal, maturity and different coupon structures. Keep static contractual
  rates and nominal terms distinct from observed yield or coupon resets.
- [TreasuryDirect](https://www.treasurydirect.gov/marketable-securities/) distinguishes treasury
  bills, notes, bonds, inflation-linked debt and floating-rate notes. The vocabulary uses Bond as
  the general bond/note class and TreasuryBill as a short-term MoneyMarketSecurity, with specific
  coupon and index relationships describing the respective contractual terms.
- [Investor.gov's bond-fund guide](https://www.investor.gov/introduction-investing/investing-basics/glossary/bond-funds-and-income-funds)
  describes both mutual fund and ETF forms of pooled bond investment. Portfolio can reuse its
  fund/share-class/listing and dated holding-line model for bond exposures. The issuer path provides
  creditor exposure context through legal entity or sovereign identity.
- [Investor.gov's mortgage-backed security glossary](https://www.investor.gov/introduction-investing/investing-basics/glossary/mortgage-backed-securities-and-collateralized)
  describes mortgage-backed debt cash flows. The vocabulary distinguishes securitized debt from
  ordinary bonds, leaving pool collateral, tranche terms and waterfall models for later source work.
- [CME Treasury futures](https://www.cmegroup.com/trading/interest-rates/basics-of-us-treasury-futures.html)
  and [short-term rate futures](https://www.cmegroup.com/education/courses/understanding-stir-futures/introduction-to-stir-futures)
  distinguish physical deliverability of eligible bonds and rate-benchmark referencing. The
  ontology includes both paths. Delivery eligibility is qualified for the applicable contract and
  date rather than a holding weight. [BIS CDS definitions](https://data.bis.org/help/glossary?item=Credit+default+swaps)
  support credit reference entity and obligation concepts. Rate swap and CDS legs, schedules,
  pricing and risk measures require additional modeling and evidence when those products are ingested.

The core FIBO mappings for Bond, GovernmentBond and CorporateBond were checked against the
2026Q3 Bonds release. The drafted module's further mappings (TradedShortTermDebt,
MortgageBackedSecurities, FuturesAndForwards) are on the branch with it. Use the
[core fixed-income module](../ttl/fixed-income.ttl) and its
[synthetic example](../ttl/examples/synthetic-fixed-income.ttl) for common instrument semantics.
A future ingestion task must test source-level bond identifiers, terms, dates, currency,
structured debt and issuer mapping coverage, and establish applicable data rights. No additional
licensed datasets or live instrument observations were retrieved for this work.
