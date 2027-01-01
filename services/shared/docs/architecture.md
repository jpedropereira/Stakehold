# shared architecture

## What this is

Cross-service infrastructure, and nothing else: a thin Postgres connection/transaction/schema-apply
helper and log setup, factored out after `auth` and `data-store` each ended up with a byte-for-byte
copy of the same code, typed env readers, and the verifier for `auth`'s delegated tokens, which
two services need. It also has an async counterpart of the database helper, added new for
`agent`'s `async def` routes (PD-9). Not a service — no entry point, no CLI, no schema, no domain
logic. Every other workspace member depends on this; it depends on nothing workspace-internal.

## What it owns

- `db/connection.py` — `get_connection`, `transaction`, `apply_schema`. The psycopg connection
  lifecycle every service's `jobs.py` needs: opening a connection, committing or rolling back one
  unit of work, and applying a schema file. None of it is domain-specific — the same operations
  apply whether the schema being applied is `auth`'s or `data-store`'s.
- `db/pool.py` — `connection_pool`. A thin `psycopg_pool.ConnectionPool` factory for services that
  handle requests rather than run one-shot jobs: `auth`'s HTTP API (task 2) is the first consumer,
  opening one pool in its FastAPI lifespan instead of paying a full TCP-plus-auth handshake on
  every request — a cost that matters specifically for `/sessions/validate`, which `web`'s
  architecture doc says gets called on every page render. `get_connection` stays the right tool for
  one-shot CLI/job entry points (`auth db init`, `data-store` ingestion runs), where a pool's
  standing connections would outlive the process for no benefit; `pool.py` is for the read-many,
  short-lived-connection shape an HTTP service has instead.
- `db/aio.py` — async `connection_pool`, `transaction`, `apply_schema`, around
  `psycopg_pool.AsyncConnectionPool` (PD-9). For services whose routes are `async def`, starting
  with `agent`: a sync database call inside an `async def` route blocks the event loop for every
  other request, the failure `auth`'s doc warns against. psycopg 3 ships an async driver, so
  the alternative, offloading each repository call with `to_thread`, would spread thread hops
  across every call site for no gain.
  - *Same names in a separate module*, not `async_`-prefixed names. Callers write
    `from shared.db import aio`, so the `aio.` prefix marks every awaited database call, and the
    API reads exactly like the sync one.
  - *No `get_connection`.* One-shot jobs and CLIs stay sync, and request-serving services take
    connections from the pool. Add one when a real async caller needs it.
  - `apply_schema` reads its file synchronously: one small local file, read once at startup.
  - *`transaction` rolls back on cancellation too*, unlike the sync one: it catches
    `BaseException`, since a cancelled task's `CancelledError` isn't an `Exception`, and shields
    the rollback from the cancellation. Without that, a cancelled transaction's writes stayed
    pending, and the next commit on the connection, or the pool's own commit when a
    `pool.connection()` block exits cleanly, kept them. That's why `shared` depends on `anyio`.
  - Its integration tests run against `app-postgres-test` (agent's future server) inside a
    throwaway schema per test, since `shared` has no database of its own.
- `db/roles.py` — `ensure_role_and_schema` and `ensure_cross_user_role`. A service's own non-superuser role and like-named
  schema in a Postgres instance it shares with other services, created once by its `db init` on
  the instance's admin connection. It started in `portfolio.jobs`. It moved here in PD-20 when
  `agent` became app-postgres's second tenant and needed the same steps. Keeping two copies
  would risk the one detail that matters drifting apart: `SET LOCAL log_statement = 'none'`
  before `CREATE ROLE ... PASSWORD`, which keeps the password literal out of the server log. It
  returns whether it created the role, so a caller can tell a first run from a rerun.
  `ensure_cross_user_role` creates a service's `BYPASSRLS` login role with no privileges and its
  `search_path`, under the same log guard. It started in `portfolio/db/roles.py` and moved here
  in PD-21, when `agent` needed its own cross-user role (`agent_cross_user`). Each service's
  grants to that role stay in the service, because they name its own tables and differ in kind:
  `portfolio`'s is `SELECT` only, while `agent`'s also includes a column-level `UPDATE` on
  `runs`.
- `logging_config.py` — `configure_logging`. Installs the one stderr handler every entry point
  needs so `logger.info` isn't silently dropped (Python's default `lastResort` handler only emits
  WARNING and above), and keeps the "results on stdout, everything else on stderr" convention
  consistent across services.
- `env.py` — `int_env`/`float_env`/`bool_env`. Typed environment-variable readers every service's
  `settings.py` needs (a required var still fails fast via that service's own `SettingsError`;
  these only cover the optional, typed ones with a default). `bool_env`'s set-but-empty-falls-
  back-to-default handling matters specifically because it's what keeps an interpolated-empty
  compose variable (e.g. `WEB_COOKIE_SECURE=` with nothing after the `=`) from silently reading
  as `False` and stripping a cookie's `Secure` flag in production.

- `delegated_token/` — `DelegatedTokenVerifier`, `JwksCache`, `http_fetcher`, the typed
  rejections, and the claim constants (`ISSUER`, `AUDIENCE`, `SCOPE`, `AUTHORIZED_PARTY`,
  `ALGORITHM`). It verifies the short-lived token `auth` mints for a chat request
  ([agent doc](../../agent/docs/architecture.md#identity-and-authorization-the-delegated-token))
  and returns its `sub` as the user's UUID.
  - **Here, not in each verifier.** `agent` and `portfolio` both verify the token. Two copies of
    security-critical checks would drift the way `apply_schema` did (see "Why extracted now").
  - **The claim constants live here too**, and `auth.delegation` imports them. `auth` can't be
    the owner, because the verifiers can't depend on `auth`, so `shared` is the one place both
    sides can read. `auth`'s unit suite also mints a token and runs it through this verifier, which
    catches drift in anything the constants don't cover.
  - **Its own JWKS cache, not PyJWT's `PyJWKClient`.** The fetch and the clock are injected, so
    the refetch rules are unit-tested without patching library internals, and the fetch uses httpx
    with an explicit 2 s timeout and no redirects. PyJWT still does the signature and claim checks
    (`jwt.decode` with `PyJWK`), which is the part worth not writing ourselves.
  - **Refetch rules.** The cache refetches after `ttl` (300 s, matching the JWKS endpoint's
    `max-age`) and once on an unknown `kid`, which is how a rotated key shows up. Refetches are
    spaced by a 30 s cooldown counted from the last attempt, so made-up `kid`s or an `auth`
    outage can't turn every request into a call to `auth`. A failed refresh keeps the keys
    already held. Sharp edge: a key rotated within 30 s of the last fetch is refused until the
    cooldown ends. That's acceptable while `auth` has no rotation (see its "Known limitation").
  - **`alg` is checked before any key lookup.** Only `EdDSA` is accepted, so `none` and HMAC
    key-confusion tokens are refused without a JWKS fetch.
  - **`JwksUnavailable` is not a `TokenRejected`.** Callers answer every rejection with 401 and
    an unreachable `auth` with 503. One base class for both would tell a caller with a good token
    that it's bad.
  - **Sync, not async.** Verification is CPU-only. An async route takes it as a sync `Depends`,
    which FastAPI runs in its threadpool, so a rare refetch doesn't block the event loop. A lock
    guards the cache for that reason.
  - **`leeway` is 10 s** on `exp` and `iat`. The containers share one host clock, so skew is small.
  - **The token is never logged** and never put in an exception message. A rejection logs its
    reason and the `jti`, and only when the `jti` looks like one `auth` mints, since an unverified
    payload is attacker-controlled.

## What it deliberately does not own

- **Schema DDL and its meaning.** Each service keeps its own `db/schema.sql` and
  `docs/schema.md` — [`data-schema.md`](../../../.claude/rules/data-schema.md)'s ownership rule
  applies per service, not to this package. `apply_schema` here only knows how to run a SQL file
  inside a transaction; it has no opinion on what the file contains.
- **`data_store.run_result`'s status/rows_saved contract.** That module is deliberately not here:
  it is shared vocabulary between exactly `data_store`'s own layers (pipeline, jobs, CLI, Airflow
  XCom), not yet something a second service's job needs to interoperate with the same way. Move it
  here if a second service needs the same `ok`/`nothing_to_do`/`partial` distinction and the two
  independent implementations start drifting — not before, since generalizing it now would mean
  guessing at a shape a second real caller hasn't asked for yet.
- **Business logic, domain modules, or an entry point of its own.** No `jobs.py`, no `cli.py`, no
  `[project.scripts]`. If this package ever needs one, it has stopped being "shared infrastructure"
  and the thing that needs it belongs in its own service instead.

## Why extracted now

`auth`'s schema/foundation task (walking-skeleton task 1, `docs/roadmap-archive/walking-skeleton.md`) copy-pasted `data-store`'s
`db/connection.py` and `logging_config.py` near-verbatim to stand up its own `db init`. A second
copy is a fork the instant one needs a fix: `apply_schema` not routing through `transaction()` —
so a failed statement left the connection aborted with no rollback — was a real bug caught in
`auth`'s copy and had to be fixed in both places by hand. Extracted on the second occurrence
rather than the first: one copy can be coincidence, two is a pattern, and `portfolio` standing up
its own database would have made it three.

## Consumers

- `data_store.jobs` and its `market_data`/`returns`/`regimes`/`fx` repositories — `transaction`.
- `data_store.jobs` and `auth.jobs` — `get_connection`, `apply_schema`, `configure_logging`.
- `auth.api` — `connection_pool` (opened/closed in the FastAPI lifespan) and `transaction` (each
  write-path repository call still wraps its statements in one, same as `data_store`'s).
- `portfolio.jobs` and `agent.db` — `ensure_role_and_schema`, in their `db init`.
- `shared.db.aio` — `agent.api`, its pool opened and closed in the FastAPI lifespan.
- `auth.settings` and `web.settings` — `int_env`/`bool_env` (`web.settings` also uses
  `float_env`).
- A verifier checks one scope, `portfolio:read` by default; `verify(required_scope=...)` asks for
  another for the agent consent or model preference write route.
- `auth.delegation` and `auth.signing` — the claim constants from `delegated_token`.
  `DelegatedTokenVerifier` is used by `portfolio` (on its read routes) and `agent` (on its API),
  each with its own name as `audience`.

## Deployment

Not independently deployed — a workspace-only library, resolved through `uv`'s
`[tool.uv.sources]` `workspace = true` mapping like every other inter-service dependency here (see
each consuming service's own `pyproject.toml`). Any service whose image bakes its own code in at
build time — currently only `data-store`'s `Dockerfile.airflow` — must also `COPY` this package
into the build context, since `uv sync` inside the image needs it present to resolve the workspace
lock.

The delegated-token scope map includes `preferences:write` with agent as its sole audience.
This scope authorizes saving Pedro's personal settings independently of consent writes.
