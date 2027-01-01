"""CI acceptance check for three concurrent linked worktrees."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def git(*args, repository=ROOT):
    # A pre-commit hook's GIT_* variables describe the parent checkout, not these worktrees.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "-C", str(repository), *args], check=True, env=env)


def worktree(path, *args, read=False):
    result = subprocess.run(
        [path / "scripts/worktree", *args],
        cwd=path,
        check=True,
        text=True,
        stdout=subprocess.PIPE if read else None,
    )
    return json.loads(result.stdout) if read else None


def demo_users(identity):
    container = subprocess.check_output(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            f"label=stakehold.worktree={identity}",
            "--filter",
            "label=com.docker.compose.service=auth-db",
        ],
        text=True,
    ).strip()
    assert container and "\n" not in container
    result = subprocess.check_output(
        [
            "docker",
            "exec",
            container,
            "psql",
            "-U",
            "auth",
            "-d",
            "auth",
            "-tA",
            "-c",
            "SELECT id FROM users WHERE display_name = 'Worktree Demo'",
        ],
        text=True,
    )
    return set(result.splitlines())


def verify_port_recovery(path, status):
    worktree(path, "stop")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", status["web_port"]))
        listener.listen()
        try:
            worktree(path, "start")
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("Startup accepted a port occupied by another process")
        worktree(path, "start", "--reallocate-ports")
        assert listener.getsockname()[1] == status["web_port"]
    recovered = worktree(path, "status", "--json", read=True)
    assert recovered["state"] == "ready"
    assert recovered["id"] == status["id"]
    assert recovered["web_port"] != status["web_port"]
    return recovered


def verify(path, graph):
    worktree(path, "start", *(["--graph"] if graph else []))
    before = worktree(path, "status", "--json", read=True)
    worktree(path, "setup")
    after = worktree(path, "status", "--json", read=True)
    assert before == after
    worktree(path, "test", "integration")
    worktree(path, "screenshot")
    artifacts = Path(after["artifacts"])
    assert len(list(artifacts.glob("*/desktop.png"))) == 1
    assert len(list(artifacts.glob("*/mobile.png"))) == 1
    assert len(list(artifacts.glob("*/report.json"))) == 1
    return after


def purge_stacks(identity):
    """Remove every Docker resource labelled with this run's worktree identity."""
    for kind, list_args, remove_args in (
        ("container", ["ls", "-aq"], ["rm", "--force"]),
        ("network", ["ls", "-q"], ["rm"]),
        ("volume", ["ls", "-q"], ["rm", "--force"]),
        ("image", ["ls", "-q"], ["rm", "--force"]),
    ):
        ids = subprocess.check_output(
            ["docker", kind, *list_args, "--filter", f"label=stakehold.worktree={identity}"],
            text=True,
        ).split()
        if ids:
            subprocess.run(["docker", kind, *remove_args, *dict.fromkeys(ids)], check=True)


def cleanup(repository, root, paths):
    """Remove this run's worktrees, stacks and temporary directory, whatever state they're in.

    Each worktree goes through the wrapper first, since that is part of what's under test. Where
    the wrapper fails, its stacks are removed by ownership label and the checkout by plain Git,
    so a failed run leaves nothing registered or running. Returns the paths the wrapper failed.
    """
    failures = []
    for path in paths:
        if not path.exists():
            continue
        try:
            live = worktree(path, "status", "--json", read=True)
            if "id" in live:
                worktree(path, "remove", str(path), "--confirm", live["id"])
            else:
                git("worktree", "remove", str(path), repository=repository)
        except (subprocess.CalledProcessError, OSError, ValueError) as error:
            print(
                f"verify: wrapper cleanup of {path} failed ({error}); falling back", file=sys.stderr
            )
            failures.append(path)
    registry = root / "state/stakehold-worktrees/registry.json"
    identities = json.loads(registry.read_text()) if registry.exists() else {}
    purge_failures = []
    for identity in identities:
        try:
            purge_stacks(identity)
        except (subprocess.CalledProcessError, OSError) as error:
            print(f"verify: could not purge stack {identity}: {error}", file=sys.stderr)
            purge_failures.append(identity)
    for path in failures:
        if path.exists():
            try:
                git("worktree", "remove", "--force", "--force", str(path), repository=repository)
            except subprocess.CalledProcessError:
                pass  # pruned below once the directory is gone
    if purge_failures:
        raise RuntimeError(
            f"Could not purge stacks {purge_failures}. Kept recovery state at {root}"
        )
    shutil.rmtree(root)
    git("worktree", "prune", repository=repository)
    return failures


def main():
    root = Path(tempfile.mkdtemp(prefix="stakehold-worktree-ci-"))
    os.environ["XDG_STATE_HOME"] = str(root / "state")
    paths = [root / name for name in ("alpha", "beta", "gamma")]
    main_status = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
    try:
        for path in paths:
            git("worktree", "add", "--detach", str(path))
        # One with Neo4j covers it; three would strain the CI runner's memory.
        with ThreadPoolExecutor(max_workers=3) as executor:
            statuses = list(executor.map(verify, paths, [True, False, False]))
        assert len({status["id"] for status in statuses}) == 3
        groups = [{status["web_port"], *status["test_ports"]} for status in statuses]
        assert len(set.union(*groups)) == 15
        users = [demo_users(status["id"]) for status in statuses]
        assert [len(user_ids) for user_ids in users] == [2, 2, 2]
        assert len(set.union(*users)) == 6
        statuses[2] = verify_port_recovery(paths[2], statuses[2])
        worktree(paths[0], "remove", str(paths[0]), "--confirm", statuses[0]["id"])
        assert not paths[0].exists()
        for path, status, expected_users in zip(paths[1:], statuses[1:], users[1:], strict=True):
            assert worktree(path, "url", "--json", read=True)["url"] == status["url"]
            assert demo_users(status["id"]) == expected_users
        assert subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT) == main_status
    finally:
        failures = cleanup(ROOT, root, paths)
    if failures:
        raise RuntimeError(
            f"The wrapper could not clean up {failures}; removed them by force instead"
        )


if __name__ == "__main__":
    main()
