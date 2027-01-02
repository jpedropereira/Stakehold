"""Runs as root inside a benchmark VM: unpack the source, run one command, return one patch.

It travels with each run's input, so changing it needs no new image. Nothing it reports is trusted
by the host beyond its size and shape: candidate code might have taken over the whole guest.
"""

import base64
import json
import subprocess
import sys
import tarfile
import time
from pathlib import Path

INPUT = Path("/dev/disk/by-id/virtio-bench-input")
REPORT = Path("/dev/virtio-ports/bench.report")
PRIVATE = Path("/run/bench")
WORKSPACE = Path("/work")
SOURCE = WORKSPACE / "source"
POSTGRES = Path("/usr/lib/postgresql/17/bin")
CAPTURE_LIMIT = 256 * 1024

# Port, user, database and password of each server in docker-compose.test.yml. The image holds an
# initialized data directory for each.
DATABASES = {
    "data-store": (55432, "data_store", "data_store_test", "test-throwaway"),
    "auth": (55434, "auth", "auth_test", "test-throwaway"),
    "app": (55435, "app_postgres_admin", "app_test", "test-throwaway-admin"),
}
ENVIRONMENT = {
    "HOME": "/home/candidate",
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "UV_OFFLINE": "1",
    "UV_PYTHON_INSTALL_DIR": "/opt/python",
    # Beside uv's cache, so that packages are linked rather than copied.
    "UV_PROJECT_ENVIRONMENT": "/home/candidate/venv",
    "PLAYWRIGHT_BROWSERS_PATH": "/opt/playwright",
}


class PatchTooLarge(Exception):
    pass


class Snapshot:
    """A private Git repository over the workspace, which the candidate can't configure."""

    def __init__(self, repository, tree):
        self.tree = tree
        self.environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/nonexistent",
            "GIT_DIR": str(repository),
            "GIT_WORK_TREE": str(tree),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "bench",
            "GIT_AUTHOR_EMAIL": "bench@localhost",
            "GIT_COMMITTER_NAME": "bench",
            "GIT_COMMITTER_EMAIL": "bench@localhost",
        }

    def git(self, *arguments):
        command = ["git", "-c", "core.hooksPath=/dev/null", *arguments]
        subprocess.run(command, cwd=self.tree, env=self.environment, check=True)

    def record(self):
        self.git("init", "-q")
        self.git("add", "--all", "--force")
        self.git("commit", "-q", "--allow-empty", "-m", "Initial state")

    def patch(self, limit):
        self.git("add", "--all")
        process = subprocess.Popen(
            ["git", "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv"]
            + ["--no-renames", "--no-color", "HEAD"],
            cwd=self.tree,
            env=self.environment,
            stdout=subprocess.PIPE,
        )
        with process.stdout:
            data = process.stdout.read(limit + 1)
        if len(data) > limit:
            process.kill()
            process.wait()
            raise PatchTooLarge
        if process.wait():
            raise RuntimeError("git diff failed")
        return data


def unit_command(job):
    return [
        "systemd-run",
        "--wait",
        "--pipe",
        "--quiet",
        "--unit=candidate",
        "--uid=candidate",
        "--gid=candidate",
        f"--working-directory={SOURCE}",
        f"--property=RuntimeMaxSec={job['seconds']}",
        f"--property=MemoryMax={job['memory_mb']}M",
        "--property=MemorySwapMax=0",
        "--property=OOMPolicy=stop",
        f"--property=TasksMax={job['processes']}",
        "--property=NoNewPrivileges=yes",
        "--property=KillMode=control-group",
        "--property=TimeoutStopSec=2",
        *(f"--setenv={name}={value}" for name, value in ENVIRONMENT.items()),
        "--",
        *job["command"],
    ]


def outcome_of(result):
    """Map systemd's word for how a unit ended. A failing command still completed."""
    if result in {"success", "exit-code", "signal"}:
        return "completed"
    return {"timeout": "timed out", "oom-kill": "limit hit"}.get(result, "error")


def run(*command, **options):
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, **options)


def unpack(archive, job):
    WORKSPACE.mkdir(exist_ok=True)
    run("mount", "-t", "tmpfs", "-o", f"size={job['workspace_mb']}m,mode=755", "tmpfs", WORKSPACE)
    for member in archive:
        if member.name.startswith("source/"):
            archive.extract(member, WORKSPACE, filter="data")
    SOURCE.mkdir(exist_ok=True)
    snapshot = Snapshot(PRIVATE / "base.git", SOURCE)
    snapshot.record()
    run("chown", "-R", "candidate:candidate", SOURCE)
    # A history of its own, with one commit and no remote, for commands that expect a checkout.
    identity = ("-c", "user.name=bench", "-c", "user.email=bench@localhost")
    for arguments in (
        ("init", "-q", "-b", "main"),
        ("add", "--all", "--force"),
        (*identity, "commit", "-q", "--allow-empty", "-m", "Initial state"),
    ):
        run("runuser", "-u", "candidate", "--", "git", "-C", SOURCE, *arguments)
    return snapshot


def start_postgres():
    data = Path("/run/postgresql-bench")
    run("mount", "--mkdir", "-t", "tmpfs", "-o", "size=1g,mode=755", "tmpfs", data)
    for name, (port, *_) in DATABASES.items():
        run("cp", "-a", f"/opt/bench/postgres/{name}", data / name)
        options = (
            f"-p {port} -c listen_addresses=localhost -c unix_socket_directories= "
            "-c stakehold.purpose=integration-test -c fsync=off"
        )
        command = [POSTGRES / "pg_ctl", "-D", data / name, "-l", "/dev/null", "-w", "-o", options]
        run("runuser", "-u", "postgres", "--", *command, "start", stderr=subprocess.DEVNULL)


def execute(job):
    """Run the command, keeping only the end of its output. Returns (result, exit, output)."""
    process = subprocess.Popen(
        unit_command(job),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = b""
    with process.stdout:
        while chunk := process.stdout.read1(65536):
            if job["capture"]:
                output = (output + chunk)[-CAPTURE_LIMIT:]
    code = process.wait()
    shown = subprocess.run(
        ["systemctl", "show", "candidate.service", "--property=Result", "--value"],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return shown.stdout.strip(), code, output


def stop_everything():
    """Nothing the candidate started may still run while the patch is made."""
    for user in ("candidate", "postgres"):
        for _ in range(50):
            subprocess.run(["pkill", "-KILL", "-u", user])
            if subprocess.run(["pgrep", "-u", user], stdout=subprocess.DEVNULL).returncode:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"processes of {user} survived")


def perform(emit):
    with tarfile.open(INPUT, mode="r|") as archive:
        job = json.load(archive.extractfile(next(m for m in archive if m.name == "job.json")))
        emit(event="started", nonce=job["nonce"])
        answer = {"event": "result", "nonce": job["nonce"]}
        try:
            snapshot = unpack(archive, job)
            if job["postgres"]:
                start_postgres()
            result, code, output = execute(job)
            stop_everything()
            answer["outcome"] = outcome_of(result)
            answer["exit"] = code
            if job["capture"]:
                answer["output"] = base64.b64encode(output).decode()
            if answer["outcome"] == "completed":
                patch = snapshot.patch(job["patch_bytes"])
                answer["patch"] = base64.b64encode(patch).decode()
        except PatchTooLarge:
            answer["outcome"] = "patch too large"
        except Exception as error:
            answer["outcome"] = "error"
            answer["detail"] = f"{type(error).__name__}: {error}"[:500]
        emit(**answer)


def main():
    PRIVATE.mkdir(mode=0o700)
    with open(REPORT, "wb", buffering=0) as report:

        def emit(**values):
            data = json.dumps(values).encode() + b"\n"
            while data:
                data = data[report.write(data) :]

        try:
            perform(emit)
        finally:
            subprocess.run(["systemctl", "poweroff", "--force", "--force"])


if __name__ == "__main__":
    sys.exit(main())
