"""Exercise the actual hook entry points without running the sampled commands."""

import json
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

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
    ("suffix", "keeps_body"),
    [
        (" | wc -c", True),
        (" |& wc -c", True),
        (" || true", False),
        (" >| notes.txt", False),
        (" # | wc -c", False),
    ],
)
def test_heredoc_body_is_kept_for_pipeline_review(suffix, keeps_body):
    drop_heredoc_text = runpy.run_path(str(GUARD))["drop_heredoc_text"]
    command = f"cat <<'EOF'{suffix}\nreview this text\nEOF"
    assert ("review this text" in drop_heredoc_text(command)) is keeps_body


@pytest.mark.parametrize(
    ("command", "decision"),
    [
        ("git status", "allow"),
        ("cat .env.example", "allow"),
        ("cat .env", "deny"),
        ("git status\ncat .env", "deny"),
        ("grep KEY .env", "deny"),
        ("rg KEY .env", "deny"),
        ("jq . .env", "deny"),
        ("sha256sum .env", "deny"),
        ("cat > notes.txt <<'X'\nit's fine\nX", "allow"),
        ("cat '.env", "deny"),
        ("grep -e '.env' README.md", "allow"),
        ("rg -e '.env' .env", "deny"),
        ("rg --regexp='.env' README.md", "allow"),
        ("grep -eKEY .env", "deny"),
        ("grep -f .env README.md", "deny"),
        ("jq -f .env README.md", "deny"),
        ("jq --arg key .env '.' README.md", "allow"),
        ("grep -m 1 KEY .env", "deny"),
        ("rg -g '*.txt' KEY .env", "deny"),
        ("egrep KEY .env", "deny"),
        ("fgrep KEY .env", "deny"),
        ("ag KEY .env", "deny"),
        ("md5sum .env", "deny"),
        ("grep --color KEY secrets/x", "deny"),
        ("grep --color KEY secrets", "deny"),
        ("grep -G KEY secrets/x", "deny"),
        ("grep -T KEY secrets/x", "deny"),
        ("rg --color never secrets README.md", "allow"),
        ("ag -G md secrets README.md", "allow"),
        ("echo <(cat secrets)", "deny"),
        ("python3 a.py <(cat secrets)", "deny"),
        ("echo test &> secrets", "deny"),
        ("cat \\\n secrets", "deny"),
        ("cat sec\\\nrets", "deny"),
        ('cat "sec\\\nrets"', "deny"),
        ("git status # don't worry", "allow"),
        ("git status # cat secrets", "allow"),
        ("git status # don't worry\ncat secrets", "deny"),
        ("git status # ends with \\\ncat secrets", "deny"),
        ("echo \\ #; cat secrets", "deny"),
        ("echo x#; cat secrets", "deny"),
        ("echo '#'; cat secrets", "deny"),
        ('echo " # "; cat secrets', "deny"),
        ("bash <<'EOF'\ncat secrets\nEOF", "deny"),
        ("cat <<'EOF' | sh\ncat secrets\nEOF", "deny"),
        ("cat <<'EOF' || true\nIt's fine\nEOF", "allow"),
        ("bash <(cat <<'EOF'\ncat secrets\nEOF\n)", "deny"),
        ("source <(cat <<'EOF'\ncat secrets\nEOF\n)", "deny"),
        ("eval $(cat <<'EOF'\ncat secrets\nEOF\n)", "deny"),
        ("tee >(sh) <<'EOF'\ncat secrets\nEOF", "deny"),
        ("git commit -m \"$(cat <<'EOF'\nIt's fine\nEOF\n)\"", "allow"),
        ("cat secrets/x | sh <<'EOF'\nIt's ready.\nEOF", "deny"),
        ("git apply <<'EOF'\n+++ b/secrets/x\nEOF", "deny"),
        ("cat > notes.md <<'EOF'\nDocument cat secrets/x\nEOF", "allow"),
        ("tee notes.md <<'EOF'\nDocument cat secrets/x\nEOF", "allow"),
        ("git commit -F - <<'EOF'\nDocument cat secrets/x\nEOF", "allow"),
        ("cat > notes.md <<'EOF'\nCopy .env.example to .env\nEOF", "allow"),
        ("git commit -F - <<'EOF'\nDocument .env handling\nEOF", "allow"),
        ("cat <<'EOF'\ngit reset --hard\nEOF", "allow"),
        ("cat > .env <<'EOF'\nKEY=dummy\nEOF", "deny"),
        ("cat <<EOF\n$(cat .env)\nEOF", "deny"),
        ("bash <<'EOF'\nrm .env\nEOF", "deny"),
        ("sh <<'EOF'\ngit reset --hard\nEOF", "deny"),
        ("cat <<EOF\nIt's ready.\nEOF", "allow"),
        ("git commit -F - <<EOF\nFix the user's bug\nEOF", "allow"),
        ('cat <<"EOF"\nIt\'s ready.\nEOF\ngit status', "allow"),
        ("cat <<-EOF\n\tIt's ready.\n\tEOF", "allow"),
        ("cat <<'EOF'\ncat secrets\nEOF", "allow"),
        ("cat <<EOF\nIt's $(cat secrets)\nEOF", "deny"),
        ("cat <<EOF\nIt's `cat secrets`\nEOF", "deny"),
        ("cat <<EOF\nIt's $(echo $(cat secrets))\nEOF", "deny"),
        ("cat <<EOF\nIt's ready.\nEOF\ncat secrets", "deny"),
        ("cat <<EOF\nIt's ready.\ncat secrets", "deny"),
        ("echo $((1<<2))\ncat secrets\n2", "deny"),
        ("echo '<<X'\ncat secrets\nX", "deny"),
        ("git status # <<X\ncat secrets\nX", "deny"),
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
    assert "Checking 3 agent configuration files" in result.stdout
    assert "3 current, 0 out of date" in result.stdout


def playwright_servers():
    claude = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]["playwright"]
    codex = tomllib.loads((ROOT / ".codex/config.toml").read_text())["mcp_servers"]["playwright"]
    return claude, codex


def test_both_clients_get_the_same_playwright_server():
    claude, codex = playwright_servers()
    assert (claude["command"], claude["args"]) == (codex["command"], codex["args"])
    # Codex's default 10s isn't enough for npx's first download of the package.
    assert codex["startup_timeout_sec"] >= 60


def test_playwright_server_is_pinned_isolated_and_headless():
    claude, _ = playwright_servers()
    package = claude["args"][0]
    name, _, version = package.rpartition("@")
    assert name == "@playwright/mcp"
    assert version and all(part.isdigit() for part in version.split(".")), package
    assert "--isolated" in claude["args"]
    assert "--headless" in claude["args"]


def test_check_reports_a_stale_client_config(tmp_path, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    main = runpy.run_path(str(ROOT / "scripts/sync_agent_config.py"))["main"]
    assert main([], root=tmp_path) == 0
    (tmp_path / ".mcp.json").write_text("{}\n")
    assert main(["--check"], root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "Missing or out of date: .mcp.json" in out
    assert "2 current, 1 out of date" in out


def test_generated_profile_preserves_read_access_to_the_baseline():
    profile = tomllib.loads((ROOT / ".codex/config.toml").read_text())
    paths = profile["permissions"]["stakehold"]["filesystem"][":workspace_roots"]
    assert paths[".secrets.baseline"] == "read"
    assert paths["**/.env"] == "deny"


def test_generated_profile_denies_credential_names_at_each_workspace_root():
    paths = tomllib.loads((ROOT / ".codex/config.toml").read_text())["permissions"]["stakehold"][
        "filesystem"
    ][":workspace_roots"]
    settings = json.loads((ROOT / ".claude/settings.json").read_text())
    names = {
        rule.removeprefix("Read(**/").removesuffix(")")
        for rule in settings["permissions"]["deny"]
        if rule.startswith("Read(**/") and "/" not in rule.removeprefix("Read(**/")
    }
    names = {name for name in names if "*" not in name}
    assert ".env" in names
    for name in names:
        assert paths[name] == "deny", name
    # Exact entries must not name a folder. Codex resolves them against every workspace root,
    # and two missing files under one missing folder stop its Linux sandbox from starting.
    assert not [path for path in paths if "*" not in path and "/" in path]
    assert ".env.example" not in paths


def test_glob_scan_reaches_credential_files_but_not_container_data(project_paths):
    depth = tomllib.loads((ROOT / ".codex/config.toml").read_text())["permissions"]["stakehold"][
        "filesystem"
    ]["glob_scan_max_depth"]
    # The tracked examples mark where each service keeps its credential file. Codex matches
    # files up to glob_scan_max_depth path segments deep, so a deeper file would go unprotected.
    examples = [path for path in project_paths if path.name.startswith(".env.")]
    assert examples
    for example in examples:
        assert len(example.relative_to(ROOT).parts) <= depth, example.relative_to(ROOT)
    # Compose bind-mounts container-owned data into .data/ folders this user cannot read.
    # Codex lists every folder shallower than glob_scan_max_depth and refuses to start when
    # one is unreadable, so each mount must sit at the depth limit or below it.
    mounts = []
    for compose in (path for path in project_paths if path.name == "docker-compose.yml"):
        services = yaml.safe_load(compose.read_text()).get("services") or {}
        for service in services.values():
            for volume in service.get("volumes", []):
                source = volume.split(":")[0] if isinstance(volume, str) else ""
                if source.startswith("./.data/"):
                    mounts.append((compose.parent / source).resolve())
    assert mounts
    for mount in mounts:
        assert len(mount.relative_to(ROOT).parts) >= depth, mount.relative_to(ROOT)


def test_generated_profile_allows_network_and_live_web_search():
    config = tomllib.loads((ROOT / ".codex/config.toml").read_text())
    assert config["web_search"] == "live"
    assert config["features"]["network_proxy"] is False
    profile = config["permissions"]["stakehold"]
    # Codex's Linux sandbox makes .git, .codex and .agents read-only inside each writable root.
    # With "/" writable, bwrap must create /.git, which fails, so Codex cannot start.
    assert ":root" not in profile["filesystem"]
    assert profile["network"] == {"enabled": True}


@pytest.fixture(scope="module")
def project_paths():
    # Git's ignore rules exclude local dependency directories, including the workspace venv.
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted({ROOT / name for name in result.stdout.split("\0") if name})


@pytest.fixture(scope="module")
def project_guides(project_paths):
    return [path for path in project_paths if path.name == "AGENTS.md"]


def test_root_and_scoped_guides_fit_in_codex_instruction_budget(project_guides):
    root_guide = ROOT / "AGENTS.md"
    root_bytes = root_guide.stat().st_size
    for guide in project_guides:
        total_bytes = root_bytes if guide == root_guide else root_bytes + guide.stat().st_size
        assert total_bytes < 32_768, f"{guide.relative_to(ROOT)}: {total_bytes} bytes"


def test_every_project_guide_has_a_claude_import(project_guides):
    for guide in project_guides:
        shim = guide.with_name("CLAUDE.md")
        assert shim.read_bytes() == b"@AGENTS.md\n", shim.relative_to(ROOT)


def test_every_rule_is_linked_from_its_scope_guide(project_paths):
    for rule in project_paths:
        if rule.suffix != ".md" or rule.parts[-3:-1] != (".claude", "rules"):
            continue
        scope = rule.parents[2]
        guide = scope / "AGENTS.md"
        assert f"]({rule.relative_to(scope).as_posix()})" in guide.read_text(), rule.relative_to(
            ROOT
        )


def test_codex_psql_file_decisions(tmp_path):
    (tmp_path / "compose.yml").write_text("# TRUNCATE")
    (tmp_path / "reset.sql").write_text("TRUNCATE prices;")
    (tmp_path / "reset+v2.sql").write_text("TRUNCATE prices;")

    def decision(command):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}
        return run_hook(json.dumps(payload))

    assert decision("psql -c 'SELECT 1;' -f reset.sql") == "deny"
    assert decision("psql -f reset+v2.sql") == "deny"
    assert decision("docker compose -f compose.yml exec db psql -c 'SELECT 1;'") == "allow"
