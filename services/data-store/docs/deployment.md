# data-store deployment

How the service's containers, databases and images fit together. Split out of
[`architecture.md`](architecture.md) for size.

The [linked worktree workflow](../../../docs/contributor-harnesses.md#isolated-worktrees)
uses the existing service image in a worktree-owned Compose project. Each worktree has its own Postgres instance with synthetic market history loaded through
the normal repositories. The optional Airflow profile uses a separate metadata database
and starts with DAGs paused. Neo4j is optional there too (`start --graph`): nothing reads the
graph yet, and each worktree's server takes about 480 MB.

```mermaid
flowchart TB
    subgraph host["docker compose"]
        subgraph af["Airflow (custom image)"]
            AFAPI["apiserver"]
            SCHED["scheduler"]
            DAGP["dag-processor"]
            TRIG["triggerer"]
        end
        READAPI["api<br/><i>Dockerfile.api, uvicorn</i>"]
        AFDB[("airflow-postgres<br/><i>Airflow's own metadata</i>")]
        APPDB[("postgres<br/><i>the data</i>")]
        PGA["pgadmin"]
        GINIT["graph-init<br/><i>one-shot: data-store graph init</i>"]
        NEO[("neo4j<br/><i>the knowledge graph,<br/>rebuilt from the data</i>")]
    end
    CALLER(["portfolio"])

    AFAPI & SCHED & DAGP & TRIG --> AFDB
    SCHED -->|"@task.external_python:<br/>jobs.run_* in /opt/stakehold/.venv"| APPDB
    PGA --> APPDB
    GINIT -->|"constraints, indexes"| NEO
    READAPI -->|"jobs.get_*"| APPDB
    CALLER -->|"HTTPS + bearer token"| READAPI
```

**Two separate Postgres instances.** Airflow's metadata database and the data warehouse share
nothing. Airflow's is disposable; the data one is not.

**`postgres` (the data warehouse, not `airflow-postgres`) runs with `log_statement=mod`**
(`docker-compose.yml`'s `command:`), logging every `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE` —
including a direct `psql` connection bypassing `data_store`'s own code — to the container's own
log. See `auth/docs/architecture.md`'s "Deployment" section for the incident that prompted this
across all three app-data instances.

**Airflow runs a custom image** (`Dockerfile.airflow`) that layers `uv` and this workspace onto the
official Airflow image. The DAGs call the same `jobs.run_*` functions the CLI calls, through
`@task.external_python`.

**The read API is its own container** (`Dockerfile.api`), not folded into the Airflow image: it
serves live traffic on its own lifecycle, independent of whatever the scheduler is doing, and
needs none of Airflow's own image (no Playwright browser, no Airflow package at all — just this
workspace's dependencies via `uv sync` and `uvicorn`). Like the Airflow containers, it reaches
`postgres` by the compose network's service name, not `localhost:${POSTGRES_PORT}` — `DATABASE_URL`
is overridden in `docker-compose.yml` the same way `x-airflow-common`'s is.

**`api` also joins `stakehold-net`** (task 13's cross-service network, see `docs/smoke-test.md`),
opted into via `services/data-store/docker-compose.stakehold-net.yml` rather than baked into this
file directly — `portfolio` reaches it there as `http://data-store-api:8000` for `rebuild-returns`.
`web` never calls `data-store` directly (see `web/docs/architecture.md`'s "Talks to" section), so
only `portfolio`'s benefit justifies this. The Airflow containers and `pgadmin` stay off that
network — nothing cross-service talks to either.

**Two interpreters, on purpose.** Airflow's own is Python 3.13; this workspace requires 3.14 and
pulls in pandas, yfinance and Playwright. `@task.external_python` runs the task body in
`/opt/stakehold/.venv` while Airflow's environment stays clean — so a dependency change here can't
break the scheduler, and DAG parsing never imports pandas. `expect_airflow=False` is required
because that venv deliberately has no Airflow in it.

**And the task returns a value.** The operator pickles the function's return in the external
interpreter and unpickles it in Airflow's, where it becomes the task's XCom `return_value`. That
is why the result contract is plain builtins: `data_store` is not importable on the receiving
side, so a dataclass or `date` would fail to unpickle. Each DAG's final `check_run` task reads
that value and fails the run on a partial failure, or on an "ok" run that saved nothing — the
alert that was structurally impossible when a task could only report a shell's exit code.

**In `daily_pipeline`, reporting a failure and blocking on it are separate (IQ-6).**
`check_market_data_run` fails the run for a partial ingest but doesn't gate `calculate_returns`.
That gate is `tickers_to_rebuild`, which asks only whether the ingest saved any rows. When the
check was the gate, one ticker's failed split restatement left every ticker's returns stale. The
gate skips the rebuild when nothing was saved, so an empty failed ingest can't start a full one,
and `end` uses `none_failed` so a legitimate no-op stays green. An ingest task that crashes or
times out still blocks the rebuild; the next run that saves prices picks up whatever it committed.

A side effect worth noting: with no shell in the path, the `shlex.quote` escaping the old
`BashOperator` needed for `--ticker` values is gone entirely, along with the injection surface it
guarded.

## Neo4j

Neo4j holds the knowledge graph described in [`graph-schema.md`](graph-schema.md). It is a
projection of Postgres, and that decides how it is run: nothing waits for it, nothing backs it up,
and the repair for any damage is to rebuild it. So far it holds only its constraints and indexes;
the publisher that fills it arrives with KG-4 and KG-5.

**Edition and version.** Community, so one standard database per server and uniqueness constraints
only. 5.26 is the long-term support line, pinned to an exact patch so that an upgrade is a
reviewed change.

**Failure stays inside the graph.** The DAGs, the read API and every other CLI command never
connect to Neo4j. Its settings are optional and checked only when a graph job connects.
`graph-init` waits for a healthy Neo4j with `required: false`: without that, a broken Neo4j would
make `docker compose up` fail, and `scripts/stack.sh` would stop before portfolio and web. Instead
the job fails alone. The cost is that `up` succeeds with a broken graph, so look at the job when
the graph matters:

```bash
docker logs data-store-graph-init
```

**The password is required by Compose.** `DATA_STORE_GRAPH_PASSWORD` has no default, because a
default in a public repository is no password. Without it, every Compose command for this service
stops and names the variable. Neo4j reads it only when its volume is first created, so changing it
later locks `graph init` out until the graph is rebuilt. The prefix is `DATA_STORE_GRAPH_` because
the Neo4j image turns every `NEO4J_*` variable into server configuration. The container gets no
`env_file` either, since it has no use for this service's other credentials.

**Who can reach it.** Browser (<http://localhost:7474>, user `neo4j`) and Bolt are published on
127.0.0.1 only, and the container stays off `stakehold-net`. Readers will go through the read API
(KG-8), never to Neo4j directly.

**Memory.** A 384 MB heap and a 64 MB page cache use about 480 MB while empty, against 1.1 GB with
looser settings. The container is capped at 1 GB. These sizes haven't been tried with real
holdings; revisit them in KG-5.

**`data-store graph init`** applies the constraints and indexes in
[`mapping.yaml`](../ontology/neo4j/mapping.yaml), and Compose runs it on every `up`. Run it again at
any time: it creates what is missing and otherwise reports nothing to do. `IF NOT EXISTS` also
succeeds when a constraint of the same name has a *different* definition, so the command compares
what exists with the mapping and refuses a graph that differs, before creating anything.

### Rebuild

For a schema that `graph init` refuses, a changed password or damaged data. It deletes only the
projection. Check the volume's name before removing it: `postgres` beside it is not disposable.

```bash
cd services/data-store
docker compose rm --stop --force neo4j graph-init
docker volume ls --filter name=neo4j-data     # expect data-store_neo4j-data
docker volume rm data-store_neo4j-data
docker compose up -d neo4j graph-init
```

Then republish from Postgres. That command arrives with the publisher; until then the graph has no
data to lose.

## Build-time vs. runtime

`dags/` and `config/` are bind-mounted, so DAG edits and configuration changes take effect on the
next run. **Application code under `src/data_store/` is baked into the image**, along with every
other workspace member — `services/auth`, `services/portfolio`,
[`services/shared`](../../shared/docs/architecture.md), and `services/web` — even the ones this
service's code never imports at runtime. That's not caution, it's a hard requirement: the root
`pyproject.toml` depends on all of them (`package = false`), so `uv sync --frozen` inside the image
resolves the *whole* workspace lock and needs every member's source present to build it. One
missing from the `COPY` list isn't a smaller image, it's a build that fails at `uv sync` — the gap
this bit before `services/shared` existed, when `auth` and `web` were never copied in. So:

```bash
docker compose build   # required after changing src/data_store/ code
```

`config/` is mounted rather than baked because it changes far more often than code — adding a fund
or an exchange suffix is routine — and silently running yesterday's configuration is a
particularly unpleasant way to discover a build step you forgot.

**The `api` container follows the same rule.** `Dockerfile.api` `COPY`s the whole `services/`
tree at build time (every workspace member, not just `data-store` — the root `pyproject.toml`
lists all four as dependencies of the `package = false` root project, so `uv sync` needs each
one's source present even though the API only imports `data_store` itself), so it too needs
`docker compose build` after a code change; nothing under it is bind-mounted. Because that
`COPY` is service-agnostic, the root `.dockerignore` excludes `**/.env` rather than one named
service's file — any workspace member's secrets would otherwise be baked into the image.
