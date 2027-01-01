"""Shared lifecycle entry point for agents and human developers."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from runtime import Runtime, execute
from state import Checkout, Registry, WorktreeError, allocate, block_ports, git, lock


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("path", type=Path)
    create.add_argument("branch")
    create.add_argument("base", nargs="?", default="HEAD")
    for name in ("status", "doctor", "url"):
        commands.add_parser(name).add_argument("--json", action="store_true")
    for name in ("setup", "stop", "test-e2e", "session"):
        commands.add_parser(name)
    commands.add_parser("screenshot").add_argument("--path", default="/settings/pedro")
    start = commands.add_parser("start")
    for option in ("ingestion", "graph", "live-provider", "reallocate-ports"):
        start.add_argument(f"--{option}", action="store_true")
    commands.add_parser("test").add_argument("suite", choices=["unit", "integration"])
    for name in ("reset", "cleanup", "remove"):
        command = commands.add_parser(name)
        if name == "remove":
            command.add_argument("path", type=Path)
        command.add_argument("--confirm", required=True)
    commands.add_parser("prune").add_argument("--apply", action="store_true")
    commands.add_parser("claude-create")
    commands.add_parser("claude-remove")
    return cli


def report(info, as_json=False):
    if as_json:
        print(json.dumps(info))
    else:
        for key, value in info.items():
            print(f"{key}: {value}")


def remove_checkout(checkout):
    # Include ignored files. Only generated tool directories are allowed to remain.
    ignored = git(
        "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", cwd=checkout.root
    ).splitlines()
    allowed = {".venv/", ".pytest_cache/", ".testmondata", ".testmondata-shm", ".testmondata-wal"}
    for name in ignored:
        path = checkout.root / name
        if name not in allowed and path.name != "__pycache__":
            raise WorktreeError("Ignored files remain. Inspect and preserve them before removal")
        if path.is_symlink() or (
            path.is_dir()
            and any(
                child.name == ".env" or child.name.startswith(".env.") or child.name == "secrets"
                for child in path.rglob("*")
            )
        ):
            raise WorktreeError("Protected configuration found in generated directories")
    tracked = git("ls-files", cwd=checkout.root).splitlines()
    if any(
        Path(name).name == ".env"
        or (Path(name).name.startswith(".env.") and not Path(name).name.endswith(".example"))
        or "secrets" in Path(name).parts
        for name in tracked
    ):
        raise WorktreeError("Protected configuration is tracked in this checkout")
    if git("status", "--porcelain", "--untracked-files=all", cwd=checkout.root):
        raise WorktreeError("Commit or move local changes before removal")
    head = git("rev-parse", "HEAD", cwd=checkout.root)
    if not git(
        "for-each-ref",
        "--contains",
        head,
        "refs/heads",
        "refs/remotes",
        "refs/tags",
        cwd=checkout.root,
    ):
        raise WorktreeError("Create a branch or tag for this detached commit before removal")
    # Git's ordinary remove accepts ignored files. Avoid --force entirely.
    git("worktree", "remove", "--", str(checkout.root), cwd=checkout.common)


def start_options(entry):
    """The options of the last successful start, so a restart doesn't silently drop them."""
    return {
        "ingestion": entry.get("ingestion", False),
        "live": entry.get("live_provider", False),
        "graph": entry.get("graph", False),
    }


def restart(runtime, entry):
    options = start_options(entry)
    print(
        f"Starting with ingestion={'on' if options['ingestion'] else 'off'}, "
        f"graph={'on' if options['graph'] else 'off'}, "
        f"live provider={'on' if options['live'] else 'off'} (as last started)"
    )
    runtime.start(**options)


def cleanup(runtime, registry, release=True):
    runtime.down(test=True, purge=True)
    runtime.down(purge=True)
    if release:
        with registry.transaction(write=True) as entries:
            entries.pop(runtime.identity)


def prune(registry, apply):
    common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    with registry.transaction() as entries:
        candidates = [
            (identity, entry)
            for identity, entry in entries.items()
            if entry["common"] == str(common)
            and not (Path(entry["admin"]) / "gitdir").exists()
            and not Path(entry["root"]).exists()
        ]
    for identity, entry in candidates:
        print(f"{identity} {entry['root']}")
        if apply:
            with lock(registry.directory / (identity + ".lock")):
                if Path(entry["admin"]).exists() or Path(entry["root"]).exists():
                    raise WorktreeError("Worktree path reappeared during cleanup")
                runtime = Runtime(registry, identity, entry)
                runtime.purge_orphan()
                with registry.transaction(write=True) as entries:
                    entries.pop(identity, None)


def run(args):
    command = args.command
    if command == "session":
        try:
            checkout = Checkout()
        except WorktreeError, subprocess.CalledProcessError:
            return
        if checkout.identity() is None:
            print("Initialize this linked checkout with ./scripts/worktree setup.")
        return
    registry = Registry()
    if command == "prune":
        prune(registry, args.apply)
        return
    if command == "claude-create":
        event = json.load(sys.stdin)
        name = event["name"]
        if not isinstance(name, str) or not name or Path(name).name != name or name in {".", ".."}:
            raise WorktreeError("Invalid Claude worktree name")
        root = Path(git("rev-parse", "--show-toplevel", cwd=event["cwd"]))
        args.path = root / ".claude/worktrees" / name
        args.branch = "worktree-" + name
        args.base = "HEAD"
        command = "create"
    if command == "claude-remove":
        args.path = Path(json.load(sys.stdin)["worktree_path"])
        command = "remove"
    if command == "create":
        base = git("rev-parse", "--verify", "--end-of-options", args.base + "^{commit}")
        path = args.path.resolve()
        git("worktree", "add", "-b", args.branch, "--", str(path), base)
        checkout = Checkout(path)
        command = "setup"
    else:
        checkout = Checkout(args.path if command == "remove" else None)
        if command == "remove" and args.path.resolve() != checkout.root:
            raise WorktreeError("Pass the exact linked worktree root to remove")
    if command in {"setup", "start"}:
        identity = checkout.register(registry)
    else:
        identity = checkout.identity()
    if identity is None or registry.get(identity) is None:
        if command in {"status", "doctor"}:
            report({"state": "unregistered", "root": str(checkout.root)}, args.json)
            return
        raise WorktreeError("Run ./scripts/worktree setup first")

    with lock(registry.directory / (identity + ".lock")):
        entry = registry.get(identity)
        if entry is None or entry["admin"] != str(checkout.admin):
            raise WorktreeError("Worktree registration changed. Run setup again")
        runtime = Runtime(registry, identity, entry | {"root": str(checkout.root)})
        if command == "setup":
            runtime.setup(hook=args.command == "claude-create")
            if args.command == "claude-create":
                print(checkout.root)
            else:
                report({"id": identity, "root": str(checkout.root)})
        elif command in {"status", "doctor", "url"}:
            try:
                runtime.ready()
                ready = True
            except WorktreeError, OSError:
                ready = False
            if command == "url":
                if not ready:
                    raise WorktreeError("Web is not ready. Run ./scripts/worktree start")
                if args.json:
                    report({"url": runtime.web_url}, True)
                else:
                    print(runtime.web_url)
                return
            info = {
                "id": identity,
                "state": "ready" if ready else "allocated",
                "web_port": runtime.port,
                "url": runtime.web_url if ready else None,
                "test_ports": block_ports(runtime.port)[1:],
                "artifacts": str(runtime.artifacts),
            }
            if command == "doctor":
                info["checks"] = runtime.diagnostics()
            report(info, args.json)
        elif command == "start":
            if args.reallocate_ports:
                runtime.down(test=True, purge=True)
                runtime.down()
                with registry.transaction(write=True) as entries:
                    entries[identity]["port"] = allocate(
                        identity, {item["port"] for item in entries.values()}
                    )
                    runtime = Runtime(
                        registry, identity, entries[identity] | {"root": str(checkout.root)}
                    )
            runtime.setup()
            runtime.start(ingestion=args.ingestion, live=args.live_provider, graph=args.graph)
            with registry.transaction(write=True) as entries:
                entries[identity] |= {
                    "ingestion": args.ingestion,
                    "live_provider": args.live_provider,
                    "graph": args.graph,
                }
            print(runtime.web_url)
        elif command == "stop":
            runtime.down()
        elif command == "test":
            runtime.pytest(integration=args.suite == "integration")
        elif command in {"test-e2e", "screenshot"}:
            try:
                runtime.ready()
            except WorktreeError:
                runtime.setup()
                restart(runtime, entry)
            execute(
                [
                    str(runtime.venv() / "bin/python"),
                    str(Path(__file__).with_name("browser.py")),
                    runtime.web_url,
                    str(runtime.artifacts),
                    command,
                    *([] if command == "test-e2e" else ["--path", args.path]),
                ],
                cwd=runtime.root,
            )
        else:
            if args.command != "claude-remove" and args.confirm != identity:
                raise WorktreeError("Confirmation must match this worktree identity")
            if command == "reset":
                runtime.run("config", "--quiet", live=start_options(entry)["live"])
                runtime.down(purge=True)
                restart(runtime, entry)
            elif command == "remove":
                remove_checkout(checkout)
                runtime.purge_orphan()
                with registry.transaction(write=True) as entries:
                    entries.pop(identity)
            else:
                cleanup(runtime, registry)


def main():
    try:
        run(parser().parse_args())
    except subprocess.CalledProcessError as error:
        print(f"worktree: Git failed during {error.cmd[1]}", file=sys.stderr)
        return 1
    except (WorktreeError, OSError, ValueError, KeyError) as error:
        print(f"worktree: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
