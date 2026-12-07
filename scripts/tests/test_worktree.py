import os
import subprocess
from pathlib import Path

import pytest

WORKTREE = Path(__file__).resolve().parents[1] / "worktree"


def git(root, *args):
    # The pre-commit hook supplies an index path for the parent checkout.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, env=env)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init")
    git(
        main,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.test",
        "commit",
        "--allow-empty",
        "-m",
        "initial",
    )
    linked = tmp_path / "linked"
    git(main, "worktree", "add", "--detach", str(linked))
    return main, linked


def test_primary_checkout_is_refused(checkout):
    main, _ = checkout
    result = subprocess.run([WORKTREE, "status", "--json"], cwd=main, capture_output=True)
    assert result.returncode == 1
    assert b"primary checkout" in result.stderr


def test_unregistered_linked_checkout_has_machine_readable_status(checkout):
    _, linked = checkout
    result = subprocess.check_output([WORKTREE, "status", "--json"], cwd=linked, text=True)
    assert '"state": "unregistered"' in result


@pytest.fixture
def state(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "worktree_registry", WORKTREE.parent / "worktree_support/state.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "port_free", lambda _: True)
    return module


def test_registration_survives_move_and_leases_distinct_ports(checkout, state, tmp_path):
    main, linked = checkout
    registry = state.Registry()
    first = state.Checkout(linked).register(registry)
    original_port = registry.get(first)["port"]
    moved = tmp_path / "moved"
    git(main, "worktree", "move", str(linked), str(moved))
    assert state.Checkout(moved).register(registry) == first
    assert registry.get(first)["port"] == original_port
    assert registry.get(first)["root"] == str(moved)

    git(main, "worktree", "add", "--detach", str(linked))
    second = state.Checkout(linked).register(registry)
    assert second != first
    assert registry.get(second)["port"] != original_port


def test_recreated_worktree_does_not_inherit_the_old_allocation(checkout, state):
    main, linked = checkout
    registry = state.Registry()
    first = state.Checkout(linked).register(registry)
    git(main, "worktree", "remove", str(linked))
    git(main, "worktree", "add", "--detach", str(linked))
    second = state.Checkout(linked).register(registry)
    assert second != first
    assert registry.get(second)["port"] != registry.get(first)["port"]


def test_allocation_skips_a_block_with_any_occupied_port(state, monkeypatch):
    monkeypatch.setattr(state, "port_free", lambda port: port != 24002)
    assert state.allocate("0" * 32, {24004}) == 24008


def test_registration_resumes_after_allocation_failure(checkout, state, monkeypatch):
    _, linked = checkout
    registry = state.Registry()
    worktree = state.Checkout(linked)
    with monkeypatch.context() as unavailable:
        unavailable.setattr(state, "port_free", lambda _: False)
        with pytest.raises(state.WorktreeError, match="No available"):
            worktree.register(registry)
    identity = worktree.identity()
    assert registry.get(identity) is None
    assert worktree.register(registry) == identity


def test_remove_allows_uv_directory_symlink(checkout, state, monkeypatch, tmp_path):
    main, linked = checkout
    (main / ".git/info/exclude").write_text(".venv/\n")
    template = ".env.service.local.example"
    (linked / template).write_text("# Configuration template\n")
    git(linked, "add", template)
    git(
        linked,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.test",
        "commit",
        "-m",
        "add template",
    )
    git(linked, "branch", "keep-template-commit")
    lib = linked / ".venv/lib"
    lib.mkdir(parents=True)
    (lib.parent / "lib64").symlink_to("lib", target_is_directory=True)
    fake_tools = tmp_path / "fake-tools"
    fake_tools.mkdir()
    docker = fake_tools / "docker"
    docker.write_text('#!/bin/sh\nif [ "$1" = context ]; then echo unix:///test; fi\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_tools) + ":" + state.os.environ["PATH"])
    identity = state.Checkout(linked).register(state.Registry())
    subprocess.run(
        [WORKTREE, "remove", linked, "--confirm", identity],
        cwd=main,
        check=True,
        capture_output=True,
    )
    assert not linked.exists()


def test_setup_refuses_a_venv_shared_with_the_main_checkout(checkout, state):
    main, linked = checkout
    (main / ".venv").mkdir()
    (linked / ".venv").symlink_to(main / ".venv", target_is_directory=True)
    state.Checkout(linked).register(state.Registry())
    result = subprocess.run([WORKTREE, "setup"], cwd=linked, capture_output=True)
    assert result.returncode == 1
    assert b"symlinked worktree .venv" in result.stderr
