# data-store deployment

How the service's containers, databases and images fit together. Split out of
[`architecture.md`](architecture.md) for size.

The [linked worktree workflow](../../../docs/contributor-harnesses.md#isolated-worktrees)
uses the existing service image in a worktree-owned Compose project. Each worktree has its own Postgres instance with synthetic market history loaded through
the normal repositories. The optional Airflow profile uses a separate metadata database
and starts with DAGs paused.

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
    end
    CALLER(["portfolio"])

    AFAPI & SCHED & DAGP & TRIG --> AFDB
    SCHED -->|"@task.external_python:<br/>jobs.run_* in /opt/stakehold/.venv"| APPDB
    PGA --> APPDB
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

A side effect worth noting: with no shell in the path, the `shlex.quote` escaping the old
`BashOperator` needed for `--ticker` values is gone entirely, along with the injection surface it
guarded.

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
