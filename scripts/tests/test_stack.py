"""scripts/stack.sh, run on a copy in tmp_path with fake `docker` and `curl` on PATH.

The fakes record each call, so the tests check which compose projects start, in what order,
and how health is read, without Docker. The placeholder `.env` files are empty and live only in
tmp_path: stack.sh checks that they exist and never reads them.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STACK_SH = Path(__file__).resolve().parents[1] / "stack.sh"
SERVICES = ["auth", "data-store", "portfolio", "agent", "web"]

FAKE_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
if [[ "$1" == "inspect" ]]; then
  echo "${FAKE_AGENT_HEALTH:-healthy}"
fi
exit 0
"""

FAKE_CURL = """#!/usr/bin/env bash
echo "curl $*" >> "$FAKE_LOG"
exit 0
"""


@pytest.fixture
def stack(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(STACK_SH, root / "scripts" / "stack.sh")
    for service in SERVICES:
        (root / "services" / service).mkdir(parents=True)
        (root / "services" / service / ".env").touch()
    (root / "services" / "auth" / "secrets").mkdir()
    (root / "services" / "auth" / "secrets" / "signing-key.pem").touch()

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL)):
        fake = bin_dir / name
        fake.write_text(body)
        fake.chmod(0o755)

    log = tmp_path / "calls.log"
    log.touch()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_LOG": str(log),
    }

    def run(*args, **extra_env):
        result = subprocess.run(
            ["bash", str(root / "scripts" / "stack.sh"), *args],
            capture_output=True,
            text=True,
            env={**env, **extra_env},
            timeout=60,
        )
        return result, log.read_text().splitlines()

    run.root = root
    return run


def compose_calls(calls, action):
    """The service of each `docker compose -f services/<svc>/... <action>` call, in order."""
    services = []
    for call in calls:
        match = re.match(r"docker compose -f services/([^/]+)/docker-compose\.yml ", call)
        if match and f" {action}" in call:
            services.append(match.group(1))
    return services


def test_up_starts_agent_after_portfolio_and_before_web(stack):
    result, calls = stack("up")

    assert result.returncode == 0, result.stderr
    assert compose_calls(calls, "up") == ["auth", "data-store", "portfolio", "agent", "web"]


def test_up_uses_agent_stakehold_net_overlay(stack):
    _, calls = stack("up")

    agent_up = [call for call in calls if "services/agent/docker-compose.yml" in call]
    assert agent_up
    assert "-f services/agent/docker-compose.stakehold-net.yml" in agent_up[0]


def test_up_passes_extra_args_to_agent(stack):
    _, calls = stack("up", "--build")

    agent_up = [call for call in calls if "services/agent/docker-compose.yml" in call]
    assert agent_up[0].endswith("up -d --build")


def test_up_without_agent_env_names_the_file_and_starts_nothing(stack):
    (stack.root / "services" / "agent" / ".env").unlink()

    result, calls = stack("up")

    assert result.returncode == 1
    assert "services/agent/.env is missing" in result.stderr
    assert compose_calls(calls, "up") == []


PHOENIX_OVERLAY = "-f services/agent/docker-compose.phoenix.yml"


@pytest.mark.parametrize("action", ["up", "down", "ps"])
def test_phoenix_overlay_applies_to_agent_alone_when_its_env_file_exists(stack, action):
    (stack.root / "services" / "agent" / ".env.phoenix.local").touch()

    result, calls = stack(action)

    assert result.returncode == 0, result.stderr
    with_overlay = [call for call in calls if PHOENIX_OVERLAY in call]
    assert compose_calls(with_overlay, action) == ["agent"]
    # Later files win in Compose, so the optional overlay goes after stakehold-net's.
    assert f"docker-compose.stakehold-net.yml {PHOENIX_OVERLAY} {action}" in with_overlay[0]


@pytest.mark.parametrize("action", ["up", "down", "ps"])
def test_phoenix_overlay_is_left_out_without_its_env_file(stack, action):
    result, calls = stack(action)

    assert result.returncode == 0, result.stderr
    assert not any("phoenix" in call for call in calls)


def test_up_says_whether_tracing_is_on(stack):
    off, _ = stack("up")
    (stack.root / "services" / "agent" / ".env.phoenix.local").touch()
    on, _ = stack("up")

    assert "Agent tracing: off" in off.stdout
    assert "Agent tracing: on" in on.stdout


def test_down_stops_in_reverse_order(stack):
    result, calls = stack("down")

    assert result.returncode == 0, result.stderr
    assert compose_calls(calls, "down") == ["web", "agent", "portfolio", "data-store", "auth"]


def test_ps_includes_agent(stack):
    result, calls = stack("ps")

    assert result.returncode == 0, result.stderr
    assert "--- agent ---" in result.stdout
    assert "agent" in compose_calls(calls, "ps")


def test_health_reads_agent_from_its_container_healthcheck(stack):
    result, calls = stack("health")

    assert result.returncode == 0, result.stdout
    assert "  agent: OK" in result.stdout
    assert any(call.startswith("docker inspect") and call.endswith("agent-api") for call in calls)
    # agent-api isn't published to the host, so nothing curls a port of agent's.
    assert not any("8003" in call for call in calls if call.startswith("curl"))


def test_health_fails_when_agent_is_not_healthy(stack):
    result, _ = stack("health", FAKE_AGENT_HEALTH="starting")

    assert result.returncode == 1
    assert "  agent: FAILED" in result.stdout
    assert "  web: OK" in result.stdout
