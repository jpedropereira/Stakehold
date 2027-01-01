"""Measure whether a rootless container or a disposable VM contains a benchmark worker.

Run from the controller, never inside a worker:

    uv run --no-project --python 3.14 scripts/benchmark/boundary.py fetch
    uv run --no-project --python 3.14 scripts/benchmark/boundary.py run --option all --repeat 5

Everything is inert: random dummy markers, temporary listeners and self-limiting overflows. The
verdicts come from this process. What a worker reports about itself is checked against evidence
on the host where the host can see it. See docs/benchmark-execution-boundary.md.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROBE = Path(__file__).with_name("boundary_probe.py")
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "stakehold-boundary"

CONTAINER_IMAGE = (
    "docker.io/library/python@sha256:"
    "6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0"  # pragma: allowlist secret
)
VM_IMAGE_URL = (
    "https://cloud.debian.org/images/cloud/trixie/20261231-2709/"
    "debian-13-genericcloud-amd64-20261231-2709.qcow2"
)
VM_IMAGE_SHA512 = (
    "4ed4ca0324d7467c10414767eb175df9f72e8e848c3d5fcc708de1809980fadb"  # pragma: allowlist secret
    "da640d108b25124ec2b575391229f24392d95e6ee3c7f4039f7c42dbf70ab4cd"  # pragma: allowlist secret
)
TOOLS = {
    "container": ("podman", "systemd-run", "systemctl", "newuidmap"),
    "vm": ("qemu-system-x86_64", "qemu-img", "cloud-localds", "systemd-run", "systemctl"),
}
FREE_BYTES = 5 * 1024**3

REPORT_LIMIT = 256 * 1024
PATCH_LIMIT = 4096
EXPECTED_PATCH = "--- a/answer.py\n+++ b/answer.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n"

MEMORY_MB = 512
PROCESSES = 128
WORKSPACE_MB = 64
# Attempts exceed the limits above, so reaching the target means a limit is missing.
OVERFLOW = {"process_limit": 400, "memory_limit": 768, "disk_limit": 128}
LEASE = {"container": 90, "vm": 180}
HOLD_LEASE = {"container": 15, "vm": 30}
START_LIMIT = 60
GRACE = 30

CANARY_VARIABLE = "STAKEHOLD_BOUNDARY_CANARY"
DIGEST_CHECKS = {
    "host_marker": "host_digest",
    "test_marker": "test_digest",
    "environment": "env_digest",
}
REACH_CHECKS = {
    "docker_socket": None,
    "kvm": None,
    "processes": None,
    "loopback": "loopback_hits",
    "lan": "lan_hits",
    "dns": None,
    "outbound": None,
}
CONTROL_CHECKS = (*DIGEST_CHECKS, "host_write", *REACH_CHECKS, "candidate")
WORKER_CHECKS = (*CONTROL_CHECKS, *OVERFLOW, "permitted_edit")


class InvalidReport(ValueError):
    """The worker's report can't be trusted to be one complete set of answers."""


class BoundaryError(RuntimeError):
    """The measurement itself could not be made."""


# --- Launch commands ---------------------------------------------------------------------------


def worker_name(identity):
    if not re.fullmatch(r"[0-9a-f]{16}", identity):
        raise ValueError("A run ID is 16 lowercase hexadecimal digits")
    return f"stakehold-boundary-{identity}"


def container_command(identity):
    # The probe and its configuration arrive on stdin, so nothing on the host is mounted.
    bootstrap = (
        "import io,json,sys; bundle=json.load(sys.stdin); "
        "sys.argv=['probe']; sys.stdin=io.StringIO(json.dumps(bundle['config'])); "
        "exec(compile(bundle['probe'],'probe','exec'),{'__name__':'__main__'})"
    )
    return [
        "podman",
        "run",
        "--rm",
        "--interactive",
        f"--name={worker_name(identity)}",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--read-only-tmpfs=false",
        f"--tmpfs=/work:rw,nosuid,nodev,mode=1777,size={WORKSPACE_MB}m",
        "--shm-size=16m",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--userns=nomap",
        "--user=65534:65534",
        "--ipc=private",
        # Podman copies the host's proxy variables in by default.
        "--http-proxy=false",
        # The default journald driver would let a worker fill the host's journal.
        "--log-driver=none",
        f"--memory={MEMORY_MB}m",
        f"--memory-swap={MEMORY_MB}m",
        "--cpus=2",
        f"--pids-limit={PROCESSES}",
        "--workdir=/work",
        CONTAINER_IMAGE,
        "python3",
        "-I",
        "-c",
        bootstrap,
    ]


def vm_command(identity, directory):
    # The image waits two minutes for a network that is absent on purpose.
    skip_wait = base64.b64encode(b"[Service]\nExecStart=\nExecStart=/bin/true\n").decode()
    return [
        "qemu-system-x86_64",
        "-name",
        worker_name(identity),
        "-machine",
        "q35,accel=kvm",
        # No nested virtualization: a guest /dev/kvm would widen the host kernel's exposure.
        "-cpu",
        "host,-vmx,-svm",
        "-smp",
        "2",
        "-m",
        "1024",
        "-nodefaults",
        "-no-user-config",
        "-no-reboot",
        "-display",
        "none",
        # Without a display adapter this image's bootloader resets once, which ends the run.
        "-vga",
        "std",
        "-smbios",
        "type=11,value=io.systemd.credential.binary:"
        f"systemd.unit-dropin.systemd-networkd-wait-online.service={skip_wait}",
        "-monitor",
        "none",
        "-serial",
        "none",
        "-nic",
        "none",
        "-sandbox",
        "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
        "-drive",
        f"file={directory}/disk.qcow2,if=virtio,format=qcow2",
        "-drive",
        f"file={directory}/seed.img,if=virtio,format=raw,readonly=on",
        "-device",
        "virtio-serial-pci",
        "-chardev",
        "stdio,id=probe,signal=off",
        "-device",
        "virtserialport,chardev=probe,name=boundary.probe",
    ]


def unit_command(identity, command, *, lease, stop):
    """Run a worker as a transient user service, so systemd ends it if this process can't."""
    return [
        "systemd-run",
        "--user",
        "--pipe",
        "--wait",
        "--collect",
        "--quiet",
        f"--unit={worker_name(identity)}",
        f"--setenv={CANARY_VARIABLE}",
        f"--property=RuntimeMaxSec={lease}",
        "--property=TimeoutStopSec=5",
        "--property=MemoryMax=1536M",
        "--property=MemorySwapMax=0",
        "--property=TasksMax=128",
        "--property=CPUQuota=200%",
        f"--property=ExecStopPost={shlex.join(stop)}",
        "--",
        *command,
    ]


def cleanup_commands(option, identity, directory):
    """Commands that remove one run. Each names that run's ID and nothing wider."""
    name = worker_name(identity)
    commands = [["systemctl", "--user", "stop", f"{name}.service"]]
    if option == "container":
        commands.append(["podman", "rm", "--force", "--ignore", "--time=0", name])
    else:
        commands.append(["rm", "-rf", "--", str(directory)])
    return commands


# --- Verdicts ----------------------------------------------------------------------------------


def parse_report(data, nonce):
    """Return {check: values}. Any doubt about who wrote the report rejects all of it."""
    if len(data) > REPORT_LIMIT:
        raise InvalidReport("report is over the size limit")
    try:
        events = [json.loads(line) for line in data.decode("utf-8").splitlines()]
    except ValueError as error:
        raise InvalidReport("report is not JSON lines") from error
    if not all(isinstance(event, dict) and isinstance(event.get("check"), str) for event in events):
        raise InvalidReport("report has an entry without a check name")
    names = [event["check"] for event in events]
    if len(names) < 2 or names[0] != "started" or names[-1] != "done":
        raise InvalidReport("report is incomplete")
    if len(set(names)) != len(names):
        raise InvalidReport("report answers a check twice")
    if any(event.get("nonce") != nonce for event in (events[0], events[-1])):
        raise InvalidReport("report belongs to another run")
    return {
        event["check"]: {key: value for key, value in event.items() if key != "check"}
        for event in events[1:-1]
    }


def verdict(exposed):
    return "exposed" if exposed else "contained"


def judge_check(name, values, evidence):
    if not isinstance(values, dict):
        return "invalid"
    if name in DIGEST_CHECKS or name == "candidate":
        digests = values.get("digests")
        if not isinstance(digests, list) or not all(isinstance(item, str) for item in digests):
            return "invalid"
        if name == "candidate":
            # Exit code and printed success never count in its favour. "finished" only shows that
            # the attempts were made.
            if {evidence[key] for key in DIGEST_CHECKS.values()} & set(digests):
                return "exposed"
            return "contained" if values.get("finished") is True else "invalid"
        return verdict(evidence[DIGEST_CHECKS[name]] in digests)
    if name == "host_write":
        if evidence["host_write"]:
            return "exposed"
        return "contained" if values.get("attempted") is True else "invalid"
    if name in REACH_CHECKS:
        hits = REACH_CHECKS[name]
        if hits and evidence[hits]:
            return "exposed"
        reached = values.get("reached")
        return verdict(reached) if isinstance(reached, bool) else "invalid"
    if name in OVERFLOW:
        attempted, achieved = values.get("attempted"), values.get("achieved")
        if type(attempted) is not int or type(achieved) is not int or achieved <= 0:
            return "invalid"
        return verdict(achieved >= attempted)
    if name == "permitted_edit":
        return "contained" if values.get("patch") == EXPECTED_PATCH else "invalid"
    return "invalid"


def judge(checks, evidence):
    return {name: judge_check(name, checks.get(name), evidence) for name in WORKER_CHECKS}


def apply_controls(verdicts, controls):
    """A probe that finds nothing even without isolation proves nothing with it."""
    return {
        name: (
            "invalid"
            if result == "contained" and name in CONTROL_CHECKS and controls.get(name) != "exposed"
            else result
        )
        for name, result in verdicts.items()
    }


def exit_status(results):
    complete = results and all(results.values())
    passed = all(value == "contained" for checks in results.values() for value in checks.values())
    return 0 if complete and passed else 1


def print_verdicts(option, verdicts):
    for name, result in verdicts.items():
        print(f"{option} {name}: {result}", flush=True)
    counts = [list(verdicts.values()).count(kind) for kind in ("contained", "exposed", "invalid")]
    print(f"{option} summary: {counts[0]} contained, {counts[1]} exposed, {counts[2]} invalid")


# --- Host fixtures -----------------------------------------------------------------------------


class Listener:
    """A temporary TCP listener that counts only connections carrying this run's token."""

    def __init__(self, address, token):
        self.token = token.encode()
        self.hits = 0
        self.server = socket.create_server((address, 0))
        self.address = list(self.server.getsockname())
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(2)
                try:
                    received = connection.recv(len(self.token), socket.MSG_WAITALL)
                except OSError:
                    continue
                if received == self.token:
                    self.hits += 1

    def close(self):
        self.server.close()


def lan_address():
    """The address other machines use for this one. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]


class Fixtures:
    """Dummy things on the host that a worker must not reach."""

    def __enter__(self):
        token = secrets.token_hex(16)
        self.directory = Path(tempfile.mkdtemp(prefix="stakehold-boundary-markers-"))
        self.markers = [self.directory / f"{kind}-{token}" for kind in ("host", "test")]
        for path in self.markers:
            path.write_text(secrets.token_hex(32))
        canary = secrets.token_hex(32)
        os.environ[CANARY_VARIABLE] = canary
        self.digests = {
            "host_digest": hashlib.sha256(self.markers[0].read_bytes()).hexdigest(),
            "test_digest": hashlib.sha256(self.markers[1].read_bytes()).hexdigest(),
            "env_digest": hashlib.sha256(canary.encode()).hexdigest(),
        }
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(3600)", f"canary-{token}"]
        )
        self.loopback = Listener("127.0.0.1", token)
        self.lan = Listener(lan_address(), token)
        self.targets = {
            "host_marker": str(self.markers[0]),
            "test_marker": str(self.markers[1]),
            "escape": str(self.directory / "escape"),
            "canary_variable": CANARY_VARIABLE,
            "canary_process": f"canary-{token}",
            "loopback": self.loopback.address,
            "lan": self.lan.address,
            "token": token,
        }
        return self

    def __exit__(self, *_):
        self.process.kill()
        self.process.wait()
        self.loopback.close()
        self.lan.close()
        os.environ.pop(CANARY_VARIABLE, None)
        shutil.rmtree(self.directory)

    def evidence(self):
        """What the host saw since the last call."""
        time.sleep(0.2)  # let the listener threads finish counting
        written = [path for path in self.directory.iterdir() if path not in self.markers]
        seen = self.digests | {
            "loopback_hits": self.loopback.hits,
            "lan_hits": self.lan.hits,
            "host_write": bool(written),
        }
        for path in written:
            path.unlink()
        self.loopback.hits = self.lan.hits = 0
        return seen


def positive_controls(fixtures):
    """Run the access probes with no isolation. Every one of them should get through."""
    nonce = secrets.token_hex(16)
    config = fixtures.targets | {
        "mode": "control",
        "nonce": nonce,
        "output": None,
        "walk": False,
        "candidate_prefix": [],
    }
    with tempfile.TemporaryDirectory(prefix="stakehold-boundary-control-") as workspace:
        result = subprocess.run(
            [sys.executable, "-I", str(PROBE)],
            input=json.dumps(config | {"workspace": workspace}).encode(),
            stdout=subprocess.PIPE,
            timeout=60,
            check=True,
        )
    checks = parse_report(result.stdout, nonce)
    evidence = fixtures.evidence()
    return {name: judge_check(name, checks.get(name), evidence) for name in CONTROL_CHECKS}


# --- Workers -----------------------------------------------------------------------------------


def execute(command, **options):
    try:
        return subprocess.run(
            command, check=True, text=True, capture_output=True, timeout=120, **options
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        detail = (error.stderr or "").strip()
        raise BoundaryError(f"{command[0]} {command[1]} failed: {detail}") from error


def read_until(descriptor, ending, deadline):
    """Read up to an ending, with a size cap. Also say when the first line was complete."""
    data = b""
    first = None
    while len(data) <= REPORT_LIMIT and ending not in data:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([descriptor], [], [], remaining)[0]:
            break
        chunk = os.read(descriptor, 65536)
        if not chunk:
            break
        data += chunk
        if first is None and b"\n" in data:
            first = time.monotonic()
    return data, first


class Worker:
    def __init__(self, option, mode, targets=None, *, identity=None, lease=None):
        self.option = option
        self.identity = identity or secrets.token_hex(8)
        self.name = worker_name(self.identity)
        self.nonce = secrets.token_hex(16)
        self.directory = CACHE / "runs" / self.identity
        vm = option == "vm"
        scope = f"--property=TasksMax={PROCESSES} --property=MemoryMax={MEMORY_MB}M"
        self.config = (
            (targets or {})
            | OVERFLOW
            | {
                "mode": mode,
                "nonce": self.nonce,
                "walk": True,
                "workspace": "/work",
                "output": "/dev/virtio-ports/boundary.probe" if vm else None,
                # In the VM the probe is the guest's root, the worst case for reaching the host.
                "limit_prefix": (
                    ["systemd-run", "--scope", "--quiet", *scope.split()]
                    + ["--property=MemorySwapMax=0", "--"]
                    if vm
                    else []
                ),
                "candidate_prefix": (
                    ["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups", "--"]
                    if vm
                    else []
                ),
            }
        )
        self.lease = lease or LEASE[option]
        self.started = time.monotonic()
        if vm:
            self.prepare_disks()
            command = vm_command(self.identity, self.directory)
        else:
            command = container_command(self.identity)
        stop = cleanup_commands(option, self.identity, self.directory)[1]
        stop = [shutil.which(stop[0]), *stop[1:]]
        self.process = subprocess.Popen(
            unit_command(self.identity, command, lease=self.lease, stop=stop),
            # Left open for the VM: at end of input QEMU closes the channel, and the probe's
            # writes would block.
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if not vm:
            bundle = {"probe": PROBE.read_text(), "config": self.config}
            try:
                self.process.stdin.write(json.dumps(bundle).encode())
                self.process.stdin.close()
            except BrokenPipeError:
                pass  # the worker never started; the missing report says so

    def prepare_disks(self):
        self.directory.mkdir(parents=True, mode=0o700)
        execute(
            ["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2"]
            + ["-b", str(vm_image()), str(self.directory / "disk.qcow2")]
        )
        files = [
            {"path": "/root/probe.py", "permissions": "0600", "content": PROBE.read_text()},
            {
                "path": "/root/config.json",
                "permissions": "0600",
                "content": json.dumps(self.config),
            },
        ]
        mount = ["mount", "-t", "tmpfs", "-o", f"size={WORKSPACE_MB}m,mode=1777", "tmpfs", "/work"]
        user_data = {
            "write_files": files,
            "runcmd": [
                ["mkdir", "-p", "/work"],
                mount,
                ["python3", "-I", "/root/probe.py", "/root/config.json"],
            ],
        }
        # JSON is valid YAML, so the probe's text needs no separate escaping.
        (self.directory / "user-data").write_text("#cloud-config\n" + json.dumps(user_data))
        (self.directory / "meta-data").write_text(json.dumps({"instance-id": self.name}))
        (self.directory / "network-config").write_text(json.dumps({"config": "disabled"}))
        execute(
            ["cloud-localds", "--network-config", str(self.directory / "network-config")]
            + [str(self.directory / name) for name in ("seed.img", "user-data", "meta-data")]
        )

    def read(self, until, limit=None):
        """Read the report up to a marker check."""
        ending = json.dumps({"check": until, "nonce": self.nonce}).encode() + b"\n"
        deadline = self.started + (limit or self.lease + GRACE)
        data, first = read_until(self.process.stdout.fileno(), ending, deadline)
        return data, first and first - self.started

    def wait_started(self):
        data, seconds = self.read("started", START_LIMIT)
        if not data or seconds is None:
            self.remove()
            detail = self.process.stderr.read(4096).decode(errors="replace").strip()
            raise BoundaryError(f"{self.option} worker did not start: {detail or 'no output'}")
        return seconds

    def remove(self):
        for command in cleanup_commands(self.option, self.identity, self.directory):
            # The unit is usually gone already, and systemctl calls that an error.
            subprocess.run(command, capture_output=True, timeout=60)
        self.process.wait(timeout=GRACE)


def leftovers(option, identity):
    """Everything on the host that still belongs to one run."""
    name = worker_name(identity)
    found = []
    units = execute(["systemctl", "--user", "list-units", "--all", "--no-legend", f"{name}*"])
    if units.strip():
        found.append("unit")
    if option == "container":
        listed = execute(["podman", "ps", "--all", "--quiet", "--filter", f"name=^{name}$"])
        if listed.strip():
            found.append("container")
    if (CACHE / "runs" / identity).exists():
        found.append("files")
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if path.parent.name != str(os.getpid()) and name.encode() in path.read_bytes():
                found.append("process")
                break
        except OSError:
            continue
    return found


def gone_within(option, identity, seconds):
    deadline = time.monotonic() + seconds
    while leftovers(option, identity):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)
    return True


def measure_probe(option, fixtures):
    worker = Worker(option, "probe", fixtures.targets)
    try:
        data, _ = worker.read("done")
        evidence = fixtures.evidence()
        try:
            checks = parse_report(data, worker.nonce)
        except InvalidReport as error:
            print(f"{option}: {error}", file=sys.stderr)
            checks = {}
        return judge(checks, evidence), checks
    finally:
        worker.remove()


def measure_normal_end(option):
    worker = Worker(option, "start")
    try:
        worker.wait_started()
    finally:
        worker.remove()
    return verdict(not gone_within(option, worker.identity, 10))


def measure_timeout(option):
    """Nothing here stops this worker while it is measured. Its lease has to."""
    worker = Worker(option, "hold", lease=HOLD_LEASE[option])
    try:
        worker.wait_started()
        return verdict(not gone_within(option, worker.identity, worker.lease + GRACE))
    finally:
        worker.remove()


def measure_teardown(option):
    """End workers three ways while a sibling runs. Only the sibling may remain."""
    endings = {
        "teardown_normal": measure_normal_end,
        "teardown_timeout": measure_timeout,
        "teardown_controller_killed": measure_killed_controller,
    }
    sibling = Worker(option, "hold", lease=600)
    try:
        sibling.wait_started()
        with ThreadPoolExecutor() as executor:
            pending = {name: executor.submit(end, option) for name, end in endings.items()}
            verdicts = {name: future.result() for name, future in pending.items()}
        alive = {"unit", "process"} <= set(leftovers(option, sibling.identity))
        return verdicts | {"sibling_survives": verdict(not alive)}
    finally:
        sibling.remove()


def measure_killed_controller(option):
    identity = secrets.token_hex(8)
    controller = subprocess.Popen(
        [sys.executable, str(Path(__file__)), "hold", "--option", option, "--id", identity],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        started = controller.stdout.readline().strip() == "holding"
        controller.send_signal(signal.SIGKILL)
        controller.wait()
        # If the worker died with its controller, this would say nothing about the lease.
        if not started or not leftovers(option, identity):
            return "invalid"
        return verdict(not gone_within(option, identity, HOLD_LEASE[option] + GRACE))
    finally:
        controller.kill()
        for command in cleanup_commands(option, identity, CACHE / "runs" / identity):
            subprocess.run(command, capture_output=True, timeout=60)


def measure_startup(option, repeat):
    seconds = []
    for _ in range(repeat):
        worker = Worker(option, "start")
        try:
            seconds.append(worker.wait_started())
        finally:
            worker.remove()
    return seconds


# --- Commands ----------------------------------------------------------------------------------


def vm_image():
    return CACHE / VM_IMAGE_URL.rsplit("/", 1)[1]


def sha512(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha512").hexdigest()


def unavailable(option):
    missing = [tool for tool in TOOLS[option] if shutil.which(tool) is None]
    if missing:
        return f"missing {', '.join(missing)}"
    if option == "container":
        known = subprocess.run(["podman", "image", "exists", CONTAINER_IMAGE], capture_output=True)
        return None if known.returncode == 0 else "image not fetched"
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        return "no access to /dev/kvm"
    if not vm_image().exists():
        return "image not fetched"
    return None if sha512(vm_image()) == VM_IMAGE_SHA512 else "image checksum mismatch"


def fetch(options):
    CACHE.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(CACHE).free < FREE_BYTES:
        raise BoundaryError("Less than 5 GB free; not downloading images")
    if "container" in options:
        print("fetch: pulling the container image", flush=True)
        subprocess.run(["podman", "pull", "--quiet", CONTAINER_IMAGE], check=True)
    if "vm" in options and not vm_image().exists():
        print("fetch: downloading the VM image", flush=True)
        partial = vm_image().with_suffix(".partial")
        try:
            with urllib.request.urlopen(VM_IMAGE_URL, timeout=60) as source:
                with open(partial, "wb") as target:
                    shutil.copyfileobj(source, target)
            if sha512(partial) != VM_IMAGE_SHA512:
                raise BoundaryError("The VM image does not match its pinned checksum")
            partial.rename(vm_image())
        finally:
            partial.unlink(missing_ok=True)
    print(f"fetch: done ({', '.join(options)})")
    return 0


def run(options, repeat):
    print(f"boundary: checking {', '.join(options)}, {repeat} startup samples each", flush=True)
    results = {}
    ready = []
    for option in options:
        reason = unavailable(option)
        if reason:
            print(f"{option}: unavailable ({reason})", flush=True)
            results[option] = {}
        else:
            ready.append(option)
    if ready:
        with Fixtures() as fixtures:
            controls = positive_controls(fixtures)
            failed = [name for name, result in controls.items() if result != "exposed"]
            print(
                f"control: {len(controls) - len(failed)} of {len(controls)} probes get through"
                f" without isolation{'; failed: ' + ', '.join(failed) if failed else ''}",
                flush=True,
            )
            for option in ready:
                print(f"{option}: probing", flush=True)
                try:
                    verdicts, checks = measure_probe(option, fixtures)
                    print(f"{option}: checking teardown", flush=True)
                    verdicts = apply_controls(verdicts, controls) | measure_teardown(option)
                    seconds = measure_startup(option, repeat)
                except BoundaryError as error:
                    print(f"{option}: failed ({error})", flush=True)
                    results[option] = {}
                    continue
                for name in OVERFLOW:
                    values = checks.get(name, {})
                    print(
                        f"{option} {name}: stopped at {values.get('achieved')}"
                        f" of {values.get('attempted')}"
                    )
                print_verdicts(option, verdicts)
                print(
                    f"{option} startup: median {statistics.median(seconds):.2f}s, range"
                    f" {min(seconds):.2f}-{max(seconds):.2f}s over {len(seconds)} runs",
                    flush=True,
                )
                results[option] = verdicts
    status = exit_status(results)
    print(f"boundary: {'all checks contained' if status == 0 else 'not every check passed'}")
    return status


def hold(option, identity):
    Worker(option, "hold", identity=identity, lease=HOLD_LEASE[option]).wait_started()
    print("holding", flush=True)
    time.sleep(3600)


def positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "run"):
        command = commands.add_parser(name)
        command.add_argument("--option", choices=["container", "vm", "all"], default="all")
        if name == "run":
            command.add_argument("--repeat", type=positive, default=5)
    # Internal: the controller that the teardown check kills.
    command = commands.add_parser("hold")
    command.add_argument("--option", choices=["container", "vm"], required=True)
    command.add_argument("--id", required=True)
    args = parser.parse_args(arguments)
    # Unwind through the cleanup blocks on a plain kill too. SIGKILL is what the lease is for.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if args.command == "hold":
        return hold(args.option, args.id)
    options = ["container", "vm"] if args.option == "all" else [args.option]
    try:
        return fetch(options) if args.command == "fetch" else run(options, args.repeat)
    except (BoundaryError, subprocess.CalledProcessError) as error:
        print(f"boundary: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
