"""The package's dependency rules, checked on the source (services/agent/AGENTS.md)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "agent"

# (forbidden module, the only subpackage allowed to import it, or None for nowhere)
RULES = [
    ("agent_evals", None),  # the dependency runs the other way
    ("pydantic_ai", None),  # the runtime loop is ours, not a framework's
    ("opentelemetry.sdk", "observability"),  # runtime and adapters use the API only
    ("anthropic", "models/adapters"),  # no vendor type crosses the port
    ("openai", "models/adapters"),
    # Tools reach portfolio only through the PortfolioClient port, so evals can swap in a fake,
    # and no tool can make a request of its own (.claude/rules/tools.md).
    ("httpx", "clients"),
]


def imported_modules(source: str) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


def violations(path: Path, source: str) -> list[str]:
    relative = path.relative_to(SRC).as_posix()
    found = []
    for module in imported_modules(source):
        for forbidden, allowed_in in RULES:
            if module != forbidden and not module.startswith(forbidden + "."):
                continue
            if allowed_in is not None and relative.startswith(allowed_in + "/"):
                continue
            found.append(f"{relative} imports {module}")
    return found


def test_the_source_tree_is_where_the_test_looks():
    assert (SRC / "runtime" / "runner.py").is_file()


def test_no_module_breaks_the_dependency_rules():
    found = [
        problem
        for path in sorted(SRC.rglob("*.py"))
        for problem in violations(path, path.read_text())
    ]

    assert found == []


@pytest.mark.parametrize(
    ("where", "source"),
    [
        ("runtime/x.py", "import agent_evals"),
        ("runtime/x.py", "from pydantic_ai import Agent"),
        ("runtime/x.py", "from opentelemetry.sdk.trace import TracerProvider"),
        ("models/x.py", "import anthropic"),
        ("tools/x.py", "from openai.types import Completion"),
        ("tools/x.py", "import httpx"),
    ],
)
def test_the_check_catches_a_forbidden_import(where, source):
    assert violations(SRC / where, source)


@pytest.mark.parametrize(
    ("where", "source"),
    [
        ("observability/setup.py", "from opentelemetry.sdk.trace import TracerProvider"),
        ("models/adapters/anthropic.py", "import anthropic"),
        ("runtime/x.py", "from opentelemetry import trace"),
        ("runtime/x.py", "import anthropicish"),
        ("clients/http.py", "import httpx"),
    ],
)
def test_the_check_allows_permitted_imports(where, source):
    assert violations(SRC / where, source) == []


# What context/ may take from tools/ (services/agent/AGENTS.md): the ToolResult value types and
# the labelling of untrusted paths, which is part of ToolResult's contract. Never a tool, the
# registry or the size cap's machinery.
CONTEXT_MAY_IMPORT_FROM_TOOLS = {"ToolResult", "ToolStatus", "labelled_content"}


def tools_names_imported(source: str) -> set[tuple[str, str]]:
    found = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.startswith("agent.tools")
        ):
            found.update((node.module, alias.name) for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(
                (alias.name, "*") for alias in node.names if alias.name.startswith("agent.tools")
            )
    return found


def test_context_takes_only_the_tool_result_types_from_tools():
    found = [
        f"{path.relative_to(SRC).as_posix()} imports {module}.{name}"
        for path in sorted((SRC / "context").rglob("*.py"))
        for module, name in tools_names_imported(path.read_text())
        if module != "agent.tools.base" or name not in CONTEXT_MAY_IMPORT_FROM_TOOLS
    ]

    assert found == []
