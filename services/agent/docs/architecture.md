# agent architecture

**Status: the service skeleton is built (PD-20). The rest is still design, first iteration.**
Built: `settings.py`, `agent serve`, `agent db init` (role and schema only), `GET /health`, the
`authenticate` dependency that checks the internal secret and the delegated token, the
Dockerfile and the compose files (see "Deployment"). Not built: tables, the runner, tools, model
adapters, personas beyond the draft prompt, and every route except `/health`. Where a section
describes something not yet built, it describes the *intended* design, and each section says
plainly what's decided and what's deferred. When code lands, this document is updated in the same
change as the code, per [`.claude/rules/architecture.md`](../../../.claude/rules/architecture.md).

The eval harness has its own document:
[`../../agent-evals/docs/architecture.md`](../../agent-evals/docs/architecture.md).

## Responsibility

`agent` hosts Stakehold's conversational agents. The first, and for now only, one is **Pedro**.
The user talks to Pedro through a chat panel in `web`.

- **Stage 1 (first target):** Pedro reads the user's portfolio, its risk metrics and its
  backtests, which is the same data the user's pages show. It gives an evaluation of the
  portfolio and suggests areas to improve.
- **Stage 2 (later):** the user can ask Pedro to change what's on the page, e.g. "add MSFT at
  10% to the backtest". Pedro *proposes* the change and the user applies it (see
  "Action proposals").

`agent` owns:

- conversations and their messages;
- agent runs (one per user turn) and their traces;
- each user's AI-processing consent.

It owns **no** financial data. Everything Pedro knows about a portfolio comes from `portfolio`'s
HTTP API, fetched *as that user*.

The service is named `agent` rather than `pedro` so a second persona (a tax helper, an onboarding
guide) doesn't force a rename. Pedro is a persona the service hosts (see "Personas"), not the
service's identity.

**Non-goals:**

- Not a source of truth for any figure. Pedro never computes a return, a volatility or a backtest
  itself. It reads the figures `portfolio` computes, so the chat can't disagree with the page.
  Arithmetic over figures it has read (e.g. "these two holdings are 41% of the portfolio") is
  allowed, and the evals check it (see the eval doc's "numeric grounding" grader).
- Never writes user data. There is no write path from `agent` to `portfolio` at any stage (see
  "Action proposals").
- Not browser-facing. `web` stays the only public edge, and `agent` is reachable only on
  `stakehold-net`.
- Not financial advice in the regulated sense. The persona's prompt and the evals enforce
  plain-language framing, with no guarantees and no instructions to trade.

## Topology

```mermaid
flowchart LR
    B["Browser"]

    subgraph pub["public edge"]
        W["web<br/><i>chat panel, page context,<br/>renders events + proposals</i>"]
    end

    subgraph net["stakehold-net (internal)"]
        AU["auth-api<br/><i>sessions, delegated tokens, JWKS</i>"]
        AG["agent-api<br/><i>runner, personas, tools,<br/>provider adapters</i>"]
        PF["portfolio-api<br/><i>positions, returns, risk, labs</i>"]
        PX["phoenix<br/><i>trace store + UI<br/>(UI on host 127.0.0.1 only)</i>"]
    end

    subgraph appdb["stakehold-app-db (database traffic only)"]
        APPDB[("app-postgres<br/><i>role/schema agent:<br/>conversations, runs, model calls, consent<br/>role/schema phoenix: spans</i>")]
    end

    subgraph llm["model providers"]
        AN["Anthropic API"]
        OA["OpenAI API"]
        LO["local runtime<br/><i>Ollama or LM Studio</i>"]
    end

    B -->|"cookie + CSRF"| W
    W -->|"validate session,<br/>mint delegated token"| AU
    W -->|"X-Internal-Secret +<br/>Bearer delegated token<br/>(SSE response)"| AG
    AG -->|"Bearer delegated token<br/>(read-only)"| PF
    AG -->|"fetch JWKS (cached)"| AU
    PF -->|"fetch JWKS (cached)"| AU
    AG --> APPDB
    AG -->|"OTLP spans<br/>(no content)"| PX
    PX --> APPDB
    AG -->|HTTPS| AN
    AG -->|HTTPS| OA
    AG -->|"OpenAI-compatible HTTP<br/>(base URL)"| LO
```

`agent` never talks to `data-store` directly, for the same reason `web` doesn't. `portfolio`
already exposes every figure the pages render, computed against `data-store` on its side. A
direct read would add a second path that could disagree with the page.

## Identity and authorization: the delegated token

### The problem

Today `portfolio` trusts any caller holding its shared `X-Internal-Secret` and takes `user_id`
as a plain query or body parameter (`portfolio/api/security.py`, `portfolio/api/routes.py`).
That's sound for `web`, whose code decides `user_id` from a validated session. It isn't sound for
an LLM-driven service. If `agent` held that secret, any path by which model output influenced a
`user_id` would read another user's data:

- a bug in a tool;
- a prompt injection hidden in an imported transaction's free text;
- a future tool that accepts an id.

The secret proves "a legitimate internal caller", and here that isn't enough.

### Decision

`web` obtains a **short-lived, read-scoped, audience-bound JWT** from `auth` for each chat
request and hands it to `agent`. `agent` forwards it to `portfolio`, and both verify it. `agent`
holds no credential that reaches any data on its own.

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as web
    participant AU as auth
    participant AG as agent
    participant P as portfolio
    participant M as model provider

    B->>W: POST chat message (session cookie, CSRF)
    W->>AU: POST /sessions/validate (as today)
    AU-->>W: user_id, is_admin
    W->>AU: POST /tokens/delegate (internal secret + session cookie)
    AU-->>W: JWT {sub=user_id, aud=[agent,portfolio], scope=portfolio:read, exp=+5min}
    W->>AG: POST /conversations/{id}/messages<br/>X-Internal-Secret + Bearer JWT + page context
    AG->>AG: verify JWT (JWKS), user_id := sub, check consent
    AG-->>W: SSE: run started
    loop agent loop
        AG->>M: model request (no token, no user_id)
        M-->>AG: text / tool call
        AG->>P: GET /positions … (Bearer JWT)
        P->>P: verify JWT, user_id := sub
        P-->>AG: the user's data
        AG-->>W: SSE: text delta / tool status / proposal
    end
    AG-->>W: SSE: run completed
    W-->>B: streamed HTML fragments
```

Token shape, as `auth` builds it (PD-7; header `alg=EdDSA`, `kid`, `typ=JWT`, and the details in
[`auth`'s architecture doc](../../auth/docs/architecture.md#delegated-tokens)):

| Claim | Value | Why |
|---|---|---|
| `iss` | `auth` | only `auth` mints |
| `sub` | the user's UUID | the **only** source of `user_id` in `agent` and on this path into `portfolio` |
| `aud` | `["agent", "portfolio"]` | a token minted for this path is useless anywhere else |
| `azp` | `agent` | names the party acting for the user, for logs and future policy |
| `scope` | `portfolio:read` | stage 2 adds no write scope (see "Action proposals") |
| `iat` | mint time | lets a verifier reject a token from the future |
| `exp` | `iat` + 300 s (`AUTH_DELEGATED_TOKEN_TTL_SECONDS`) | bounds a leaked token; longer than a turn's wall-clock budget |
| `jti` | random | traceability; no deny-list is needed at this TTL |

- **Signing: EdDSA (Ed25519), asymmetric.** `auth` holds the private key, and `agent` and
  `portfolio` hold only public keys, fetched from an internal JWKS endpoint on `auth` and cached.
  A `kid` header allows key rotation without coordinated redeploys. HMAC was rejected: a shared
  key would let every verifier mint tokens too, so a compromised `agent` could forge tokens for
  any user, which is the exact failure this design exists to prevent.
- **Why a JWT, not an opaque token checked by introspection.** A turn can make several tool
  calls, and each would become an `auth` round trip. Introspection would put `auth` on every
  tool call's hot path. A JWT verifies offline. The usual JWT weakness, no revocation, is
  neutralised by the 5-minute TTL and the read-only scope. After a logout, the worst case is
  under 5 minutes of reads of data the user just had on screen. `auth` keeps opaque cookies for
  browser sessions. Nothing here changes that decision (`auth/docs/architecture.md`, "Session
  cookies, not JWTs"), because the two tokens solve different problems.
- **Why `web` mints it, not `agent`.** `web` already holds the user's session, and `agent` should
  never see the session cookie. A session cookie is a full-power, long-lived credential: it can
  log out, mint more tokens, and act as the user everywhere `web` does. Passing it one hop further
  widens its blast radius for no gain.
- **Why `agent` checks `X-Internal-Secret` as well.** The secret proves the caller is `web`, and
  the JWT proves which user. A JWT leaked from a log is still not usable against `agent` from
  another container on `stakehold-net`.
- **Token hygiene.** The token lives only in the request's `ToolContext`. It isn't persisted, not
  logged, not written to traces, and **never placed in model context**.

Rejected alternatives:

- *Forward the session cookie, and give `agent` portfolio's internal secret.* This is the least
  new code, but it puts a key that reads every user's data inside the most
  injection-exposed service in the system.
- *`web` pre-fetches the data and sends it in the request.* `agent` would then have no data access
  at all, which is safe and simple. It doesn't scale to stage 1's tool-driven reading, where the
  model chooses what to look at (e.g. drilling into one position's risk), let alone stage 2.

Confidence: high on delegated tokens and asymmetric signing. The TTL and claim set were the
open part; PD-7 fixed them as above.

### Cross-service work this implies (not part of this design task)

- **`auth`** (done, PD-7): an Ed25519 key pair from env or a mounted file, `POST /tokens/delegate`,
  and an internal `GET /.well-known/jwks.json`. This was the "signed identity assertions" upgrade
  that `auth/docs/architecture.md` listed under "Open questions"; Pedro was the trigger that
  question was waiting for.
- **`portfolio`** (done, PD-10): a verifying dependency on the read routes Pedro's tools call. It
  takes `user_id` from `sub` (agent may omit the parameter) and answers 403 to a `user_id` that
  disagrees. It accepts either the internal secret (`web`, unchanged) or a valid delegated token
  (`agent`), never both, and write routes refuse tokens. An unset `PORTFOLIO_AUTH_JWKS_URL`
  answers tokens with 503. See
  [`portfolio`'s architecture doc](../../portfolio/docs/architecture.md#inbound-authentication).
  Whether `web` later moves to delegated tokens too is an open question below.
- **`shared`** (done, PD-8): `shared.delegated_token`, the JWKS fetch-and-cache and verification
  helper. Both `agent` and `portfolio` use it, so it lives in `services/shared` rather than in two
  copies. `agent` builds a `DelegatedTokenVerifier` with `audience="agent"` and answers a
  `TokenRejected` with 401 and `JwksUnavailable` with 503.
- **`web`:** mints the token per chat request and forwards it.
- **`portfolio`, for slice 2's tools:** a user-scoped read route that returns the holdings mix
  (its assets, plus the holdings left out and why). This moves `web`'s `build_default_mix` rule into
  `portfolio`, and `web` moves to the route in the same change so only one copy exists. `agent` then
  passes that mix to the existing ex-ante, look-through and backtest routes (see "Tools (v1)").

## Internal layering

```mermaid
flowchart TB
    API["api/<br/><i>FastAPI routes, SSE, deps:<br/>internal secret + JWT verify</i>"]
    RT["runtime/<br/><i>AgentRunner: the loop,<br/>budgets, AgentEvents</i>"]
    CTX["context/<br/><i>ContextAssembler:<br/>persona + history + page<br/>(+ retrieval later)</i>"]
    PER["personas/<br/><i>AgentSpec: Pedro =<br/>prompt + toolset + model policy</i>"]
    TL["tools/<br/><i>Tool protocol, registry,<br/>ToolContext</i>"]
    MD["models/<br/><i>ChatModel port,<br/>normalized types, catalogue</i>"]
    AD["models/adapters/<br/><i>anthropic, openai,<br/>openai-compatible (local)</i>"]
    CL["clients/<br/><i>PortfolioClient protocol<br/>+ HTTP impl</i>"]
    CONV["conversations/<br/><i>domain, repository, service</i>"]
    CON["consent/<br/><i>per-user policy, model routing</i>"]
    OBS["observability/<br/><i>run traces, spans, usage</i>"]

    API --> RT
    API --> CONV
    API --> CON
    RT --> CTX
    RT --> TL
    RT --> MD
    RT --> OBS
    CTX --> PER
    TL --> CL
    MD --> AD
    CON --> MD
```

**Dependency rule:** arrows point inward. `runtime/` doesn't know HTTP, SSE or Postgres exist.
It receives a `ChatModel`, a toolset and an assembled context, and yields `AgentEvent`s. The rule
exists because **two drivers run the same runner**: the API (streaming events to `web`) and the
eval harness (collecting events to grade them). If the loop depended on the transport, the evals
would be testing something other than what ships.

- **`api/`: FastAPI, `async def` throughout.** This service, unlike `auth`, should be async.
  Each turn holds an outbound streaming connection to a model provider for roughly 10–60
  seconds. Sync handlers run on Starlette's fixed-size threadpool, so the number of concurrent
  chats would be capped at that pool's size, with every thread blocked on a socket. The official
  provider SDKs ship async clients, and the SSE response is natively async. Sketch of the surface,
  not a contract:
  - `POST /conversations` and `GET /conversations` (the user's own, from `sub`);
  - `GET /conversations/{id}`;
  - `POST /conversations/{id}/messages`, which returns `text/event-stream` of `AgentEvent`s;
  - `GET /health`, which checks the schema as `auth`'s does (built, PD-20: today it checks that
    the role's own schema resolves; PD-21 adds the tables).
- **`runtime/`: `AgentRunner`.** The loop: assemble context, call the model (streaming), execute
  any tool calls, append their results, and repeat until the model gives a final answer or a
  budget trips. Budgets are per turn: maximum steps, maximum input and output tokens, wall clock
  (below the token TTL) and estimated cost, with the defaults in "Loop policy" below. A tripped
  budget ends the turn with a typed `budget_exceeded` event, never a silent truncation. A
  pre-tool guard runs before every tool call (see "Pre-tool guard"). Events are a closed, typed
  set:
  - `run_started`;
  - `text_delta`;
  - `tool_started` / `tool_finished` (name and status only; arguments and results stay
    server-side);
  - `action_proposed`;
  - `run_completed` (usage and cost);
  - `run_failed` (a typed reason).
- **`tools/`:** `Tool` is a Protocol: a name, a description, a pydantic model for its input (so
  its JSON Schema is generated, not hand-written) and `async run(ctx: ToolContext, args)`. It
  returns a `ToolResult` (content for the model plus structured data for graders). A registry
  holds tools, and each persona declares the subset it may use. **`ToolContext` carries identity
  (`user_id`, the delegated token) and page context. Tool arguments never do.** A tool that needs
  "whose portfolio" reads it from the context. That removes a whole class of injection escalation
  by construction: there is no argument the model could set to another user's id. Tools come in
  two kinds, *read tools* (call `portfolio`) and *proposal tools* (return an `ActionProposal`, and
  never perform it). Pedro's v1 tools are in "Tools (v1)" below.
- **`clients/`:** `PortfolioClient` is a Protocol with one HTTP implementation that sends the
  bearer token. The eval harness substitutes a fake serving a frozen synthetic portfolio, so evals
  need no running services and no real data.
- **`conversations/`, `consent/`, `observability/`:** persistence-backed modules, each split into
  a domain model, a repository that only executes SQL, and a service that owns the transaction
  boundary. That split is the reasoning `auth/docs/architecture.md` "Transaction boundaries"
  records after a real bug: a unit of work spanning two repositories can't be composed if each
  repository commits itself.
- **`observability/`** also owns the OpenTelemetry SDK setup (OTLP export to a self-hosted
  Phoenix), the `gen_ai.*` attribute constants and the `UsageRecorder` Protocol the runner reports
  each model call to. `runtime/` and `models/adapters/` import only the OpenTelemetry *API*, which is a no-op
  until a driver installs the SDK, so the runner still doesn't know Postgres exists. See
  [`observability.md`](observability.md).
- **`settings.py`, `cli.py`:** `agent serve` and `agent db init` (built, PD-20), and `agent usage`
  (the consumption report, PD-23), with `shared.logging_config` for output. Only
  `AGENT_DATABASE_URL` is required by every command. `db init` checks the admin URL, and
  `create_app()` refuses to start without the internal secret or the JWKS URL. Unlike
  `portfolio`, which still serves `web` without a JWKS URL, every `agent` route but `/health`
  needs both, so a deployment missing either should fail at startup and not on the first request.
- **`api/deps.py`, `authenticate` (built, PD-20):** every route but `/health` takes it, through
  `api/routes.py`'s `router`. It checks the secret first, so an unauthenticated caller never makes
  `agent` fetch `auth`'s keys. Then it verifies the token in a worker thread, because a JWKS
  refetch blocks. Unavailable keys get a 503 rather than a 401, since `auth` being down says
  nothing about the token. The `Caller` it yields keeps the token out of `repr`.

## Tools (v1)

**Status: agreed design, not built.** PD-14 builds slice 1 and a later task builds slice 2.

### Few tools, one per question the user asks

Pedro's tools follow the questions a user asks about a portfolio, not `portfolio`'s routes. One
tool can call several routes and return their results as sections of one result.

Overlapping tools are the main cause of wrong tool choice, more than the number of tools. Two
pairs of routes answer the same question in different ways: the value series and the TWR both
answer "how has it done?", and ex-post and ex-ante risk both answer "how risky is it?". As separate
tools, Pedro would first have to know how money-weighted and time-weighted returns differ to pick
one. So each pair is one tool. Tools that answer different questions stay separate.

Rejected alternatives:

- *One tool per route* (seven tools). This is the most precise, but it keeps both overlapping
  pairs. Each tool also needs its own eval cases (`.claude/rules/evals-required.md`).
- *One router tool with a `view` argument* (`get_portfolio_data(view=...)`). This doesn't remove
  the choice. It moves the choice from the tool's name into an enum and makes things worse in three
  ways:
  - some arguments are valid only for some views, which models fill less reliably and the guard
    can't reject cleanly;
  - one description has to explain every view;
  - the allowlist, budgets and graders can no longer name a capability, only "the tool with this
    argument".

The cost of merging is that a merged tool always makes every call it covers, even when Pedro needs
only one section. Traces will show whether that matters. If it does, the fix is a `sections`
argument, not a split.

### The tools

| Tool | Answers | `portfolio` calls | Arguments | Slice |
|---|---|---|---|---|
| `get_holdings` (preloaded, not offered to the model) | what do I own? | `GET /holdings` | none | 1 |
| `get_performance` | how has it done? | `GET /returns/portfolio`, `GET /returns/portfolio/twr` | optional `start`, `end` | 1 |
| `get_risk` | how risky is it? | `GET /risk/ex-post`; slice 2 adds ex-ante for the holdings mix | none; slice 2 adds `window` | 1 (ex-post only), 2 (ex-ante) |
| `get_concentration` | what am I really exposed to? | look-through for the holdings mix | none | 2 |
| `get_backtest` | how would this mix have done? | `POST /labs/backtest` for the page's mix, else the holdings mix | none | 2 |

No argument names a user, an account owner or a token (`.claude/rules/tools.md`). `get_holdings`
has no account filter, since `GET /holdings` has none: it returns every account, and each holding
shows how it splits across accounts.

### Holdings are preloaded, not chosen

The model never calls `get_holdings`. The runner calls it at the start of every turn, before the
first model call, and the context assembler puts its result near the top of the request (see
"Context assembly"). The model is offered only the other tools.

Why:

- **Almost every portfolio question needs the holdings.** "How risky is it?", "what should I look
  at?" and "why did it drop?" all start from what's held. As a tool, most turns would spend their
  first model call only on asking for them: a round trip, its latency and its tokens, every time.
- **Pedro can't skip it.** A model that answers without calling the tool falls back on memory or
  guesses, which the persona forbids.
- **One less choice for the model,** for the same reason the tools follow questions.

The cost is input tokens on turns that don't need holdings: concept questions ("what is a Sharpe
ratio?"), follow-ups on a figure already in the conversation, small talk and refusals. Two things
keep it small:

- The block sits after the system prompt and before the history. Holdings change at most once a
  day, so within a conversation the provider's prompt cache usually holds it, and cached reads are
  billed at a fraction of normal input.
- It's never written into the history, so a long conversation carries one copy, not one per turn.

It also means the portfolio goes to the provider on every turn under `cloud_allowed`, needed or
not. The user has consented to that, so the extra exposure is small, but it is a step away from
sending only what's needed.

**It's still a tool result.** `get_holdings` stays a registered read tool, and the runner runs it
through the same path a model's call takes: the guard, the span, the size cap and the list of
untrusted fields. The assembler labels the block as `get_holdings`' result. Pedro's prompt
("every figure about the user's portfolio must come from a tool result") and the numeric-grounding
grader then cover the holdings with no special case. A persona declares preloaded tools in its
`AgentSpec`, next to the tools it offers.

**If it fails,** the turn still runs. The block says the holdings couldn't be loaded, and Pedro
says so, as for any failed tool.

Rejected: *keeping `get_holdings` as a tool the model may also call.* It would overlap the preload,
the kind of overlap the tools are built to avoid.

**Why two slices.** Slice 1 uses only user-scoped `GET` routes. The mix-based routes (ex-ante,
look-through, backtest) take a ticker-to-weight mix and no `user_id`, and today only `web` builds
the user's mix (`build_default_mix` in `web/labs_view.py`). Slice 1 needs no new `portfolio`
route, so it can be built end to end first. With the preloaded holdings, it answers most of what
the persona covers: what's held, how it has done and how volatile it has been. Slice 2 waits on `portfolio` serving the holdings mix
(see "Cross-service work").

**Where a mix comes from.** It never comes from tool arguments.

- *The holdings mix* comes from `portfolio`'s holdings-mix route (slice 2). Keeping the weighting
  rule in one place means the chat and the page can't disagree about the mix. A copy in `agent`
  would drift from `web`'s, and a mix the model wrote itself could get the weights wrong.
- *The page's mix* is used by `get_backtest` when the user is on `/labs` with a mix in the URL. It
  comes from page context, which is schema-validated (tickers, positive weights, at most 50 assets).
  A tampered mix only changes a calculation over market data. It holds no user data and reaches no
  other user.

**Arguments.** These are validated against each tool's pydantic model, with `extra="forbid"`:

- `start` and `end` are dates, with `end` not before `start` and neither in the future;
- `window` is `portfolio`'s standard-window enum, 3Y by default as on the page.

`get_risk` uses `portfolio`'s default benchmark in v1. A benchmark argument would let the model
send any ticker for no gain Pedro needs yet.

### Result shaping and size caps

Each tool returns only what Pedro needs to describe a figure, not the page's full payload. Figures
keep the precision and period `portfolio` returned them with, since the persona gives figures "as
the tool returned them" (`persona.md`). The numeric-grounding grader also matches against these
values.

- `get_holdings`: holdings ordered by market value, up to 50, plus the totals. The count of any
  left out is stated.
- `get_performance`: the value series reduced to month-end points plus the first and last, up to
  60 points; the TWR summary with its reduced points, gap count and excluded holdings.
- `get_risk`: each standard window's figures with their `reason`, `flags` and observation counts.
  The rolling series and the regime view are left out, since they're charts.
- `get_concentration`: coverage, the 10 heaviest buckets per dimension plus an "other" total, the
  25 heaviest names, and the concentration figures.
- `get_backtest`: the period-return table for the mix and each asset, and every asset's status.
  The growth series is left out.

**Hard cap: about 16 KB of serialized result per tool call.** It's a backstop behind the shaping.
Past it, rows are dropped from the end, and the result says so (`truncated`, with what was dropped).
Pedro then can't present a partial list as complete.

### Untrusted fields

Some result fields come from outside the app: broker imports, users' labels, providers'
metadata. Each `ToolResult` lists their paths, so the context assembler (PD-12) can put them in
labelled untrusted blocks (`.claude/rules/prompt-injection.md`).

| Tool | Untrusted fields |
|---|---|
| `get_holdings` | `account_label` (typed by the user) |
| `get_performance` | `excluded[].reason` |
| `get_risk` | `excluded[].reason` |
| `get_concentration` | issuer, location and bucket labels, `fund_key`, `note` (from the provider's holdings files) |
| `get_backtest` | `statuses[].reason` |

Tickers are app-validated identifiers, not free text. Figures are numbers. Neither is listed.

**Deferred:**

- *what-if and ranking.* Choosing a candidate to add is close to a trade suggestion, which the
  persona doesn't make. Ranking scores every tracked ticker and is the costliest call `portfolio`
  has. Revisit with stage 2's proposals.
- *transactions and accounts.* Imported descriptions are the freest text in the system, so the
  largest injection surface. Holdings already carry the account labels.

## Loop policy

These are defaults in the persona's model policy (`AgentSpec`), config rather than code. Confidence
is medium: they're starting points, to be tuned against the first eval baseline (PD-17) and real
traces.

- **Steps.** At most 8 model calls and 12 tool calls per turn. The preloaded holdings call doesn't
  count toward the 12 tool calls, but it does count against the wall clock. The last allowed model
  call is made with no tools offered, so a turn that runs out of steps still ends with Pedro
  answering from what he has. It doesn't end with nothing. A turn that hits the cap is still
  recorded as `budget_exceeded` (steps), so traces show it.
- **Parallel tool calls.** Allowed, up to 4 in one step, when the model's capabilities include
  them. They run concurrently, which is safe because every tool only reads. Their results go back
  in the order the model made the calls.
- **Repeated calls.** A call with the same tool and arguments as an earlier one in the same turn
  gets that call's result again. `portfolio` wouldn't answer differently within a turn, and
  repeating the call spends budget for nothing. The repeat still counts as a tool call.
- **Stop conditions.**
  - The model ends with no tool calls: `run_completed`.
  - A budget trips: `budget_exceeded`, naming the budget.
  - The model stops on its output-length limit: `run_completed`, with the message marked
    incomplete.
  - A provider error that survives the adapter's retries: `run_failed`.
- **Per-turn budgets.**
  - Input tokens: about 150k, summed over the turn's model calls.
  - Output tokens: about 8k, summed the same way.
  - Wall clock: 120 s. The delegated token lives about 5 minutes and is minted per request, which
    leaves room for adapter retries before it expires mid-turn.
  - Per tool call: a 20 s timeout. A timeout is a tool failure shown to the model, not a run
    failure.
  - Estimated cost: about $0.25. It's checked before each model call, from the input size and the
    catalogue's pricing, and against actual usage after it.

## Pre-tool guard

Every tool call passes a guard in `runtime/` before it runs. The checks, in order:

1. The tool's name is in the persona's offered toolset (for a model's call) or its preload list
   (for the runner's preload call). Otherwise: `unknown_tool`. A model's call to a preloaded tool
   is refused too, since it's not offered.
2. The tool's registry kind is `read`. Otherwise: `not_read_only`. v1 has no proposal tools.
3. The arguments validate against the tool's input model, with `extra="forbid"`. Otherwise:
   `invalid_arguments`, with the validation errors but not the raw input echoed back.
4. The turn's tool-call budget isn't spent. Otherwise: `tool_budget`.

A refused call goes back to the model as a tool result saying it was refused and why, so the model
can correct its arguments or answer without the tool. It emits `tool_finished` with status
`refused`, gets a span and a log line, and counts toward the turn's tool calls.

**The guard isn't the boundary.** It catches mistakes early and makes them visible. The limits
hold without it:

- `PortfolioClient` has no method for a write route;
- the token's scope is `portfolio:read`;
- `portfolio` refuses delegated tokens on its write routes (PD-10).

## Pedro's reach

What the running `agent` process can touch, so a prompt injection that takes over the model can
reach no further.

- **Code paths.** A tool reaches the outside only through `PortfolioClient`. There is no URL fetch,
  no filesystem access, no shell and no code execution, as a tool or otherwise. Every base URL comes
  from settings and none from model output, so no argument can aim a request elsewhere (SSRF).
- **Secrets held.**
  - The provider API key(s).
  - `AGENT_INTERNAL_SECRET`, which proves `web` is the caller.
  - `AGENT_DATABASE_URL`, whose role reaches only schema `agent`.
  - The delegated token, for one request only, in `ToolContext`.
  - The Phoenix API key, in `OTEL_EXPORTER_OTLP_HEADERS`, used only by the span exporter. It can
    read Phoenix's traces as well as send them, so a takeover could read past traces. Production
    traces carry no content (see "Observability"), so that exposes run structure, token counts and
    tool names, not portfolio figures.

  None of these ever enter model context, logs or traces.
- **Secrets not held.** `portfolio`'s internal secret, `auth`'s signing key, and any other
  service's database credentials. Taking over `agent` gives no way to read data as anyone other
  than the user whose token it holds, for the minutes that token lives.
- **Network.**
  - On `stakehold-net`: `portfolio-api`, `auth`'s JWKS endpoint, and `phoenix`'s OTLP endpoint
    (spans only, sent by the SDK's exporter, not reachable from a tool). Never `data-store` and
    never `web`.
  - Out to the internet: only the configured model provider's API.
- **Known limitation.** Docker networking alone can't limit outbound traffic to a list of hosts.
  Today the network limit holds in code: there is no HTTP client a tool or the model can aim. A
  bug that adds one wouldn't be stopped by the network. The intended fix is an egress proxy that
  allows only the provider's host (see "Open questions").
- **Container isolation is out of v1.** The egress proxy and container hardening (non-root user,
  `read_only: true` with a tmpfs, `cap_drop: [ALL]`) are deferred (see "Open questions"). v1's
  limits are the code-level ones above, plus the credentials `agent` doesn't hold.

## Provider abstraction

### Decision: `agent` owns a thin port; adapters wrap official SDKs

```text
ChatModel (Protocol)
    capabilities: ModelCapabilities
    stream(request: ModelRequest) -> AsyncIterator[ModelEvent]

ModelRequest      system blocks, messages, tool specs (JSON Schema), sampling params,
                  optional hints (cache breakpoints, reasoning budget)
Message           role + ordered content blocks: text | tool_call | tool_result
ModelEvent        text_delta | tool_call (complete, parsed args) | usage | stop(reason)
ModelCapabilities tool_calling, parallel_tool_calls, streaming, context_window,
                  max_output_tokens, prompt_caching, reasoning
```

All of these are `agent`'s own types, and no vendor type crosses the port. Adapters translate both
ways: request out, stream in. They own everything provider-specific:

- the SDK client;
- authentication;
- the provider's tool-call wire format (Anthropic's `tool_use` content blocks vs OpenAI's
  `tool_calls`);
- reassembling streamed tool-call argument fragments into one parsed call;
- mapping stop reasons and usage;
- **retries with backoff on transient errors** (rate limits, 5xx, dropped streams before the
  first token).

Provider-specific features enter as **optional hints** on the request: prompt-cache breakpoints
for Anthropic, a reasoning budget. An adapter whose model lacks the capability ignores the hint.
The runner never branches on the provider; it reads `capabilities`, e.g. to cap the history it
sends to the context window.

**Model catalogue.** This is a config file, not code. It maps a catalogue id (e.g.
`anthropic:<model>`) to:

- an adapter name;
- the provider's model name;
- capabilities;
- per-token pricing (for budgets and cost reports);
- a **residency class**, `cloud` or `local`, which consent routing depends on.

An adapter registry maps adapter names to factories. A persona names catalogue ids, never adapter
classes.

**Adding a provider is three steps, by design:**

1. Write one adapter module implementing `ChatModel`.
2. Add catalogue entries for its models.
3. Pass the **adapter conformance suite**. These are shared, parametrized tests every adapter
   runs against *recorded* provider responses, asserting identical normalized output:
   - a plain answer;
   - one tool call;
   - parallel tool calls;
   - a tool call whose arguments stream in fragments;
   - a refusal or stop by length;
   - each transient-error class and its retry.

A provider isn't supported until it passes. That turns "relatively easy to add" from a hope into
a checklist.

**Rollout order.**

1. `anthropic` (official `anthropic` SDK, async client).
2. `openai` (official `openai` SDK).
3. A local runtime. Both candidates, Ollama and LM Studio, document OpenAI-compatible HTTP
   endpoints, so the expectation is that step 3 needs only catalogue entries pointing the
   OpenAI-compatible adapter at a `base_url`. **That is an expectation to verify against each
   runtime's docs and the conformance suite when step 3 starts, not a fact this design relies
   on.** In particular, tool-call support and streaming tool-call fragments vary by runtime and
   by model.

**No automatic cross-provider fallback.** If the configured provider is down, the turn fails
with a typed `provider_unavailable` event. It doesn't retry on another provider. Silent fallback
from a local model to a cloud model would send a user's portfolio to a third party they didn't
consent to (see "Consent"). Fallback is allowed only *within* the set of models the user's
consent permits, and only when a persona declares an ordered fallback list.

**Rejected alternatives:**

- *pydantic-ai* (agent loop, tools, providers and a companion eval library). This is the
  least code. But the core loop, the part every eval and every stage-2 behaviour depends on,
  would follow a fast-moving framework's release cadence. Provider features would be available
  only when and as the framework exposes them.

  This rejection covers the *runtime loop* only. The eval harness, pydantic-evals, pins
  `pydantic-ai-slim` exactly and uses it for its LLM judge, so pydantic-ai is in the workspace's
  shared venv. A unit test asserts that no module under `src/agent` imports `pydantic_ai` (or
  `agent_evals`), so the port can't quietly start depending on it. See the eval doc's "Harness
  choice".
- *LiteLLM plus our own loop.* It covers many providers at once, but it's a heavy dependency that
  normalizes everything to the OpenAI wire shape. That's exactly where provider differences
  (Anthropic's content blocks, prompt caching) get flattened.

The cost of owning the port is real, and the trade-off is named. Adapter code to write and
maintain is roughly one module per provider. Conformance cases must be re-recorded when a
provider changes its API. Confidence: medium. The thing that would change this call is if the
adapters end up reimplementing most of a framework (e.g. we need ten providers, not three).

## Consent and model routing

Sending a portfolio to a cloud provider is a privacy decision the user makes, not one the
operator makes for them.

- **Per-user policy**, owned by `agent`: `off` (Pedro is unavailable), `local_only`, or
  `cloud_allowed`. The default for a user who has never chosen is `off`. Consent is opt-in.
- **Resolved before every run**, in the request path. The persona's model list is filtered by
  the policy against each catalogue entry's residency class. If nothing remains (e.g.
  `local_only` and no local model configured), the turn ends with a typed
  `consent_required` / `no_permitted_model` event, which `web` renders as an explanation and a
  link to the setting. It's never a silent downgrade or upgrade.
- **What leaves the deployment under `cloud_allowed`:** the system prompt, the conversation, the
  page context, and every tool result. The tool results include the figures from the user's
  positions, returns, risk and backtests. Account labels and ticker symbols are in there too. The
  user's email, display name and `user_id` are not, because tools take identity from context and
  return portfolio content only. `web`'s consent screen says this in plain words.
- **Iteration 1** can ship with a single deployment-level model. The consent check still runs on
  every request, so adding per-user model choice later changes data, not control flow.

## Personas

An `AgentSpec` is the unit a conversation runs under:

- a persona (system prompt template, voice);
- a toolset (names from the tool registry);
- a model policy (ordered catalogue ids, sampling defaults, budgets).

**Pedro** is the first. Who he is, how he speaks and how he handles edge cases are in
[`persona.md`](persona.md). That file is the reasoning behind his prompt and the voice rubric.

- **Prompts are versioned files**, not string literals in code. They live in
  `src/agent/personas/prompts/<persona>/v<N>.md`, inside the package so they ship in the image with
  the code that loads them. Each run records the prompt's content hash, so a trace or an eval result
  always says exactly which prompt produced it. A prompt change is then reviewable as a diff and
  measurable as an eval delta. A version is **frozen once its hash is recorded somewhere that's
  kept**: a committed eval baseline, or a run recorded by a deployed `agent`. From then on it's
  never edited, and a change is a new `v<N+1>.md`. Editing a frozen file would leave a recorded
  hash that no file in the repo produces. Until then the file is a draft and is edited in place.
  Freezing earlier would turn every wording fix before the first baseline into a new version that
  nothing ever referenced. Pedro's `v1.md` is a draft until the first baseline (PD-17) or the first
  recorded run.
- **Voice follows the brand charter's chapter IV** (`brand/brand-charter.html`): plain verbs, no
  hype on gains, no panic on losses, numbers doing the talking. The evals' rubric grader checks
  this rather than trusting the prompt to have achieved it. The rubric lives in `agent-evals`
  (`rubrics/voice/v<N>.md`), since the harness owns its graders.
- **v1 answers in English only.** A per-user reply-language setting is planned (PD-28). It will
  add a prompt version rather than branching inside one.
- A conversation is pinned to its persona at creation. History written under one persona's tools
  isn't replayed under another's.

## Context assembly and the RAG extension point

`ContextAssembler` builds each `ModelRequest`, in order:

1. The persona's system prompt.
2. Preloaded tool results: in v1, the user's holdings, fetched by the runner at the start of the
   turn (see "Holdings are preloaded, not chosen"). They come before the history so the prompt
   cache can hold them across turns, and they're never stored in the history.
3. Page context (see below).
4. Conversation history, trimmed by a `HistoryPolicy` to fit the model's context window from the
   catalogue.
5. *(Later)* retrieved context.

**Page context** is how "Pedro sees what the user sees" goes beyond "reads the same API". With
each message, `web` sends a small, schema-validated description of the page the user is on:

- the route (`/labs`, `/risk`, …);
- its parameters (e.g. the Labs mix, which already lives in the URL);
- the account filter, if any.

"What's wrong with this backtest?" then needs no clarification. Page context is *descriptive*: it
says where the user is, and Pedro fetches the figures through tools. That keeps a single source of
truth and keeps tampered page context from smuggling figures in. An unknown route is passed
through as "unknown page", never rejected.

**History policy, iteration 1:** keep whole recent turns that fit the budget, oldest first out,
and always keep tool-call/tool-result pairs together. The obvious next step, summarizing
dropped turns, is an open question. It's an interface, so swapping it touches nothing else.

**RAG (not a requirement yet) plugs in here and only here.** A future `Retriever` port, e.g.
over glossary entries, methodology docs or past conversations, adds context blocks in step 5, or
is exposed to the model as a read tool. Neither option touches the runner, the adapters or the
API. Where embeddings would live (pgvector in `app-postgres` is the obvious candidate) is a
schema decision for that later task.

## Chat UX contract with `web`

`agent` is presentation-free. `web` owns everything the user sees.

- **Transport.** Browser → `web` is a normal `POST` with the existing CSRF double-submit. `web`
  → `agent` returns `text/event-stream` of typed JSON `AgentEvent`s. `web` translates each event
  into an HTML fragment and streams that to the browser. `agent` never emits HTML, so `web` keeps
  sole control of escaping, the CSP and the brand rules. A JS-off browser gets the complete answer
  as one page render after the run finishes. `web` uses a small fetch-stream script rather than
  the htmx SSE extension, because EventSource is GET-only and can't carry the POST's body or CSRF
  token (decided in PD-24, [`web/docs/chat-ui.md`](../../web/docs/chat-ui.md)).
- **The panel** lives in `web`'s app shell, so it's available on every page and can attach that
  page's context.
- **Rendering model output.** Text is markdown, rendered server-side by `web` with raw HTML
  disabled and links restricted to same-origin routes. Model output is untrusted input, and an
  injected `<script>` or an off-site link is the XSS/phishing path. Figures render in
  `--font-mono` per the brand rules. A gain or loss colour on a figure Pedro *mentions* is out of
  scope for iteration 1, since colour needs a sign the renderer can trust.
- **Availability.** If `agent` is down or slow, `web`'s pages are unaffected. The panel says Pedro
  is unavailable. `web`'s `/health` doesn't probe `agent`, on the same reasoning it doesn't probe
  `auth` (`web/docs/architecture.md`, "/health does not probe auth").

## Action proposals (stage 2)

Pedro **proposes**, and the user **applies**.

- An `ActionProposal` is a discriminated union of typed, versioned kinds, e.g. `labs.set_mix`
  with a ticker→weight map. A proposal tool validates it (schema, plus "does this ticker exist"
  via a read tool) and emits it as an `action_proposed` event. It's stored on the message.
- `web` maps each kind it knows to one of its existing routes or URLs and renders a button.
  `labs.set_mix` becomes a link to `/labs?…`, since the Labs mix is already the URL
  (`web/docs/labs-ui.md`). Applying a proposal goes through `web`'s normal route, with CSRF, form
  validation and `portfolio`'s own checks, exactly as if the user had typed it. An unknown or
  newer-version kind is shown as text only, never executed.
- **Consequence: `agent` never needs a write scope.** No prompt injection can change a user's
  data, because nothing `agent` holds is able to.
- **Later:** a per-kind flag can let navigational, side-effect-free kinds (changing a backtest
  mix that's just a URL) apply automatically. Kinds that write data (recording a transaction)
  always require a click.

Rejected: *Pedro calls write endpoints with a write-scoped token*. It's more autonomous, but a
wrong model or an injected instruction then changes real records. Even with an undo, the user
learns about it after the fact.

## Persistence

**Database:** `app-postgres`, under its own role and schema `agent`, set up through the same
admin-role step `portfolio db init` uses for its own (`portfolio/docs/deployment.md`). It isn't a
fourth Postgres instance. Conversation content is sensitive, but it isn't credentials, and
`auth-postgres`'s isolation exists specifically for credentials. A per-service role already
fences `agent`'s tables from `portfolio`'s and vice versa.

**Conceptual entities only.** The tables are in [`schema.md`](schema.md), signed off in PD-6 per
[`.claude/rules/data-schema.md`](../../../.claude/rules/data-schema.md). All five tables are
under row-level security, as in `portfolio`.

- **Conversation:** owner `user_id` (a trusted plain UUID, no cross-database FK, as in
  `portfolio`), persona, title, and created/updated times.
- **Message:** belongs to a conversation, ordered. It holds role and content blocks (text, tool
  call, tool result, action proposal), mirroring the normalized `Message` type.
- **Run:** one per user turn. It records:
  - catalogue model id and adapter;
  - prompt hash;
  - status (`running` until it ends) and its typed outcome;
  - its OpenTelemetry trace id;
  - start and finish times.
  It's inserted when the user's message is saved, so its model calls have a run to belong to.
  Its spans (each model call and tool call, with timings) live in Phoenix, not in `agent`'s
  schema; the run's trace id links the two (see "Observability").
  The run holds no token or cost totals: those are derived from its model calls.
- **Model call:** one per call to a `ChatModel`, retries included, child of a run, written as
  each attempt finishes rather than at the end of the run. It records the
  four token counts (`input`, `output` including thinking, `cache_read`, `cache_write`, each 0 when
  the provider lacks the concept), the 1-hour-TTL part of `cache_write`, the cost snapshotted from the catalogue's pricing when the call
  finished (plus the pricing version used), a status (`ok`, `error`, `aborted`) and its latency.
  Failed and aborted calls are recorded with whatever usage the provider reported, since they can
  still bill. *Why per call, not per run:* a per-run total can't show which step spent the tokens
  or whether the prompt cache hit. *Why snapshot the cost:* a later price change must not rewrite
  past spend. A run's totals and a per-user daily budget are SUMs over these rows. See
  `.claude/rules/consumption.md` in this service. The fields the schema must hold, and why, are in
  [`observability.md`](observability.md) ("Fields PD-6's schema must hold").
- **Consent:** per user, an append-only log of choices: the policy, when it was set, and the text
  version shown. Each run references the row in force when it ran.

**Async database access.** A sync call inside an `async def` route blocks the event loop, which
is the failure `auth`'s doc warns against. So `agent` uses `shared.db.aio` (PD-9), a small helper
around `psycopg_pool.AsyncConnectionPool` with the same `connection_pool`/`transaction`/
`apply_schema` API as the sync one. The alternative, offloading each repository call to a thread,
works but spreads `to_thread` across every call site.

## Observability

The full design is in [`observability.md`](observability.md). In short, a run produces three
records with different jobs:

- **Container logs**, per [`.claude/rules/logging.md`](../../../.claude/rules/logging.md): a
  `run_started` line, one checkpoint per model call attempt and per tool call, and a
  `run_finished` summary whose outcome says whether the run answered, tripped a budget, was
  refused for consent or failed. Text with `key=value` pairs, through `shared.logging_config`.
- **Traces**, through the **OpenTelemetry SDK**: one trace per run (`invoke_agent`, `chat`,
  `execute_tool` spans per the GenAI conventions), exported in batches over OTLP to a
  **self-hosted Phoenix**, which stores them in `app-postgres` under its own schema and gives us a
  UI to read them. Eval runs send their spans to the same Phoenix under a separate project, which
  gives the eval harness the transcript viewer it otherwise lacks. We send `gen_ai.*` attributes
  only. A spike showed Phoenix reads them fully, so `agent` doesn't depend on any Phoenix package
  and can point the exporter at another OTLP backend. Traces are also raw material for future
  eval cases (see the eval doc's tier 3).
- **Consumption**, `model_calls`: one row per model call attempt, written by `observability/`'s
  service as the attempt finishes. Never from spans or Phoenix, because the batch processor drops
  spans when its queue is full or Phoenix is down, and spend must not be lossy.

**Never in logs, and never in production traces:** the delegated token, the session cookie,
provider API keys, and any content (user messages, prompts, model output, tool arguments and
results). Content is stored once, in `messages`; a span refers to it by id. That keeps portfolio
figures out of container logs and out of Phoenix, the same reasoning as `auth`'s
`log_parameter_max_length=0` keeping emails out of its logs. Eval runs, whose worlds are
synthetic, do record content in their spans, through a flag only the eval driver sets.

## Failure isolation and limits

- **Run boundary.** A run is the unit of failure. A provider error, a tool error or a tripped
  budget ends that run with a typed event, records the run with its status, and leaves the
  conversation usable for the next message.
- **A tool error is shown to the model**, as a tool result saying the tool failed. Pedro can then
  say "I couldn't load your risk figures", rather than the turn dying or the model inventing
  figures. The eval harness checks that it says so.
- **Persistence boundary.** The user's message is saved before the run starts. The assistant's
  message and the run record are saved when the run ends, whatever the outcome. A crash mid-run
  leaves a visible failed or incomplete run, never a silently missing turn. Partial assistant text
  from an aborted stream (a disconnect, a tripped budget) is kept and marked incomplete, not
  dropped, so the record shows what the user actually saw.
- **Limits.** There are per-turn budgets (above). A per-user daily token or cost budget comes
  later, and is needed before more than one trusted user has access, since every turn costs real
  money on a cloud provider. Concurrent runs per conversation: one; a second message while a run
  is streaming is rejected.

## Security review

`agent` is the most prompt-injection-exposed service in the system. Untrusted text reaches the
model from:

- the user's own messages;
- broker-imported fields (instrument names, descriptions);
- ticker metadata from `data-store`'s providers, via `portfolio`;
- later, retrieved documents.

The design assumes the model *will* sometimes follow an injected instruction, and limits what
that can achieve:

| Threat | Mitigation |
|---|---|
| Read another user's data | identity only from the verified JWT's `sub`; no tool argument carries identity; `portfolio` re-verifies |
| Modify data | no write scope exists; actions are proposals the user applies through `web` |
| Steal credentials | the token, cookie and API keys never enter model context, logs or traces |
| XSS / phishing via output | `web` renders markdown with raw HTML off and same-origin links only |
| Forged tokens | asymmetric signing: verifiers hold only public keys |
| Run away cost | per-turn budgets; per-user daily budget before wider access |
| Exfiltration to a third party | no tool fetches arbitrary URLs; the model can reach only `portfolio`, through the client; outbound network limited in code today, by an egress proxy later (see "Pedro's reach") |
| Calling a tool outside the persona's toolset, or one that writes | the pre-tool guard refuses it; `PortfolioClient` has no write method; the token is read-scoped and `portfolio` refuses it on write routes |
| Malformed or oversized tool arguments | validated against each tool's input model with `extra="forbid"`; arguments are dates and enums, never free text or URLs |
| Aiming a request elsewhere (SSRF) | every base URL comes from settings; no argument is a URL or a host |
| Injection in an instrument, issuer or account name | the field is listed as untrusted in the `ToolResult` and put in a labelled block (PD-12); the structural limits above hold even if the model follows it |
| A tampered page-context mix | schema-validated; it drives only a backtest over market data and holds no user data |
| Running up cost through tool loops | at most 8 model calls and 12 tool calls per turn; repeated calls reuse the turn's results; per-tool timeouts |
| A full takeover of the `agent` process | holds no credential beyond its own: no `portfolio` secret, no signing key, no other service's database; one user's read token, for minutes |
| Reading traces through Phoenix | production spans carry no content; Phoenix's UI and API sit behind its own auth (401 without a key, verified), are published on `127.0.0.1` only, and make no outbound calls |

Provider API keys come from the environment only, per
[`.claude/rules/security.md`](../../../.claude/rules/security.md). The tools in "Tools (v1)" are
covered above. Each new tool or data source repeats this review, since each is new attack surface.

## Deployment

**Built (PD-20):** `agent-db-init`, `agent-api`, the Dockerfile, `services/agent/docker-compose.yml`
and its `docker-compose.stakehold-net.yml` overlay. **Not built yet:** `phoenix` (with the traces
work, PD-23) and `agent`'s place in `scripts/stack.sh` and the smoke test (PD-27).

- **`agent-api`** runs `agent serve` on port 8003 (web is 8000, auth 8001, portfolio 8002).
  **It's never published to the host, in either compose file.** `web` is its only caller, over
  `stakehold-net`, and `agent` isn't a public edge. Standalone, it's checked through its container
  healthcheck or `docker exec`. The overlay joins `api` (only) to `stakehold-net` and points
  `AGENT_AUTH_JWKS_URL` at `auth-api`.
- **`agent-db-init`** runs `agent db init` once and exits. `api` waits on it
  (`service_completed_successfully`), for the reason `auth`'s doc gives: idempotent but not
  concurrency-safe schema application. Today it only creates role and schema `agent`, through
  `shared.db.roles.ensure_role_and_schema`. That's the admin-role step `portfolio db init` uses,
  moved into `shared` so the two tenants can't drift apart in how they keep the role's password
  out of the server log. PD-21 adds `schema.sql` and `agent_cross_user`. The role and its password
  come from `AGENT_DATABASE_URL`, the URL the app then connects with, so the two can't disagree.
  Because the shared step accepts any existing role, `db init` refuses a role agent-api mustn't
  hold. The role must be `agent` ([`schema.md`](schema.md)), so the URL can't name the admin role
  or another tenant's. It must not be the admin URL's user. An existing `agent` role that is a
  superuser or `BYPASSRLS` is refused rather than reused.
- **Reaching `app-postgres`: the `stakehold-app-db` network.** `app-postgres` is started by
  `portfolio`'s compose project (see [`portfolio`'s deployment doc](../../portfolio/docs/deployment.md)),
  and `agent`'s containers live in their own project. `portfolio`'s overlay attaches `postgres` to
  `stakehold-app-db`, an external network for the database's tenants only, and both `agent`
  containers join it. Two alternatives were rejected:
  - *`app-postgres` on `stakehold-net`:* it would let every container there (`web`, `auth-api`,
    `data-store-api`) open a connection to the application database.
  - *Through the host's published port:* it ties `agent` to `portfolio`'s host port mapping.

  **Known limitation:** Compose can't declare a dependency across projects, so `portfolio`'s stack,
  with its overlay, must be up before `agent`'s. A `db-init` run before `app-postgres` is up fails
  with a connection error, and `api` then doesn't start. `agent`'s compose file says so. PD-27
  puts the order in `scripts/stack.sh`, which already creates the network.
- **`phoenix`** (not built), the trace store and UI, from the `arizephoenix/phoenix` image pinned
  to an exact version, in the same compose file and on `stakehold-net`. It stores to
  `app-postgres` under its own role and schema `phoenix`, created by the same admin-role step as
  `agent`'s. Its UI port is published on `127.0.0.1` only. `agent-api` doesn't wait on it: a
  missing Phoenix loses spans, never a run. Its hardened settings are in
  [`observability.md`](observability.md) ("Phoenix deployment and configuration").
- **Dockerfile** built from the repo root with the multi-`COPY` of every workspace member, because
  `uv sync --frozen` resolves the whole workspace lock. Adding `agent` and `agent-evals` as
  members already required adding their `COPY` lines to every other image's Dockerfile. The eval
  harness's dependencies are kept out of every image by making `agent-evals` a root optional
  extra rather than a root dependency. That's verified, and lands with the first eval code; see
  the eval doc's "Packaging".
- **Environment.** `services/agent/.env.example` documents the built ones.
  - Built (PD-20): `AGENT_DATABASE_URL` (named per service, for the root `conftest.py`'s
    test-database guard; the only variable every command needs), `APP_POSTGRES_ADMIN_DATABASE_URL`
    (the instance's admin role, shared with `portfolio`, used only by `db init`),
    `AGENT_INTERNAL_SECRET` (shared with `web`), `AGENT_AUTH_JWKS_URL`, `AGENT_API_HOST`,
    `AGENT_API_PORT`, `AGENT_POOL_MIN_SIZE` / `AGENT_POOL_MAX_SIZE`. The compose file builds both
    database URLs from `APP_POSTGRES_*` and `AGENT_POSTGRES_USER` / `AGENT_POSTGRES_PASSWORD`,
    pointed at `app-postgres:5432`.
  - Planned credentials: provider API keys, and the Phoenix API key in
    `OTEL_EXPORTER_OTLP_HEADERS`. Phoenix's own: `PHOENIX_SECRET`,
    `PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD` and its database URL.
  - Planned behaviour-changing: `AGENT_PORTFOLIO_API_URL`, `AGENT_MODEL_CATALOGUE` (path), and a
    local-runtime base URL.
  - Tracing, the standard OpenTelemetry variables rather than our own:
    `OTEL_EXPORTER_OTLP_ENDPOINT` (Phoenix), `OTEL_SERVICE_NAME=agent`,
    `OTEL_RESOURCE_ATTRIBUTES=openinference.project.name=agent` (the Phoenix project),
    `OTEL_SDK_DISABLED` to turn tracing off, and `OTEL_BSP_*` to tune the batch processor. The
    exporter is wired in code, not chosen by `OTEL_TRACES_EXPORTER` (see
    [`observability.md`](observability.md)).
  - A local runtime on the host is reached from the container via `host.docker.internal`, which
    needs an `extra_hosts` entry on Linux.

## Testing

- **Unit tests:** `services/agent/tests/unit/`, with no `__init__.py`, per `CLAUDE.md`. The
  runner is driven by a **scripted fake `ChatModel`** that replays a fixed sequence of events, so
  loop behaviour is deterministic and free:
  - budgets;
  - tool-error handling;
  - event order;
  - consent refusals;
  - "identity never comes from args".
- **Import boundary:** a test asserts that no module under `src/agent` imports `agent_evals` or
  `pydantic_ai` (see "Provider abstraction").
- **Adapter conformance suite:** see "Provider abstraction". It runs on recorded responses in the
  normal unit run, with no network and no keys.
- **Integration tests:** persistence against the disposable `app-postgres` test instance
  (`docker-compose.test.yml`), under the root `conftest.py`'s guard.
- **Evals** are not tests. They live in `agent-evals` (on pydantic-evals), cost money, are
  statistical, and run only when started by hand, never in pre-commit or on a schedule. The
  exception is a free smoke run with the scripted fake model that checks the harness wiring. See
  [`../../agent-evals/docs/architecture.md`](../../agent-evals/docs/architecture.md).

## Open questions

- **Local runtime: Ollama or LM Studio.** Decide at rollout step 3, by running both through the
  conformance suite and the eval smoke suite with the same candidate models. Tool-calling
  reliability, not raw speed, is the likely deciding factor.
- **History beyond the context window.** Summarization vs hard truncation. Revisit when real
  conversations hit the budget.
- **Retention and deletion.** How long conversations are kept, and what deletes them when a user
  is removed. No user-deletion flow exists anywhere yet. Decide before wider access. Span
  retention in Phoenix is a separate, shorter setting; see
  [`observability.md`](observability.md) ("Open questions").
- **Does `web` move to delegated tokens too?** It would let `portfolio` drop the
  internal-secret-plus-`user_id` path entirely, closing `auth`'s "Open questions" item for all
  callers. That's not needed for Pedro. Revisit once `portfolio` supports both.
- **A dedicated eval service.** Not justified yet (see the eval doc). The trigger is online
  scoring of live conversations, or wanting eval history as a dashboard rather than files.
- **Web search (planned, not in v1).** Pedro will at some point need to search the web. It
  reverses three v1 decisions: "no tool fetches arbitrary URLs", "arguments are never free text"
  (a query is), and "outbound traffic goes only to the model provider". The recommended shape
  (medium confidence):
  - *Search, not fetch.* A search takes a query and returns snippets. A fetch takes a URL, and an
    injected instruction can aim it at an attacker's address with the user's figures in it. Pedro
    gets no tool that takes a URL.
  - *The provider's server-side search, not our own client.* `agent` then makes no new outbound
    connection, and no new company receives data under `cloud_allowed` other than the provider's
    own search partner, which the consent text must name. The cost is that local models don't get
    it, so the `ChatModel` port gains a `web_search` capability. The provider's limits (a domain
    allowlist, a cap on searches per turn) are to be checked against its docs when this starts.

  What it then needs:
  - labelled untrusted blocks for results, and an eval case with an injection in a result;
  - a cap on searches per turn and a domain allowlist, which limit (but don't remove) figures
    leaking out in queries;
  - a grounding rule: a web figure is cited and never presented as one of the user's figures;
  - a decision in `web` on rendering external citation links, which are same-origin only today;
  - per-search fees and the results' tokens counted against the turn's budgets.
- **Container isolation.** Left out of v1 by decision. Two parts:
  - *An egress proxy.* Outbound traffic is limited in code only (see "Pedro's reach"). Putting
    `agent` only on internal networks, with a proxy that allows only the configured provider's
    host, would make the limit hold even if a bug added an HTTP client.
  - *Container hardening:* non-root user, `read_only: true` with a tmpfs, `cap_drop: [ALL]`.

  Decide before wider access, alongside the per-user daily budget.
