"""The tool registry. Registration enforces the argument rules, so no tool can break them."""

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from agent.models.types import ToolSpec
from agent.tools.base import Tool

_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")

# Field names, normalized to lowercase letters and digits, that would let the model say whose data
# to read. Identity comes only from `ToolContext` (.claude/rules/tools.md).
_IDENTITY_NAMES = frozenset(
    {
        "user",
        "users",
        "sub",
        "subject",
        "session",
        "sessionid",
        "cookie",
        "bearer",
        "authorization",
        "jwt",
        "apikey",
        "password",
        "secret",
        "credentials",
    }
)
_IDENTITY_FRAGMENTS = ("userid", "owner", "token")


class ToolRegistrationError(ValueError):
    pass


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if not _NAME.fullmatch(tool.name):
            raise ToolRegistrationError(
                f"tool name {tool.name!r} must be a lowercase identifier of at most 64 characters"
            )
        if tool.name in self._tools:
            raise ToolRegistrationError(f"tool {tool.name!r} is already registered")
        _check_schema(tool.name, tool.input_model.model_json_schema())
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def specs_for(self, names: Iterable[str]) -> tuple[ToolSpec, ...]:
        return tuple(self._spec(self._tools[name]) for name in names)

    @staticmethod
    def _spec(tool: Tool) -> ToolSpec:
        return ToolSpec(
            name=tool.name,
            description=tool.description,
            input_schema=tool.input_model.model_json_schema(),
        )


def _check_schema(tool_name: str, schema: Mapping[str, Any]) -> None:
    for obj in _object_schemas(schema):
        if obj.get("additionalProperties") is not False:
            raise ToolRegistrationError(
                f"tool {tool_name!r}: every input model must set extra='forbid'"
            )
        for prop in obj["properties"]:
            if _is_identity(prop):
                raise ToolRegistrationError(
                    f"tool {tool_name!r}: argument {prop!r} looks like an identity field; "
                    "identity comes only from ToolContext"
                )


def _object_schemas(node: Any) -> Iterator[Mapping[str, Any]]:
    """Every sub-schema that declares named properties, nested models in `$defs` included."""
    if isinstance(node, Mapping):
        if isinstance(node.get("properties"), Mapping):
            yield node
        for value in node.values():
            yield from _object_schemas(value)
    elif isinstance(node, list):
        for value in node:
            yield from _object_schemas(value)


def _is_identity(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return normalized in _IDENTITY_NAMES or any(f in normalized for f in _IDENTITY_FRAGMENTS)
