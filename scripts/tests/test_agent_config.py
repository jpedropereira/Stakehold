"""Exercise the actual hook entry points without running the sampled commands."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / "scripts/agent_guard.py"


def run_hook(event, payload):
    result = subprocess.run(
        [sys.executable, str(GUARD), event],
        input=payload,
        text=True,
        capture_output=True,
        check=True,
        cwd=ROOT / "services/agent",
    )
    response = json.loads(result.stdout)
    if event == "codex":
        return response.get("hookSpecificOutput", {}).get("permissionDecision", "allow")
    return response["permission"]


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
        ("git reset --hard", "ask"),
        ("docker compose down -v", "ask"),
    ],
)
def test_shell_decisions(command, decision):
    cwd = str(ROOT / "services/agent")
    assert run_hook("cursor-shell", json.dumps({"command": command, "cwd": cwd})) == decision
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}
    assert run_hook("codex", json.dumps(payload)) == ("deny" if decision == "ask" else decision)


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
    assert run_hook("codex", json.dumps(payload)) == decision


def test_cursor_file_decisions():
    assert run_hook("cursor-read", json.dumps({"file_path": "/checkout/.env.ci"})) == "deny"
    assert run_hook("cursor-read", json.dumps({"file_path": "/checkout/.env.example"})) == "allow"
    for path, decision in ((".secrets.baseline", "deny"), ("README.md", "allow")):
        payload = {"cwd": str(ROOT), "tool_input": {"file_path": path}}
        assert run_hook("cursor-edit", json.dumps(payload)) == decision


@pytest.mark.parametrize("event", ["codex", "cursor-shell", "cursor-read", "cursor-edit"])
@pytest.mark.parametrize("payload", ["{", "{}"])
def test_malformed_hook_input_is_denied(event, payload):
    assert run_hook(event, payload) == "deny"


def test_generated_agent_config_is_current():
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/sync_agent_config.py"), "--check"],
        cwd=ROOT,
        check=True,
    )


@pytest.mark.parametrize(
    "scope", [".", "services/agent", "services/agent-evals", "services/data-store"]
)
def test_cursor_hook_resolves_shared_guard(scope, monkeypatch):
    cwd = ROOT / scope
    monkeypatch.setenv("CURSOR_PROJECT_DIR", str(cwd))
    config = json.loads((cwd / ".cursor/hooks.json").read_text())
    hook = config["hooks"]["beforeShellExecution"][0]
    result = subprocess.run(
        ["bash", "-c", hook["command"]],
        input=json.dumps({"command": "git reset --hard", "cwd": str(cwd)}),
        text=True,
        capture_output=True,
        cwd=cwd,
        check=True,
    )
    assert json.loads(result.stdout)["permission"] == "ask"
