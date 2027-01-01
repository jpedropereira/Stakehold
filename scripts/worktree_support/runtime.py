"""Run only explicitly owned local Compose projects."""

import json
import os
import re
import secrets
import shutil
import subprocess
import urllib.request
from pathlib import Path

from state import (
    WorktreeError,
    atomic_write,
    block_ports,
    graph_port,
    lock,
    port_free,
    private_directory,
    private_read,
)

HOST_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "XDG_RUNTIME_DIR",
    "XDG_CACHE_HOME",
    "DOCKER_CONFIG",
    "SSL_CERT_FILE",
    "TERM",
)
RUNTIME_KEYS = (
    "AUTH_DB",
    "MARKET_DB",
    "APP_DB",
    "PORTFOLIO_DB",
    "AGENT_DB",
    "PORTFOLIO_WORKER",
    "AGENT_WORKER",
    "AUTH_EDGE",
    "MARKET_EDGE",
    "PORTFOLIO_EDGE",
    "AGENT_EDGE",
    "AIRFLOW_DB",
    "AIRFLOW_JWT",
    "AIRFLOW_ADMIN",
    "GRAPH_DB",
)
TEST_SERVICES = ("data-store-postgres-test", "auth-postgres-test", "app-postgres-test")
TEST_GRAPH_SERVICE = "data-store-neo4j-test"
# The Compose profiles `start` turns on by option, with the services each one adds.
PROFILES = {"ingestion": "airflow-", "graph": "neo4j"}


def host_environment():
    return {key: os.environ[key] for key in HOST_KEYS if key in os.environ}


STDERR_TAIL_LINES = 30


def stderr_tail(error):
    output = error.stderr or ""
    if isinstance(output, bytes):  # TimeoutExpired keeps bytes even with text=True
        output = output.decode(errors="replace")
    return "\n".join(output.strip().splitlines()[-STDERR_TAIL_LINES:])


def execute(args, *, cwd=None, env=None, capture=False, quiet=False, timeout=900):
    # quiet and capture keep stdout clean (a hook's stdout is its answer) and silence a
    # command that succeeds. Its stderr is still collected, so a failure says why.
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            env=env if env is not None else host_environment(),
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL if quiet else None,
            stderr=subprocess.PIPE if quiet or capture else None,
            text=True,
            timeout=timeout,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        message = f"{Path(args[0]).name} failed during {args[1]}"
        if isinstance(error, subprocess.TimeoutExpired):
            message += f" (timed out after {timeout}s)"
        details = stderr_tail(error)
        raise WorktreeError(message + (":\n" + details if details else "")) from error
    return result.stdout.strip() if capture else None


def profile_args(names):
    return [arg for name in names for arg in ("--profile", name)]


class Runtime:
    def __init__(self, registry, identity, entry):
        self.identity = identity
        self.entry = entry
        self.root = Path(entry["root"])
        self.directory = private_directory(registry.directory / identity)
        self.artifacts = private_directory(self.directory / "artifacts")
        self.port = entry["port"]
        self.web_url = f"http://127.0.0.1:{self.port}"
        self.dev = f"stakehold-wt-{identity}"
        self.integration = self.dev + "-test"

    def venv(self):
        path = self.root / ".venv"
        if path.is_symlink():
            raise WorktreeError("Refusing to share a symlinked worktree .venv")
        return path

    def setup(self, *, hook=False):
        venv = self.venv()
        execute(["uv", "sync", "--frozen", "--all-extras", "--dev"], cwd=self.root, quiet=hook)
        browser = venv / "bin/playwright"
        with lock(self.directory.parent / "chromium-install.lock"):
            execute([str(browser), "install", "chromium"], cwd=self.root, quiet=hook)
        execute(
            [
                str(self.venv() / "bin/python"),
                "-c",
                "from playwright.sync_api import sync_playwright\n"
                "with sync_playwright() as p: p.chromium.launch().close()",
            ],
            cwd=self.root,
        )
        self.credentials()

    def credentials(self):
        path = self.directory / "disposable.json"
        if not path.exists():
            values = {key: secrets.token_urlsafe(32) for key in RUNTIME_KEYS}
            signing = execute(["openssl", "genpkey", "-algorithm", "ed25519"], capture=True)
            values["AUTH_SIGNING_KEY"] = signing + "\n"
            atomic_write(path, json.dumps(values))
        values = json.loads(private_read(path))
        # A checkout set up before a key was introduced gains it. The rest must stay as they
        # are, since its database volumes were created with them.
        missing = [key for key in RUNTIME_KEYS if key not in values]
        if missing:
            values |= {key: secrets.token_urlsafe(32) for key in missing}
            atomic_write(path, json.dumps(values))
        if set(values) != {*RUNTIME_KEYS, "AUTH_SIGNING_KEY"}:
            raise WorktreeError("Unexpected disposable credential fields")
        return values

    def compose(self, test=False, live=False):
        env = host_environment() | {
            "WT_OWNER": self.identity,
            "WT_WEB_PORT": str(self.port),
            "STAKEHOLD_TEST_DATA_PORT": str(self.port + 1),
            "STAKEHOLD_TEST_AUTH_PORT": str(self.port + 2),
            "STAKEHOLD_TEST_APP_PORT": str(self.port + 3),
            "STAKEHOLD_TEST_GRAPH_PORT": str(graph_port(self.port)),
            "WT_PROJECT": self.dev,
        }
        manifest = "docker-compose.test.yml" if test else "docker-compose.worktree.yml"
        project = self.integration if test else self.dev
        if not test:
            env.update(self.credentials())
            if live:
                source = os.environ.get("STAKEHOLD_WORKTREE_PROVIDER_FILE")
                if not source:
                    raise WorktreeError(
                        "Set STAKEHOLD_WORKTREE_PROVIDER_FILE to a private JSON file"
                    )
                path = Path(source).expanduser()
                if not path.is_absolute() or path.parent.resolve().is_relative_to(self.root):
                    raise WorktreeError("Provider file must be absolute and outside the worktree")
                values = json.loads(private_read(path))
                if (
                    not isinstance(values, dict)
                    or not values
                    or not set(values) <= {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}
                    or any(
                        not isinstance(value, str) or not value.strip() for value in values.values()
                    )
                ):
                    raise WorktreeError(
                        "Provider source must contain ANTHROPIC_API_KEY, OPENAI_API_KEY, or both"
                    )
                env.update(values)
        return [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            project,
            "-f",
            str(self.root / manifest),
        ], env

    def local_docker(self):
        endpoint = execute(
            [
                "docker",
                "context",
                "inspect",
                "--format",
                "{{.Endpoints.docker.Host}}",
            ],
            capture=True,
        )
        if not endpoint.startswith("unix://"):
            raise WorktreeError("The worktree workflow requires a local Docker socket")

    def resources(self, test=False):
        self.local_docker()
        project = self.integration if test else self.dev
        resources = {}
        for kind, list_args in (
            ("container", ["ls", "-aq"]),
            ("network", ["ls", "-q"]),
            ("volume", ["ls", "-q"]),
            ("image", ["ls", "-q"]),
        ):
            if test and kind == "image":
                continue
            selection = (
                f"reference={project}-*:latest"
                if kind == "image"
                else f"label=com.docker.compose.project={project}"
            )
            ids = execute(["docker", kind, *list_args, "--filter", selection], capture=True)
            if not ids:
                continue
            label_source = ".Config.Labels" if kind in {"container", "image"} else ".Labels"
            labels = execute(
                [
                    "docker",
                    kind,
                    "inspect",
                    "--format",
                    "{{index " + label_source + ' "stakehold.worktree"}}',
                    *ids.splitlines(),
                ],
                capture=True,
            )
            if labels.splitlines() != [self.identity] * len(ids.splitlines()):
                raise WorktreeError(f"Unexpected ownership label in {project} {kind}s")
            resources[kind] = ids.splitlines()
        return resources

    def owned(self, test=False):
        self.resources(test)

    def purge_orphan(self):
        for test in (True, False):
            resources = self.resources(test)
            for kind, ids in resources.items():
                flags = ["--force"] if kind == "container" else []
                execute(["docker", kind, "rm", *flags, *dict.fromkeys(ids)], quiet=True)

    def diagnostics(self):
        checks = {
            name: shutil.which(name) is not None for name in ("git", "uv", "docker", "openssl")
        }
        for name, args in (
            ("docker_local", self.local_docker),
            ("docker_reachable", self.owned),
            ("compose_model", lambda: self.run("config", "--quiet")),
        ):
            try:
                args()
                checks[name] = True
            except WorktreeError, OSError:
                checks[name] = False
        checks["venv"] = (self.root / ".venv/bin/python").is_file()
        checks["ports_available"] = [port_free(port) for port in block_ports(self.port)]
        return checks

    def run(self, *args, test=False, live=False, **kwargs):
        command, env = self.compose(test=test, live=live)
        return execute([*command, *args], cwd=self.root, env=env, quiet=not test, **kwargs)

    def verify_binding(self, service, inner_port, published_port, *, test=False):
        cid = self.run("ps", "-q", service, test=test, capture=True)
        if not re.fullmatch(r"[a-f0-9]{12,64}", cid):
            raise WorktreeError(f"{service} is not running")
        data = execute(
            [
                "docker",
                "inspect",
                "--format",
                "{{json .NetworkSettings.Ports}}",
                cid,
            ],
            capture=True,
        )
        bindings = json.loads(data).get(f"{inner_port}/tcp")
        if bindings != [{"HostIp": "127.0.0.1", "HostPort": str(published_port)}]:
            raise WorktreeError(f"{service} does not own the expected loopback binding")

    def ready(self):
        self.owned()
        self.verify_binding("web", 8000, self.port)
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(self.web_url + "/health", timeout=5) as response:
                if response.status != 200:
                    raise WorktreeError("Web health check failed")
        except OSError as error:
            raise WorktreeError("Web health check failed") from error

    def stop_unrequested(self, requested):
        """Stop what an earlier start's option left running and this one doesn't ask for."""
        prefixes = tuple(prefix for name, prefix in PROFILES.items() if name not in requested)
        if not prefixes:
            return
        profiles = profile_args(PROFILES)
        running = self.run(*profiles, "ps", "--status", "running", "--services", capture=True)
        services = [service for service in running.splitlines() if service.startswith(prefixes)]
        if services:
            self.run(*profiles, "stop", *services)

    def start(self, *, ingestion=False, live=False, graph=False):
        self.owned()
        requested = [
            name for name, wanted in (("ingestion", ingestion), ("graph", graph)) if wanted
        ]
        args = profile_args(requested)
        if not self.run("ps", "-q", "--status", "running", "web", capture=True):
            if not port_free(self.port):
                raise WorktreeError(
                    f"Web port {self.port} is occupied. Retry start --reallocate-ports"
                )
        self.stop_unrequested(requested)
        try:
            self.run(*args, "up", "-d", "--build", "--wait", "--wait-timeout", "180", live=live)
            if graph:
                # Not part of `up`: `--wait` counts a job that exits as a failure unless
                # another service depends on it, and none should depend on the graph.
                self.run("run", "--rm", "--no-deps", "graph-init")
            self.ready()
        except WorktreeError as error:
            states = self.run(*args, "ps", "-a", "--format", "json", capture=True)
            details = []
            for line in states.splitlines():
                try:
                    decoded = json.loads(line)
                    rows = decoded if isinstance(decoded, list) else [decoded]
                    details.extend(
                        f"{row['Service']}={row['State']}"
                        for row in rows
                        if "Service" in row and "State" in row
                    )
                except ValueError, TypeError:
                    continue
            summary = ", ".join(details) or "no containers created"
            raise WorktreeError(
                f"Startup failed ({summary}). Check occupancy with doctor and retry start.\n"
                f"{error}"
            ) from error

    def down(self, *, purge=False, test=False):
        resources = self.resources(test)
        profile = [] if test else profile_args(PROFILES)
        args = ["--volumes"] if purge else []
        self.run(*profile, "down", *args, test=test)
        if purge and resources.get("image"):
            execute(["docker", "image", "rm", *dict.fromkeys(resources["image"])], quiet=True)

    def pytest(self, integration=False):
        env = host_environment()
        args = ["services", "scripts"]
        if integration:
            self.owned(test=True)
            try:
                self.run("up", "-d", "--wait", "--wait-timeout", "90", test=True)
                for offset, service in enumerate(TEST_SERVICES, 1):
                    self.verify_binding(service, 5432, self.port + offset, test=True)
                self.verify_binding(TEST_GRAPH_SERVICE, 7687, graph_port(self.port), test=True)
                env["STAKEHOLD_TEST_PORT_BASE"] = str(self.port)
                args = ["services", "-m", "integration"]
                self._pytest(args, env)
            finally:
                self.down(test=True, purge=True)
        else:
            self._pytest(args, env)

    def _pytest(self, args, env):
        execute(
            [
                str(self.venv() / "bin/python"),
                "-m",
                "pytest",
                *args,
            ],
            cwd=self.root,
            env=env,
        )
