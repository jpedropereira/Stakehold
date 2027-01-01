#!/usr/bin/env bash
# Convenience wrapper around the per-service docker compose commands documented in
# docs/smoke-test.md. Does not merge or replace any service's own docker-compose.yml --
# see that doc for why a merged root compose file was rejected (service-name collisions).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# agent comes after portfolio: its containers reach app-postgres over stakehold-app-db, which
# portfolio's overlay attaches app-postgres to, and Compose can't declare that dependency across
# projects. web comes last, as the only caller of the others.
SERVICES=(auth data-store portfolio agent web)
HEALTH_NAMES=(auth portfolio data-store web)
HEALTH_URLS=(
  http://localhost:8001/health
  http://localhost:8002/health
  http://localhost:8082/health
  http://localhost:8000/health
)

# Phoenix (agent's trace store) is optional. Its env file is what opts in: Compose refuses the
# overlay without that file. Only its existence is checked here; its contents are never read.
agent_tracing_configured() {
  [[ -f "services/agent/.env.phoenix.local" ]]
}

compose() {
  local service="$1"
  shift
  local files=(
    -f "services/${service}/docker-compose.yml"
    -f "services/${service}/docker-compose.stakehold-net.yml"
  )
  # Every command needs the overlay, not only `up`: recreating agent-api without it turns
  # tracing off, and `down` without it leaves the phoenix container running.
  if [[ "$service" == agent ]] && agent_tracing_configured; then
    files+=(-f "services/agent/docker-compose.phoenix.yml")
  fi
  docker compose "${files[@]}" "$@"
}

cmd_up() {
  # stakehold-net joins the services' APIs. stakehold-app-db joins app-postgres to its tenants
  # only (portfolio and agent), so the other APIs can't reach it.
  local network
  for network in stakehold-net stakehold-app-db; do
    if ! docker network inspect "$network" >/dev/null 2>&1; then
      echo "Creating ${network} network..."
      docker network create "$network"
    fi
  done

  for service in "${SERVICES[@]}"; do
    if [[ ! -f "services/${service}/.env" ]]; then
      echo "services/${service}/.env is missing -- copy it from .env.example and fill in" \
        "real secrets before starting the stack (see docs/smoke-test.md)." >&2
      exit 1
    fi
  done

  if [[ ! -f "services/auth/secrets/signing-key.pem" ]]; then
    echo "services/auth/secrets/signing-key.pem is missing -- generate it with" \
      "'openssl genpkey -algorithm ed25519 -out services/auth/secrets/signing-key.pem'" \
      "(see docs/smoke-test.md)." >&2
    exit 1
  fi

  if agent_tracing_configured; then
    echo "Agent tracing: on (starting Phoenix with agent)"
  else
    echo "Agent tracing: off (no services/agent/.env.phoenix.local)"
  fi

  for service in "${SERVICES[@]}"; do
    echo "Starting ${service}..."
    compose "$service" up -d "$@"
  done

  echo "Waiting for health endpoints..."
  local attempt=0
  until cmd_health; do
    attempt=$((attempt + 1))
    if ((attempt >= 15)); then
      echo "Services did not become healthy in time." >&2
      exit 1
    fi
    sleep 2
  done
}

cmd_down() {
  # Reverse of startup order, matching docs/smoke-test.md's teardown.
  for ((i = ${#SERVICES[@]} - 1; i >= 0; i--)); do
    service="${SERVICES[i]}"
    echo "Stopping ${service}..."
    compose "$service" down
  done
}

cmd_ps() {
  for service in "${SERVICES[@]}"; do
    echo "--- ${service} ---"
    compose "$service" ps
  done
}

cmd_health() {
  local failed=0
  echo "Checking health endpoints..."
  for i in "${!HEALTH_URLS[@]}"; do
    local url="${HEALTH_URLS[$i]}"
    local name="${HEALTH_NAMES[$i]}"
    if curl -sf -o /dev/null "$url"; then
      echo "  ${name}: OK (${url})"
    else
      echo "  ${name}: FAILED (${url})"
      failed=1
    fi
  done
  # agent-api isn't published to the host (web is its only caller), so read its container
  # healthcheck, which probes /health from inside the container.
  local agent_health
  agent_health="$(docker inspect -f '{{.State.Health.Status}}' agent-api 2>/dev/null || true)"
  if [[ "$agent_health" == "healthy" ]]; then
    echo "  agent: OK (agent-api container healthcheck)"
  else
    echo "  agent: FAILED (agent-api container healthcheck: ${agent_health:-not running})"
    failed=1
  fi
  return "$failed"
}

case "${1:-}" in
  up) shift; cmd_up "$@" ;;
  down) cmd_down ;;
  ps) cmd_ps ;;
  health) cmd_health ;;
  *)
    echo "Usage: $0 {up|down|ps|health} [extra docker compose args for up, e.g. --build]" >&2
    exit 1
    ;;
esac
