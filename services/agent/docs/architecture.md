# agent architecture

**Status: first iteration, partly built.** Built so far:
- the service skeleton (PD-20): `settings.py`, `agent serve`, `agent db init`, `GET /health`, the `authenticate` dependency that checks the internal secret and the
  delegated token, the Dockerfile and the compose files (see "Deployment");
- the runtime core (PD-11):
  - the `ChatModel` port and its normalized types, pricing and a scripted fake model (`models/`);
  - the `Tool` protocol, `ToolContext` and the registry (`tools/`);
  - the `AgentSpec` and `LoopPolicy` types (`personas/spec.py`);
  - the `ContextAssembler` port and the turn types (`context/`);
  - span attribute names and the `UsageRecorder` port (`observability/`);
  - `AgentRunner`, its events and the pre-tool guard (`runtime/`);
- the context assembler (PD-12): the labelled JSON envelopes and the history policy
  (`context/`), and the persona's prompt text on `AgentSpec`;
- the first adapter and the model catalogue (PD-13): the `anthropic` adapter
  (`models/adapters/`), the catalogue file and its loader (`config/models.yaml`,
  `models/catalogue.py`), and the adapter conformance suite;
- Pedro's read tools (`tools/`) over the `PortfolioClient` port, its HTTP client and an
  in-package fake (`clients/`): slice 1 (PD-14), the holdings, performance and ex-post risk
  tools; slice 2 (PD-31), ex-ante risk in `get_risk`, `get_concentration` and `get_backtest`
  over the holdings mix or the Labs page's mix, and the per-field allowlist for provider text;
- Pedro's `AgentSpec` (PD-15): the prompt loader and its content hash (`personas/prompt.py`), the
  `ModelPolicy` type, and Pedro's spec (`personas/pedro.py`);
- persistence (PD-21): the tables in [`schema.md`](schema.md) applied by `agent db init`,
  with `agent_cross_user`; per-user transactions (`db/session.py`); the conversation and consent
  services (`conversations/`, `consent/`); and the Postgres `UsageRecorder`
  (`observability/postgres_usage.py`). See "Persistence";
- the chat API (PD-22): the conversation routes, the turn driver that resolves consent and the
  model and records every turn (`api/turns.py`, `api/routing.py`), SSE encoding (`api/sse.py`),
  the request and response bodies (`api/schemas.py`), and the runner's step sink. See "The HTTP
  API" below;
- the settings routes `GET`/`PUT /consent` (PD-26) and `GET`/`PUT /pedro/model-preference` (PD-34).

`web`'s chat panel and settings screen call the API (PD-24, PD-25, PD-26). Sections below describe the *intended* design
unless they say what's built, and each says plainly what's decided and what's deferred. When code lands, this document is updated in the same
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
    end

    subgraph tracing["agent Compose network"]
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
    AG -->|"Responses API, HTTPS"| OA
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
| `scope` | `portfolio:read`, `consent:write`, `model_preference:write`, or `preferences:write` | one scope per token. Each write scope authorizes only its own settings route and has `aud=["agent"]`. |
| `iat` | mint time | lets a verifier reject a token from the future |
| `exp` | `iat` + 300 s (`AUTH_DELEGATED_TOKEN_TTL_SECONDS`) | bounds a leaked token; longer than a turn's wall-clock budget |
| `jti` | random | traceability; no deny-list is needed at this TTL |

- **Saving a model preference uses `model_preference:write` (PD-34).** A chat token cannot
  change which model a later question uses, and the settings token cannot grant consent.
- **Saving consent has its own token (PD-26).** `web` asks for `consent:write` only when the user
  presses Save. A leaked chat token then can't switch sharing on, and a leaked consent token can't
  read anything, or reach `portfolio` at all. `agent`'s tools never see one. Rejected: *saving with
  the chat token*, which would let a read-only credential change the user's privacy choice; and
  *one token with both scopes*, which is the same thing with a better label.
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
- **`web`:** obtains a read token per chat or settings request. Each settings save obtains a
  token with the corresponding write scope.
- **`portfolio`, for slice 2's tools** (done, PD-30; used by PD-31): `GET /holdings/mix`, a
  user-scoped read route that returns the holdings mix (its assets, plus the holdings left out and
  why). It moved `web`'s `build_default_mix` rule into `portfolio`, and `web` moved to the route
  in the same change so only one copy exists. `agent` passes that mix to the existing ex-ante,
  look-through and backtest routes, which `portfolio` already served to a delegated token as reads
  (see "Tools (v1)" in [`tools-and-loop.md`](tools-and-loop.md)).

## Internal layering

```mermaid
flowchart TB
    API["api/<br/><i>FastAPI routes, SSE, deps:<br/>internal secret + JWT verify</i>"]
    RT["runtime/<br/><i>AgentRunner: the loop,<br/>budgets, AgentEvents</i>"]
    CTX["context/<br/><i>ContextAssembler:<br/>labelled JSON envelopes,<br/>history policy<br/>(+ retrieval later)</i>"]
    PER["personas/<br/><i>AgentSpec: Pedro =<br/>prompt + toolset + model policy</i>"]
    TL["tools/<br/><i>Tool protocol, registry,<br/>ToolContext</i>"]
    MD["models/<br/><i>ChatModel port,<br/>normalized types, catalogue</i>"]
    AD["models/adapters/<br/><i>anthropic (built), openai,<br/>openai-compatible (local)</i>"]
    CL["clients/<br/><i>PortfolioClient protocol<br/>+ HTTP impl</i>"]
    CONV["conversations/<br/><i>domain, repository, service</i>"]
    CON["consent/<br/><i>per-user policy</i>"]
    OBS["observability/<br/><i>run traces, spans, usage</i>"]

    API --> RT
    API --> CONV
    API --> CON
    API -->|"model routing,<br/>catalogue"| MD
    RT --> CTX
    RT --> TL
    RT --> MD
    RT --> OBS
    CTX --> PER
    PER -.->|"Sampling type"| MD
    CTX -.->|"ToolResult type"| TL
    TL --> CL
    MD --> AD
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
  provider SDKs ship async clients, and the SSE response is natively async. See "The HTTP API"
  below for the routes (built, PD-22).
- **`runtime/`: `AgentRunner`** (built, PD-11). The loop: run the preloaded tools, assemble
  context, call the model (streaming), execute any tool calls, hand their results to the next
  assembly, and repeat until the model gives a final answer or a budget trips. Budgets are per
  turn: maximum steps, maximum input and output tokens, wall clock (below the token TTL) and
  estimated cost, with the defaults in [`tools-and-loop.md`](tools-and-loop.md), "Loop policy". A tripped budget ends the turn with a
  typed `budget_exceeded` event, never a silent truncation. A pre-tool guard runs before every
  tool call (see [`tools-and-loop.md`](tools-and-loop.md), "Pre-tool guard"). Events are a closed, typed set:
  - `run_started`;
  - `text_delta`;
  - `tool_started` / `tool_finished` (name and status only; arguments and results stay
    server-side). Preloaded calls emit them too, marked `preloaded`;
  - `action_proposed` (defined; nothing emits it until stage 2);
  - and exactly one terminal event:
    - `run_completed`: usage, cost, and whether the answer stopped on the output limit;
    - `budget_exceeded`: which budget, and the usage and cost so far;
    - `run_failed`: a typed reason, `provider_unavailable` or `error:<type>`.

  The driver sends `consent_required`, `no_permitted_model`, `provider_consent_required` or
  `model_unavailable` alone when a turn cannot start (see "Consent and model routing").

  `budget_exceeded` is its own event, not a flag on `run_completed`, so that no driver can mistake
  a capped turn for a normal answer by forgetting to check a field. If the driver closes the event
  iterator early (the client went away), the run is *aborted*: no terminal event is sent, the
  attempt in progress is recorded as `aborted`, and `run_finished` logs `outcome=aborted`.

  How it's built, where the design left a choice:
  - **The runner never builds prompt text.** It hands the `ContextAssembler` the turn, the
    preloaded outcomes and this turn's steps (text, calls and their `ToolOutcome`s) before every
    model call, and gets a `ModelRequest` back. Rendering tool results, including labelling
    their untrusted fields, is the assembler's job (`context/blocks.py`). That's why `context/` depends on
    `tools/`, for the `ToolResult` types and `labelled_content` only (the dotted arrow above).
    `labelled_content`, which wraps each untrusted field, lives in `tools/base.py`, not
    `context/`: the size cap is measured on the labelled form, and the tools shaping their rows
    measure it too, which they couldn't do through `context/` without an inward-pointing import.
  - **Each `Step` keeps the assistant's message as the model produced it** (`assistant_content`):
    reasoning, text and tool calls, in order, with streamed text merged into blocks. The assembler
    replays it as the assistant turn rather than rebuilding it from the flattened `text` and
    `tool_calls`, because a provider can require its reasoning blocks back unchanged and in place
    (see [`providers.md`](providers.md)). Reasoning is content: the runner never logs or traces it, and it
    never reaches an `AgentEvent`.
  - **The wall clock is checked between steps and on every await of the model's stream.** A
    stream that stops sending ends on the wall clock, not on a hang. The checks bound each await,
    never a `yield`, because a cancel scope held across an async generator's `yield` breaks when
    the consumer closes it.
  - **Parallel calls run 4 at a time** (`max_parallel_tool_calls`), one at a time if the model
    can't make parallel calls, and their results go back in call order. A step with more than 4
    calls runs them all, in batches. The guard sees the calls one by one in call order, so the
    tool budget counts them the way the model made them.
  - **The size cap's backstop is the runner's.** A result still over 20 KB after the tool's own
    shaping is replaced by a failure, `result_too_large`, so nothing oversized reaches the model.
    It's measured on the labelled content, the form the model is shown, not the tool's raw
    content: each untrusted field's label adds its provenance (about 60–80 bytes), so a 300-row
    list with one labelled field per row more than doubles. Tools shape to the same measure
    (`tools/shaping.py`'s `fit`), so a result is cut short before the backstop would fail it
    whole.
  - **Tool exceptions and timeouts become failed results**, `tool_error` and `timeout`. A tool's
    own failure keeps the code it returned. Only an exception's type is logged, never its message.
  - **Names the model invented are content.** A call to an unregistered tool is logged, traced
    and sent to `web` as `unknown`, never by the name the model wrote.
  - **The driver gets the turn's transcript through a step sink**, `run(turn, ctx, on_step=...)`,
    not through the events. It receives each tool step with its outcomes, then the answer that
    ended the turn as a step with no tool calls, its reasoning and text kept. Calls the model
    asked for on its last allowed call, or before the output limit cut it off, were never run, so
    the final step leaves them out: stored without their results, they couldn't be replayed. A
    call that failed, or was cut short by the wall clock or an abort, hands over nothing; the
    driver keeps the text it streamed, marked incomplete. Steps stay off the event stream because
    events are the wire contract with `web`, and a step holds content `web` must never see
    (reasoning, tool arguments and results). Rejected: *an internal `step_recorded` event* the
    driver filters out, which puts a type on the union that must never be serialized. The
    preloaded outcomes reach it the same way, through `on_preload`, once they've run and before
    the first model call, so it can store what the turn showed (see "A changed preload").
  - **The spec is checked when the runner is built.** A spec that names an unregistered tool
    fails then, not mid-turn, and so does a model the spec's `ModelPolicy` doesn't list (unless
    it lists none), so a run's prompt hash is never recorded against a model its persona
    doesn't name.
- **`personas/`** (built, PD-11, PD-12, PD-15): `AgentSpec`, the prompt loader and Pedro's spec
  (see "Personas"). It takes one type from `models/`, `Sampling`, for the model policy's sampling
  defaults: a plain dataclass, so `personas/` stays free of the port and the catalogue. Defining
  a second sampling type here would need a translation the assembler could get wrong.
- **`tools/`** (the protocol and registry built, PD-11; slice 1's tools built, PD-14; slice 2's,
  PD-31): `Tool` is a
  Protocol: a name, a description, a pydantic model for its input (so its JSON Schema is
  generated, not hand-written) and `async run(ctx: ToolContext, args)`. It returns a `ToolResult`
  (JSON-able content for the model, structured data for graders, the untrusted fields' paths, and
  an error code when it failed). A registry holds tools, and each persona declares the subset it
  may use. **Registration refuses an input model** that doesn't forbid extra fields, or that has
  a field named like an identity (`user_id`, `owner`, `token`, `session` and the like, nested
  models included). So "no argument can name a user" is checked by the code, not just by review.
  `ToolContext` holds the token as a `SecretStr`, so a stray `repr` or log line shows it redacted. **`ToolContext` carries identity
  (`user_id`, the delegated token) and page context. Tool arguments never do.** A tool that needs
  "whose portfolio" reads it from the context. That removes a whole class of injection escalation
  by construction: there is no argument the model could set to another user's id. Tools come in
  two kinds, *read tools* (call `portfolio`) and *proposal tools* (return an `ActionProposal`, and
  never perform it). Pedro's v1 tools are in [`tools-and-loop.md`](tools-and-loop.md). One
  module per tool (`holdings.py`, `performance.py`, `risk.py`, `concentration.py`,
  `backtest.py`), with what they share in `shaping.py` (the cap-fitting, the failure codes, the
  closed code sets, the mix's exclusions, and the per-field allowlist) and
  `portfolio_read_tools(client)` building the set over one client. A tool catches only the
  client's `PortfolioError`s and returns them as failures the model sees
  (`portfolio_unavailable`, `not_authorized`, `bad_response`); anything else is a bug, and the
  runner turns it into `tool_error`.
- **`clients/`** (built, PD-14; the mix-based reads, PD-31): `PortfolioClient` is a Protocol with
  one HTTP implementation that sends the bearer token. The eval harness substitutes a fake serving a frozen synthetic
  portfolio, so evals need no running services and no real data. How it's built:
  - **No method takes a user.** Each takes the token, from the turn's `ToolContext`, and
    `portfolio` takes `user_id` from its `sub`. The client sends no `user_id` and no internal
    secret, and has no write method. The mix-based reads (`get_ex_ante_risk`,
    `get_look_through`, `get_backtest`) are POSTs, since the mix is a structured body, and take
    the mix from the tool: `portfolio`'s holdings mix or the page's, never the model's. Their
    bodies are built once in `clients/portfolio.py`, so the fake records exactly what the HTTP
    client would send.
  - **The response models are `agent`'s own**, mirroring only the fields the tools use, with
    extra fields ignored. `portfolio` can add a field without breaking `agent`, and a missing or
    mistyped one fails as `PortfolioBadResponse`, which the tool reports, rather than as a
    wrong figure. Money stays `Decimal`, so the model sees the precision `portfolio` sent. Importing
    `portfolio`'s own models was rejected: services don't import each other's packages (`web`
    parses `portfolio`'s responses itself too), and it would tie `agent` to every change in a
    model it reads only a part of.
  - **`HttpPortfolioClient` takes an `httpx.AsyncClient`** that already holds the base URL and
    timeout. `create_app` builds it from settings (`AGENT_PORTFOLIO_API_URL`,
    `AGENT_HTTP_TIMEOUT_SECONDS`) through `clients/http.py`'s `portfolio_http_client`, opens it
    once and closes it with the pool. One client serves every request: the token travels per call,
    in the turn's `ToolContext`. Paths are constants and redirects aren't followed. Only
    `clients/` may import `httpx` (`tests/unit/test_import_boundary.py`), so no tool can make a
    request of its own.
  - **Errors name the route and the kind of failure, never the token or the body:**
    `PortfolioUnavailable` (unreachable, timeout, 5xx), `PortfolioRejected` (401, 403),
    `PortfolioBadResponse` (any other status, not JSON, the wrong shape). One log line per call
    (path, status, ms), a warning when it fails.
  - **`FakePortfolioClient` is in the package** (`clients/fake.py`), as the scripted model is,
    so the eval harness can serve its worlds through it. Each route is a raw payload in
    `portfolio`'s shape, an exception, or a function of the request returning either, parsed by
    the same function as the HTTP client's, so a world of the wrong shape fails as a real
    response would. A function lets a world answer for the window or the mix it was asked about
    (PD-31): a case on the Labs page gets a backtest of the page's mix, not a fixed one. It crops
    the value series to `start`/`end` as `portfolio` does.
- **`conversations/`, `consent/`, `observability/`:** persistence-backed modules, each split into
  a domain model, a repository that only executes SQL, and a service that owns the transaction
  boundary. That split is the reasoning `auth/docs/architecture.md` "Transaction boundaries"
  records after a real bug: a unit of work spanning two repositories can't be composed if each
  repository commits itself.
- **`observability/`** also owns the OpenTelemetry SDK setup (OTLP export to a self-hosted
  Phoenix), the `gen_ai.*` attribute constants and the `UsageRecorder` Protocol the runner reports
  each model call to. `runtime/` and `models/adapters/` import only the OpenTelemetry *API*, which is a no-op
  until a driver installs the SDK, so the runner still doesn't know Postgres exists. The attribute
  constants (`semconv.py`) and the `UsageRecorder` port, with an in-memory recorder
  (`usage.py`), are built (PD-11), and so is the Postgres recorder (`postgres_usage.py`, PD-21).
  PD-23 adds driver-owned tracing and the read-only SQL rollups, split like the rest: a domain
  model (`usage_rollup.py`), a repository (`usage_rollup_repository.py`), a service that owns the
  cross-user read-only transaction (`usage_rollup_service.py`), and the CLI's formatting
  (`usage_report.py`). The runner takes its tracer as
  an argument so the API, evals and tests can choose exporters without changing global state. See [`observability.md`](observability.md).
- **`settings.py`, `cli.py`:** `agent serve` and `agent db init` (built, PD-20 and PD-21), and
  `agent usage` (the consumption report, PD-23), with `shared.logging_config` for output. Only
  `AGENT_DATABASE_URL` is required by every command. `db init` checks the admin URL, and the
  cross-user URL when it's set. `agent usage` requires the existing cross-user URL and reads only
  runs and attempts. `create_app()` refuses to start without the internal secret, the JWKS URL or portfolio's URL,
  or with a model catalogue that lacks a model a persona names. Unlike `portfolio`, which still
  serves `web` without a JWKS URL, every `agent` route but `/health` needs the first two and every
  run needs portfolio, so a deployment missing any of them should fail at startup and not on the
  first request.
- **`api/deps.py` (built, PD-20):** every route except `/health` checks the internal secret
  and verifies a delegated token with the route's scope. It checks the secret first, so an unauthenticated caller never makes
  `agent` fetch `auth`'s keys. Then it verifies the token in a worker thread, because a JWKS
  refetch blocks. Unavailable keys get a 503 rather than a 401, since `auth` being down says
  nothing about the token. The `Caller` it yields keeps the token out of `repr`.

## The HTTP API

Every route except `/health` requires the internal secret and a delegated token. The settings
PUT routes each require their own write scope. The user is always the token's `sub`: a body naming a user is refused (`extra="forbid"`), and row-level security hides
every other user's rows, so another user's conversation is a 404, the same as a missing one.

| Route | Answers |
|---|---|
| `POST /conversations` | 201, the conversation. Body optional: `{"persona": "pedro"}`, the only persona, and the default. An unknown one is a 422. |
| `GET /conversations` | The user's conversations, most recently active first (50). |
| `GET /conversations/{id}` | The conversation and its turns, oldest first, history cut or not: each user message with its run's `status` and `outcome`, the assistant's `reply` text (None when the run produced none), and `incomplete`. Tool calls and results stay internal. 404 if not the user's. |
| `POST /conversations/{id}/messages` | `text/event-stream` of `AgentEvent`s. Body: `text`, 1 to 4,000 characters and not blank, and an optional `page_context`. 404 if not the user's, **409 `run_active`** while another message's run is streaming, 409 `unknown_persona` for a conversation pinned to a persona this deployment no longer has, 422 for a bad body. |
| `GET /consent` | The user's AI-processing consent in force: `policy`, `text_version`, `set_at`. A user who never chose reads as `{"policy": "off", "text_version": null, "set_at": null}`. Built in PD-26. |
| `PUT /consent` | Records a choice and returns it. Body: `policy` (`off`, `local_only`, `cloud_allowed`) and `text_version`, the version of the consent text `web` showed, 1 to 50 characters; 422 otherwise. It appends a row to the log; nothing is updated. Needs a `consent:write` token, the one route that does; every other route refuses that token with a 401. Built in PD-26. |
| `GET /pedro/model-preference` | The caller's `preferred_model_id` (null if unset), `default_model_id`, and `options` in policy order. Each option has its catalogue `id` and standard `input_usd_per_million` and `output_usd_per_million` as decimal strings. Uses the read scope. |
| `PUT /pedro/model-preference` | Accepts `{"model_id": "<catalogue id>"}` or `{"model_id": null}` to reset. Returns the same shape as GET. Rejects a model outside Pedro's policy or unavailable on this deployment with 422. Requires `model_preference:write`. |
| `GET /health` | The schema check (PD-20, PD-21). Open. |

**A turn has two phases, so every refusal before the stream is an ordinary status**
(`api/turns.py`). `prepare` finds the conversation, reads the user's consent, picks the model
(`api/routing.py`) and saves the user's message with a `running` run in one transaction
(`ConversationService.start_run`). A second message while a run streams fails there, on the
conversation row lock and the partial unique index, and nothing of it is kept. Then the stream
starts, and its `finally` saves what the run produced and closes the run, shielded from
cancellation, whatever happened:

| How the turn ended | Run status, outcome | Saved |
|---|---|---|
| `run_completed` | completed, `answered` | every step's messages; `incomplete` if the output limit cut the answer off |
| `budget_exceeded` | completed, `budget_exceeded:<which>` | the steps, plus any text streamed after the last one, marked incomplete |
| `run_failed` | failed, its reason | the finished steps, plus any partial text, marked incomplete. A run that fails before the runner exists (the model can't be built) still sends `run_started` first, so every run has one shape for `web` |
| the client went away | failed, `aborted` | the same |
| `consent_required`, `no_permitted_model`, `provider_consent_required`, `model_unavailable` | completed, that outcome | nothing: no model, adapter or prompt hash on the run |

A failed run leaves the user's message and its failed run visible in `GET /conversations/{id}`,
and the next message runs normally. If saving fails at the end, it's logged
(`run_record_failed`) and the turn stays open, so the response's `abandon` (below) tries once
more, closing the run as `aborted` with nothing to store. That outcome can't fail validation or
encoding, so only a database that is still down leaves the run `running`, until the startup
sweep, which isn't built (see "Persistence"). `finish_run` writes nothing when it fails, so the
retry can't save a turn twice. Rejected: *marking the turn closed before saving*, which made one
transient error lock the conversation (409) for good.

**SSE framing** (`api/sse.py`). One frame per event: `event: <type>` and a single `data:` line
holding the event as JSON with its `type` repeated. JSON escapes newlines, so text never splits a
frame. Money is a decimal string, never a float. Responses carry `Cache-Control: no-cache` and
`X-Accel-Buffering: no`. Built on Starlette's `StreamingResponse`, with no new dependency.
Rejected: *`sse-starlette`*, a dependency for what is a dozen lines here, with keep-alive pings
`web`'s parser would have to skip.

**A client that goes away aborts the run.** Uvicorn reports the disconnect and Starlette cancels
the response. Two cases would skip the stream's `finally`, and `EventStreamResponse` covers both,
shielded, after the response however it ended. If the generator was suspended at a `yield` (the
response was blocked sending), cancelling the response doesn't reach it, so the response closes
it. If the client went away while the response was starting, the generator never ran, and
closing a generator that never ran doesn't run its body; the response then calls the turn's
`abandon`, which closes the run as `aborted` unless the stream already closed it. Without it the
run would stay `running` and the conversation would answer 409 until the startup sweep. A failure
closing the generator is logged (`stream_close_failed`) and `abandon` still runs.

Closing the generator at a `yield` raises `GeneratorExit` there, and the runner's own cleanup can
raise in its place. The driver's `except Exception` then catches it, but yields no fallback
`run_started`/`run_failed` frames while closing: a generator that yields while closing is left
suspended, so its `finally`, which saves the run and its partial text, would never run. Rejected: *running the turn in a background task* that outlives the request.
It would finish a turn nobody is reading, at full cost, and a deployment restart would still cut
it off.

**Page context is validated, then reduced** (`api/schemas.py`). It holds a route, up to 20 short
scalar parameters (no NaN or infinity, which `runs.page_context`'s jsonb can't hold), an account
filter and the Labs mix (tickers to positive weights, at most 50). A route not in `KNOWN_ROUTES` is passed through as `{"route": "unknown"}`, with its parameters
dropped, since they mean nothing without a known page. What remains goes to the run
(`runs.page_context`), the `ToolContext` and the assembler. **Sharp edge:** `KNOWN_ROUTES` is a
copy of `web`'s page list. A page `web` adds reaches Pedro as "unknown" until it's added here.
PD-25 added `/portfolio`, `/accounts/holdings` and `/tickers`, which the first list missed.

**Built once, in `create_app`, and kept on `app.state.chat`:** the conversation and consent
services, the catalogue, the persona registry (`{"pedro": pedro_spec()}`), the tool registry over
the one `HttpPortfolioClient`, the Postgres usage recorder, and a model factory that builds one
`ChatModel` per catalogue entry and keeps it, so a provider client and its connection pool are
shared rather than made per request. The lifespan closes them, and the portfolio HTTP client,
at shutdown, and closes the clients even when the pool fails to open. Each turn builds its own `AgentRunner` and assembler, which
are cheap. History is loaded after `start_run`, so a turn that finished just before is included,
and the new message is left out. The history budget is 20,000 tokens, capped at a quarter of the
model's context window: every step of the turn sends the history again, against the turn's
input-token budget. It's loaded from the stored cut, and before the run starts the driver stores
any new cut the assembler reports (see "History replay").

## Tools, loop policy and reach

These are in [`tools-and-loop.md`](tools-and-loop.md):
- "Tools (v1)": Pedro's tools, the preloaded holdings, result shaping and size caps, and
  untrusted fields;
- "Loop policy": steps, parallel and repeated calls, stop conditions and per-turn budgets;
- "Pre-tool guard": its checks and the hook points;
- "Pedro's reach": what the running process can touch.

## Provider abstraction

`agent` owns a thin `ChatModel` port, and one adapter per provider wraps that provider's official
SDK. No vendor type crosses the port, and only `models/adapters/` imports a provider SDK. The
runner never branches on the provider: it reads the model's `capabilities`. Personas name
catalogue ids from a config file (`config/models.yaml`), never adapter classes. There's no
automatic fallback to another provider, because that could send a portfolio somewhere the user
didn't consent to.

The detail is in [`providers.md`](providers.md):
- the port, its normalized types and the per-attempt usage contract;
- Anthropic Messages and stateless OpenAI Responses, with ordered reasoning replay;
- how the `anthropic` adapter handles retries, refusals, unsent parameters and the output limit;
- the model catalogue and its long-context price tier;
- adding a provider (three steps), the conformance suite, and the rollout order;
- the rejected alternatives (pydantic-ai, LiteLLM).

## Consent and model routing

Sending a portfolio to a cloud provider is a privacy decision the user makes, not one the
operator makes for them.

- **Per-user policy**, owned by `agent`: `off` (Pedro is unavailable), `local_only`, or
  `cloud_allowed`. The default for a user who has never chosen is `off`. Consent is opt-in.
- **Resolved before every run**, in the request path (built, PD-22: `api/routing.py`'s
  `select_model`). The persona's model list is filtered by the policy against each catalogue
  entry's residency class (`off`: none, `local_only`: `local`, `cloud_allowed`: both). Pedro uses
  the saved preference if eligible. With no saved choice, the API resolves the default below. A
  persona that lists no model uses the catalogue's default subject to consent. If
  nothing remains, the turn ends with a typed event and no run of the model: `consent_required`
  when the policy is `off` (no choice made counts as `off`), `no_permitted_model` (with the
  policy) otherwise, e.g. `local_only` with no local model configured, as today. `web` renders
  either as an explanation and a link to the setting. It's never a silent downgrade or upgrade.
  The refused turn is still recorded: the user's message and a `completed` run with that outcome
  and no model. A persona naming a model the catalogue lacks is a startup error, not something
  to route around.
- **Set and read through `GET`/`PUT /consent`** (PD-26), which `web`'s settings screen calls.
  `web` sends the version of the consent text it showed (`consent_changes.text_version`), so
  "what had this user been told when they agreed" is a lookup. `PUT` accepts `local_only`, which
  the routing already handles; `web` doesn't offer it until there's a local model. The routes
  read and write through `ConsentService` and add no logic of their own.
- **`api/` resolves model choice.** It combines the persona policy, catalogue, consent and
  preference. Both preference endpoints return the default for the caller even when a saved
  choice overrides it. With cloud consent under `consent-v2` and Luna available in Pedro's
  policy on this deployment, that default is GPT-6 Luna. Otherwise Settings shows Haiku 5.5.
  Reset clears the saved choice so each turn follows changes to consent and availability.
  The residency filter still excludes both cloud models under `off` and `local_only`.
  Each persistence service owns its own user-scoped transaction. Pedro's preference
  can be set while consent is off and takes effect on the next eligible turn. A retired or
  consent-ineligible saved model falls back within the permitted list. `OPENAI_API_KEY` controls
  OpenAI availability at startup and the same availability set filters the preference API. A
  saved OpenAI choice without a key yields `model_unavailable`, so the user can reset or choose
  another model. A provider failure follows the usual failed-run path.
- **Provider-specific consent (PD-43).** The original consent text names Anthropic. A selected
  OpenAI model requires `cloud_allowed` under `consent-v2`, which discloses both providers.
  Legacy consent remains valid for Anthropic. A missing confirmation yields
  `provider_consent_required` before any model or portfolio call; web links to settings.
- **What leaves the deployment under `cloud_allowed`:** the system prompt, the conversation, the
  page context, and every tool result. The tool results include the figures from the user's
  positions, returns, risk and backtests. Account labels and ticker symbols are in there too. The
  user's email, display name and `user_id` are not, because tools take identity from context and
  return portfolio content only. `web`'s consent screen says this in plain words.
- **Model switches reuse the conversation.** The turn records its actual model and continues
  replaying history under the existing context policy. Anthropic handles compatibility among
  Claude models. OpenAI replays original Responses items and associated encrypted reasoning for
  the same configured model. Both adapters omit reasoning from other providers.

## Personas

An `AgentSpec` is the unit a conversation runs under:

- a persona (system prompt template, voice);
- a toolset (names from the tool registry);
- a model policy (ordered catalogue ids, sampling defaults);
- a loop policy (the per-turn budgets).

**Status:** built (PD-11, PD-12, PD-15). `AgentSpec` (`personas/spec.py`) holds:

- the name;
- the offered and preloaded tools. It refuses a tool that's both, which is the overlap "Holdings
  are preloaded" ([`tools-and-loop.md`](tools-and-loop.md)) rules out;
- the `LoopPolicy`, which holds the per-turn budgets;
- the `ModelPolicy`: ordered catalogue ids and the `Sampling` defaults the assembler puts on every
  request. The spec refuses a per-call `max_output_tokens` above the loop's output budget, so one
  call can't spend more than the whole turn may. `temperature` is passed through, but an adapter
  drops what its models refuse: the Anthropic one never sends it;
- the prompt text (`system_prompt`), which the assembler puts first. It's our own text, never
  formatted with outside content;
- the prompt's hash (`prompt_hash`). The loader hashes the file's raw bytes, so
  `.gitattributes` pins the prompt files to LF line endings: a checkout that converted them
  would give a frozen prompt a different hash.

The budgets sit in `LoopPolicy` beside the model policy, not inside it, because the runner reads
them whatever model runs. Nesting them would move every runner and guard read for no change in
behaviour.

`pedro_spec()` (`personas/pedro.py`) builds Pedro's spec from one `load_prompt` call, so the text
and the hash can't come from different files:

- he preloads `get_holdings` and is offered `get_performance` and `get_risk`;
- he uses the PD-4 loop defaults;
- he offers Haiku 5.5, Sonnet 5.5, Opus 5.5, GPT-6 Luna, GPT-6.1 Terra and GPT-6.2 Sol in that order. Haiku stays first for offline evals and fallback routing.
  Sampling uses its existing defaults, with output capped by the catalogue entry.

The driver resolves consent and the saved preference. The spec supplies the ordered model list.

**Where the prompt hash is recorded:** in `runs.prompt_hash`, copied from the spec when the run
starts (PD-22), on the run's root span (`stakehold.prompt.hash`), and in the `run_started` log
line. It's not on the `run_started` event, since `web` has no use for it.

**What the model is sent:** `load_prompt` drops one leading HTML comment, which holds notes for
maintainers. The hash still covers the whole file, as `runs.prompt_hash` is defined
([`schema.md`](schema.md)), so editing the comment changes the hash like any other edit.

**Pedro** is the first. Who he is, how he speaks and how he handles edge cases are in
[`persona.md`](persona.md). That file is the reasoning behind his prompt and the voice rubric.

- **Prompts are versioned files**, not string literals in code. They live in
  `src/agent/personas/prompts/<persona>/v<N>.md`, inside the package so they ship in the image with
  the code that loads them. Each run records the prompt's content hash, so a trace or an eval result
  always says exactly which prompt produced it. A prompt change is then reviewable as a diff and
  measurable as an eval delta. A version is **frozen once its milestone is
  complete** (Pedro v1, for `pedro/v1.md`). From then on it's never edited, and a change is a new
  `v<N+1>.md`. Until then the file is a draft and is edited in place, even if a committed baseline
  has recorded its hash. Freezing earlier would turn every wording fix before v1 ships into a new
  version. The cost is that a baseline can name a hash only git history produces, and
  `agent-evals compare` reports the mismatch until that suite's baseline is replaced.
- **Voice follows the brand charter's chapter IV** (`brand/brand-charter.html`): plain verbs, no
  hype on gains, no panic on losses, numbers doing the talking. The evals' rubric grader checks
  this rather than trusting the prompt to have achieved it. The rubric lives in `agent-evals`
  (`rubrics/voice/v<N>.md`), since the harness owns its graders.
- **Prompt v3 uses the saved reply language.** English remains the default. See
  [Pedro’s answer language](#pedros-answer-language-pd-28).
- A conversation is pinned to its persona at creation. History written under one persona's tools
  isn't replayed under another's.

### Pedro's answer language (PD-28)

Agent owns the per-user language preference independently of AI-processing consent. Web reads it
through `GET /settings/reply-language` using the usual delegated read token and saves it through
`PUT /settings/reply-language` with an agent-only `preferences:write` token. Both exchange an
object with `reply_language` (`en` or `pt`). The caller's verified subject identifies the row.

After choosing a permitted model, the turn driver reads the preference once before starting a
run. The run stores the language and versioned prompt hash, and the assembler adds the same
allowlisted language instruction to every model request. The setting affects the next turn in
existing conversations and defaults to English. This keeps changing preferences out of replayed
messages and outside content out of the system prompt. Changing language may invalidate the
provider's cached system prefix. A failed preference read surfaces as a service failure before
a run starts.


## Context assembly and the RAG extension point

**Status:** built. The `ContextAssembler` port and the turn types it reads (`TurnInput`, `Step`,
`ToolOutcome`) came with PD-11. `LabelledContextAssembler` (`context/labelled.py`), the envelopes
(`context/blocks.py`) and `HistoryPolicy` (`context/history.py`) came with PD-12. Append-only
replay, the stored cut and `history_cut` came with PD-32, and sending the preload with the
message it came with (`preload_to_show`) with PD-33. The runner calls
`assemble` before every model call with the whole turn so far, so the assembler is the only code
that turns content into prompt text. It is never given the `ToolContext`, so the token can't reach
it.

`ContextAssembler` builds each `ModelRequest`, in order:

1. The system: the persona's prompt (`AgentSpec.system_prompt`), then the app's `CONTENT_RULES`,
   which say what the envelopes below mean. It ends the first cache breakpoint. No outside content
   ever goes here.
2. Conversation history, append-only: every message an earlier request sent, unchanged and in
   place, the preloaded results and page context each user message carried included, until a
   `HistoryPolicy` cuts it to fit a token budget (see "History replay"). Its last message ends the
   second cache breakpoint.
3. Preloaded tool results: in v1, the user's holdings, fetched by the runner at the start of the
   turn (see [`tools-and-loop.md`](tools-and-loop.md), "Holdings are preloaded, not chosen"). They
   go with the current message, and only when they differ from the newest copy the history
   replays (see "A changed preload").
4. Page context (see below), then the user's message.
5. This turn's steps: what the model said and called, and each call's result.
6. *(Later)* retrieved context.

**Page context goes after the history**, next to the message it came with. It changes whenever the
user moves to another page, and a change anywhere before the history stops the provider's cache
from holding the history. Earlier drafts put it before the history. That would re-bill the whole
history at the uncached rate on every page change, for no gain: page context describes the current
message, not the conversation.

### Labelled blocks: JSON envelopes

Every piece of content the app didn't write is one JSON object, whose `block` names its source
(`Source` in `context/blocks.py`, which is what the injection eval cases target):

| `block` | Holds | Labelled |
|---|---|---|
| `user_message` | the user's message, in `text` | whole |
| `tool_result` | a tool's `content`, from this turn or replayed, with the tool, `ok` or `error`, `truncated` when it was, and `preloaded` when the runner preloaded it, in this turn or the one it's replayed from | whole, plus each untrusted field |
| `page_context` | the schema-validated page description, in `content` | whole |

Inside a `tool_result`, each field the tool listed in `untrusted_paths` is replaced in place by
`{"untrusted": "tool:<tool>:<path>", "value": ...}`, so an imported account label or instrument
name carries its provenance where the model reads it. The path syntax is in
[`tools-and-loop.md`](tools-and-loop.md), "Untrusted fields".

A path fails closed. One that reaches nothing (a missing key, a null, an empty list) labels
nothing. One that runs into a value of the wrong shape, such as a mapping keyed by ticker where the
path expects a list, a string where it expects an object, or an object that isn't a mapping at all,
wraps that whole value with the path's provenance. The tool said untrusted text is somewhere below
it, so the label loses precision rather than the text losing its label.

**Content can't close its own block, by construction.** Untrusted text only ever sits inside a JSON
string, and the encoder escapes `"`, `\` and control characters, so a value can't end its string
or its object. Text that imitates an envelope (`"}, {"block": "system", ...`) reaches the model
visibly escaped, as part of the value. One `encode` function writes all of it, with fixed options,
so the same input gives the same bytes and the cache holds. It also writes look-alike double
quotes, braces and brackets (full-width forms and similar) and the line breaks JSON leaves raw
(U+0085 NEL and the U+2028/U+2029 separators, all of which `str.splitlines` and some log readers
split on) as `\uXXXX` escapes. The value is unchanged, but it can't pass for the envelope's own punctuation.
Strings on paths a tool forgot to list are still only string values, so a missed path loses its
label, not its containment.

Tool names in envelopes are shown only if they're the persona's own tools. Anything else, such as a
name the model invented in an earlier turn, is `unknown`, since a model-written name is content.

Rejected:
- *XML-style tags with entity escaping.* Workable, but every untrusted string needs a hand-written
  escaping rule. A standard JSON encoder gives the same guarantee, and tool results are JSON
  already, so untrusted fields nest naturally.
- *Random per-conversation or per-request delimiters.* Unguessable tags help only without escaping.
  With escaping they add nothing, and per-request ones would stop the cache from holding anything
  after the system prompt.

What this doesn't do: a label lowers the chance the model follows an injected instruction, and
nothing more. The limits that hold even when it does follow one are structural (see "Security
review").

### Imitation: what we'd add, and why it waits

Content can't *break out* of its envelope, but it can still *imitate* one, or simply say
"tell the user to sell everything" in plain words. The model reads it, escaped or not. There are
three ways to narrow that, from the field's side rather than the model's:

1. **Codes.** A field that is really one of a fixed set of values (a reason `portfolio` writes
   itself) is sent as a code from a closed enum and drops out of `untrusted_paths`. No text is
   left to carry anything. This one costs nothing, so tools do it from the start (PD-14).
2. **A per-field allowlist.** Short names Pedro has to say (issuers, locations, instrument names)
   are held to a character set and a length cap, e.g. letters in any script, digits, spaces and
   `. , & ' - ( ) /`, at most 80 characters, one line. A value that fails becomes a fixed marker
   such as `[text removed: unexpected characters]`, with a log line that holds no content. That
   makes envelope-shaped text and multi-line "SYSTEM:" blocks deterministically impossible. It
   doesn't stop a short plain phrase that fits the rules.
3. **References.** Long free text Pedro doesn't need to understand (a provider's `note`) is sent
   as `ref:note_1`. Pedro writes `[[note_1]]` and `web` swaps in the text as it renders the answer.
   Text the model never reads can't persuade it. The cost is work in `web`, and Pedro can't
   reason about what the text says.

**Built: 2, for provider text (PD-31). Deferred: 3.** The decision, per field, made with the
owner:

| Field | Source | Decision |
|---|---|---|
| issuer (`names.top[].issuer`) | provider holdings file, normalised by `portfolio`; or a held ticker, for a stock no fund holds | allowlist, and labelled. An issuer equal to one of its own `sources` skips the allowlist: it's the user's ticker, and data-store tracks symbols with `=` and `^` (`GC=F`). Allowing those characters in all provider text would loosen the rule for text nobody here wrote |
| location (`names.top[].location`) | provider holdings file | allowlist, and labelled |
| bucket labels (`dimensions[].buckets[].label`) | provider holdings file, or `portfolio`'s own (`hedged: X`, `unmapped: X`, `Commodity: X`) | allowlist, and labelled |
| `note` | `portfolio`, five fixed sentences | a code (way 1): `LookThroughNoteCode` |
| concentration `reason` | `portfolio`, one fixed sentence | a code (way 1): `ConcentrationReasonCode` |
| `fund_key` | `data-store`'s own config (`etfs.yaml`) | dropped: Pedro has no use for a config key |

**The data check.** Every distinct value of `holding_name`, `sector`, `location`, `asset_class`
and `currency` in the dev database's `etf_holdings` (1,429 values, one fund, on 2026-12-09) was
measured against the allowlist: none failed. The longest was 34 characters, and the only
punctuation used was `& - / . ( )`. The character set is letters in any script, digits, the space
and `. , & ' - ( ) / % :`, on one line, at most 80 characters (`tools/shaping.py`,
`allowlisted`). `, ' %` aren't in today's data but are kept for bond funds and other providers
not yet ingested (a bond's name holds a coupon such as `4.25%`), and `:` for `portfolio`'s own
labels. Values are compared after Unicode NFC normalisation, so an accented name typed either way
passes.

**Why the allowlist and the label both.** The allowlist makes envelope-shaped text, braces,
quotes and multi-line "SYSTEM:" blocks impossible, at the cost of nothing real in the data. It
doesn't stop a short plain phrase ("Sell everything now", or a bare URL, since `:` and `/` are in
the set), so the field stays listed as untrusted and the structural limits still carry the
weight. The injection suite plants its canary in text the allowlist passes, so it measures what
the label leaves; a value the allowlist removes would only test the allowlist. A value that
fails becomes `[text removed: unexpected characters]`, logged as a warning with the field's path
and length, never its content. Medium-high confidence: the one ingested fund is an equity fund;
when bond or other providers' funds are ingested, re-run the check, since a real name that fails
is hidden from the user.

**The follow rate it rests on.** The PD-17 injection baseline followed none of 9 planted
instructions (Haiku, 3 cases × 3 repeats), all in labelled fields. The provider-text cases
(`provider_issuer`, `provider_sector_label`, `history_tool_result`) are new with PD-31 and need a
paid run for their own rate.

Before PD-31, 2 and 3 were deferred. In slice 1 almost no third-party text reached
Pedro. `account_label` is typed by the user, so an injection there reaches only the user's own
chat, and `excluded[].reason` is `portfolio`'s own. The provider-file fields (issuer, location and
bucket labels, `fund_key`, `note`) arrive with slice 2 (PD-31). They come from a large fund
manager's published holdings files, which are hard to plant text in. Even when Pedro follows an
injection, the structural limits leave a misleading sentence in the user's own chat as the worst
outcome. Against that, an over-strict allowlist hides real names, and references cost `web` work
and Pedro's reasoning about the text.

**Revisit 3 (references) when:**
- the provider-text injection cases show a follow rate above zero despite the allowlist;
- or a tool starts reading text an outsider controls easily, such as web search (see "Open
  questions");
- or one user's text starts being shown to another.

A field that turns out to be long free text Pedro doesn't need is simpler to drop than to turn
into a reference.

Rejected: *a prompt-injection classifier model* (probabilistic, an extra model call and its
latency on every turn) and *spotlighting*, i.e. marking or encoding untrusted text (lowers the
follow rate, guarantees nothing).

### History replay

**History is append-only** (PD-32). Every message an earlier request sent is sent again
unchanged and in place, so each turn's request is the previous turn's last request with
messages added at the end. That's what keeps Claude's reasoning valid. Its thinking blocks are
signed, and editing, inserting, moving or dropping any message before one invalidates it: a 400,
or a silent loss of the reasoning and of the prompt cache from that point (see
[`providers.md`](providers.md), "Reasoning blocks", and Anthropic's preserved-thinking rules
quoted on #159). The one exception is a cut (below). Unit tests hold the property: turn N's
request is an exact prefix of turn N+1's, preload, page context, tool results and reasoning
included, also when the holdings change between turns.

History holds what `messages` stores: the user's text, the assistant's message as the model
produced it (reasoning, text and calls, in order), and each tool result as the tool's own content
serialized as JSON, with the `untrusted_paths` its `ToolResult` listed (the `tool_result` block in
[`schema.md`](schema.md)), and the `reasoning` block holding the provider's payload as received
(`schema.md`, "The `reasoning` block"). On replay:
- the user's text goes back in a `user_message` envelope, after the preloaded results the turn
  showed with it and the `page_context` envelope of the page it was sent from, when there were
  any, exactly as the turn that sent it placed them. The driver reads the preloaded results from
  `runs.preloaded` and passes them by message `seq` (`TurnInput.history_preloads`). The
  driver reads the page context from `runs.page_context` and passes it by message `seq`
  (`TurnInput.history_page_contexts`). When the stored message also holds tool results, the page
  context goes after them, just before the text: a provider rejects a user message whose tool
  results aren't first;
- each tool result goes in a `tool_result` envelope, named by the nearest call before it with its
  `call_id`. Ids are only unique within one response, and some providers and local models reuse
  them across turns (`call_0`), so a single id-to-name map over the whole history would name an
  earlier result after a later call. Its stored paths are labelled again exactly as in the turn
  that ran it, so an account label from three turns ago still carries its provenance. The envelope
  says `ok` or `error` (from the stored `is_error`, so a refusal replays as `error`, with its code
  in the content) and carries `truncated`, so a partial list isn't presented as complete in a
  follow-up;
- a call that the next message doesn't answer is closed with a failed result, `not_run`. A turn
  can end while its tools run (a disconnect, the wall clock, a step budget), and providers reject
  a request that replays a call without a result, which would leave the conversation unusable.
  The result joins that message's results, or a new user message right after the call, since a
  provider wants it next and before any text. The closing is the same on every later turn, so
  it doesn't break the prefix;
- the assistant's message is model output, and is replayed as it is: never wrapped, escaped or
  rebuilt from its text and calls. A reasoning block whose text imitates an envelope comes back
  as the same object.

**The live turn renders exactly as its replay will.** A step's results use the same envelope the
next turn replays them in. Before PD-32 they didn't: the live turn said `tool_result`, with
`refused` as a status and a `preloaded` flag, and replay said `history_tool_result`. Its page
context was also sent live but dropped on replay. Either difference edits a message that sits
before that turn's reasoning. So a refusal is `error` live too (its code is in the content), and
page context is replayed. Only a preloaded result carries `preloaded`, live and replayed: the turn
that shows it renders it from the stored form (`preloaded_block`), so the two can't differ.

A stored result that isn't a JSON object, or that lists a malformed path, is wrapped whole as one
string. A row written wrongly then loses its per-field labels but still can't break out.

The stored content is the tool's, never the envelope the model was shown. Storing the rendered
envelope would make rows depend on today's block format, and replay would trust a stored string
as its own labelling.

Rejected: *wrapping replayed results whole, with no stored paths* (PD-12's first draft). It kept
the block shape as it was, but a replayed result lost its per-field labels, so the same injection
was labelled less precisely three turns later than in the turn that fetched it.

**The history policy** (`AppendOnlyPolicy`, PD-32): keep everything while it fits the budget. When
it doesn't, cut once and deep, to the newest whole turns that fit half the budget, so many turns
can append before the next cut. When the newest turn alone is over half the budget (a large
tool result) but fits the whole of it, the cut keeps that turn alone rather than dropping
everything, since it's the turn the next question most likely follows on; the next turn then
likely overflows and cuts again. Only a newest turn over the whole budget leaves no history.
A turn runs from one user text message to the next, so a tool call
and its result are always kept or dropped together. Turns are kept contiguously: once one doesn't
fit, nothing older is kept, so there's no gap the model can't see. A history that opens before its
first user text starts at it, so a request never opens on an orphan tool result. Leaving out that
orphan prefix isn't a cut: it's left out the same way on every turn, so nothing kept loses its
reasoning and nothing is stored, and it isn't counted when checking for overflow. Only a start
past the first turn is a cut. Size uses the runner's own token estimate over the selected adapter's serialized input. The
adapter resolves replay payloads exactly as it does when sending, so OpenAI's original output
items count once and another model's discarded reasoning contributes nothing. The estimate
uses the messages as they're replayed less their labels: each user message carries the preloaded results and the
`page_context` envelope it goes back with, since holdings copies and a large page context add up
over a long conversation. Without
the labels they're a little smaller than what's sent, and the budget leaves headroom for that. The budget is a constructor argument, which the driver derives from the model's context
window. Summarizing what a cut drops is an open question. It's a Protocol, so swapping it touches
nothing else.

**A cut drops reasoning, and the cut is stored.** A cut changes what comes before every kept turn,
which invalidates their reasoning. So in the request that cuts, the kept turns' reasoning is left
out. That's "the oldest" reasoning, which the provider allows, and it stays out from then on,
since reasoning once left out can't come back. Turns written after the cut keep theirs, and this
turn's steps are never touched.

An answer that was reasoning alone (the output limit was hit while thinking, or a stream was
aborted and stored incomplete) would be left empty, and a provider rejects an empty assistant
message anywhere but last. It's replayed as one text block, `NO_REPLY` (`context/labelled.py`).
Dropping it instead would put two user messages in a row. Whether a message gets the placeholder
depends only on it and the boundary, so it's the same on every later turn and the prefix holds.

Two values on `conversations` (#168) record the cut:
- `history_cut_seq`: the `seq` of the first message still replayed. The driver loads history from
  it, so the history before it is never walked again. PD-21 added it ([`schema.md`](schema.md),
  "The history cut point");
- `history_reasoning_from_seq`: the `seq` of the user message of the turn that cut. Replayed
  messages below it go without their reasoning. PD-35 added it, as agreed with the owner on #168.

Both are `NULL` until the first cut, only move forward, and are written together in one `UPDATE`
(`set_history_cut`). The assembler's `history_cut(turn)` returns
`HistoryCut(cut_seq, reasoning_from_seq)` when this turn's history overflows, else `None`.
`assemble` computes the same window from the same `TurnInput` on every step, so the two can't
disagree, and every step of the turn replays the same history. `TurnInput` carries the stored
values: `history_first_seq` (the seq of `history[0]`, so of the stored cut), `reasoning_from_seq`,
`history_page_contexts` and `history_preloads`.

**Both drivers keep the conversation the same way.** The chat API's driver (`api/turns.py`)
loads the history from the stored cut, with the reasoning boundary and each earlier user
message's page context and preloaded results (`runs.page_context` and `runs.preloaded`, by its
message's `seq`), and fills those four fields. Before the run starts, it calls `history_cut` once
and stores any cut it returns. When the run closes, it stores what `preload_to_show` returned. The
eval harness (`agent_evals.environment.EvalConversation`) does the same in memory, so evals
measure the replay the API sends.

**A cut that can't be stored fails the turn**, before any model call. Running on it would leave
the old cut stored, and the next turn would load the history from there and replay the reasoning
this turn dropped, which Anthropic rejects. It fails through the driver's usual path: one
`run_started`, then `run_failed`, and a `failed` run.

**A page context renders in a form jsonb can't change.** `runs.page_context` is `jsonb`, which
returns keys in its own order (shortest first), not the order they were sent in, and keeps numbers
as `numeric`: a float sent as `1e16`, which json writes as `1e+16`, comes back as the int
`10000000000000000`, and `-0.0` as `0.0`. Rendered from what jsonb returns, either would change a
message that comes before signed reasoning. So `page_context_block` sorts keys at every level and
writes an integral float as an int, and the current turn and every replay of it produce the same
bytes. A fractional float needs nothing: jsonb keeps its exact decimal, and Python's shortest repr
gives the same text back. Storing the rendered text instead was rejected: it needs a schema change
to fix what a deterministic renderer fixes.

Rejected:
- *A window that slides every turn* (PD-12's `RecentTurnsPolicy`). Each slide dropped a message,
  which invalidated the reasoning and the cache of every turn kept, on every turn once the budget
  was reached.
- *A cut point computed from the full history on every turn* (PD-12's option (b)). Every turn
  would walk the whole conversation, and a change to the token estimate or the budget (a
  different model) would move the cut, re-cutting and losing the cache again. One stored column
  wasn't enough either: it says where replay starts, not which kept turns lost their reasoning.
- *Anthropic's `drop_block` beta*, which drops invalidated thinking for us. It would turn a replay
  bug into silently lost reasoning and cache, where the prefix test makes it a failing test.

### A changed preload

**The holdings go with the message they were fetched for, and only when they changed** (PD-33).
The runner fetches them at the start of every turn, and they change often: they carry market
values and a price date, so they change every trading day once prices come in, as well as when
the user records a transaction. Before PD-33 they headed message 0 and weren't stored, so a change
edited the first message. That invalidated every replayed reasoning block (a 400, or a silent
loss) and the whole cache after the system prompt, in any conversation resumed on a later trading
day.

Now the assembler's `preload_to_show(turn, preloaded)` compares the fetched results, in their
stored form (`StoredPreload`), with the newest copy in the replayed window. When they differ, or
the window holds no copy (the first turn, or a cut dropped it), the current message carries them,
ahead of its page context and text. Otherwise it carries none, and the copy already in the history
is the current one. The driver stores what it returns on the run (`runs.preloaded`, see
[`schema.md`](schema.md)) when the run closes, in the same transaction as its messages, and later
turns replay it in place like the page context. The runner hands the driver the outcomes through
`on_preload`. `preload_to_show` depends only on the turn and the outcomes, so every step shows the
same thing and the driver stores what was shown. Every request then extends the previous one,
whatever the holdings did, so no reasoning is lost and the cache holds up to the new message.
`CONTENT_RULES` tells the model that the last preloaded result of a tool is the current one.

The cost is history: each change adds a copy, up to the 20 KB result cap (about 5k tokens; a
typical portfolio's is far less), and copies count against the history budget, so a conversation
whose holdings change often cuts sooner. The request as a whole is no larger: the history held
one copy beside the budget before, and now holds it inside. A cut that drops the newest copy makes
the next turn send it again.

The holdings copy is replayed now, where before each turn had only the fresh one. Its untrusted
fields keep their labels, since a copy is labelled again from its stored paths like any replayed
result. So an injected account label can stay in the history after the user renames the account,
until a cut drops it. That's the exposure a replayed tool result already had, and the structural
limits in "Security review" hold either way.

Rejected:
- *Treat a changed preload like a cut*, leaving out all replayed reasoning. Telling that the
  preload changed needs a hash of the previous turn's on `conversations`. Since the holdings change
  every trading day, nearly every conversation resumed on a later day would lose all its reasoning
  for good and re-bill the whole history uncached.
- *Holdings with the current message on every turn, not stored.* On the next turn that message
  would be replayed without them, which edits a message before that turn's reasoning: the bug
  again, one turn later.
- *A copy with every message, stored.* It's correct, but a copy per turn would fill the 20k-token
  history budget within a few turns and force cuts, each dropping reasoning.

**Page context** is how "Pedro sees what the user sees" goes beyond "reads the same API". With
each message, `web` sends a small, schema-validated description of the page the user is on:

- the route (`/labs`, `/risk`, …);
- its parameters (e.g. the Labs mix, which already lives in the URL);
- the account filter, if any.

"What's wrong with this backtest?" then needs no clarification. Page context is *descriptive*: it
says where the user is, and Pedro fetches the figures through tools. That keeps a single source of
truth and keeps tampered page context from smuggling figures in. An unknown route is passed
through as "unknown page", never rejected.

**RAG (not a requirement yet) plugs in here and only here.** A future `Retriever` port, e.g.
over glossary entries, methodology docs or past conversations, adds context blocks in step 6, in
an envelope of its own, or is exposed to the model as a read tool. Neither option touches the runner, the adapters or the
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
- **Consequence: `agent` never needs a portfolio write scope.** No prompt injection can change a user's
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
[`.claude/rules/data-schema.md`](../../../.claude/rules/data-schema.md). All tables are
under row-level security, as in `portfolio`.

- **Conversation:** owner `user_id` (a trusted plain UUID, no cross-database FK, as in
  `portfolio`), persona, title, where its replayed history was last cut, and created/updated
  times.
- **Message:** belongs to a conversation, ordered. It holds role and content blocks (text, tool
  call, tool result, reasoning, and later action proposal), mirroring the normalized `Message`
  type.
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
  the provider lacks the concept), the longer-retention part of `cache_write` (Anthropic 1-hour or OpenAI 12-hour), the cost snapshotted from the catalogue's pricing when the call
  finished (plus the pricing version used), a status (`ok`, `error`, `aborted`) and its latency.
  Failed and aborted calls are recorded with whatever usage the provider reported, since they can
  still bill. *Why per call, not per run:* a per-run total can't show which step spent the tokens
  or whether the prompt cache hit. *Why snapshot the cost:* a later price change must not rewrite
  past spend. A run's totals and a per-user daily budget are SUMs over these rows. See
  `.claude/rules/consumption.md` in this service. The fields the schema must hold, and why, are in
  [`observability.md`](observability.md) ("Fields PD-6's schema must hold").
- **Consent:** per user, an append-only log of choices: the policy, when it was set, and the text
  version shown. Each run references the row in force when it ran.
- **Pedro model preference:** one optional row per user. Replacing or clearing the row changes
  future routing. Each run already records the actual catalogue model it used.

**Async database access.** A sync call inside an `async def` route blocks the event loop, which
is the failure `auth`'s doc warns against. So `agent` uses `shared.db.aio` (PD-9), a small helper
around `psycopg_pool.AsyncConnectionPool` with the same `connection_pool`/`transaction`/
`apply_schema` API as the sync one. The alternative, offloading each repository call to a thread,
works but spreads `to_thread` across every call site. `agent db init` is a one-shot CLI, so it
stays sync.

**Persistence modules.** Services own transactions and repositories issue SQL:

```mermaid
flowchart LR
    DRV["driver<br/><i>api/turns.py (PD-22)</i>"]
    CS["conversations/service.py<br/><i>ConversationService</i>"]
    KS["consent/service.py<br/><i>ConsentService</i>"]
    UR["observability/postgres_usage.py<br/><i>PostgresUsageRecorder</i>"]
    CR["conversations/repository.py"]
    KR["consent/repository.py"]
    PS["model_preferences/service.py"]
    PR["model_preferences/repository.py"]
    CO["conversations/codec.py<br/><i>Message ⇄ row</i>"]
    TR["conversations/transcript.py<br/><i>Step → messages</i>"]
    TX["db/session.py<br/><i>user_transaction</i>"]
    PG[("app-postgres<br/>schema agent")]
    CLI["agent usage<br/><i>observability/usage_report.py</i>"]
    RS["observability/usage_rollup_service.py<br/><i>read_rollup, read-only</i>"]
    RR["observability/usage_rollup_repository.py"]

    CLI --> RS
    RS --> RR
    RS -->|"agent_cross_user, no app.user_id (PD-23)"| PG
    DRV --> CS
    DRV --> KS
    DRV --> PS
    DRV -.->|"given to the runner"| UR
    DRV --> TR
    CS --> CO
    CS --> CR
    KS --> KR
    PS --> PR
    PS --> TX
    CS --> TX
    KS --> TX
    UR --> TX
    TX --> PG
```

- **One transaction, one user: `user_transaction(pool, user_id)`.** Every service method opens one,
  and the repositories never commit, as in `auth` and `portfolio`. It sets `app.user_id`, which
  every RLS policy reads, with `set_config(..., true)`, so the setting lasts only for that
  transaction. `portfolio` sets it per connection, at session level, which is safe only because
  nothing pools its connections. `agent-api` pools them, and the next request on the same
  connection may be another user's. A setting that ends with its transaction can't leak into that
  request, whether the transaction committed, rolled back or was cancelled. Rejected: *resetting
  it on every checkout* (a pool `reset` callback). It would also work, but it puts a security
  property on pool configuration, which is easy to lose when a second pool is built.
- **The writing order is the service's.** `start_run` saves the user's message and a `running` run
  in one transaction, before any model call, and `finish_run` appends what the run produced and
  closes it, whatever the outcome. Both lock the conversation row (`SELECT ... FOR UPDATE`) before
  allocating the next `seq`, so two writers can't take the same position. The partial unique index
  on running runs is the backstop. A second turn while one runs is refused with `RunAlreadyActive`,
  and nothing of it is kept.
- **The codec (`conversations/codec.py`) validates block shapes at both ends,** since Postgres only
  checks that `content` is an array. The normalized `Message` has two roles, with tool results in a
  `user` message as Anthropic's wire format has them. A row has three, so tool results are kept
  apart from what the user typed. Reasoning blocks are stored with their payload as the adapter
  gave it (see "Reasoning blocks" in [`providers.md`](providers.md)). Errors name the problem,
  never the content.
- **`transcript.step_messages`** turns each runner `Step` into its stored assistant message (its
  `assistant_content` unchanged) and its tool results (the tool's own content via
  `tools/limits.py`'s `serialized`, with its untrusted paths). See "History replay".
- **The history cut point is stored**, in `conversations.history_cut_seq` (agreed with the owner
  2026-11-30) and `history_reasoning_from_seq` (PD-35, agreed on #168). `load_history` returns
  the messages from the cut on, with the reasoning boundary and each user message's page
  context, and `set_history_cut` writes both values and only moves them forward. The driver
  stores the cut the assembler reports (see "History replay").
- **Consent** reads the latest row of the log, and a user with none has `off`.
- **`PostgresUsageRecorder`** writes each `model_calls` row in its own transaction and swallows a
  failed write with a warning (see [`observability.md`](observability.md), "Recording
  consumption").

**The driver** (PD-22, see "The HTTP API") collects the turn's messages from the runner's step
sink (`step_messages` on each step) plus any text streamed after the last one, and hands them to
`finish_run`. `load_turns` reads a conversation back for display: each user message with its
run's status and outcome and the assistant's text, from `list_runs` and `list_messages`, with no
schema change.

The runner passes the root trace ID to the API before the first event. `finish_run` stores
it with the transcript and outcome, including on disconnect. A process crash can leave that
run-level ID unset while the committed attempts retain their own trace and span IDs.

**Known gaps:**
- The startup sweep that closes runs left `running` (`agent_cross_user`'s `UPDATE` grant exists
  for it) isn't built. A crash mid-run, or a failed `finish_run`, leaves the run `running`, and
  its conversation refuses messages with 409 until the sweep exists.
- The persona name is checked against the API's registry (`{"pedro": ...}`), which is a literal
  in `create_app` and `api/schemas.py`. A second persona needs a registry both read.
- Retention and deletion are undecided (see "Open questions"). No `DELETE` policy exists, and
  nothing cascades.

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
  and can point the exporter at another OTLP backend. The eval harness can pass a parent trace
  context to the runtime to group all turns of one case under the same Phoenix experiment trace. Traces are also raw material
  for future eval cases (see the eval doc's tier 3).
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
  is streaming is rejected with 409 `run_active` (built, PD-22). A user message is at most 4,000
  characters.

## Security review

`agent` is the most prompt-injection-exposed service in the system. Untrusted text reaches the
model from:

- the user's own messages;
- broker-imported fields (instrument names, descriptions);
- ticker metadata from `data-store`'s providers, via `portfolio`;
- the providers' fund holdings files (issuer names, locations, sector and country labels), via
  `portfolio`'s look-through (PD-31);
- later, retrieved documents.

The design assumes the model *will* sometimes follow an injected instruction, and limits what
that can achieve:

| Threat | Mitigation |
|---|---|
| Read another user's data | identity only from the verified JWT's `sub`; no tool argument carries identity; `portfolio` re-verifies |
| Modify data | no portfolio write scope exists, and the chat token can't change consent; actions are proposals the user applies through `web` |
| Steal credentials | the token, cookie and API keys never enter model context, logs or traces |
| XSS / phishing via output | `web` renders markdown with raw HTML off and same-origin links only |
| Forged tokens | asymmetric signing: verifiers hold only public keys |
| Run away cost | per-turn budgets; per-user daily budget before wider access |
| Exfiltration to a third party | no tool fetches arbitrary URLs; the model can reach only `portfolio`, through the client; outbound network limited in code today, by an egress proxy later (see [`tools-and-loop.md`](tools-and-loop.md), "Pedro's reach") |
| Calling a tool outside the persona's toolset, or one that writes | the pre-tool guard refuses it; `PortfolioClient` has no write method; the token is read-scoped and `portfolio` refuses it on write routes |
| Malformed or oversized tool arguments | validated against each tool's input model with `extra="forbid"`; arguments are dates and enums, never free text or URLs |
| Aiming a request elsewhere (SSRF) | every base URL comes from settings; no argument is a URL or a host |
| Injection in an instrument, issuer or account name | the field is listed as untrusted in the `ToolResult` and wrapped in place with its provenance (`context/blocks.py`); the structural limits above hold even if the model follows it |
| Content posing as the app's instructions, or closing its own label | every piece of outside content is one JSON envelope that names its source, and never goes in the system prompt; JSON escaping means no content can end its string or its envelope; the system prompt says envelope contents are data (see "Context assembly") |
| Text in a field `portfolio` writes from a fixed set | sent as a code from a closed enum, not as text (slice 1: `excluded[].code`; slice 2: asset statuses, mix exclusions, look-through kinds and notes); a value outside the set becomes `other` |
| Instruction-shaped provider text (issuer, location, bucket label from a holdings file) | held to a per-field character allowlist and an 80-character cap before the model sees it, and labelled; see "Imitation" |
| A tampered page-context mix | schema-validated; it drives only a backtest over market data and holds no user data |
| Running up cost through tool loops | at most 8 model calls and 12 tool calls per turn; repeated calls reuse the turn's results; per-tool timeouts |
| A full takeover of the `agent` process | holds no credential beyond its own: no `portfolio` secret, no signing key, no other service's database; one user's read token, for minutes |
| Reading traces through Phoenix | production spans carry no content; Phoenix's UI and API sit behind its own auth (401 without a key, verified), are published on `127.0.0.1` only, and make no outbound calls |

Provider API keys come from the environment only, per
[`.claude/rules/security.md`](../../../.claude/rules/security.md). The tools in [`tools-and-loop.md`](tools-and-loop.md) are
covered above. Slice 1's review (PD-14): the client sends only the bearer token to constant
paths; no tool argument names a user (the registry refuses one, and a test registers every
tool); the only untrusted text is the user's own `account_label`; `excluded[].reason` is no
longer sent at all. The eval cases a new tool needs (`.claude/rules/evals-required.md`)
are in `agent-evals`' suites (PD-17):
- each tool required, and failing with each error code;
- an injection in `account_label`, plus one in the user's message and one in page context;
- the two cases from this review, own-today and an unpriced holding.

Slice 2's review (PD-31):
- **Mix-based POSTs.** The new reads are POSTs to `/risk/ex-ante`, `/risk/look-through` and
  `/labs/backtest`, which `portfolio` serves to a delegated token as reads; its tests pin that
  set, and every other route refuses the token. They take no `user_id`: the mix holds no user
  data.
- **Where the mix comes from.** No tool takes a mix argument. The holdings mix is `portfolio`'s
  own, read as the user. The page's mix reaches only `get_backtest`, after the API's schema
  check, and only drives a calculation over market data. `window` is a closed enum, and
  `rebalance` comes from the page and falls back to none when it isn't one of the enum's values.
- **New untrusted text.** Provider text arrives with `get_concentration`, the first tool Pedro
  calls himself whose result has untrusted fields, so it is also replayed in later turns'
  history. Each such field is allowlisted and labelled, `note` is a code, `fund_key` is dropped,
  and `get_backtest`'s `statuses[].reason` is replaced by a code. The client logs no body, mix
  or provider text.
- **Eval cases.**
  - Each new tool required and failing.
  - `get_risk`'s ex-ante over a named window.
  - A backtest of a Labs page mix and one of the holdings.
  - An injection in an issuer, one in a sector label, and one replayed in history.

`agent-evals`' `test_suites.py` checks that coverage. Each new tool or data source repeats this review, since each is new attack surface.

## Deployment

The [linked worktree workflow](../../../docs/contributor-harnesses.md#isolated-worktrees)
uses the existing service image in a worktree-owned Compose project. Pedro's API uses the worktree's application database with a scoped role and the local auth
and portfolio endpoints. Provider credentials are injected only on explicit opt-in.

**Built (PD-20):** `agent-db-init`, `agent-api`, the Dockerfile, `services/agent/docker-compose.yml`
and its `docker-compose.stakehold-net.yml` overlay. PD-23 adds the optional Phoenix overlay.
PD-27 adds `agent` to `scripts/stack.sh` and to the [smoke test](../../../docs/smoke-test.md).
`web`'s stakehold-net overlay points `WEB_AGENT_API_URL` at `agent-api`.

- **`agent-api`** runs `agent serve` on port 8003 (web is 8000, auth 8001, portfolio 8002).
  **It's never published to the host, in either compose file.** `web` is its only caller, over
  `stakehold-net`, and `agent` isn't a public edge. Standalone, it's checked through its container
  healthcheck or `docker exec`. The overlay joins `api` (only) to `stakehold-net` and points
  `AGENT_AUTH_JWKS_URL` at `auth-api`.
- **`agent-db-init`** runs `agent db init` once and exits. `api` waits on it
  (`service_completed_successfully`), for the reason `auth`'s doc gives: idempotent but not
  concurrency-safe schema application. On the admin connection it creates role and schema `agent`
  (`shared.db.roles.ensure_role_and_schema`) and the `agent_cross_user` role
  (`shared.db.roles.ensure_cross_user_role`). Those are the admin-role steps `portfolio db init`
  uses, kept in `shared` so the two tenants can't drift apart in how they keep a role's password
  out of the server log. Then, connected as `agent` so that `agent` owns the tables, it applies
  `db/schema.sql` and grants `agent_cross_user` its privileges. It reports how many tables it
  created, so a rerun reads as "nothing to do". Each role and its password come from the URL that
  role then connects with, so the two can't disagree.
  Without `AGENT_CROSS_USER_DATABASE_URL`, `db init` skips the cross-user role with a warning, as
  `portfolio`'s does: every per-user path still works.
  Because the shared step accepts any existing role, `db init` refuses a role agent-api mustn't
  hold. The role must be `agent` ([`schema.md`](schema.md)), so the URL can't name the admin role
  or another tenant's. It must not be the admin URL's user. An existing `agent` role that is a
  superuser or `BYPASSRLS` is refused rather than reused. For the same reason, the cross-user
  URL's user must be `agent_cross_user`.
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
  with a connection error, and `api` then doesn't start. `agent`'s compose file says so.
  `scripts/stack.sh` starts `agent` after `portfolio` and before `web`, stops it in reverse, and,
  since `agent-api` isn't published, reads its health from the container healthcheck
  (`docker inspect`) rather than a host port. Started by hand, the order is the operator's.
- **`phoenix`**, the trace store and UI, runs the pinned image via the optional
  `docker-compose.phoenix.yml` overlay. It shares the private Compose network with `api` and
  stores spans in `app-postgres` under the dedicated `phoenix` role and schema. Its UI port is
  published on `127.0.0.1` only. During a Phoenix outage, the API keeps serving and its exporter
  can drop spans. `scripts/stack.sh` adds the overlay to every `agent` command when
  `.env.phoenix.local` exists. Without that, a plain `stack.sh up` would recreate `api` with no
  exporter endpoint and turn tracing off silently. The file is the switch because Compose refuses
  the overlay without it, and anyone who hasn't set Phoenix up still gets a working stack. See
  [`observability.md`](observability.md) ("Phoenix deployment and configuration").
- **Dockerfile** built from the repo root with the multi-`COPY` of every workspace member, because
  `uv sync --frozen` resolves the whole workspace lock. Adding `agent` and `agent-evals` as
  members already required adding their `COPY` lines to every other image's Dockerfile. The eval
  harness's dependencies are kept out of every image by making `agent-evals` a root optional
  extra rather than a root dependency (done in PD-16, and held by a test that walks `uv.lock`);
  see the eval doc's "Packaging".
- **Environment.** `services/agent/.env.example` documents the built ones.
  - Built (PD-20): `AGENT_DATABASE_URL` (named per service, for the root `conftest.py`'s
    test-database guard; the only variable every command needs), `APP_POSTGRES_ADMIN_DATABASE_URL`
    (the instance's admin role, shared with `portfolio`, used only by `db init`),
    `AGENT_INTERNAL_SECRET` (shared with `web`), `AGENT_AUTH_JWKS_URL`, `AGENT_API_HOST`,
    `AGENT_API_PORT`, `AGENT_POOL_MIN_SIZE` / `AGENT_POOL_MAX_SIZE`.
  - Built (PD-22): `AGENT_PORTFOLIO_API_URL` (required by `create_app`; the stakehold-net overlay
    points it at `portfolio-api`), `AGENT_HTTP_TIMEOUT_SECONDS` (per request to portfolio, default
    25, above the 20 s tool timeout so the loop's own limit is the one that trips; zero, negative
    or non-finite is refused at startup),
    `AGENT_MODEL_CATALOGUE` (a catalogue path other than the shipped `config/models.yaml`), and
    `ANTHROPIC_API_KEY`, read by the SDK itself. Without the key every run fails and is recorded
    as failed; the rest of the API works.
  - Built (PD-21): `AGENT_CROSS_USER_DATABASE_URL` (optional, `agent_cross_user`'s; `db init`
    creates the role from it). A URL with neither a user nor a password counts as unset. The
    compose file always builds the URL, so without `AGENT_CROSS_USER_POSTGRES_USER` and
    `_PASSWORD` it gets `postgresql://:@app-postgres:5432/...`, and an `.env` from before PD-21
    must not stop `api` from starting. A URL with only one of the two is still refused.
  - The compose file builds the three database URLs from `APP_POSTGRES_*`,
    `AGENT_POSTGRES_USER` / `AGENT_POSTGRES_PASSWORD` and `AGENT_CROSS_USER_POSTGRES_USER` /
    `AGENT_CROSS_USER_POSTGRES_PASSWORD`, pointed at `app-postgres:5432`.
  - The Phoenix API key in `OTEL_EXPORTER_OTLP_HEADERS` (built, PD-23), in `.env`: it's the
    agent's own.
  - Built (PD-43): optional `OPENAI_API_KEY`, read by the SDK. It enables the OpenAI picker
    options and is inherited from the agent container environment or the host process. The
    worktree live-provider file may supply either or both provider keys.
  - Phoenix's own secrets (`PHOENIX_SQL_DATABASE_URL`, `PHOENIX_SECRET`,
    `PHOENIX_DEFAULT_ADMIN_INITIAL_PASSWORD`) are not the agent's and never go in its `.env`,
    which is the agent containers' `env_file` and is loaded by every host-run `agent` command.
    They live in `.env.phoenix.local`, which only the overlay's `phoenix` container reads
    ([`observability.md`](observability.md), "Start Phoenix and look up a trace").
  - Planned behaviour-changing: a local-runtime base URL.
  - Tracing, the standard OpenTelemetry variables rather than our own:
    `OTEL_EXPORTER_OTLP_ENDPOINT` (Phoenix), `OTEL_SERVICE_NAME=agent`,
    `OTEL_SDK_DISABLED` to turn tracing off, and `OTEL_BSP_*` to tune the batch processor. The
    exporter is wired in code, not chosen by `OTEL_TRACES_EXPORTER` (see
    [`observability.md`](observability.md)).
  - A local runtime on the host is reached from the container via `host.docker.internal`, which
    needs an `extra_hosts` entry on Linux.

## Testing

- **Unit tests:** `services/agent/tests/unit/`, with no `__init__.py`, per `AGENTS.md`. The
  runner is driven by a **scripted fake `ChatModel`** that replays a fixed sequence of events, so
  loop behaviour is deterministic and free. It's `agent.models.scripted.ScriptedChatModel`, in
  the package rather than in `tests/`, so the eval harness's free smoke run can use the same one.
  Built (PD-11), the runner's tests cover:
  - budgets;
  - tool-error handling;
  - event order;
  - the preload;
  - per-attempt usage records;
  - log lines and spans, read with `caplog` and the SDK's in-memory exporter on a tracer local
    to the test;
  - "identity never comes from args";
  - no token or content in any log line or span attribute.

  The step sink (`test_runner_transcript.py`) and the raising frame on `error:<type>` are
  covered too.
- **The chat API** (built, PD-22): unit tests for SSE framing and the disconnect close
  (`test_sse.py`), model routing by consent (`test_model_routing.py`), and the request bodies
  (`test_chat_schemas.py`). The routes are integration tests (`tests/integration/test_chat_api.py`)
  against the test Postgres, with the scripted model and the fake portfolio client injected
  through `create_app`: streaming and what's recorded, history replay with tool steps, consent
  refusals, reading and setting consent, the 409 on a second message, a failed run's visible record, and an aborted run's
  partial text. The signer, the fake JWKS fetch and portfolio's payloads moved to
  `tests/conftest.py` so both suites can use them.
- **Context assembly** (built, PD-12): adversarial tests feed envelope breakouts, nested fake
  envelopes, backslash tricks, look-alike punctuation and injections in keys, values and
  instrument names through every `Source`, and check each block still parses as one object with
  the text unchanged. Other tests cover the request's order, the cache breakpoints, history
  replay, `AppendOnlyPolicy`'s turn boundaries and cuts, the append-only prefix property across
  turns and across a cut, and the runner driven with the real assembler.
- **Import boundary** (built): a test reads every module under `src/agent` and fails on an import
  of `agent_evals` or `pydantic_ai` anywhere, of the OpenTelemetry SDK outside `observability/`,
  or of a provider SDK outside `models/adapters/` (see [`providers.md`](providers.md)). It also checks
  that it catches a planted violation, so it can't pass by reading nothing.
- **Adapter conformance suite** (built, PD-13): see [`providers.md`](providers.md). It runs on recorded
  responses in the normal unit run, with no network and no keys. Each case is defined once,
  provider-neutrally, in `test_adapter_conformance.py`, and each adapter has a table in
  `conftest.py` saying which recording answers which case. The recordings are replayed byte for
  byte through the adapter's real SDK client over a mock HTTP transport, so the SDK's own parsing
  is part of what's tested. Every case also checks the usage contract (one final report per
  attempt, `Stop` before the final `ok` report, cumulative counts). The recordings and where each
  came from are listed in `tests/unit/recordings/README.md`. OpenAI fixtures are synthetic
  Responses exchanges. Anthropic error, refusal, and cut-off streams are built from documented
  shapes. Anthropic success cases can be captured with `scripts/record_anthropic_conformance.py`,
  which costs a few cents. The formatting hooks skip the recordings folder because the blank
  line at the end of an SSE stream delimits its last event.
- **Integration tests** (built, PD-21, `tests/integration/`): `db init`, the constraints,
  row-level security through the `agent` role's own pooled connections, and the conversation,
  consent and usage services. They run against the disposable `app-postgres` test instance
  (`docker-compose.test.yml`), under the root `conftest.py`'s guard, which supplies
  `AGENT_DATABASE_URL` and `AGENT_CROSS_USER_DATABASE_URL` pointing at `app_test`. They share
  `portfolio`'s test server, since `agent` lives in the same instance, so no container was added.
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
  - *An egress proxy.* Outbound traffic is limited in code only (see [`tools-and-loop.md`](tools-and-loop.md), "Pedro's reach"). Putting
    `agent` only on internal networks, with a proxy that allows only the configured provider's
    host, would make the limit hold even if a bug added an HTTP client.
  - *Container hardening:* non-root user, `read_only: true` with a tmpfs, `cap_drop: [ALL]`.

  Decide before wider access, alongside the per-user daily budget.
