# Knowledge graph schema (Neo4j)

**Status: approved by the owner on 1 January 2027** (KG-2,
[#292](https://github.com/jpedropereira/Stakehold/issues/292)). KG-3 created
the Neo4j constraints and indexes (`data-store graph init`). The Postgres tables and the data come
with KG-4, KG-5 and KG-7. The approval includes the
amendments made after review of [#384](https://github.com/jpedropereira/Stakehold/pull/384),
confirmed on 1 January 2027. A change to this schema needs a new approval.

It maps [ontology 0.1.0](../ontology/README.md) to Neo4j and to the Postgres tables behind it.

[`mapping.yaml`](../ontology/neo4j/mapping.yaml) is the exact, machine-readable version: every
label, relationship, property, type and constraint. This document explains the reasons.
`tests/unit/test_graph_mapping.py` checks the mapping against the ontology and its SHACL shapes.

## What was approved

1. Postgres is the system of record, and Neo4j is a projection that can be rebuilt from it.
2. Eleven new Postgres tables ([below](#postgres-tables)), created by KG-4, KG-5 and KG-7.
3. The Neo4j labels, relationships, keys and indexes ([below](#neo4j-model)).
4. Two ways of storing a sourced claim: as a node, or on the edge ([below](#sourced-claims)).
5. One published snapshot per fund and report date, the newest scrape winning
   ([below](#choosing-the-published-scrape)).
6. Answers to the questions KG-1 left open ([below](#questions-left-open-by-kg-1)).

## Ownership

```mermaid
flowchart LR
    P[Provider files and APIs] --> H[(Postgres: etf_holdings)]
    P --> K[(Postgres: kg_* tables)]
    R[Owner's reviews] --> K
    H --> V[Resolver]
    K --> V
    V -->|line claims| K
    H --> U[Publisher]
    K --> U
    U --> N[(Neo4j)]
    N --> A[Graph read API, KG-8]
    H --> E[Existing read API]
```

Postgres holds everything that can't be recomputed: source rows, identities, claims, evidence and
review decisions. The publisher is Neo4j's only writer. **Losing Neo4j means republishing, not
restoring a backup**, and nobody corrects a fact by editing the graph, because the next publication
would undo it.

The alternative was to keep curated facts only in Neo4j. That needs fewer tables, but reviews would
live in one unreplayable place, and the service would have two databases to back up consistently.

The schema assumes **Neo4j Community**, which has uniqueness constraints and indexes. Property
existence, property type and key constraints are [Enterprise
only](https://neo4j.com/docs/cypher-manual/current/constraints/), so the publisher checks those
([Validation](#validation)).

## Identity

**Things with no universal code get a `uid`**: a UUIDv7 minted once in `kg_entities`. This covers
instruments, listings, funds, organizations, indexes and commodities. It is never derived from an
ISIN or ticker, because those are reassigned and can turn out to be wrong. Correcting an identifier
then changes one claim, not the identity of the entity.

**Standard vocabulary uses its published code**, so the same country can't be created twice:

| Label | Key |
| --- | --- |
| `TradingVenue` | `mic` |
| `Currency` | `code` (ISO 4217) |
| `GeographicArea` | `code`: ISO 3166 alpha-2 for a country. An economic area uses a code naming its exact composition (`EA20`, `EA21`), never two letters |
| `ClassificationScheme` | `schemeCode`, `schemeVersion` |
| `Industry` | `schemeCode`, `schemeVersion`, `classificationCode` |
| `MacroIndicatorSeries` | `dataProvider`, `indicatorCode`, `providerRegion`: the macro store's own key |
| `Identifier` | `scheme`, `identifierScope`, `identifierValue` |

Currencies are major units. A London listing quoted in pence links to `GBP`, and the pence stay in
the price tables.

**Identifiers and names are nodes that point at an entity.** An `Identifier` identifies at most one
entity at a time. A `NameAlias` may be a candidate for several, and a name is never a key.

**Merging duplicates:** when two entities prove to be the same, one row gets `merged_into_uid`. Its
claims move to the survivor and affected snapshots are republished. Nothing is deleted from
Postgres.

## Neo4j model

### Labels

A node carries its own label and its ancestors', so a query can ask at any level: Alphabet Class A
is `:FinancialInstrument:Security:EquitySecurity`. Alphabet Inc. is
`:Organization:Company:LegalEntity`, one node in both roles.

| Key label | More specific labels |
| --- | --- |
| `FinancialInstrument` | `Security` (`EquitySecurity`, `FundShareClass`, `ExchangeTradedCommodity`, `DebtSecurity`), `Derivative` (`FuturesContract`) |
| (under `DebtSecurity`) | `Bond` (`GovernmentBond`, `CorporateBond`), `MoneyMarketSecurity` |
| `Organization` | `Company`, `LegalEntity` (`SovereignIssuer`) |
| `Fund` | `BondFund`, `MoneyMarketFund` |
| `GeographicArea` | `Country`, `EconomicArea` |
| No subclasses | `Listing`, `TradingVenue`, `Currency`, `Index`, `FuturesProduct`, `Industry`, `ClassificationScheme`, `Commodity`, `EconomicRole`, `IndicatorConcept`, `MacroIndicatorSeries`, `EconomicMechanism`, `HoldingSnapshot`, `HoldingLine`, `Identifier`, `NameAlias`, `Evidence`, `Assertion` |
| Not in the ontology | `Publication`: what was published, and when |

`Assertion` is the ontology's `RelationshipAssertion`. Statuses and identifier schemes are string
properties, because nothing else is ever attached to them.

### Relationships

| Group | Types | Stored as |
| --- | --- | --- |
| Identity | `IDENTIFIES`, `ALIAS_OF` | claim node |
| Ownership and issuance | `EQUITY_IN`, `ISSUED_BY` | claim node |
| Held instrument | `HELD_INSTRUMENT` | claim node |
| Classification | `CLASSIFIED_AS`, `CORRESPONDS_TO_INDUSTRY` | claim node |
| Listings | `LISTS`, `ON_VENUE`, `TRADING_CURRENCY` | edge |
| Funds and instruments | `SHARE_CLASS_OF`, `BASE_CURRENCY`, `HEDGED_TO_CURRENCY`, `REFERENCE_CURRENCY`, `DENOMINATED_IN`, `TRACKS_INDEX`, `UNDERLYING_INDEX`, `UNDERLYING_COMMODITY`, `CONTRACT_OF` | edge |
| Industries and commodities | `BROADER_INDUSTRY`, `PRODUCES_COMMODITY`, `CONSUMES_COMMODITY`, `HAS_ECONOMIC_ROLE` | edge |
| Geography and macro | `DOMICILED_IN`, `HEADQUARTERED_IN`, `OPERATES_IN`, `REVENUE_GEOGRAPHY`, `HAS_MEMBER_COUNTRY`, `REPRESENTS_SOVEREIGN`, `GEOGRAPHIC_SCOPE`, `MEASURES_CONCEPT` | edge |
| What the provider reported | `REPORTED_COUNTRY`, `REPORTED_INDUSTRY`, `REPORTED_MARKET_CURRENCY` | edge |
| Structure, not claims | `IN_SNAPSHOT`, `REPORTED_FOR`, `IN_SCHEME`, `DRIVEN_BY`, `MAY_AFFECT` | plain edge |
| Claims and evidence | `SUBJECT`, `OBJECT`, `DERIVED_FROM` | plain edge |

`DRIVEN_BY` and `MAY_AFFECT` link an `EconomicMechanism` to its driver and target. They are
hypotheses, so no query may turn them into weights.

### Sourced claims

Neo4j can't point a node at a relationship, so evidence has to sit either on the edge or in a node
beside it. We use both.

**Claim nodes**, for facts where rival claims must be visible together:

```mermaid
flowchart LR
    S[EquitySecurity] -->|EQUITY_IN, assertionUid| C[Company]
    A[Assertion, status accepted] -->|SUBJECT| S
    A -->|OBJECT| C
    A -->|DERIVED_FROM| E[Evidence]
    B[Assertion, status candidate] -->|SUBJECT| S
    B -->|OBJECT| D[Another Company]
```

Every claim is an `Assertion` with its status, dates and evidence. Only an accepted claim also gets
the direct edge, so **following an edge never follows a guess**.

**Edges**, for stable facts such as a listing's venue: the edge itself carries `status`,
`evidenceUids` and the dates. Only accepted claims are published, so `status` is always `accepted`.
A rejected or candidate claim of this kind is visible in Postgres only. If one of these predicates
becomes contested, moving it to claim nodes is a mapping change and a republish, with no loss of
data.

Making every claim a node would be more uniform. It would also add a node and three relationships
for each country, sector and currency on every holding line, to describe claims that are rarely
disputed.

**Dates:** `effectiveUntil` is exclusive, and a missing date means unknown, not "always".
Conflicting claims stay as separate assertions, with no automatic winner.

### Constraints and indexes

Each key above has one uniqueness constraint, on its topmost label; the 23 statements are in
`mapping.yaml`. Each constraint creates its own index, which serves only lookups on all its
properties. Three more indexes serve partial lookups: `HoldingSnapshot.fundKey`,
`Identifier.identifierValue` and `Assertion(predicate, status)`.

Uniqueness ignores a node missing a key property, so the publisher must reject one before writing.

## Holdings snapshots

A `HoldingSnapshot` is one scrape of one fund, keyed on `fundKey` and `scrapeDate`, like
`etf_holdings`. Three dates stay separate: `reportDate` (what the provider says it describes, absent
when unknown), `scrapeDate` (`as_of_date`) and `ingestedAt`.

Each `HoldingLine` has `etf_holdings.id` as its `lineReference`. Every line is published, cash and
derivatives included.

### Choosing the published scrape

The ontology allows one report per scope and date, so that history and overlap queries can't count a
report twice. A **report** is therefore `(reported_for_uid, COALESCE(report_date, as_of_date))`: the
fund or share class it covers, and its report date, or its scrape date when it has none.

**Postgres picks the winner before anything is written to Neo4j**: the newest scrape of each report.

```sql
SELECT DISTINCT ON (s.reported_for_uid, COALESCE(h.report_date, s.as_of_date))
       s.fund_key, s.as_of_date
FROM kg_holding_snapshots s
JOIN (SELECT DISTINCT fund_key, as_of_date, report_date FROM etf_holdings) h
  USING (fund_key, as_of_date)
ORDER BY s.reported_for_uid, COALESCE(h.report_date, s.as_of_date),
         s.as_of_date DESC, s.fund_key;
```

- **Publishing a superseded scrape does nothing**, and logs that it was skipped. So neither a late
  retry nor the order of a rebuild can replace a newer scrape with an older one.
- **The winner is chosen before checking whether it is ready.** If it isn't
  [resolved](#keeping-resolutions-current), the publisher refuses it and keeps what is already
  published. It never falls back to an older scrape.
- **A published snapshot that is no longer a winner is removed.** This covers a same-day rerun that
  changes a scrape's report date.
- **A fund and its share class reporting for the same date** is an error, not a contest: neither new
  snapshot is published until the owner decides which scope is right.

### Reported, normalized and inferred values

`etf_holdings` stores every provider's values in the same columns, but they don't all come from the
provider. Vanguard gives a listing country and no currency or exchange, and `vanguard_mapping.py`
derives both. Publishing those as "reported" would credit Vanguard with our guess. `mapping.yaml`
(`provider_fields`) gives each field's origin for each provider:

| Origin | Meaning | In the graph |
| --- | --- | --- |
| Reported | The provider's own text. All iShares fields | The `reported*` property |
| Normalized | The same fact in our spelling. Vanguard's asset class, sector and location | The `reported*` property, with its name listed in `normalizedFields` |
| Inferred | Not stated by the provider. Vanguard's currency and exchange | `inferredCurrency` or `inferredExchange`. The `reported*` property and its `REPORTED_*` edge are absent |

- A Vanguard line that isn't equity gets no sector, since the stored one is a constant we add.
- Vanguard's location is the **listing** market, where iShares gives a country of its own choosing:
  Tencent is Hong Kong in one and China in the other. Both are published as that provider's view.
- Currency exposure for a Vanguard fund can use `inferredCurrency`, and the answer must say it is
  inferred.
- The resolver scopes a Vanguard ticker by its listing country, not by the inferred exchange.
- A fund that changes provider needs a new `fund_key`, because old rows don't record theirs.

### Resolution

| `resolutionStatus` | When | Claims in the graph |
| --- | --- | --- |
| `resolved` | One identity accepted | Accepted assertion and `HELD_INSTRUMENT` |
| `ambiguous` | Several plausible identities | One candidate assertion each, no edge |
| `unresolved` | No identity yet, or one unconfirmed candidate | At most one candidate, no edge |
| `not_applicable` | Cash, FX and similar | None |

- **`weightPercent` is a string.** Neo4j has no decimal type and a float would change the value.
  Portfolio already does this arithmetic in `Decimal`. Cypher may use `toFloat()` to sort, not to
  produce a figure shown to a user.
- **A missing weight is left out**, never stored as zero.
- **A missing asset class is published as `Unknown`**, because the ontology requires the field and
  the column is nullable. It can mean a type Vanguard gave that we don't map.

**Reviews attach to identifiers and aliases, never to lines.** A same-day rerun replaces the rows in
`etf_holdings`, so a decision attached to a line would be lost. Instead the owner accepts, say, that
a ticker in iShares' Nasdaq scope identifies a given security, and the resolver applies that to
every snapshot. Country, sector and currency work the same way: iShares' `United States` is a
`NameAlias` of the country. A single OpenFIGI candidate is not accepted automatically. KG-4 has to
validate a rule first, since the KG-1 audit found strict agreement for only 23.88 of 99.65 points of
IWDA's equity weight.

An identifier claim applies to a snapshot only if its period covers the report date.

### Keeping resolutions current

Line claims are derived from two inputs, the holding rows and the accepted identities, and **either
can change after a snapshot was resolved**. If the owner revokes a wrong ticker match, the rows
don't change, yet every claim built on that match is now wrong. A newly accepted match is the same
problem in reverse: lines that could now be resolved stay unresolved.

So each resolution records exactly what it used:

- **`resolved_revision`**: the value of `kg_identity_revision`, a counter that goes up with any
  change to an `IDENTIFIES` or `ALIAS_OF` claim, or to a merge. A database trigger raises it in the
  same transaction, so a decision made by hand in SQL counts too. A release that changes the
  resolver's rules raises it as well.
- **`resolved_ingested_at`**: the `ingested_at` of the rows it read.

**The publisher requires both to equal the current values**, and otherwise refuses the snapshot.
They are compared for equality, not order, because a rerun that began before the resolver finished
would pass a "resolved later than ingested" test with no claims at all.

A publishing run therefore re-resolves every winning snapshot that is out of date, then publishes.
Any identity decision makes them all out of date, including those it doesn't touch. That costs some
database work. Tracking only the affected lines would be cheaper, but would have to predict which
unmatched lines a new claim could match, and a missed one would be silent. Snapshots whose claims
came out the same need no rewrite, only a new `identityRevision` on their `Publication`.

Until that run finishes, Neo4j still shows the old attribution. Each `Publication` carries the
`identityRevision` it was built from, so a reader can tell that a snapshot is behind the identities.

## Postgres tables

KG-4 creates the identity, claim, revision and publication tables, KG-5 the two holdings tables, and
KG-7 `kg_mechanisms`. Each adds them to [`schema.md`](schema.md) in the same change. As elsewhere in
this service, allowed values are checked in code rather than in DDL. Every table also has
`created_at`, and every mutable one `updated_at`, both `TIMESTAMPTZ NOT NULL DEFAULT now()`.

**`kg_entities`**: everything a claim can be about.

| Column | Type | Notes |
| --- | --- | --- |
| `uid` | `UUID` | PK, UUIDv7, minted in Python (Postgres 17 can't) |
| `root_label` | `VARCHAR(40)` | The label holding the key |
| `labels` | `TEXT[]` | Most specific labels. An array, since Alphabet is both `Company` and `LegalEntity` |
| `natural_key` | `JSONB` | Key properties of standard vocabulary, else null. Unique with `root_label` |
| `name` | `TEXT` | Null for identifiers and aliases |
| `attributes` | `JSONB` | Other literal properties, such as `maturityDate`. Checked against the mapping |
| `merged_into_uid` | `UUID` | FK to `kg_entities`. Null unless merged |

`attributes` avoids a table for each of some twenty classes, most with one or two fields of their
own. The cost is that Postgres doesn't check those fields; the mapping does.

**`kg_identifiers`**: `uid` (PK, FK to `kg_entities`), `scheme VARCHAR(20)`, `scope VARCHAR(100)`,
`value VARCHAR(100)`, all `NOT NULL`. Unique on `(scheme, scope, value)`.

**`kg_name_aliases`**: `uid` (PK, FK to `kg_entities`), `alias_text TEXT`, `alias_scope
VARCHAR(100)`, all `NOT NULL`. Unique on `(alias_scope, alias_text)`.

**`kg_evidence`**: `uid UUID` (PK), `source_url TEXT`, `source_locator TEXT`, `retrieved_on DATE`,
`synthetic BOOLEAN DEFAULT false`, all `NOT NULL`, and `observation_date DATE`, nullable: the date
or period start the source describes. Unique on `(source_url, source_locator, retrieved_on,
observation_date)` with `NULLS NOT DISTINCT`.

**`kg_assertions`**: every claim about an entity, whatever its status.

| Column | Type | Notes |
| --- | --- | --- |
| `uid` | `UUID` | PK, UUIDv7 |
| `subject_uid`, `object_uid` | `UUID` | FKs to `kg_entities` |
| `predicate` | `VARCHAR(40)` | The relationship type, such as `EQUITY_IN` |
| `status` | `VARCHAR(10)` | `accepted`, `candidate`, `disputed` or `rejected` |
| `effective_from`, `effective_until` | `DATE` | Nullable. `CHECK (effective_from < effective_until)` |
| `role_context` | `TEXT` | Nullable. Part of the claim. Required by the ontology for commodity use, economic roles and crosswalks |
| `match_type` | `VARCHAR(10)` | `exact` or `partial`, for crosswalks |
| `decided_by` | `VARCHAR(50)` | `review`, or the name of the rule that set the status |
| `decision_note` | `TEXT` | Nullable. Why |
| `decided_at` | `TIMESTAMPTZ` | When the status was last set |

- **A claim is what is asserted; an observation is evidence for it.** Seeing the same relationship
  in two annual reports is one claim with two evidence rows, each with its own `observation_date`. A
  separate claim per observation would make the owner review the same fact again every year, and
  give one fact several edges.
- Unique on `(subject_uid, predicate, object_uid, effective_from, role_context)` with `NULLS NOT
  DISTINCT`. A different period or a different context is a different claim: an industry can use
  gold for two separate purposes.
- **Ingesting again only adds evidence.** It never deletes an evidence row, and never changes a
  status set by `review`, so new evidence for a rejected claim doesn't reopen it. If a source later
  supplies the start date of an undated claim, that claim gets the date and keeps its status.
- In the graph, each `Evidence` node has its `observationDate`, and the claim's own
  `observationDate` is the newest of them.
- **An exclusion constraint stops an identifier from identifying two entities at once.** It covers
  accepted `IDENTIFIES` rows with the same subject and overlapping periods, and needs the
  `btree_gist` extension. It is in the database because this mistake would merge two companies'
  exposures without any error.

**`kg_assertion_evidence`**: `assertion_uid`, `evidence_uid`, both FKs and together the PK. The
repository writes a claim with at least one evidence row in the same transaction.

**`kg_identity_revision`**: one row, `revision BIGINT NOT NULL`. See
[Keeping resolutions current](#keeping-resolutions-current).

**`kg_holding_snapshots`**: links a scrape to what it describes.

| Column | Type | Notes |
| --- | --- | --- |
| `fund_key`, `as_of_date` | `VARCHAR(50)`, `DATE` | PK, as in `etf_holdings` |
| `reported_for_uid` | `UUID` | FK to the fund or share class |
| `evidence_uid` | `UUID` | FK to the provider file |
| `resolved_revision` | `BIGINT` | The identity revision used. Null until resolved |
| `resolved_ingested_at` | `TIMESTAMPTZ` | The `ingested_at` of the rows used. Null until resolved |

**`kg_holding_claims`**: the resolver's output for each line. It is derived, and can be recomputed.

| Column | Type | Notes |
| --- | --- | --- |
| `uid` | `UUID` | PK |
| `holding_id` | `BIGINT` | FK to `etf_holdings`, `ON DELETE CASCADE` |
| `predicate` | `VARCHAR(40)` | `HELD_INSTRUMENT` or one of the three `REPORTED_*` types |
| `object_uid` | `UUID` | FK to `kg_entities` |
| `status` | `VARCHAR(10)` | As above |
| `via_assertion_uid` | `UUID` | FK to the identifier or alias claim behind it, so a reader can see why |

Unique on `(holding_id, predicate, object_uid)`.

**`kg_mechanisms`**: `uid` (PK, FK to `kg_entities`), `driver_uid`, `target_uid` (FKs to
`kg_entities`), `evidence_uid` (FK), all `NOT NULL`. The description and context are in
`kg_entities.attributes`.

**`kg_publications`**: one row per attempt, with `id BIGSERIAL` (PK), `scope VARCHAR(100)`,
`ontology_version VARCHAR(20)`, `status VARCHAR(10)` (`started`, `succeeded` or `failed`),
`identity_revision BIGINT`, `source_rows INTEGER`, `published_nodes INTEGER`, `started_at`,
`finished_at` and `last_error TEXT`.

## Publication and replay

There are two kinds of scope, and **each is one Neo4j transaction**, so a reader sees the old
version or the new one, never half of each:

- **`identities`**: all entities, claims and evidence. Upserts by key, then removes what Postgres no
  longer has.
- **`snapshot|<fund>|<scrape date>`**: one [winning scrape](#choosing-the-published-scrape). Deletes
  any published snapshot of the same report or the same key, with its lines and their assertions,
  then writes the winner.

IWDA's 1,246 lines come to about 2,500 nodes and under 15,000 relationships, a modest transaction.

- **Order:** resolve what is out of date, then publish identities, then snapshots. All three read
  one identity revision; if it moves during the run, the remaining snapshots are refused and the
  next run picks them up. Between the two, older snapshots may meet newer identities. A merged
  entity's node stays until no published line points to it.
- **Repeating is safe.** Publishing unchanged data gives the same graph, except for `publishedAt`.
- **Failure:** Neo4j rolls back and the previous version stays. If the process dies after Neo4j
  commits, the `kg_publications` row still says `started`, and publishing again is safe.
- **One publisher at a time**, held by a Postgres advisory lock.
- **Rebuild:** empty Neo4j, apply the constraints, resolve, publish identities, then every winning
  snapshot, in any order. It uses today's claims, so an identity resolved later also improves older
  snapshots. The graph shows our best current reading of history, not what we believed then.

Each scope has one `Publication` node, holding its latest success. The history is in Postgres.

## Validation

| Where | What it checks |
| --- | --- |
| Postgres | Foreign keys, one row per identity, no overlapping identifier periods |
| Publisher, before writing | The snapshot is the winner and its resolution is current. Every node and edge against `mapping.yaml`: labels, endpoints, required properties, types. Also an identifier scheme's target (a LEI must identify a `LegalEntity`) and crosswalk rules. One failure stops the whole scope |
| Neo4j | Uniqueness |
| Check queries, after writing | No direct edge without an accepted claim, no line without a snapshot, one snapshot per report, no fund and share-class reports for the same date, hierarchy within one scheme. Counts match Postgres |

`data-store graph init` applies the constraints and refuses a graph whose schema differs. KG-4 writes the publisher's checks and KG-5 the snapshot ones.

## Reading the graph

Rules for KG-8's API and every later reader:

- **Report the gaps.** A weighted answer also returns the weight that is ambiguous, unresolved or
  not applicable, and the number of lines with no weight.
- **Return the qualifiers**: status, dates and evidence.
- **Say what is inferred**, and when a snapshot's `identityRevision` is behind that of `identities`.
- **No edge means "not known"**, not "no".
- **Choose a date.** Edges from different periods can coexist, so a query filters on
  `effectiveFrom` and `effectiveUntil`. The examples below leave this out for brevity.

Examples for the ontology's [questions](../ontology/README.md#questions-the-core-answers). KG-8
turns them into tested queries.

Companies held through a fund (also concentration and overlap, run per fund):

```cypher
MATCH (:Listing {uid: $listing})-[:LISTS]->(s:FundShareClass)-[:SHARE_CLASS_OF]->(f:Fund)
MATCH (snap:HoldingSnapshot)-[:REPORTED_FOR]->(scope) WHERE scope = f OR scope = s
WITH snap ORDER BY snap.scrapeDate DESC LIMIT 1
MATCH (line:HoldingLine)-[:IN_SNAPSHOT]->(snap)
OPTIONAL MATCH (line)-[:HELD_INSTRUMENT]->(held)
OPTIONAL MATCH (held)-[:EQUITY_IN]->(company:Company)
RETURN snap.reportDate, line.resolutionStatus, line.weightPercent, held.uid, company.uid, company.name
```

How a holding changed over time:

```cypher
MATCH (c:Company {uid: $company})<-[:EQUITY_IN]-()<-[:HELD_INSTRUMENT]-(line:HoldingLine)
MATCH (line)-[:IN_SNAPSHOT]->(snap:HoldingSnapshot {fundKey: $fund})
RETURN coalesce(snap.reportDate, snap.scrapeDate) AS reported, line.weightPercent ORDER BY reported
```

Country, industry and currency of a snapshot's lines:

```cypher
MATCH (line:HoldingLine)-[:IN_SNAPSHOT]->(:HoldingSnapshot {fundKey: $fund, scrapeDate: $date})
OPTIONAL MATCH (line)-[:REPORTED_COUNTRY]->(country:Country)
OPTIONAL MATCH (line)-[:REPORTED_INDUSTRY]->(industry:Industry)
OPTIONAL MATCH (line)-[:REPORTED_MARKET_CURRENCY]->(currency:Currency)
RETURN line.weightPercent, country.code, line.reportedLocation, industry.name, currency.code,
       line.inferredCurrency, line.normalizedFields
```

What an instrument tracks or is backed by:

```cypher
MATCH (i:FinancialInstrument {uid: $instrument})
OPTIONAL MATCH (i)-[:SHARE_CLASS_OF]->(:Fund)-[:TRACKS_INDEX]->(tracked:Index)
OPTIONAL MATCH (i)-[:UNDERLYING_INDEX]->(underlying:Index)
OPTIONAL MATCH (i)-[:UNDERLYING_COMMODITY]->(commodity:Commodity)
RETURN tracked.name, underlying.name, commodity.name
```

Commodities a company's industry depends on, showing how good the crosswalk is:

```cypher
MATCH (:Company {uid: $company})-[:CLASSIFIED_AS]->(own:Industry)
MATCH (own)-[x:CORRESPONDS_TO_INDUSTRY]->{0,1}(industry:Industry)-[use:CONSUMES_COMMODITY]->(c:Commodity)
RETURN c.name, industry.name, [r IN x | r.matchType] AS crosswalk, use.roleContext, use.evidenceUids
```

Macro series and economic mechanisms for a country, including through an economic area:

```cypher
MATCH (country:Country {code: $country})
OPTIONAL MATCH (bloc:EconomicArea)-[:HAS_MEMBER_COUNTRY]->(country)
WITH country, collect(bloc) AS blocs
UNWIND [country] + blocs AS area
OPTIONAL MATCH (series:MacroIndicatorSeries)-[:GEOGRAPHIC_SCOPE]->(area)
OPTIONAL MATCH (m:EconomicMechanism)-[:MAY_AFFECT]->(area)
RETURN area.code, collect(DISTINCT series.name) AS series, collect(DISTINCT m.mechanismDescription) AS mechanisms
```

What is uncertain in a snapshot:

```cypher
MATCH (line:HoldingLine)-[:IN_SNAPSHOT]->(:HoldingSnapshot {fundKey: $fund, scrapeDate: $date})
WHERE line.resolutionStatus <> 'resolved'
OPTIONAL MATCH (claim:Assertion {predicate: 'HELD_INSTRUMENT'})-[:SUBJECT]->(line)
OPTIONAL MATCH (claim)-[:OBJECT]->(candidate)
RETURN line.reportedName, line.weightPercent, line.resolutionStatus, claim.status, candidate.name
```

## Compatibility

- `GET /etf-holdings`, `GET /etf-holdings/{fund_key}/latest` and portfolio's look-through don't
  change. They keep reading Postgres, and work when Neo4j is down.
- `etf_holdings` gains no column, and its delete-then-insert load stays as it is. The cascade to
  `kg_holding_claims` is the only new effect.
- KG-8 adds graph endpoints beside these, and KG-9 decides how look-through moves to them.
- `Publication.ontologyVersion` tells a reader which vocabulary it is reading. A new ontology
  version updates `mapping.yaml` in the same change, and is followed by a rebuild rather than an
  in-place migration.

## Questions left open by KG-1

- **Which claims need nodes?** The seven listed as claim nodes [above](#relationships): the six
  KG-1 named, and `ALIAS_OF`, since one name can match several entities.
- **Which country does a directly held stock get?** The `REPORTED_COUNTRY` of fund lines resolved to
  the same company, from each fund's latest snapshot. If funds disagree, the graph returns every
  answer with its fund, date and weight, and portfolio chooses. With no such line the country is
  unknown. Legal domicile is never a fallback.
- **Where do industry crosswalks come from?** A published concordance, or a pair reviewed by hand
  with its evidence. Each has a `matchType` of `exact` or `partial` that readers must show. A shared
  name is never enough.

## Known limitations

- Neo4j Community accepts an incomplete node if something other than the publisher writes it.
- Candidate claims about stable facts are not in the graph.
- A rebuild can't reproduce what the graph said on a past date.
- Market and notional values are not modelled, so a derivative counts at its reported weight. KG-5
  revisits this.
