"""The installed part of the boundary: unit files, launcher and installer."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from scripts.benchmark.host import launcher

HOST = Path(launcher.__file__).parent
IMAGE = "a" * 64


def settings(name):
    found = {}
    for line in (HOST / name).read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            found.setdefault(key, []).append(value)
    return found


@pytest.mark.parametrize(
    "key, value",
    [
        ("DynamicUser", "yes"),
        ("SupplementaryGroups", "kvm"),
        ("PrivateNetwork", "yes"),
        ("RestrictAddressFamilies", "none"),
        ("ProtectHome", "yes"),
        ("ProtectSystem", "strict"),
        ("PrivateTmp", "yes"),
        ("ProtectProc", "invisible"),
        ("PrivatePIDs", "yes"),
        ("DevicePolicy", "closed"),
        ("DeviceAllow", "/dev/kvm rw"),
        ("CapabilityBoundingSet", ""),
        ("NoNewPrivileges", "yes"),
        ("RestrictNamespaces", "yes"),
        ("MemorySwapMax", "0"),
        ("KillMode", "control-group"),
        ("CollectMode", "inactive-or-failed"),
    ],
)
def test_service_restriction(key, value):
    assert settings("stakehold-bench@.service")[key] == [value]


@pytest.mark.parametrize(
    "key",
    ["MemoryMax", "CPUQuota", "TasksMax", "RuntimeMaxSec", "LimitFSIZE", "IOWriteBandwidthMax"],
)
def test_service_limit(key):
    (value,) = settings("stakehold-bench@.service")[key]
    assert value and value != "infinity"


def test_service_opens_nothing_else():
    service = settings("stakehold-bench@.service")
    for key in ("User", "BindPaths", "AmbientCapabilities", "ReadWritePaths", "EnvironmentFile"):
        assert key not in service
    assert any("docker.sock" in paths for paths in service["InaccessiblePaths"])


def test_socket_is_private_to_the_installing_user():
    unit = settings("stakehold-bench.socket")
    assert unit["SocketUser"] == ["@USER@"]
    assert unit["SocketMode"] == ["0600"]
    assert unit["Accept"] == ["yes"]
    assert unit["MaxConnections"] == ["2"]


def header(**changes):
    values = {
        "mode": "run",
        "image": IMAGE,
        "lease": 60,
        "memory_mb": 2048,
        "input_bytes": 10,
    }
    return json.dumps(values | changes).encode()


def test_valid_header():
    assert launcher.parse_header(header())["lease"] == 60


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"[]",
        b"{}",
        b"\xff",
        header(image="../etc/passwd"),
        header(image="A" * 64),
        header(lease=0),
        header(lease=launcher.MAX_LEASE + 1),
        header(lease=True),
        header(lease="60"),
        header(memory_mb=launcher.MAX_MEMORY_MB + 1),
        header(input_bytes=0),
        header(input_bytes=launcher.MAX_INPUT + 1),
        header(mode="shell"),
        header(extra=1),
    ],
)
def test_bad_header_is_refused(data):
    with pytest.raises(launcher.Refused):
        launcher.parse_header(data)


def test_vm_has_no_network_shared_folder_or_host_device(tmp_path):
    command = launcher.vm_command(tmp_path, 2048)
    joined = " ".join(command)
    for forbidden in ("virtfs", "9p", "virtiofs", "vfio", "usb", "-netdev", "fat:", "vsock"):
        assert forbidden not in joined
    for flag, value in (("-nic", "none"), ("-monitor", "none"), ("-serial", "none")):
        assert command[command.index(flag) + 1] == value
    sandbox = command[command.index("-sandbox") + 1]
    assert sandbox.startswith("on,") and "spawn=deny" in sandbox
    assert "-vmx,-svm" in command[command.index("-cpu") + 1]


def serve(tmp_path, monkeypatch, data, script, *, hang_up=False, **limits):
    """Run the launcher on one end of a socket, with a shell script in QEMU's place."""
    monkeypatch.setattr(launcher, "IMAGES", tmp_path)
    (tmp_path / f"{IMAGE}.qcow2").write_bytes(b"image")
    monkeypatch.setattr(launcher, "create_disk", lambda *_: None)
    monkeypatch.setattr(launcher, "WORK", tmp_path)
    for name, value in limits.items():
        monkeypatch.setattr(launcher, name, value)
    command = ["sh", "-c", script]
    monkeypatch.setattr(launcher, "vm_command", lambda *_: command)
    ours, theirs = socket.socketpair()
    thread = threading.Thread(target=launcher.serve, args=(theirs.fileno(), theirs.fileno()))
    thread.start()
    with ours:
        ours.settimeout(10)
        ours.sendall(data)
        if hang_up:
            ours.close()
            thread.join(10)
            theirs.close()
            return thread
        received = b""
        while thread.is_alive():
            thread.join(0.05)
            ours.setblocking(False)
            try:
                received += ours.recv(1 << 20)
            except BlockingIOError:
                pass
        try:
            received += ours.recv(1 << 20)
        except BlockingIOError:
            pass
    theirs.close()
    return received


def frames(data):
    found = []
    while data:
        kind, size = launcher.FRAME.unpack(data[: launcher.FRAME.size])
        end = launcher.FRAME.size + size
        found.append((kind, data[launcher.FRAME.size : end]))
        data = data[end:]
    return found


def ending(data):
    kind, payload = frames(data)[-1]
    assert kind == b"L"
    return json.loads(payload)["end"]


def test_guest_output_is_framed_apart_from_the_launcher(tmp_path, monkeypatch):
    forged = '{"end": "lease"}'
    data = serve(tmp_path, monkeypatch, header() + b"\n" + b"x" * 10, f"printf '{forged}'")
    assert b"".join(part for kind, part in frames(data) if kind == b"G") == forged.encode()
    assert ending(data) == "guest-exit"
    hello = json.loads(frames(data)[0][1])
    assert hello["uid"] == os.getuid()


def test_lease_ends_the_guest(tmp_path, monkeypatch):
    data = serve(tmp_path, monkeypatch, header(lease=1) + b"\n" + b"x" * 10, "sleep 60")
    assert ending(data) == "lease"


def test_output_is_capped(tmp_path, monkeypatch):
    data = serve(tmp_path, monkeypatch, header() + b"\n" + b"x" * 10, "yes", MAX_OUTPUT=100_000)
    assert ending(data) == "output-limit"
    assert sum(len(part) for kind, part in frames(data) if kind == b"G") <= 100_000


def test_closing_the_connection_kills_the_guest(tmp_path, monkeypatch):
    pid = tmp_path / "pid"
    script = f"echo $$ > {pid}; exec sleep 60"
    thread = serve(tmp_path, monkeypatch, header() + b"\n" + b"x" * 10, script, hang_up=True)
    assert not thread.is_alive()
    if pid.exists():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)


def test_working_files_are_removed(tmp_path, monkeypatch):
    serve(tmp_path, monkeypatch, header() + b"\n" + b"x" * 10, "true")
    assert [path.name for path in tmp_path.iterdir()] == [f"{IMAGE}.qcow2"]


def test_unknown_image_is_refused(tmp_path, monkeypatch):
    data = serve(tmp_path, monkeypatch, header(image="b" * 64) + b"\n" + b"x" * 10, "echo started")
    assert ending(data) == "refused"
    assert not any(kind == b"G" for kind, _ in frames(data))


def test_selftest_reports_what_it_can_reach(tmp_path):
    marker = tmp_path / "marker"
    marker.write_text("dummy")
    path = str(tmp_path / "service.sock")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen()
        answer = launcher.selftest(
            {
                "mode": "selftest",
                "read": [str(marker), str(tmp_path / "absent")],
                "write": [str(tmp_path / "escape")],
                "unix": [path, str(tmp_path / "absent.sock")],
                "tcp": [["127.0.0.1", 1]],
                "process": [str(os.getpid()), secrets.token_hex(16)],
            }
        )
    assert answer["read"] == [hashlib.sha256(b"dummy").hexdigest(), None]
    assert answer["write"] == [True]
    assert answer["unix"] == [True, False]
    assert answer["tcp"] == [False]
    assert answer["process"] == [True, False]
    assert answer["uid"] == os.getuid()


def test_installer_dry_run_changes_nothing_and_shows_every_target():
    result = subprocess.run(
        [HOST / "install.sh", "--dry-run", "--user", "someone"],
        capture_output=True,
        text=True,
        check=True,
    )
    for target in (
        "/etc/systemd/system/stakehold-bench.socket",
        "/etc/systemd/system/stakehold-bench@.service",
        "/usr/local/lib/stakehold-bench/launcher.py",
        "/var/lib/stakehold-bench/images",
    ):
        assert target in result.stdout
    assert "SocketUser=someone" in result.stdout


@pytest.mark.parametrize("user", ["root", "", "a b", "x;id"])
def test_installer_refuses_an_unsuitable_user(user):
    result = subprocess.run(
        [HOST / "install.sh", "--dry-run", "--user", user], capture_output=True, text=True
    )
    assert result.returncode != 0


def test_installer_can_replace_an_earlier_install():
    """uutils' install fails on /dev/stdin when the target exists, so only a first run worked."""
    commands = [
        line for line in (HOST / "install.sh").read_text().splitlines() if line[:8] == "install "
    ]
    assert len(commands) == 5
    assert not any("/dev/stdin" in command for command in commands)
