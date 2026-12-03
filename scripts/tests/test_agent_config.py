"""Exercise the actual hook entry points without running the sampled commands."""

import json
import subprocess
import sys
import tomllib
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
        ("cat ./secrets", "deny"),
        ("cat secrets", "deny"),
        ('python3 -c "import secrets"', "allow"),
        ('git commit -m "Rotate secrets"', "allow"),
        ('git commit -m "Document .env handling"', "allow"),
        ("git commit -m .env", "allow"),
        ("grep -rn secrets services", "allow"),
        ("git log --grep secrets", "allow"),
        ("rg -F '.env' README.md", "allow"),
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
        ("*** Update File: .secrets.baseline \r\n@@\n-old\n+new", "deny"),
        ("*** Update File: README.md\n  *** Move to: .env  ", "deny"),
        ("  *** Add File: normal.txt  \r\n+content", "allow"),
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
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/sync_agent_config.py"), "--check"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Checking 2 Codex configuration files" in result.stdout
    assert "2 current, 0 out of date" in result.stdout


def test_generated_profile_preserves_read_access_to_the_baseline():
    profile = tomllib.loads((ROOT / ".codex/config.toml").read_text())
    paths = profile["permissions"]["stakehold"]["filesystem"][":workspace_roots"]
    assert paths[".secrets.baseline"] == "read"
    assert paths["**/.env"] == "deny"
