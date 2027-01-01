import os
import subprocess
import sys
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


def test_the_wrapper_does_not_run_on_the_hosts_python3(checkout, tmp_path, monkeypatch):
    """The support scripts are 3.14 code (black, targeting requires-python, strips the
    parentheses from `except A, B:`). Hosts such as Ubuntu 24.04 ship an older python3, so the
    wrapper must get its interpreter from uv rather than from PATH."""
    _, linked = checkout
    shims = tmp_path / "shims"
    shims.mkdir()
    for name in ("python3", "python"):
        shim = shims / name
        shim.write_text("#!/bin/sh\necho 'host python used' >&2\nexit 3\n")
        shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")

    result = subprocess.run(
        [WORKTREE, "status", "--json"], cwd=linked, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
    assert '"state": "unregistered"' in result.stdout


@pytest.fixture
def support(monkeypatch):
    """The support modules imported as the wrapper imports them: top-level `state`, `runtime`
    and `cli` beside each other. Removed from sys.modules again afterwards."""
    import importlib

    monkeypatch.syspath_prepend(str(WORKTREE.parent / "worktree_support"))
    names = ("state", "runtime", "cli", "verify")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    modules = {name: importlib.import_module(name) for name in names}
    yield modules
    for name in names:
        sys.modules.pop(name, None)


def test_a_failed_quiet_command_reports_its_stderr(support):
    runtime = support["runtime"]
    failing = "import sys; sys.stderr.write('Bind for 127.0.0.1:24000 failed\\n'); sys.exit(1)"
    for options in ({"quiet": True}, {"capture": True}):
        with pytest.raises(runtime.WorktreeError) as raised:
            runtime.execute([sys.executable, "-c", failing], **options)
        assert "Bind for 127.0.0.1:24000 failed" in str(raised.value)


class FakeRuntime:
    """Records start() calls; ready() fails so test-e2e and screenshot start the stack."""

    starts = []

    def __init__(self, registry, identity, entry):
        self.web_url = "http://127.0.0.1:1"
        self.root = Path(entry["root"])
        self.artifacts = self.root

    def setup(self, **_):
        pass

    def ready(self):
        raise FakeRuntime.error("not running")

    def start(self, *, ingestion=False, live=False, graph=False):
        FakeRuntime.starts.append({"ingestion": ingestion, "live": live, "graph": graph})

    def run(self, *args, **kwargs):
        pass

    def down(self, **_):
        pass

    def venv(self):
        return self.root / ".venv"


@pytest.fixture
def fake_cli(support, checkout, monkeypatch):
    _, linked = checkout
    cli = support["cli"]
    FakeRuntime.starts = []
    FakeRuntime.error = cli.WorktreeError
    monkeypatch.setattr(cli, "Runtime", FakeRuntime)
    monkeypatch.setattr(cli, "execute", lambda *args, **kwargs: None)
    monkeypatch.chdir(linked)

    def invoke(*argv):
        cli.run(cli.parser().parse_args(argv))

    return cli, invoke


@pytest.mark.parametrize(
    "flags",
    [[], ["--ingestion"], ["--live-provider"], ["--graph"], ["--ingestion", "--live-provider"]],
)
def test_reset_and_auto_start_keep_the_last_start_options(fake_cli, flags, capsys):
    cli, invoke = fake_cli
    invoke("start", *flags)
    expected = {
        "ingestion": "--ingestion" in flags,
        "live": "--live-provider" in flags,
        "graph": "--graph" in flags,
    }
    identity = cli.Checkout().identity()

    invoke("reset", "--confirm", identity)
    invoke("test-e2e")
    invoke("screenshot")

    assert FakeRuntime.starts == [expected] * 4
    assert f"ingestion={'on' if expected['ingestion'] else 'off'}" in capsys.readouterr().out


def test_a_plain_start_replaces_the_recorded_options(fake_cli):
    cli, invoke = fake_cli
    invoke("start", "--ingestion", "--live-provider", "--graph")
    invoke("start")
    invoke("reset", "--confirm", cli.Checkout().identity())

    assert FakeRuntime.starts[-1] == {"ingestion": False, "live": False, "graph": False}


def test_acceptance_cleanup_falls_back_when_the_wrapper_fails(support, checkout, tmp_path):
    verify = support["verify"]
    main, linked = checkout
    run_root = tmp_path / "run"
    paths = [run_root / name for name in ("alpha", "beta")]
    for path in paths:
        git(main, "worktree", "add", "--detach", str(path))
    # These checkouts have no scripts/worktree, so every wrapper call fails.

    failures = verify.cleanup(main, run_root, paths)

    assert failures == paths
    listed = git(main, "worktree", "list", "--porcelain")
    assert not any(str(path) in listed for path in paths)
    assert str(linked) in listed
    assert not run_root.exists()


def test_reset_preflights_provider_before_purging(fake_cli, monkeypatch):
    cli, invoke = fake_cli
    invoke("start", "--live-provider")
    identity = cli.Checkout().identity()

    def invalid_provider(self, *args, **kwargs):
        assert args == ("config", "--quiet")
        assert kwargs["live"]
        raise cli.WorktreeError("Provider file is missing")

    monkeypatch.setattr(FakeRuntime, "run", invalid_provider, raising=False)
    monkeypatch.setattr(FakeRuntime, "down", lambda *a, **k: pytest.fail("purged before preflight"))
    with pytest.raises(cli.WorktreeError, match="Provider file is missing"):
        invoke("reset", "--confirm", identity)


@pytest.mark.parametrize("purge_fails", [False, True])
def test_acceptance_reconciles_registered_stack_after_checkout_disappears(
    support, tmp_path, monkeypatch, purge_fails
):
    verify = support["verify"]
    root = tmp_path / "run"
    missing = root / "alpha"
    registry = root / "state/stakehold-worktrees/registry.json"
    registry.parent.mkdir(parents=True)
    identity = "a" * 32
    registry.write_text(f'{{"{identity}": {{"root": "{missing}"}}}}')
    purged = []

    def purge(identity):
        purged.append(identity)
        if purge_fails:
            raise OSError("daemon unreachable")

    monkeypatch.setattr(verify, "purge_stacks", purge)
    monkeypatch.setattr(verify, "git", lambda *args, **kwargs: None)
    if purge_fails:
        with pytest.raises(RuntimeError, match="recovery state"):
            verify.cleanup(tmp_path, root, [missing])
        assert registry.exists()
    else:
        assert verify.cleanup(tmp_path, root, [missing]) == []
        assert not root.exists()
    assert purged == [identity]


def test_plain_start_stops_running_ingestion_services(support, monkeypatch):
    runtime_type = support["runtime"].Runtime
    runtime = object.__new__(runtime_type)
    calls = []

    def compose(*args, **kwargs):
        calls.append(args)
        if "ps" in args:
            return "web" if args[-1] == "web" else "airflow-scheduler\nweb"

    monkeypatch.setattr(runtime, "run", compose)
    monkeypatch.setattr(runtime, "owned", lambda: None)
    monkeypatch.setattr(runtime, "ready", lambda: None)
    runtime.start()
    stop = next(args for args in calls if "stop" in args)
    assert stop[-2:] == ("stop", "airflow-scheduler")
    assert calls.index(stop) < next(index for index, args in enumerate(calls) if "up" in args)


@pytest.mark.parametrize(
    "providers",
    [
        {"ANTHROPIC_API_KEY": "fake-anthropic"},  # pragma: allowlist secret
        {"OPENAI_API_KEY": "fake-openai"},  # pragma: allowlist secret
        {
            "ANTHROPIC_API_KEY": "fake-anthropic",  # pragma: allowlist secret
            "OPENAI_API_KEY": "fake-openai",  # pragma: allowlist secret
        },
    ],
)
def test_worktree_live_provider_accepts_either_or_both(support, monkeypatch, tmp_path, providers):
    import json

    runtime = object.__new__(support["runtime"].Runtime)
    runtime.root = tmp_path / "checkout"
    runtime.port = 24000
    runtime.identity = "example"
    runtime.dev = "example-dev"
    runtime.integration = "example-test"
    monkeypatch.setattr(runtime, "credentials", lambda: {})
    provider_file = tmp_path / "provider.json"
    provider_file.write_text(json.dumps(providers))
    provider_file.chmod(0o600)
    monkeypatch.setenv("STAKEHOLD_WORKTREE_PROVIDER_FILE", str(provider_file))
    _, env = runtime.compose(live=True)
    assert {key: env[key] for key in providers} == providers
    _, env = runtime.compose()
    assert not set(providers) & env.keys()


class FailingPage:
    """A browser page that only records listeners, so a scenario can report through them."""

    def __init__(self):
        self.listeners = {}

    def on(self, event, listener):
        self.listeners[event] = listener


class FakePlaywright:
    """Just enough of sync_playwright() for browser.run() to collect and report errors."""

    def __enter__(self):
        self.chromium = self
        return self

    def __exit__(self, *_):
        return False

    def launch(self):
        return self

    def new_context(self, **_):
        return self

    def route(self, *_):
        pass

    def new_page(self):
        return FailingPage()

    def close(self):
        pass


def test_browser_errors_are_printed_and_not_only_saved(tmp_path, monkeypatch, capsys):
    import importlib.util
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location(
        "worktree_browser", WORKTREE.parent / "worktree_support/browser.py"
    )
    browser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(browser)
    base = "http://127.0.0.1:1"
    failed = SimpleNamespace(url=base + "/settings/pedro/model?secret=1")
    monkeypatch.setattr(browser, "sync_playwright", FakePlaywright)
    monkeypatch.setattr(
        browser, "exercise", lambda page, _: page.listeners["requestfailed"](failed)
    )

    with pytest.raises(SystemExit):
        browser.run(base, tmp_path, "test-e2e", "/settings/pedro")

    printed = capsys.readouterr().err
    assert "Failed request: /settings/pedro/model" in printed
    assert "secret=1" not in printed


def test_every_port_block_has_its_own_graph_port(support):
    graph_port = support["state"].graph_port
    ports = [graph_port(base) for base in range(24000, 28000, 4)]

    assert len(set(ports)) == 1000
    assert (min(ports), max(ports)) == (28000, 28999)


def test_allocation_skips_a_block_whose_graph_port_is_taken(support, monkeypatch):
    state = support["state"]
    monkeypatch.setattr(state, "port_free", lambda port: port != 28000)

    assert state.allocate("0" * 32, set()) == 24004


def _credentials_runtime(support, tmp_path):
    runtime = object.__new__(support["runtime"].Runtime)
    runtime.directory = tmp_path
    return runtime


def test_credentials_saved_before_neo4j_gain_only_the_missing_one(support, tmp_path):
    """Replacing the others would lock the worktree out of its existing database volumes."""
    import json

    runtime = _credentials_runtime(support, tmp_path)
    created = runtime.credentials()
    old = {key: value for key, value in created.items() if key != "GRAPH_DB"}
    path = tmp_path / "disposable.json"
    path.write_text(json.dumps(old))

    updated = runtime.credentials()

    assert {key: updated[key] for key in old} == old
    assert updated["GRAPH_DB"]
    assert runtime.credentials() == updated


def test_unknown_credential_fields_are_still_refused(support, tmp_path):
    import json

    runtime = _credentials_runtime(support, tmp_path)
    path = tmp_path / "disposable.json"
    path.write_text(json.dumps(runtime.credentials() | {"REAL_SECRET": "x"}))

    with pytest.raises(support["runtime"].WorktreeError, match="credential fields"):
        runtime.credentials()


@pytest.mark.parametrize("graph", [False, True])
def test_start_runs_neo4j_and_applies_its_schema_only_when_asked(support, monkeypatch, graph):
    runtime = object.__new__(support["runtime"].Runtime)
    calls = []

    def compose(*args, **kwargs):
        calls.append(args)
        if "ps" in args:
            return "web" if args[-1] == "web" else "neo4j\nweb"

    monkeypatch.setattr(runtime, "run", compose)
    monkeypatch.setattr(runtime, "owned", lambda: None)
    monkeypatch.setattr(runtime, "ready", lambda: None)
    runtime.start(graph=graph)

    [up] = [args for args in calls if "up" in args]
    assert ("graph" in up) == graph
    assert any(args[:1] == ("run",) and "graph-init" in args for args in calls) == graph
    assert any("stop" in args and "neo4j" in args for args in calls) != graph
