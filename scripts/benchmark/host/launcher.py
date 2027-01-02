"""Start one benchmark VM for one connection, and end it with that connection.

systemd runs this as a temporary account (stakehold-bench@.service). Standard input and output
are the controller's socket. The controller sends one JSON header line, then the input disk.

Everything sent back is framed, so that a guest can't imitate the launcher: "L" frames are this
program's own JSON, "G" frames are bytes from the guest.

install.sh copies this file to a root-owned path. Keep it short enough to read before installing.
"""

import hashlib
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

IMAGES = Path("/var/lib/stakehold-bench/images")
WORK = Path("/var/tmp")
FRAME = struct.Struct(">cI")

MAX_HEADER = 8192
MAX_INPUT = 256 * 1024**2
MAX_OUTPUT = 8 * 1024**2
MAX_LEASE = 3600
MAX_MEMORY_MB = 4096
RUN_FIELDS = {"mode", "image", "lease", "memory_mb", "input_bytes"}
TEST_FIELDS = {"mode", "read", "write", "unix", "tcp", "process"}


class Refused(Exception):
    """The request is outside what this launcher accepts."""


def parse_header(data):
    try:
        header = json.loads(data.decode("utf-8"))
    except ValueError as error:
        raise Refused("header is not JSON") from error
    if not isinstance(header, dict):
        raise Refused("header is not an object")
    if header.get("mode") == "selftest" and set(header) == TEST_FIELDS:
        return header
    if header.get("mode") != "run" or set(header) != RUN_FIELDS:
        raise Refused("header has the wrong fields")
    if not isinstance(header["image"], str) or not re.fullmatch(r"[0-9a-f]{64}", header["image"]):
        raise Refused("image is not a checksum")
    for name, low, high in (
        ("lease", 1, MAX_LEASE),
        ("memory_mb", 512, MAX_MEMORY_MB),
        ("input_bytes", 1, MAX_INPUT),
    ):
        if type(header[name]) is not int or not low <= header[name] <= high:
            raise Refused(f"{name} is out of range")
    return header


def vm_command(directory, memory_mb):
    return [
        "/usr/bin/qemu-system-x86_64",
        *("-machine", "q35,accel=kvm"),
        # No nested virtualization: a guest /dev/kvm would expose more of the host's kernel.
        *("-cpu", "host,-vmx,-svm"),
        *("-smp", "4"),
        *("-m", str(memory_mb)),
        *("-nodefaults", "-no-user-config", "-no-reboot"),
        *("-display", "none"),
        # The image's bootloader needs a display adapter to start.
        *("-vga", "std"),
        *("-monitor", "none"),
        *("-serial", "none"),
        *("-nic", "none"),
        *("-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny"),
        *("-drive", f"file={directory}/disk.qcow2,if=none,id=disk,format=qcow2"),
        *("-device", "virtio-blk-pci,drive=disk,bootindex=1"),
        *("-drive", f"file={directory}/input,if=none,id=input,format=raw,readonly=on"),
        *("-device", "virtio-blk-pci,drive=input,serial=bench-input"),
        *("-device", "virtio-serial-pci"),
        *("-chardev", "stdio,id=report,signal=off"),
        *("-device", "virtserialport,chardev=report,name=bench.report"),
    ]


def create_disk(image, directory):
    subprocess.run(
        ["/usr/bin/qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2"]
        + ["-b", str(image), str(directory / "disk.qcow2")],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        check=True,
    )


def send(output, kind, payload):
    data = FRAME.pack(kind, len(payload)) + payload
    while data:
        data = data[os.write(output, data) :]


def say(output, **values):
    send(output, b"L", json.dumps(values).encode())


def read_header(source):
    data = b""
    while not data.endswith(b"\n"):
        byte = os.read(source, 1)
        if not byte or len(data) >= MAX_HEADER:
            raise Refused("header is missing or too long")
        data += byte
    return parse_header(data[:-1])


def copy_input(source, path, size):
    with open(path, "wb") as target:
        while size:
            chunk = os.read(source, min(size, 1 << 20))
            if not chunk:
                raise Refused("input ended early")
            target.write(chunk)
            size -= len(chunk)
        # A disk is made of whole sectors.
        target.write(b"\0" * (-target.tell() % 512))


def supervise(process, source, output, lease):
    """Relay the guest until it stops, its lease ends, or the controller goes away."""
    deadline = time.monotonic() + lease
    relayed = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "lease"
        ready = select.select([source, process.stdout], [], [], remaining)[0]
        if source in ready:
            # Nothing more is expected, so this is a hang-up or a confused controller.
            return "hang-up"
        if process.stdout in ready:
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                return "guest-exit"
            relayed += len(chunk)
            if relayed > MAX_OUTPUT:
                return "output-limit"
            send(output, b"G", chunk)


def run(header, source, output):
    image = IMAGES / f"{header['image']}.qcow2"
    if not image.is_file():
        raise Refused("image is not installed")
    directory = Path(tempfile.mkdtemp(prefix="worker-", dir=WORK))
    try:
        copy_input(source, directory / "input", header["input_bytes"])
        create_disk(image, directory)
        process = subprocess.Popen(
            vm_command(directory, header["memory_mb"]),
            # Kept open: at end of input QEMU would close the guest's report channel.
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        try:
            return supervise(process, source, output, header["lease"])
        finally:
            process.kill()
            process.wait()
            process.stdin.close()
            process.stdout.close()
    finally:
        shutil.rmtree(directory)


def succeeds(action):
    try:
        action()
        return True
    except OSError:
        return False


def connect(family, address):
    with socket.socket(family, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        connection.connect(address)


def digest(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def sees_process(text):
    """Match a process ID, or text in a command line, among the processes visible here."""
    for path in Path("/proc").glob("[0-9]*"):
        try:
            if path.name == text or text.encode() in (path / "cmdline").read_bytes():
                return True
        except OSError:
            continue
    return False


def selftest(header):
    """What an escape from QEMU could reach. Runs with this account's rights, outside the VM."""
    return {
        "uid": os.getuid(),
        "groups": sorted(os.getgroups()),
        "read": [digest(path) for path in header["read"]],
        "write": [succeeds(lambda: Path(path).write_text("selftest")) for path in header["write"]],
        "unix": [succeeds(lambda: connect(socket.AF_UNIX, path)) for path in header["unix"]],
        "tcp": [succeeds(lambda: connect(socket.AF_INET, tuple(at))) for at in header["tcp"]],
        "process": [sees_process(text) for text in header["process"]],
    }


def serve(source, output):
    try:
        header = read_header(source)
        unit = Path("/proc/self/cgroup").read_text().strip().rsplit("/", 1)[-1]
        say(output, unit=unit, uid=os.getuid(), groups=sorted(os.getgroups()))
        if header["mode"] == "selftest":
            say(output, selftest=selftest(header))
            say(output, end="selftest")
            return
        say(output, end=run(header, source, output))
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        try:
            say(output, end="refused", reason=str(error))
        except OSError:
            pass
    except BrokenPipeError, ConnectionResetError:
        pass  # the controller went away; the worker is already stopped


if __name__ == "__main__":
    serve(0, 1)
