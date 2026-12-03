"""Exercise the actual hook entry points without running the sampled commands."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "scripts/agent_guard.py"


def run_hook(payload):
    result = subprocess.run(
        [sys.executable, str(GUARD)],
        input=payload,
        text=True,
        capture_output=True,
        check=True,
        cwd=ROOT / "services/agent",
    )
    response = json.loads(result.stdout)
    return response.get("hookSpecificOutput", {}).get("permissionDecision", "allow")


@pytest.mark.parametrize(
    ("command", "decision"),
    [
        ("git status", "allow"),
        ("cat .env.example", "allow"),
        ("cat .env", "deny"),
        ("cat nested/.env.production", "deny"),
        ("cp .env.example .env.dev", "deny"),
        ("cat ../secrets/dummy", "deny"),
        ("uv run detect-secrets audit .secrets.baseline", "allow"),
        ("echo test > .secrets.baseline", "deny"),
        ("git reset --hard", "deny"),
        ("docker compose down -v", "deny"),
    ],
)
def test_shell_decisions(command, decision):
    cwd = str(ROOT / "services/agent")
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}
    assert run_hook(json.dumps(payload)) == decision


@pytest.mark.parametrize(
    ("directive", "decision"),
    [
        ("*** Add File: .env.example\n+dummy", "allow"),
        ("*** Add File: .env.test\n+dummy", "deny"),
        ("*** Delete File: .secrets.baseline", "deny"),
        ("*** Update File: README.md\n*** Move to: .env", "deny"),
        ("*** Update File: .env\n*** Move to: README.md", "deny"),
    ],
)
def test_codex_patch_decisions(directive, decision):
    payload = {
        "tool_name": "apply_patch",
        "tool_input": {"command": f"*** Begin Patch\n{directive}\n*** End Patch"},
        "cwd": str(ROOT),
    }
    assert run_hook(json.dumps(payload)) == decision


@pytest.mark.parametrize("payload", ["{", "{}"])
def test_malformed_hook_input_is_denied(payload):
    assert run_hook(payload) == "deny"


def test_generated_agent_config_is_current():
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/sync_agent_config.py"), "--check"],
        cwd=ROOT,
        check=True,
    )
