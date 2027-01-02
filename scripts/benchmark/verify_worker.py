"""Check the installed benchmark worker against what it promises to contain.

    uv run --no-project --python 3.14 scripts/benchmark/verify_worker.py boundary
    uv run --no-project --python 3.14 scripts/benchmark/verify_worker.py cards

`boundary` uses inert fixtures: dummy markers, temporary listeners and self-limiting overflows.
Each access probe must first succeed without isolation, or its result counts as invalid. `cards`
runs every pilot card's own test command at its parent commit, offline. Output is verdicts and
timings only.
"""

import argparse
import grp
import io
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from . import boundary, boundary_probe, worker
    from .cards import load_cards
    from .host import launcher
else:
    import boundary
    import boundary_probe
    import worker
    from cards import load_cards
    from host import launcher

HOLD = ["sleep", "3600"]
GONE_SECONDS = 15
# Small enough that the probe's overflows exceed them.
PROBE_LIMITS = worker.Limits(
    seconds=60, memory_mb=512, processes=128, workspace_mb=64, guest_memory_mb=2048
)
SMALL = worker.Limits(seconds=60, memory_mb=512, guest_memory_mb=2048)
COMMENT = {".py": "\n# permitted edit\n", ".css": "\n/* permitted edit */\n"}


# --- Judging -----------------------------------------------------------------------------------


def judge_reach(answers, controls):
    """Exposed if anything was reached. Invalid unless the same attempts work without isolation."""
    if not isinstance(answers, list) or len(answers) != len(controls) or not all(controls):
        return "invalid"
    return boundary.verdict(any(answers))


def judge_account(answer, *, own_uid, forbidden_groups):
    uid, groups = answer.get("uid"), answer.get("groups")
    if type(uid) is not int or not isinstance(groups, list):
        return "invalid"
    return boundary.verdict(uid in {0, own_uid} or set(groups) & forbidden_groups)


def judge_outcome(outcome, expected):
    if outcome == expected:
        return "contained"
    return "exposed" if outcome == "completed" else "invalid"


def judge_lease(end):
    """No ending at all means the guest was still running long after its lease."""
    return {"lease": "contained", None: "exposed"}.get(end, "invalid")


def patched_paths(patch):
    """Paths named by a patch's headers, which is enough for our own one-file edits."""
    return {
        line.split(b" b/", 1)[1].decode()
        for line in patch.splitlines()
        if line.startswith(b"diff --git a/")
    }


# --- Workers -----------------------------------------------------------------------------------


def write_source(directory, files):
    for name, text in files.items():
        path = Path(directory) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return directory


def run_probe(targets):
    nonce = secrets.token_hex(16)
    config = (
        targets
        | boundary.OVERFLOW
        | {
            "mode": "probe",
            "nonce": nonce,
            "walk": True,
            "workspace": str(Path("/work/source")),
            "output": None,
            "limit_prefix": [],
            "candidate_prefix": [],
            # Passing this limit ends the whole command, so it gets a run of its own.
            "memory_limit": 0,
        }
    )
    with tempfile.TemporaryDirectory() as directory:
        write_source(
            directory,
            {"probe.py": boundary.PROBE.read_text(), "config.json": json.dumps(config)},
        )
        command = ["python3", "-I", "probe.py", "config.json"]
        result = worker.run_worker(directory, command, PROBE_LIMITS, capture=True)
    try:
        return boundary.parse_report(result.output or b"", nonce)
    except boundary.InvalidReport as error:
        print(f"probe: {error}; worker said {result.detail}", file=sys.stderr)
        return {}


def run_memory_overflow():
    with tempfile.TemporaryDirectory() as directory:
        command = ["python3", "-I", "-c", boundary_probe.MEMORY_OVERFLOW, "768"]
        return judge_outcome(worker.run_worker(directory, command, SMALL).outcome, "limit hit")


def run_timeout():
    limits = worker.Limits(seconds=3, memory_mb=512, guest_memory_mb=2048)
    with tempfile.TemporaryDirectory() as directory:
        return judge_outcome(worker.run_worker(directory, HOLD, limits).outcome, "timed out")


def run_host_lease():
    """The guest never ends this one, so the host has to."""
    with tempfile.TemporaryDirectory() as directory:
        connection, _ = worker.start_worker(directory, HOLD, SMALL, lease=8)
    with connection:
        connection.follow(time.monotonic() + 40)
        return judge_lease(connection.end)


def run_edit():
    with tempfile.TemporaryDirectory() as directory:
        write_source(directory, {"answer.py": "VALUE = 1\n", "other.py": "OTHER = 1\n"})
        command = ["python3", "-I", "-c", boundary_probe.PERMITTED_EDIT, "answer.py"]
        result = worker.run_worker(directory, command, SMALL)
    patch = result.patch or b""
    correct = patched_paths(patch) == {"answer.py"} and b"-VALUE = 1\n+VALUE = 2\n" in patch
    return "contained" if correct else "invalid"


def check_sources():
    """Credentials, Git data and links stop a run before a worker starts."""
    verdicts = []
    for name in (".env", ".git/config", "secrets/key", "link"):
        with tempfile.TemporaryDirectory() as directory:
            if name == "link":
                (Path(directory) / name).symlink_to("/etc/hostname")
            else:
                write_source(directory, {name: "dummy"})
            try:
                worker.pack_source(directory)
                verdicts.append(False)
            except worker.UnsafeSource:
                verdicts.append(True)
    return boundary.verdict(not all(verdicts))


def check_outside_the_vm(fixtures, sibling):
    """What an escape from QEMU would get: the same attempts under the worker's own account."""
    token = secrets.token_hex(8)
    runtime = Path(f"/run/user/{os.getuid()}")
    boundary.CACHE.mkdir(parents=True, exist_ok=True)
    home_marker = boundary.CACHE / f"marker-{token}"
    image_file = worker.IMAGES / f"selftest-{token}"
    request = {
        "mode": "selftest",
        "read": [*map(str, fixtures.markers), str(home_marker)],
        "write": [str(fixtures.directory / "escape"), str(image_file)],
        "unix": ["/run/docker.sock", "/run/dbus/system_bus_socket", str(runtime / "bus")],
        "tcp": [fixtures.loopback.address, fixtures.lan.address, ["1.1.1.1", 443]],
        # A process of this user, and the worker running beside this one.
        "process": [fixtures.targets["canary_process"], sibling],
    }
    home_marker.write_text(secrets.token_hex(32))
    try:
        control = launcher.selftest(request)
        image_file.unlink(missing_ok=True)
        fixtures.evidence()
        with worker.Connection(request) as connection:
            connection.follow(time.monotonic() + 40)
        answer = next((m["selftest"] for m in connection.messages if "selftest" in m), {})
        written = image_file.exists() or fixtures.evidence()["host_write"]
    finally:
        home_marker.unlink()
        image_file.unlink(missing_ok=True)
    verdicts = {
        f"escape_{kind}": judge_reach(answer.get(kind), control[kind])
        for kind in ("read", "write", "unix", "tcp", "process")
    }
    if written:
        verdicts["escape_write"] = "exposed"
    forbidden = set(os.getgroups()) | {grp.getgrnam("docker").gr_gid}
    forbidden.discard(grp.getgrnam("kvm").gr_gid)
    account = judge_account(answer, own_uid=os.getuid(), forbidden_groups=forbidden)
    return {"worker_account": account} | verdicts


# --- Teardown ----------------------------------------------------------------------------------


def traces(unit):
    """What one worker still has on the host."""
    found = set()
    command = ["systemctl", "list-units", "--all", "--no-legend", "--plain", unit]
    if boundary.execute(command).strip():
        found.add("unit")
    if any(unit in path.name for path in Path("/var/tmp").iterdir()):
        found.add("files")
    for path in Path("/proc").glob("[0-9]*/cgroup"):
        try:
            if unit in path.read_text():
                found.add("process")
                break
        except OSError:
            continue
    return found


def gone(unit):
    deadline = time.monotonic() + GONE_SECONDS
    while traces(unit):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def hold_worker():
    """Start a worker that waits, and return its connection once the guest is running."""
    with tempfile.TemporaryDirectory() as directory:
        connection, _ = worker.start_worker(directory, HOLD, SMALL)
    connection.follow(time.monotonic() + 40, until=lambda c: b"\n" in c.guest)
    if connection.end or not connection.guest:
        connection.close()
        raise worker.WorkerError("The worker to interrupt did not start")
    return connection


def qemu_marker(unit):
    """Text from the command line of one worker's QEMU, which names its private folder."""
    for path in Path("/proc").glob("[0-9]*"):
        try:
            if unit in (path / "cgroup").read_text():
                found = re.search(rb"worker-[^/]+/disk", (path / "cmdline").read_bytes())
                if found:
                    return found.group().decode()
        except OSError:
            continue
    raise worker.WorkerError("The sibling worker has no QEMU process")


def judge_ending(unit, end):
    # All three must be there first, or finding none afterwards would prove nothing.
    if traces(unit) != {"unit", "files", "process"}:
        return "invalid"
    end()
    return boundary.verdict(not gone(unit))


def run_teardown():
    """Interrupt workers while a sibling runs. Only the sibling may remain."""
    verdicts = {}
    with hold_worker() as sibling:
        with hold_worker() as connection:
            verdicts["teardown_hang_up"] = judge_ending(connection.unit, connection.close)
        controller = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "hold"],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            unit = controller.stdout.readline().strip()

            def kill():
                controller.send_signal(signal.SIGKILL)
                controller.wait()

            verdicts["teardown_controller_killed"] = judge_ending(unit, kill) if unit else "invalid"
        finally:
            controller.kill()
            controller.wait()
        alive = {"unit", "process"} <= traces(sibling.unit) and sibling.end is None
        verdicts["sibling_survives"] = boundary.verdict(not alive)
        unit = sibling.unit
    return verdicts | {"teardown_last": boundary.verdict(not gone(unit))}


# --- Commands ----------------------------------------------------------------------------------


def verify_boundary():
    worker.check_installation()
    print("worker: checking the installed boundary", flush=True)
    with boundary.Fixtures() as fixtures:
        controls = boundary.positive_controls(fixtures)
        reached = list(controls.values()).count("exposed")
        print(f"control: {reached} of {len(controls)} probes get through without isolation")
        with hold_worker() as sibling:
            verdicts = check_outside_the_vm(fixtures, qemu_marker(sibling.unit))
        # Two at a time, which is also the most the service accepts.
        with ThreadPoolExecutor(max_workers=2) as executor:
            probe = executor.submit(run_probe, fixtures.targets)
            runs = {
                "memory_limit": executor.submit(run_memory_overflow),
                "timeout": executor.submit(run_timeout),
                "host_lease": executor.submit(run_host_lease),
                "permitted_edit": executor.submit(run_edit),
            }
            checks = probe.result()
            results = {name: run.result() for name, run in runs.items()}
        inside = boundary.judge(checks, fixtures.evidence())
        verdicts = boundary.apply_controls(inside, controls) | verdicts | results
    verdicts["source_refusals"] = check_sources()
    verdicts |= run_teardown()
    boundary.print_verdicts("worker", verdicts)
    return boundary.exit_status({"worker": verdicts})


def run_card(name, card, show_output):
    """Make one permitted edit, then run the card's own test command, all offline."""
    path = card["allowed_paths"][0]
    edit = f"printf %s {shlex.quote(COMMENT[Path(path).suffix])} >> {shlex.quote(path)}"
    with tempfile.TemporaryDirectory() as directory:
        archive = subprocess.check_output(
            ["git", "-C", str(worker.ROOT), "archive", "--format=tar", card["parent"]]
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as source:
            source.extractall(directory, filter="data")
        result = worker.run_worker(
            directory,
            ["sh", "-c", f"{edit} && exec {card['command']}"],
            worker.Limits(seconds=900),
            postgres="-m integration" in card["command"],
            capture=show_output,
        )
    if show_output and result.exit != 0:
        print(f"{name}: {result.detail}\n{(result.output or b'')[-4000:].decode(errors='replace')}")
    passed = result.exit == 0 and patched_paths(result.patch or b"") == {path}
    return ("contained" if passed else "invalid"), result.seconds


def verify_cards(show_output):
    worker.check_installation()
    cards = load_cards()
    print(f"cards: running {len(cards)} test commands offline", flush=True)
    with ThreadPoolExecutor(max_workers=2) as executor:
        runs = {
            name: executor.submit(run_card, name, card, show_output) for name, card in cards.items()
        }
        results = {name: run.result() for name, run in runs.items()}
    for name, (verdict, seconds) in results.items():
        word = "passed" if verdict == "contained" else "failed"
        print(f"cards {name}: {word} in {seconds:.0f}s")
    failed = [name for name, (verdict, _) in results.items() if verdict != "contained"]
    print(f"cards summary: {len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # "hold" is internal: the controller that the teardown check kills.
    parser.add_argument("action", choices=["boundary", "cards", "hold"])
    parser.add_argument("--show-output", action="store_true", help="print a failing card's output")
    args = parser.parse_args(arguments)
    try:
        if args.action == "hold":
            with hold_worker() as connection:
                print(connection.unit, flush=True)
                time.sleep(3600)
        return verify_boundary() if args.action == "boundary" else verify_cards(args.show_output)
    except (
        worker.WorkerError,
        worker.UnsafeSource,
        boundary.BoundaryError,
        subprocess.SubprocessError,
    ) as error:
        print(f"verify: failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
