"""Private host-local registry for linked worktree installations."""

import fcntl
import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path


class WorktreeError(Exception):
    pass


def git(*args, cwd=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.check_output(
        ["git", *args], cwd=cwd, env=env, text=True, stderr=subprocess.DEVNULL
    ).strip()


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
    ):
        raise WorktreeError(f"Expected a private directory at {path}")
    return path


def private_read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:
        metadata = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise WorktreeError(f"Expected a private file at {path}")
        return handle.read()


def atomic_write(path, data):
    fd, filename = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


@contextmanager
def lock(path):
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "r+") as handle:
        metadata = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise WorktreeError(f"Expected a private lock at {path}")
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def port_free(port):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def graph_port(base):
    """The host port of a block's test Neo4j. It has its own range because a block's four ports
    were already taken, and widening blocks would have moved every registered worktree.
    The root conftest.py does the same sum from STAKEHOLD_TEST_PORT_BASE; keep them in step."""
    return 28000 + (base - 24000) // 4


def block_ports(base):
    """Every port a worktree owns: web, the three test Postgres servers, and the test Neo4j."""
    return [*range(base, base + 4), graph_port(base)]


def allocate(identity, used):
    for offset in range(1000):
        base = 24000 + 4 * ((int(identity, 16) + offset) % 1000)
        if base not in used and all(map(port_free, block_ports(base))):
            return base
    raise WorktreeError("No available worktree port block in 24000–28999")


class Registry:
    def __init__(self):
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        self.directory = private_directory(state_home / "stakehold-worktrees")
        self.file = self.directory / "registry.json"

    @contextmanager
    def transaction(self, *, write=False):
        with lock(self.directory / "registry.lock"):
            entries = json.loads(private_read(self.file)) if self.file.exists() else {}
            yield entries
            if write:
                atomic_write(self.file, json.dumps(entries, indent=2) + "\n")

    def get(self, identity):
        with self.transaction() as entries:
            return entries.get(identity)


class Checkout:
    def __init__(self, path=None):
        self.root = Path(git("rev-parse", "--show-toplevel", cwd=path)).resolve()
        self.common = Path(
            git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=self.root)
        ).resolve()
        self.admin = Path(git("rev-parse", "--absolute-git-dir", cwd=self.root)).resolve()
        if self.admin == self.common:
            raise WorktreeError("Refusing to manage the primary checkout")
        if self.admin.parent != self.common / "worktrees":
            raise WorktreeError("Expected a Git linked worktree")
        self.marker = self.admin / "stakehold-worktree-id"

    def identity(self, create=False):
        try:
            identity = private_read(self.marker).strip()
        except FileNotFoundError:
            if not create:
                return None
            identity = uuid.uuid4().hex
            atomic_write(self.marker, identity + "\n")
        if not re.fullmatch(r"[a-f0-9]{32}", identity):
            raise WorktreeError("Invalid worktree identity")
        return identity

    def register(self, registry):
        with registry.transaction(write=True) as entries:
            identity = self.identity(create=True)
            existing = entries.get(identity)
            if existing and existing["admin"] != str(self.admin):
                raise WorktreeError("Worktree identity already belongs to another Git directory")
            if existing is None:
                existing = {
                    "port": allocate(identity, {entry["port"] for entry in entries.values()})
                }
            entries[identity] = existing | {
                "root": str(self.root),
                "common": str(self.common),
                "admin": str(self.admin),
            }
        return identity
