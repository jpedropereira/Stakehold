"""Build the benchmark workers' VM image, with every dependency already inside.

    uv run --no-project --python 3.14 scripts/benchmark/image.py build

This is the only VM with a network, and it runs only the setup script beside this file. It
receives each card's lockfile and package metadata, never its source: a later card's source would
show the fix to an earlier one.
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
from pathlib import Path

if __package__:
    from . import boundary, guest_agent
    from .cards import load_cards
    from .worker import IMAGES, add_bytes
else:
    import boundary
    import guest_agent
    from cards import load_cards
    from worker import IMAGES, add_bytes

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
UV_VERSION = "0.12.4"
UV_SHA256 = (
    "c8c60f47e6f88d18dbf6f33d7279fb1fbf7ae76631768152cf5578c3d65729b4"  # pragma: allowlist secret
)
DISK = "12G"
FREE_BYTES = 8 * 1024**3
TIMEOUT = 1500

BOOTSTRAP = b'''"""Run the agent that came with this worker's input."""
import tarfile

with tarfile.open("/dev/disk/by-id/virtio-bench-input", mode="r|") as archive:
    first = archive.next()
    assert first.name == "agent.py"
    code = archive.extractfile(first).read()
exec(compile(code, "agent.py", "exec"), {"__name__": "__main__"})
'''
SERVICE = b"""[Unit]
Description=Benchmark agent
After=multi-user.target
FailureAction=poweroff-immediate

[Service]
ExecStart=/usr/bin/python3 -I /opt/bench/bootstrap.py

[Install]
WantedBy=graphical.target
"""
USER_DATA = {
    "runcmd": [
        [
            "bash",
            "-c",
            "mkdir -p /root/build; tar -xf /dev/disk/by-id/virtio-build-input -C /root/build;"
            " if bash /root/build/setup.sh >/dev/virtio-ports/log 2>&1;"
            " then { cat /root/versions; echo BUILD-OK; } >/dev/virtio-ports/build;"
            " else echo BUILD-FAILED >/dev/virtio-ports/build; fi;"
            " rm -f /root/versions; sync; poweroff",
        ]
    ]
}


def show(revision, path):
    return subprocess.check_output(["git", "-C", str(ROOT), "show", f"{revision}:{path}"])


def project_files(parent):
    """A card's lock and package metadata, with empty packages in place of its source."""
    listed = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", parent], text=True
    ).splitlines()
    for path in ("pyproject.toml", "uv.lock", ".python-version"):
        yield path, show(parent, path)
    for path in listed:
        if re.fullmatch(r"services/[^/]+/pyproject\.toml", path):
            data = show(parent, path)
            project = tomllib.loads(data.decode())["project"]
            folder = path.rsplit("/", 1)[0]
            yield path, data
            yield f"{folder}/src/{project['name'].replace('-', '_')}/__init__.py", b""
            if isinstance(project.get("readme"), str):
                yield f"{folder}/{project['readme']}", b""


def build_input():
    target = io.BytesIO()
    packages = set()
    with tarfile.open(fileobj=target, mode="w") as archive:
        for name, card in load_cards().items():
            for path, data in project_files(card["parent"]):
                add_bytes(archive, f"locks/{name}/{path}", data)
                if path.startswith("services/") and path.endswith("pyproject.toml"):
                    packages.add(tomllib.loads(data.decode())["project"]["name"])
        settings = {
            "UV_URL": "https://github.com/astral-sh/uv/releases/download/"
            f"{UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz",
            "UV_SHA256": UV_SHA256,
            "WORKSPACE_PACKAGES": " ".join(sorted(packages)),
        }
        databases = [
            f"{name} {user} {database} {password}\n"
            for name, (_, user, database, password) in guest_agent.DATABASES.items()
        ]
        for name, data in {
            "settings": "".join(f'{key}="{value}"\n' for key, value in settings.items()).encode(),
            "databases": "".join(databases).encode(),
            "bootstrap.py": BOOTSTRAP,
            "bench-agent.service": SERVICE,
            "setup.sh": (HERE / "image_setup.sh").read_bytes(),
        }.items():
            add_bytes(archive, name, data)
    return target.getvalue()


def build_command(directory):
    return [
        "qemu-system-x86_64",
        *("-machine", "q35,accel=kvm", "-cpu", "host,-vmx,-svm", "-smp", "8", "-m", "4096"),
        *("-nodefaults", "-no-user-config", "-no-reboot", "-display", "none", "-vga", "std"),
        *("-monitor", "none", "-serial", "none"),
        *("-nic", "user,model=virtio-net-pci"),
        *("-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny"),
        *("-drive", f"file={directory}/disk.qcow2,if=none,id=disk,format=qcow2,discard=unmap"),
        *("-device", "virtio-blk-pci,drive=disk,bootindex=1"),
        *("-drive", f"file={directory}/seed.img,if=virtio,format=raw,readonly=on"),
        *("-drive", f"file={directory}/input,if=none,id=input,format=raw,readonly=on"),
        *("-device", "virtio-blk-pci,drive=input,serial=build-input"),
        *("-device", "virtio-serial-pci", "-chardev", "stdio,id=build,signal=off"),
        *("-device", "virtserialport,chardev=build,name=build"),
        # Not the serial console: the login prompt would take it from the setup script.
        *("-chardev", f"file,id=log,path={directory}/build.log"),
        *("-device", "virtserialport,chardev=log,name=log"),
    ]


def sha256(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def run_build(directory):
    """Run the setup in a VM and return the versions it reports."""
    with subprocess.Popen(
        build_command(directory), stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as process:
        try:
            deadline = time.monotonic() + TIMEOUT
            data, _ = boundary.read_until(process.stdout.fileno(), b"BUILD-", deadline)
            if not data.endswith(b"\n"):
                data += boundary.read_until(process.stdout.fileno(), b"\n", deadline)[0]
            if b"BUILD-OK" in data:
                process.wait(timeout=120)
        finally:
            process.kill()
    if b"BUILD-OK" not in data:
        raise boundary.BoundaryError(f"The setup failed. See {directory}/build.log")
    lines = data.decode().split("BUILD-OK")[0].split()
    return dict(line.split("=", 1) for line in lines)


def build(images):
    began = time.monotonic()
    if not images.is_dir():
        raise boundary.BoundaryError(f"{images} is missing. Run host/install.sh first")
    if shutil.disk_usage(images).free < FREE_BYTES:
        raise boundary.BoundaryError("Less than 8 GB free; not building an image")
    boundary.fetch(["vm"])
    base = boundary.vm_image()
    if boundary.sha512(base) != boundary.VM_IMAGE_SHA512:
        raise boundary.BoundaryError("The Debian image does not match its pinned checksum")
    directory = boundary.CACHE / "build"
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True, mode=0o700)
    boundary.execute(
        ["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(base)]
        + [str(directory / "disk.qcow2"), DISK]
    )
    data = build_input()
    (directory / "input").write_bytes(data + b"\0" * (-len(data) % 512))
    (directory / "user-data").write_text("#cloud-config\n" + json.dumps(USER_DATA))
    boundary.execute(["cloud-localds", str(directory / "seed.img"), str(directory / "user-data")])
    print("image: installing dependencies in a build VM", flush=True)
    versions = run_build(directory)
    print(f"image: packing after {time.monotonic() - began:.0f}s", flush=True)
    packed = images / "building.partial"
    try:
        boundary.execute(
            ["qemu-img", "convert", "-O", "qcow2", str(directory / "disk.qcow2"), str(packed)]
        )
        checksum = sha256(packed)
        packed.chmod(0o644)
        packed.rename(images / f"{checksum}.qcow2")
    finally:
        packed.unlink(missing_ok=True)
    size = (images / f"{checksum}.qcow2").stat().st_size
    manifest = {
        "image_sha256": checksum,
        "bytes": size,
        "base_sha512": boundary.VM_IMAGE_SHA512,
        "versions": versions,
        "locks": {name: card["lock_sha256"] for name, card in load_cards().items()},
    }
    partial = images / "manifest.partial"
    partial.write_text(json.dumps(manifest, indent=2) + "\n")
    os.replace(partial, images / "manifest.json")
    shutil.rmtree(directory)
    for old in images.glob("*.qcow2"):
        if old.stem != checksum:
            old.unlink()
    print(f"image: done in {time.monotonic() - began:.0f}s, {size / 1024**3:.1f} GB, {checksum}")


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["build"])
    parser.add_argument("--images", type=Path, default=IMAGES)
    args = parser.parse_args(arguments)
    try:
        build(args.images)
    except (boundary.BoundaryError, subprocess.SubprocessError, OSError) as error:
        print(f"image: failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
