"""The controller and guest agent, without a VM."""

import base64
import hashlib
import io
import json
import os
import socket
import subprocess
import tarfile
import threading

import pytest

from scripts.benchmark import guest_agent, image, worker

NONCE = "nonce"
PATCH = b"--- a/x\n+++ b/x\n"


@pytest.fixture(autouse=True)
def no_inherited_repository(monkeypatch):
    """A commit hook sets GIT_DIR and others to the real repository. Without this, the tests' own
    git commands write their hostile settings there."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    (folder / "pkg").mkdir(parents=True)
    (folder / "pkg/run.sh").write_text("echo hello\n")
    (folder / "pkg/run.sh").chmod(0o755)
    (folder / "answer.py").write_text("VALUE = 1\n")
    (folder / ".env.example").write_text("KEY=\n")
    return folder


def packed(folder):
    with tarfile.open(fileobj=io.BytesIO(worker.pack_source(folder))) as archive:
        return {member.name: member for member in archive.getmembers()}


def test_source_is_packed_without_host_identity(source):
    members = packed(source)
    assert set(members) == {
        "source/pkg/run.sh",
        "source/answer.py",
        "source/.env.example",
    }
    assert members["source/pkg/run.sh"].mode == 0o755
    assert members["source/answer.py"].mode == 0o644
    for member in members.values():
        identity = (member.uid, member.gid, member.uname, member.gname, member.mtime)
        assert identity == (0, 0, "", "", 0)


@pytest.mark.parametrize(
    "name", [".env", "services/a/.env", ".env.local", ".env.production", "secrets/key", ".git/HEAD"]
)
def test_credentials_and_git_data_are_refused(source, name):
    path = source / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("dummy")
    with pytest.raises(worker.UnsafeSource) as error:
        worker.pack_source(source)
    assert "dummy" not in str(error.value)


def test_committed_templates_are_allowed(source):
    (source / ".env.tool.local.example").write_text("KEY=\n")
    assert "source/.env.tool.local.example" in packed(source)


def test_worktree_git_file_is_refused(source):
    (source / ".git").write_text("gitdir: /elsewhere")
    with pytest.raises(worker.UnsafeSource):
        worker.pack_source(source)


@pytest.mark.parametrize("target", ["/etc/hostname", "answer.py", "pkg"])
def test_links_are_refused(source, target):
    (source / "link").symlink_to(target)
    with pytest.raises(worker.UnsafeSource):
        worker.pack_source(source)


def test_special_files_are_refused(source):
    os.mkfifo(source / "pipe")
    with pytest.raises(worker.UnsafeSource):
        worker.pack_source(source)


def test_oversized_source_is_refused(source, monkeypatch):
    monkeypatch.setattr(worker, "MAX_SOURCE", 5)
    with pytest.raises(worker.UnsafeSource):
        worker.pack_source(source)


def guest(**changes):
    result = {
        "event": "result",
        "nonce": NONCE,
        "outcome": "completed",
        "exit": 0,
        "patch": base64.b64encode(PATCH).decode(),
    }
    return [{"event": "started", "nonce": NONCE}, result | changes]


def encode(events):
    return b"".join(json.dumps(event).encode() + b"\n" for event in events)


def test_completed_result():
    outcome, code, patch, _ = worker.read_answer(encode(guest()), "guest-exit", NONCE, 1000)
    assert (outcome, code, patch) == ("completed", 0, PATCH)


@pytest.mark.parametrize("outcome", ["timed out", "limit hit"])
def test_stopped_command_carries_no_patch(outcome):
    data = encode(guest(outcome=outcome))
    assert worker.read_answer(data, "guest-exit", NONCE, 1000)[:3] == (outcome, None, None)


def test_host_lease_is_a_timeout_even_if_the_guest_claims_success():
    assert worker.read_answer(encode(guest()), "lease", NONCE, 1000)[0] == "timed out"


@pytest.mark.parametrize(
    "data, end",
    [
        (b"", "guest-exit"),
        (b"\xff\n", "guest-exit"),
        (b"[" * 100_000, "guest-exit"),
        (encode(guest()[:1]), "guest-exit"),
        (encode(guest() + guest()[1:]), "guest-exit"),
        (encode(guest(nonce="forged")), "guest-exit"),
        (encode(guest(outcome="solved")), "guest-exit"),
        (encode(guest(exit="0")), "guest-exit"),
        (encode(guest(patch="not base64!")), "guest-exit"),
        (encode(guest(patch=None)), "guest-exit"),
        (encode(guest(patch=base64.b64encode(b"x" * 1001).decode())), "guest-exit"),
        (encode(guest()), "output-limit"),
        (encode(guest()), None),
    ],
)
def test_doubtful_answer_is_invalid(data, end):
    assert worker.read_answer(data, end, NONCE, 1000)[:3] == ("invalid", None, None)


@pytest.fixture
def launcher(monkeypatch):
    """A stand-in for the installed launcher, answering with the frames a test gives it."""
    ours, theirs = socket.socketpair()
    monkeypatch.setattr(worker, "open_connection", lambda: ours)
    monkeypatch.setattr(worker, "check_host", lambda limits: None)
    monkeypatch.setattr(worker, "installed_image", lambda: "a" * 64)
    seen = {}

    def answer(events=None, end="guest-exit"):
        def serve():
            with theirs, theirs.makefile("rwb") as stream:
                header = json.loads(stream.readline())
                hello = json.dumps({"unit": "u", "uid": 61000, "groups": [991]}).encode()
                stream.write(worker.FRAME.pack(b"L", len(hello)) + hello)
                stream.flush()
                data = stream.read(header["input_bytes"])
                with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                    job = json.load(archive.extractfile("job.json"))
                seen.update(header=header, job=job)
                nonced = [event | {"nonce": job["nonce"]} for event in events or guest()]
                for kind, payload in (
                    (b"G", encode(nonced)),
                    (b"L", json.dumps({"end": end}).encode()),
                ):
                    stream.write(worker.FRAME.pack(kind, len(payload)) + payload)

        threading.Thread(target=serve, daemon=True).start()
        return seen

    return answer


def test_run_returns_the_patch_and_logs_only_its_digest(launcher, source, capsys):
    seen = launcher()
    result = worker.run_worker(source, ["pytest"], worker.Limits(seconds=30))
    assert result.outcome == "completed" and result.patch == PATCH
    assert seen["job"]["command"] == ["pytest"]
    assert seen["header"]["lease"] > 30
    output = capsys.readouterr()
    logged = output.out + output.err
    assert hashlib.sha256(PATCH).hexdigest()[:12] in logged and "completed" in logged
    assert "+++ b/x" not in logged and "VALUE" not in logged


def test_run_reports_an_invalid_worker(launcher, source, capsys):
    launcher(events=guest(outcome="error"))
    result = worker.run_worker(source, ["pytest"])
    assert result.outcome == "invalid" and result.patch is None
    assert "invalid" in capsys.readouterr().err


def test_run_waits_for_a_free_worker(launcher, source, monkeypatch):
    """systemd hangs up at once while the previous worker is still shutting down."""
    launcher()
    free = worker.open_connection
    attempts = []

    def busy_at_first():
        attempts.append(1)
        if len(attempts) < 3:
            ours, theirs = socket.socketpair()
            theirs.close()
            return ours
        return free()

    monkeypatch.setattr(worker, "open_connection", busy_at_first)
    assert worker.run_worker(source, ["pytest"]).outcome == "completed"
    assert len(attempts) == 3


def test_run_gives_up_if_no_worker_gets_free(source, monkeypatch):
    def busy():
        ours, theirs = socket.socketpair()
        theirs.close()
        return ours

    monkeypatch.setattr(worker, "open_connection", busy)
    monkeypatch.setattr(worker, "BUSY_SECONDS", 0.3)
    with pytest.raises(worker.WorkerError, match="busy"):
        worker.Connection({"mode": "run"}, b"data")


def test_changed_host_files_stop_the_run(monkeypatch, tmp_path):
    installed = tmp_path / "launcher.py"
    installed.write_text("old")
    monkeypatch.setattr(worker, "INSTALLED", {"launcher.py": installed})
    with pytest.raises(worker.WorkerError, match="install.sh"):
        worker.check_installation()


def test_low_memory_stops_the_run(monkeypatch):
    monkeypatch.setattr(worker, "available_mb", lambda: 500)
    with pytest.raises(worker.WorkerError, match="memory"):
        worker.check_memory(worker.Limits())


# --- Guest agent -------------------------------------------------------------------------------


@pytest.fixture
def tree(tmp_path):
    folder = tmp_path / "tree"
    folder.mkdir()
    (folder / "answer.py").write_text("VALUE = 1\n")
    (folder / "old.py").write_text("OLD = 1\n")
    (folder / ".gitignore").write_text("*.pyc\n")
    snapshot = guest_agent.Snapshot(tmp_path / "base.git", folder)
    snapshot.record()
    return folder, snapshot


def test_patch_has_edits_new_files_and_deletions(tree):
    folder, snapshot = tree
    (folder / "answer.py").write_text("VALUE = 2\n")
    (folder / "new.py").write_text("NEW = 1\n")
    (folder / "old.py").unlink()
    (folder / "cache.pyc").write_text("generated")
    patch = snapshot.patch(10_000).decode()
    assert "+VALUE = 2" in patch and "b/new.py" in patch and "-OLD = 1" in patch
    assert "cache.pyc" not in patch


def test_untouched_tree_has_an_empty_patch(tree):
    assert tree[1].patch(10_000) == b""


def test_patch_over_the_limit_is_refused(tree):
    folder, snapshot = tree
    (folder / "big.txt").write_text("x" * 5000)
    with pytest.raises(guest_agent.PatchTooLarge):
        snapshot.patch(1000)


def test_candidate_git_settings_run_nothing(tree, tmp_path):
    folder, snapshot = tree
    ran = tmp_path / "ran"
    subprocess.run(["git", "init", "-q", folder], check=True)
    assert (folder / ".git/config").exists(), "git is writing to another repository"
    script = f"touch {ran}; cat"
    for key in ("filter.evil.clean", "diff.evil.command", "diff.evil.textconv", "core.fsmonitor"):
        subprocess.run(["git", "-C", folder, "config", key, script], check=True)
    hook = folder / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {ran}\n")
    hook.chmod(0o755)
    (folder / ".gitattributes").write_text("*.py filter=evil diff=evil\n")
    (folder / "answer.py").write_text("VALUE = 2\n")
    assert b"+VALUE = 2" in snapshot.patch(10_000)
    assert not ran.exists()


def test_link_out_of_the_tree_is_recorded_not_followed(tree, tmp_path):
    folder, snapshot = tree
    (tmp_path / "private").write_text("private contents")
    (folder / "link").symlink_to(tmp_path / "private")
    assert b"private contents" not in snapshot.patch(10_000)


def test_command_runs_unprivileged_with_every_limit():
    job = {"command": ["pytest", "-q"], "seconds": 9, "memory_mb": 700, "processes": 80}
    command = guest_agent.unit_command(job)
    for part in (
        "--uid=candidate",
        "--property=RuntimeMaxSec=9",
        "--property=MemoryMax=700M",
        "--property=MemorySwapMax=0",
        "--property=TasksMax=80",
        "--property=NoNewPrivileges=yes",
        "--setenv=UV_OFFLINE=1",
    ):
        assert part in command
    assert command[-3:] == ["--", "pytest", "-q"]


@pytest.mark.parametrize(
    "result, outcome",
    [
        ("success", "completed"),
        ("exit-code", "completed"),
        ("signal", "completed"),
        ("timeout", "timed out"),
        ("oom-kill", "limit hit"),
        ("resources", "error"),
        ("", "error"),
    ],
)
def test_unit_result_maps_to_an_outcome(result, outcome):
    assert guest_agent.outcome_of(result) == outcome


def test_postgres_matches_the_integration_guard():
    """The agent's servers must be the ones conftest.py and docker-compose.test.yml expect."""
    compose = (worker.ROOT / "docker-compose.test.yml").read_text()
    for name, (port, user, database, password) in guest_agent.DATABASES.items():
        assert f"POSTGRES_DB: {database}" in compose and database.endswith("_test"), name
        assert f"POSTGRES_USER: {user}\n" in compose
        assert f"POSTGRES_PASSWORD: {password} " in compose
        assert f":-{port}}}:5432" in compose


# --- Image -------------------------------------------------------------------------------------


def test_build_input_holds_locks_but_no_historical_source():
    with tarfile.open(fileobj=io.BytesIO(image.build_input())) as archive:
        sizes = {member.name: member.size for member in archive.getmembers()}
    for card in image.load_cards():
        assert f"locks/{card}/uv.lock" in sizes
    sources = [name for name in sizes if name.startswith("locks/") and name.endswith(".py")]
    assert sources and all(name.endswith("/__init__.py") for name in sources)
    assert all(sizes[name] == 0 for name in sources)
