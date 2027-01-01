# Runs the agent HTTP API (`agent serve`) and its one-shot `agent db init`. Built from the repo
# root, not services/agent, so uv can resolve the whole workspace lock -- root pyproject.toml
# depends on every service (package = false), so each member's source must be present at
# `uv sync` time even though this image only ever runs agent's own entry points. Mirrors
# services/portfolio/Dockerfile's same-reason multi-COPY layout.
#
# Rebuild after changing services/agent/src/agent or services/shared/src/shared (docker compose
# build): application code is a build-time snapshot, not mounted live.
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

ENV UV_CACHE_DIR=/opt/stakehold/.uv-cache

WORKDIR /opt/stakehold

COPY pyproject.toml uv.lock ./
COPY services/agent services/agent
COPY services/agent-evals services/agent-evals
COPY services/auth services/auth
COPY services/data-store services/data-store
COPY services/portfolio services/portfolio
COPY services/shared services/shared
COPY services/web services/web

RUN uv sync --frozen

# Documents the in-network port only: the compose files never publish it to the host, since web
# is agent's only caller (docs/architecture.md, "Deployment").
EXPOSE 8003

CMD ["uv", "run", "--frozen", "agent", "serve"]
