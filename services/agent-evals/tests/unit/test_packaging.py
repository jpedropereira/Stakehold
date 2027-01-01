"""The harness stays out of the service images (docs/architecture.md, "Packaging").

Every image runs a plain `uv sync --frozen`, which installs the root project's dependencies and
the default `dev` group. This walks `uv.lock` from exactly those roots, so a change that pulls
`agent-evals` back into the default install, directly or through another package, fails here
rather than in a 200 MB image.
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HARNESS = {"agent-evals", "pydantic-evals", "pydantic-ai-slim"}


def lock_packages() -> dict[str, list[dict]]:
    """Package name -> its lock entries (a name can have one entry per resolution fork)."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    packages: dict[str, list[dict]] = {}
    for package in lock["package"]:
        packages.setdefault(package["name"], []).append(package)
    return packages


def closure(packages: dict[str, list[dict]], roots: list[dict]) -> set[str]:
    """Every package reachable from `roots`, following the extras each edge asks for."""
    seen: set[str] = set()
    pending = list(roots)
    while pending:
        dep = pending.pop()
        name = dep["name"]
        extras = dep.get("extra", [])
        key = f"{name}[{','.join(sorted(extras))}]"
        if key in seen:
            continue
        seen.add(key)
        for entry in packages.get(name, []):
            pending.extend(entry.get("dependencies", []))
            for extra in extras:
                pending.extend(entry.get("optional-dependencies", {}).get(extra, []))
    return {key.split("[")[0] for key in seen}


def root_entry(packages: dict[str, list[dict]]) -> dict:
    (entry,) = packages["stakehold"]
    return entry


def test_the_default_install_does_not_reach_the_harness():
    packages = lock_packages()
    root = root_entry(packages)
    default = root["dependencies"] + root["dev-dependencies"]["dev"]

    assert closure(packages, default) & HARNESS == set()


def test_the_evals_extra_does_reach_the_harness():
    # Without this, the test above would pass just as well if the harness weren't locked at all.
    packages = lock_packages()
    root = root_entry(packages)

    assert HARNESS <= closure(packages, root["optional-dependencies"]["evals"])


def test_the_root_project_declares_agent_evals_only_as_the_evals_extra():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]

    assert "agent-evals" not in project["dependencies"]
    assert project["optional-dependencies"]["evals"] == ["agent-evals"]
