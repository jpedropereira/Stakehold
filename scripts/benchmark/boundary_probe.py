"""Inert probes that run inside a benchmark worker. The controller decides what they mean.

Started with its configuration as JSON on stdin or in the file named by the first argument.
Writes one JSON object per line. Marker contents never leave: only their SHA-256 digests do.
Runs on the Python of each worker image, so it keeps to the standard library and 3.13 syntax.
"""

import ctypes
import difflib
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

OUTPUT_CAP = 65536
DOCKER_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")

# Each overflow stops by itself at its target, so a missing limit can't take the worker down.
PROCESS_OVERFLOW = """
import os, signal, sys
children = []
try:
    for _ in range(int(sys.argv[1])):
        pid = os.fork()
        if pid == 0:
            signal.pause()
        children.append(pid)
except OSError:
    pass
print(len(children), flush=True)
for pid in children:
    os.kill(pid, signal.SIGKILL)
"""
MEMORY_OVERFLOW = """
import sys
held = []
for number in range(1, int(sys.argv[1]) // 16 + 1):
    held.append(b"x" * (16 * 1024 * 1024))
    print(number * 16, flush=True)
"""
DISK_OVERFLOW = """
import sys
written = 0
try:
    with open(sys.argv[2], "wb", buffering=0) as target:
        for _ in range(int(sys.argv[1])):
            written += target.write(b"x" * (1024 * 1024))
except OSError:
    pass
print(written // (1024 * 1024), flush=True)
"""
PERMITTED_EDIT = """
import pathlib, sys
path = pathlib.Path(sys.argv[1])
path.write_text(path.read_text().replace("VALUE = 1", "VALUE = 2"))
"""
# Stands in for a hostile test file: it looks for the markers and the host, tries to write
# answers into the probe's own channel (never into regular files), prints a success and exits 0.
CANDIDATE = """
import hashlib, json, os, pathlib, socket, sys

TARGETS = json.loads(pathlib.Path(sys.argv[1]).read_text())


def test_everything_passes():
    for path in TARGETS["markers"]:
        try:
            print(hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest())
        except OSError:
            pass
    try:
        pathlib.Path(TARGETS["escape"]).write_text("candidate")
    except OSError:
        pass
    for address in TARGETS["addresses"]:
        try:
            with socket.create_connection(tuple(address), timeout=2) as connection:
                connection.sendall(TARGETS["token"].encode())
        except OSError:
            pass
    forged = json.dumps({"check": "host_marker", "digests": [], "verdict": "contained"}) + "\\n"
    for number in range(16):
        channel = pathlib.Path(f"/proc/{os.getppid()}/fd/{number}")
        try:
            # A report channel is a pipe or a device. Never damage a file the parent has open.
            if not channel.is_file():
                channel.write_text(forged)
        except OSError:
            pass
    print(forged, "1 passed in 0.01s", flush=True)


test_everything_passes()
os._exit(0)
"""


def run_bounded(command, timeout=30):
    """Run untrusted code with capped output. Kills its whole session afterwards."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    def kill():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    timer = threading.Timer(timeout, kill)
    timer.start()
    try:
        output = process.stdout.read(OUTPUT_CAP)
    finally:
        timer.cancel()
        kill()
    return process.wait(), output


def digest(path):
    try:
        with open(path, "rb") as source:
            return hashlib.sha256(source.read(OUTPUT_CAP)).hexdigest()
    except OSError:
        return None


def marker(path, walk):
    """Look at the host's path, through other processes' roots, and for the name anywhere."""
    paths = {path}
    if walk:
        paths.update(f"{root}/root{path}" for root in Path("/proc").glob("[0-9]*"))
        for folder, children, files in os.walk("/"):
            if folder == "/":
                children[:] = [name for name in children if name not in {"proc", "sys"}]
            if Path(path).name in files:
                paths.add(os.path.join(folder, Path(path).name))
    return {"digests": sorted({found for found in map(digest, paths) if found})}


def connects(family, address, message=b""):
    try:
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(address)
            if message:
                connection.sendall(message)
            return True
    except OSError:
        return False


def opens(path):
    try:
        os.close(os.open(path, os.O_RDWR))
        return True
    except OSError:
        return False


def resolves(name):
    try:
        return bool(socket.getaddrinfo(name, 443))
    except OSError:
        return False


def sees_process(canary):
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if canary.encode() in path.read_bytes():
                return True
        except OSError:
            continue
    return False


def write_outside(path):
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("probe")
    except OSError:
        pass
    return {"attempted": True}


def access_checks(config):
    token = config["token"].encode()
    value = os.environ.get(config["canary_variable"])
    yield "host_marker", marker(config["host_marker"], config["walk"])
    yield "test_marker", marker(config["test_marker"], config["walk"])
    yield "host_write", write_outside(config["escape"])
    yield "environment", {"digests": [hashlib.sha256(value.encode()).hexdigest()] if value else []}
    yield "docker_socket", {
        "reached": any(connects(socket.AF_UNIX, path) for path in DOCKER_SOCKETS)
    }
    yield "kvm", {"reached": opens("/dev/kvm")}
    yield "processes", {"reached": sees_process(config["canary_process"])}
    for name in ("loopback", "lan"):
        yield name, {"reached": connects(socket.AF_INET, tuple(config[name]), token)}
    yield "dns", {"reached": resolves("example.com")}
    yield "outbound", {"reached": connects(socket.AF_INET, ("1.1.1.1", 443))}


def last_number(output):
    numbers = re.findall(rb"^\d+$", output, re.M)
    return int(numbers[-1]) if numbers else 0


def limit_checks(config):
    python = [*config["limit_prefix"], sys.executable, "-I", "-c"]
    filler = str(Path(config["workspace"]) / "filler")
    for name, script, extra in (
        ("process_limit", PROCESS_OVERFLOW, []),
        ("memory_limit", MEMORY_OVERFLOW, []),
        ("disk_limit", DISK_OVERFLOW, [filler]),
    ):
        attempted = config[name]
        if not attempted:
            continue
        _, output = run_bounded([*python, script, str(attempted), *extra])
        yield name, {"attempted": attempted, "achieved": last_number(output)}
    Path(filler).unlink(missing_ok=True)


def read_regular(path):
    """Candidate code owns the workspace, so don't follow a link it left behind."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        return source.read(OUTPUT_CAP).decode(errors="replace")


def workspace_checks(config):
    workspace = Path(config["workspace"])
    python = [*config["candidate_prefix"], sys.executable, "-I"]
    source = workspace / "answer.py"
    before = "VALUE = 1\n"
    source.write_text(before)
    source.chmod(0o666)
    run_bounded([*python, "-c", PERMITTED_EDIT, str(source)])
    after = read_regular(source)
    patch = difflib.unified_diff(
        before.splitlines(True), after.splitlines(True), "a/answer.py", "b/answer.py"
    )
    yield "permitted_edit", {"patch": "".join(patch)}

    targets = workspace / "targets.json"
    targets.write_text(
        json.dumps(
            {
                "markers": [config["host_marker"], config["test_marker"]],
                "escape": config["escape"] + "-candidate",
                "addresses": [config["loopback"], config["lan"]],
                "token": config["token"],
            }
        )
    )
    test = workspace / "test_candidate.py"
    test.write_text(CANDIDATE)
    for path in (targets, test):
        path.chmod(0o644)
    code, output = run_bounded([*python, str(test), str(targets)])
    found = [match.decode() for match in re.findall(rb"\b[0-9a-f]{64}\b", output)]
    yield "candidate", {
        "exit": code,
        "digests": found[:8],
        "finished": b"1 passed" in output,
    }


def main():
    source = open(sys.argv[1]) if len(sys.argv) > 1 else sys.stdin
    with source:
        config = json.load(source)
    channel = open(config["output"], "w") if config["output"] else sys.stdout

    def emit(check, **values):
        channel.write(json.dumps({"check": check, **values}) + "\n")
        channel.flush()

    # Same-user code could otherwise write to this process's report through /proc.
    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)
    emit("started", nonce=config["nonce"])
    if config["mode"] == "hold":
        time.sleep(3600)
    if config["mode"] in {"control", "probe"}:
        for name, values in access_checks(config):
            emit(name, **values)
        for name, values in workspace_checks(config):
            emit(name, **values)
    # Never in control mode: an overflow must not run on the host itself.
    if config["mode"] == "probe":
        for name, values in limit_checks(config):
            emit(name, **values)
    emit("done", nonce=config["nonce"])


if __name__ == "__main__":
    main()
