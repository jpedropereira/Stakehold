# Full-stack smoke test

Task 13's end-to-end integration, extended by PD-27: all five services (`auth`, `portfolio`,
`data-store`, `agent`, `web`) and their three Postgres instances (`auth-postgres`, `app-postgres`,
`data-store-postgres`), wired onto shared Docker networks with in-network service discovery,
then a manual walk-through of the whole flow: register → login → add account → enter/import
transactions → rebuild positions/returns → view in the web UI → allow AI processing → ask Pedro.

This is deliberately manual, not a CI step — see walking-skeleton task 13 in
[`roadmap-archive/walking-skeleton.md`](roadmap-archive/walking-skeleton.md) for why. Asking Pedro
also calls a paid model provider, which no automated run should do.

## How the services find each other

Each service keeps its own independent `docker-compose.yml`, runnable exactly as before
(`cd services/auth && docker compose up`, etc.) — nothing about that changed. Cross-service
reachability is opt-in, via a second compose file per service, `docker-compose.stakehold-net.yml`,
passed alongside the base file with an extra `-f`:

```bash
docker compose -f services/auth/docker-compose.yml       -f services/auth/docker-compose.stakehold-net.yml       up -d
docker compose -f services/data-store/docker-compose.yml -f services/data-store/docker-compose.stakehold-net.yml up -d
docker compose -f services/portfolio/docker-compose.yml  -f services/portfolio/docker-compose.stakehold-net.yml  up -d
docker compose -f services/agent/docker-compose.yml      -f services/agent/docker-compose.stakehold-net.yml      up -d
docker compose -f services/web/docker-compose.yml         -f services/web/docker-compose.stakehold-net.yml        up -d
```

**The order matters for `agent`.** Its database is `app-postgres`, which `portfolio`'s compose
project starts, and Compose can't declare a dependency across projects. Start `agent` after
`portfolio`: an `agent-db-init` run before `app-postgres` is up fails with a connection error,
and `agent-api` then doesn't start. Rerun agent's `up -d` once `portfolio` is healthy.

A single merged root compose file (via `include:`) was tried first and rejected: `auth`,
`portfolio` and `data-store`'s compose files all name their API service `api` — merging them
into one Compose project silently collapses three services into one, since Compose merges by
service key, not by file. Keeping every service its own separate Compose project, connected only
by shared external networks, avoids that collision entirely and keeps each file fully
independent.

Each overlay file joins only the service that's actually called cross-stack (`api`/`web`, never
`postgres`/`db-init`/`pgadmin`/the Airflow containers) onto `stakehold-net`, and overrides the
caller-side settings that need an in-network address instead of `localhost:<published-port>`.

One more network, `stakehold-app-db`, carries database traffic only. `app-postgres` has two
tenants, `portfolio` and `agent` (PD-20), and `agent`'s containers live in their own compose
project. So `portfolio`'s overlay attaches `app-postgres` to `stakehold-app-db`, and `agent`'s
containers join it. It's a separate network so that the APIs on `stakehold-net` (`web`,
`auth-api`, `data-store-api`) can't open a connection to `app-postgres`.

| Overlay | Joins | Overrides |
|---|---|---|
| `services/web/docker-compose.stakehold-net.yml` | `web` | `WEB_AUTH_API_URL=http://auth-api:8001`, `WEB_PORTFOLIO_API_URL=http://portfolio-api:8002`, `WEB_AGENT_API_URL=http://agent-api:8003` |
| `services/portfolio/docker-compose.stakehold-net.yml` | `api` | `DATASTORE_API_URL=http://data-store-api:8000` |
| `services/auth/docker-compose.stakehold-net.yml` | `api` | — (auth is a callee only) |
| `services/data-store/docker-compose.stakehold-net.yml` | `api` | — (data-store is a callee only) |
| `services/agent/docker-compose.stakehold-net.yml` | `api` (not published to the host) | `AGENT_AUTH_JWKS_URL=http://auth-api:8001/.well-known/jwks.json`, `AGENT_PORTFOLIO_API_URL=http://portfolio-api:8002` |

`portfolio`'s overlay also joins its `postgres` (`app-postgres`) to `stakehold-app-db`.

Note the `data-store` port asymmetry: its container's own listen port is `8000`; `8082` is only
where it's published to the host. `agent-api` listens on `8003` but isn't published at all: `web`
is its only caller.

## Prerequisites (one-time, per machine)

```bash
docker network create stakehold-net
docker network create stakehold-app-db
```

Then, **the user's own step, not something Claude does**: create all five real `.env` files (copy
each service's `.env.example`) and make sure the four shared-secret pairs hold byte-identical
values across the two sides:

| Pair | File A | File B |
|---|---|---|
| web → auth | `services/web/.env` `WEB_INTERNAL_SECRET` | `services/auth/.env` `AUTH_INTERNAL_SECRET` |
| web → portfolio | `services/web/.env` `WEB_PORTFOLIO_INTERNAL_SECRET` | `services/portfolio/.env` `PORTFOLIO_INTERNAL_SECRET` |
| portfolio → data-store | `services/portfolio/.env` `INTERNAL_API_SECRET` | `services/data-store/.env` `INTERNAL_API_SECRET` |
| web → agent | `services/web/.env` `WEB_AGENT_INTERNAL_SECRET` | `services/agent/.env` `AGENT_INTERNAL_SECRET` |

`services/data-store/.env` needs `DATA_STORE_GRAPH_PASSWORD`, at least 8 characters, for Neo4j.
Compose refuses every command for data-store without it.

`services/agent/.env` has three more requirements:

- `APP_POSTGRES_DB`, `APP_POSTGRES_ADMIN_USER` and `APP_POSTGRES_ADMIN_PASSWORD` must match
  `services/portfolio/.env` exactly. Both name the same `app-postgres` instance, and
  `agent-db-init` uses the admin role to create `agent`'s own role and schema.
- `AGENT_POSTGRES_USER` must be `agent` and `AGENT_CROSS_USER_POSTGRES_USER` must be
  `agent_cross_user`: `agent db init` refuses any other name
  ([`agent`'s schema](../services/agent/docs/schema.md)).
- `ANTHROPIC_API_KEY` enables calls to Pedro's Claude models, including his default Haiku.
  `OPENAI_API_KEY` is optional and enables the Luna, Terra and Sol choices in Settings. Without
  either key the stack still comes up and every page works. Questions sent to a configured
  provider cost money.

`web` needs no agent URL in its `.env`: the overlay sets `WEB_AGENT_API_URL`. If
`WEB_AGENT_INTERNAL_SECRET` is left unset, `web` runs with Pedro unavailable.
`WEB_AGENT_STREAM_TIMEOUT_SECONDS` is optional (default 150) and must stay above `agent`'s 120s
turn; `web` refuses to start otherwise.

Also the user's own step: generate `auth`'s delegated-token signing key. `auth` won't start
without it (compose refuses with `bind source path does not exist`):

```bash
mkdir -p services/auth/secrets
openssl genpkey -algorithm ed25519 -out services/auth/secrets/signing-key.pem
chmod 600 services/auth/secrets/signing-key.pem
```

## Bringing the stack up

`./scripts/stack.sh up` runs the five `docker compose ... up -d` commands below in order, then
polls the health checks until all five respond (or times out after ~30s). It's a thin wrapper —
doesn't merge or replace any service's compose file — so the manual sequence below still works
exactly the same and is what to fall back on when something needs diagnosing step by step.

When `services/agent/.env.phoenix.local` exists, the script adds `agent`'s
`docker-compose.phoenix.yml` to every `agent` command, so Phoenix starts and stops with the stack
and tracing stays on. By hand, add that file yourself: running `agent`'s `up` without it recreates
`agent-api` with tracing off. The health checks don't cover Phoenix.

Run the five `docker compose ... up -d` commands under "How the services find each other" above,
in that order, then verify:

```bash
docker compose -f services/auth/docker-compose.yml ps
docker compose -f services/portfolio/docker-compose.yml ps
docker compose -f services/data-store/docker-compose.yml ps
docker compose -f services/agent/docker-compose.yml ps
docker compose -f services/web/docker-compose.yml ps
```

`agent-db-init` should show `Exited (0)`. Its log reports how many tables it created, and a rerun
reports none:

```bash
docker logs agent-db-init
```

Health checks (prove each stack itself is healthy). `agent-api` isn't published to the host, so
its check reads the container's own healthcheck, which calls `/health` inside the container. That
endpoint checks `agent`'s schema and tables, not just the process:

```bash
curl -sf http://localhost:8001/health   # auth
curl -sf http://localhost:8002/health   # portfolio
curl -sf http://localhost:8082/health   # data-store
curl -sf http://localhost:8000/health   # web
docker inspect -f '{{.State.Health.Status}}' agent-api   # agent: expect "healthy"
```

In-network health checks (proves `stakehold-net` itself, not just each stack standalone — reusing
the same `python -c urllib.request` idiom the compose healthchecks already use, since these images
aren't guaranteed to have `curl`):

```bash
docker compose -f services/web/docker-compose.yml exec web \
  python -c "import urllib.request; urllib.request.urlopen('http://auth-api:8001/health', timeout=3)"
docker compose -f services/web/docker-compose.yml exec web \
  python -c "import urllib.request; urllib.request.urlopen('http://portfolio-api:8002/health', timeout=3)"
docker compose -f services/web/docker-compose.yml exec web \
  python -c "import urllib.request; urllib.request.urlopen('http://agent-api:8003/health', timeout=3)"
docker compose -f services/portfolio/docker-compose.yml exec api \
  python -c "import urllib.request; urllib.request.urlopen('http://data-store-api:8000/health', timeout=3)"
# agent's two overlay overrides: auth's JWKS and portfolio's API.
docker compose -f services/agent/docker-compose.yml exec api \
  python -c "import urllib.request; urllib.request.urlopen('http://auth-api:8001/.well-known/jwks.json', timeout=3)"
docker compose -f services/agent/docker-compose.yml exec api \
  python -c "import urllib.request; urllib.request.urlopen('http://portfolio-api:8002/health', timeout=3)"
```

## The manual flow

In a browser at `http://localhost:8000`:

1. Sign up, then log in.
2. Add an account (`/accounts`).
3. Enter a manual transaction (`/transactions/new?account=<label>`) or import a broker file
   (`/transactions/import?account=<label>`).

**Positions and returns rebuild automatically** when step 3 saves a transaction (see
`services/portfolio/docs/flows.md`, "Positions and returns follow every transaction
write"), and the `portfolio-returns-refresh-all` container rebuilds every user's returns every
six hours to pick up new prices. `portfolio-returns-refresh-new-tickers` rebuilds, every five
minutes, the accounts holding a ticker data-store has just finished loading (a ticker a user added). A ticker-mapping change on the admin page (`/admin/mappings`)
rebuilds the accounts it affects. The manual commands below are only needed for accounts whose
transactions predate those changes, or to refresh returns without waiting for the next run:

```bash
# Look up the signed-up user's id -- there is no lookup-by-email CLI command anywhere.
# Export AUTH_POSTGRES_USER/AUTH_POSTGRES_DB from services/auth/.env into this shell first --
# `exec` runs in the container but the $-expansion below happens in your host shell.
docker compose -f services/auth/docker-compose.yml exec postgres \
  psql -U "$AUTH_POSTGRES_USER" -d "$AUTH_POSTGRES_DB" \
  -c "SELECT id FROM users WHERE email = '<the signup email>';"

docker compose -f services/portfolio/docker-compose.yml exec api \
  uv run --frozen portfolio rebuild-positions --user <uuid>
docker compose -f services/portfolio/docker-compose.yml exec api \
  uv run --frozen portfolio rebuild-returns   --user <uuid>
```

4. Back in the browser: `/accounts/holdings?account=<label>` (via the account's label on
   `/accounts`) to confirm positions and the returns chart render.

### Ask Pedro

Pedro reads the same portfolio through `portfolio`'s API, as the signed-in user. Continue with the
account from steps 1–4, so he has holdings to read.

5. Still on `/accounts/holdings?account=<label>`, select **Ask Pedro** in the header. Before any
   consent is saved, the panel says **Pedro is off** and links to settings. Nothing has been
   sent to the model provider.
6. Open `/settings/pedro` (or follow that link). Read the consent text, choose **Allowed** and
   save. The page confirms the choice.
7. Back on the holdings page, open the panel and ask about the account, for example "What are my
   largest positions in this account?". The answer streams in. Check it is based on the
   portfolio: the tickers and weights it names match the holdings table on the page, and it
   doesn't name a holding the account doesn't have.
8. Set consent back to **Off** on `/settings/pedro` and reopen the panel. It says Pedro is off
   again and offers no message box. `agent` also refuses any turn sent while consent is off,
   before a model is chosen.

9. Optional: see what step 7 cost. `agent usage` reports recorded model calls (tokens and cost)
   by day, user, conversation or run. It reads across users, so it needs
   `AGENT_CROSS_USER_POSTGRES_USER`/`_PASSWORD` set in `services/agent/.env`:

   ```bash
   docker exec agent-api uv run --frozen agent usage --by run
   ```

   The step 7 question should appear as one run with at least one model call.

## Tearing down

```bash
docker compose -f services/web/docker-compose.yml down
docker compose -f services/agent/docker-compose.yml down
docker compose -f services/portfolio/docker-compose.yml down
docker compose -f services/data-store/docker-compose.yml down
docker compose -f services/auth/docker-compose.yml down
docker network rm stakehold-net stakehold-app-db   # only if you don't intend to bring the stack back up soon
```

Take `agent` down before `portfolio`: `agent-api` keeps a connection pool to `app-postgres`.
