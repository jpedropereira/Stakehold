"""Run one command over a source-only copy in a disposable, offline VM.

    result = run_worker(source, ["uv", "run", "pytest"], Limits(seconds=300))

The command runs without network access, in a VM under a temporary account that can't reach
Docker, this user's files or the network (docs/benchmark-execution-boundary.md). Only a bounded
patch comes back. Progress goes to stderr and never includes source, output or patch text.

Needs host/install.sh to have been run once, and an image from image.py.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import secrets
import select
import socket
import stat
import struct
import sys
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOCKET = Path("/run/stakehold-bench.sock")
IMAGES = Path("/var/lib/stakehold-bench/images")
INSTALLED = {
    "launcher.py": Path("/usr/local/lib/stakehold-bench/launcher.py"),
    "stakehold-bench@.service": Path("/etc/systemd/system/stakehold-bench@.service"),
}
FRAME = struct.Struct(">cI")
MAX_FRAME = 1 << 20
MAX_SOURCE = 128 * 1024**2
STARTUP_SECONDS = 60
BUSY_SECONDS = 20
MEMORY_RESERVE_MB = 1024


class WorkerError(RuntimeError):
    """The worker could not be started or followed. Says nothing about the candidate."""


class UnsafeSource(ValueError):
    """The source holds something that must never enter a worker."""


@dataclass(frozen=True)
class Limits:
    seconds: int = 600
    memory_mb: int = 3000
    guest_memory_mb: int = 4096
    processes: int = 512
    workspace_mb: int = 1024
    patch_bytes: int = 1024**2


@dataclass(frozen=True)
class Result:
    outcome: str  # completed, timed out, limit hit or invalid
    seconds: float
    exit: int | None = None
    patch: bytes | None = None
    output: bytes | None = None  # diagnostics, only when asked for; candidate-controlled
    detail: str | None = None


# --- Input -------------------------------------------------------------------------------------


def forbidden_name(part):
    return part in {".git", ".env", "secrets"} or (
        # Committed templates end in .example and hold no values.
        part.startswith(".env.")
        and not part.endswith(".example")
    )


def _raise(error):
    raise error


def source_files(source):
    """Yield (relative path, path, mode). Refuse anything doubtful instead of leaving it out."""
    for folder, folders, files in os.walk(source, onerror=_raise):
        folders.sort()
        for name in sorted([*folders, *files]):
            path = Path(folder) / name
            relative = path.relative_to(source)
            if forbidden_name(name):
                raise UnsafeSource(f"{relative} must not enter a worker")
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                yield relative, path, 0o755 if mode & 0o100 else 0o644
            elif not stat.S_ISDIR(mode):
                raise UnsafeSource(f"{relative} is a link or special file")


def add_bytes(archive, name, data, mode=0o644):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    member.mode = mode
    archive.addfile(member, io.BytesIO(data))


def add_source(archive, source):
    total = 0
    for relative, path, mode in source_files(Path(source)):
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
            data = file.read(MAX_SOURCE + 1)
        total += len(data)
        if total > MAX_SOURCE:
            raise UnsafeSource("the source is over the size limit")
        add_bytes(archive, f"source/{relative}", data, mode)


def pack_source(source):
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w", format=tarfile.PAX_FORMAT) as archive:
        add_source(archive, source)
    return target.getvalue()


def pack_input(source, job):
    target = io.BytesIO()
    with tarfile.open(fileobj=target, mode="w", format=tarfile.PAX_FORMAT) as archive:
        add_bytes(archive, "agent.py", (HERE / "guest_agent.py").read_bytes())
        add_bytes(archive, "job.json", json.dumps(job).encode())
        add_source(archive, source)
    return target.getvalue()


# --- Host --------------------------------------------------------------------------------------


def check_installation():
    for name, path in INSTALLED.items():
        if not path.exists() or path.read_bytes() != (HERE / "host" / name).read_bytes():
            raise WorkerError(
                f"{path} is missing or differs from this checkout."
                " Run: sudo ./scripts/benchmark/host/install.sh"
            )


def available_mb():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    raise WorkerError("The host does not report its available memory")


def check_memory(limits):
    needed = limits.guest_memory_mb + MEMORY_RESERVE_MB
    if available_mb() < needed:
        raise WorkerError(f"Not enough free memory: a worker needs {needed} MB")


def check_host(limits):
    check_installation()
    check_memory(limits)


def installed_image():
    manifest = IMAGES / "manifest.json"
    if not manifest.exists():
        raise WorkerError("No image is installed. Run scripts/benchmark/image.py build")
    return json.loads(manifest.read_text())["image_sha256"]


def open_connection():
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.connect(str(SOCKET))
    except OSError as error:
        connection.close()
        raise WorkerError(f"Cannot reach {SOCKET}: {error.strerror}") from error
    return connection


class Connection:
    """One launcher connection. Closing it ends the worker, whatever state it is in."""

    def __init__(self, header, data=b""):
        line = json.dumps(header).encode() + b"\n"
        deadline = time.monotonic() + BUSY_SECONDS
        while not self.greet(line):
            self.close()
            if time.monotonic() > deadline:
                raise WorkerError("Every worker is busy, or the service fails at once")
            time.sleep(0.2)
        try:
            self.socket.settimeout(STARTUP_SECONDS)
            self.socket.sendall(data)
        except BrokenPipeError, ConnectionResetError:
            pass  # refused; its last message says why
        except OSError as error:
            self.close()
            raise WorkerError("The launcher stopped accepting input") from error

    def greet(self, line):
        """Send the header. False if systemd hung up, as it does while every worker is taken."""
        self.socket = open_connection()
        self.buffer = b""
        self.guest = b""
        self.end = None
        self.messages = []
        try:
            self.socket.sendall(line)
        except BrokenPipeError, ConnectionResetError:
            return False
        self.follow(time.monotonic() + STARTUP_SECONDS, until=lambda c: c.messages)
        return bool(self.messages)

    def follow(self, deadline, until=lambda connection: False):
        """Collect frames until the launcher ends, a condition holds, or time runs out."""
        while self.end is None and not until(self):
            if self.take_frame():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.socket], [], [], remaining)[0]:
                return
            try:
                chunk = self.socket.recv(65536)
            except ConnectionResetError:
                return
            if not chunk:
                return
            self.buffer += chunk

    def take_frame(self):
        if len(self.buffer) < FRAME.size:
            return False
        kind, size = FRAME.unpack_from(self.buffer)
        if size > MAX_FRAME or kind not in {b"L", b"G"}:
            raise WorkerError("The launcher sent an unknown frame")
        end = FRAME.size + size
        if len(self.buffer) < end:
            return False
        payload, self.buffer = self.buffer[FRAME.size : end], self.buffer[end:]
        if kind == b"G":
            self.guest += payload
        else:
            message = json.loads(payload)
            self.messages.append(message)
            self.end = message.get("end")
        return True

    @property
    def unit(self):
        return self.messages[0].get("unit") if self.messages else None

    def close(self):
        self.socket.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# --- Runs --------------------------------------------------------------------------------------

INVALID = ("invalid", None, None)


def read_answer(data, end, nonce, patch_limit):
    """Return (outcome, exit, patch, event). Anything unexpected from the guest is invalid."""
    if end == "lease":
        return "timed out", None, None, {}
    if end != "guest-exit":
        return *INVALID, {"detail": f"worker ended with {end}"}
    try:
        events = [json.loads(line) for line in data.decode("utf-8").splitlines()]
        started, result = events
        if [started["event"], result["event"]] != ["started", "result"]:
            raise ValueError("unexpected events")
        if {started["nonce"], result["nonce"]} != {nonce}:
            raise ValueError("answer belongs to another run")
        outcome = result["outcome"]
        if outcome in {"timed out", "limit hit"}:
            return outcome, None, None, result
        if outcome != "completed":
            return *INVALID, {"detail": f"{outcome}: {result.get('detail')}"[:600]}
        if type(result["exit"]) is not int:
            raise ValueError("exit is not a number")
        patch = base64.b64decode(result["patch"], validate=True)
        if len(patch) > patch_limit:
            raise ValueError("patch is over the limit")
        return outcome, result["exit"], patch, result
    except (ValueError, TypeError, KeyError, RecursionError) as error:
        return *INVALID, {"detail": f"unusable answer ({type(error).__name__})"}


def start_worker(source, command, limits=Limits(), *, postgres=False, capture=False, lease=None):
    """Start a run and return (connection, nonce). The caller must close the connection."""
    check_host(limits)
    nonce = secrets.token_hex(16)
    job = {
        "nonce": nonce,
        "command": [str(part) for part in command],
        "seconds": limits.seconds,
        "memory_mb": limits.memory_mb,
        "processes": limits.processes,
        "workspace_mb": limits.workspace_mb,
        "patch_bytes": limits.patch_bytes,
        "postgres": postgres,
        "capture": capture,
    }
    data = pack_input(source, job)
    header = {
        "mode": "run",
        "image": installed_image(),
        "lease": lease or limits.seconds + STARTUP_SECONDS,
        "memory_mb": limits.guest_memory_mb,
        "input_bytes": len(data),
    }
    return Connection(header, data), nonce


def log(message):
    print(f"worker: {message}", file=sys.stderr, flush=True)


def run_worker(source, command, limits=Limits(), *, postgres=False, capture=False):
    began = time.monotonic()
    connection, nonce = start_worker(source, command, limits, postgres=postgres, capture=capture)
    log(f"{nonce[:8]} started, {limits.seconds}s limit")
    with connection:
        connection.follow(began + limits.seconds + STARTUP_SECONDS + 30)
        outcome, code, patch, event = read_answer(
            connection.guest, connection.end, nonce, limits.patch_bytes
        )
    output = None
    if capture:
        try:
            output = base64.b64decode(event.get("output", ""), validate=True)
        except TypeError, ValueError:
            outcome, code, patch = INVALID
    seconds = time.monotonic() - began
    described = f"{nonce[:8]} {outcome} after {seconds:.1f}s"
    if patch is not None:
        digest = hashlib.sha256(patch).hexdigest()[:12]
        described += f", exit {code}, patch {len(patch)} bytes, sha256 {digest}"
    log(described)
    return Result(outcome, seconds, code, patch, output, event.get("detail"))


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="folder to copy in, without Git data")
    parser.add_argument("--patch", type=Path, help="new file to write the patch to")
    parser.add_argument("--seconds", type=int, default=Limits.seconds)
    parser.add_argument("--postgres", action="store_true", help="start the test databases")
    parser.add_argument("command", nargs="+", help="command to run, after --")
    args = parser.parse_args(arguments)
    try:
        result = run_worker(
            args.source, args.command, Limits(seconds=args.seconds), postgres=args.postgres
        )
    except (WorkerError, UnsafeSource, OSError) as error:
        log(f"failed: {error}")
        return 2
    if result.outcome != "completed":
        return 2
    if args.patch:
        with open(args.patch, "xb") as target:
            target.write(result.patch)
    return 0 if result.exit == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
