from datetime import date
from uuid import uuid4

import pytest
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size
from agent.tools.registry import ToolRegistrationError, ToolRegistry
from pydantic import BaseModel, ConfigDict, SecretStr


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DateRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date | None = None
    end: date | None = None


class Tool:
    def __init__(self, name="get_performance", input_model=DateRange, kind=ToolKind.READ):
        self.name = name
        self.description = "How has it done?"
        self.kind = kind
        self.input_model = input_model

    async def run(self, ctx, args):
        return ToolResult(content={})


def test_specs_carry_the_schema_generated_from_the_input_model():
    registry = ToolRegistry([Tool()])

    (spec,) = registry.specs_for(["get_performance"])

    assert spec.name == "get_performance"
    assert spec.description == "How has it done?"
    assert spec.input_schema == DateRange.model_json_schema()
    assert spec.input_schema["additionalProperties"] is False


def test_specs_keep_the_order_asked_for():
    registry = ToolRegistry([Tool("get_a", NoArgs), Tool("get_b", NoArgs)])

    assert [s.name for s in registry.specs_for(["get_b", "get_a"])] == ["get_b", "get_a"]


def test_specs_for_an_unregistered_name_fail():
    with pytest.raises(KeyError):
        ToolRegistry().specs_for(["get_nothing"])


def test_get_returns_none_for_an_unregistered_name():
    assert ToolRegistry().get("get_nothing") is None


def test_a_name_can_be_registered_only_once():
    registry = ToolRegistry([Tool()])

    with pytest.raises(ToolRegistrationError, match="already registered"):
        registry.register(Tool())


@pytest.mark.parametrize("name", ["", "Get_Risk", "get risk", "1tool", "a" * 65])
def test_a_name_must_be_a_lowercase_identifier(name):
    with pytest.raises(ToolRegistrationError, match="name"):
        ToolRegistry([Tool(name, NoArgs)])


def test_an_input_model_must_forbid_extra_fields():
    class Loose(BaseModel):
        start: date | None = None

    with pytest.raises(ToolRegistrationError, match="extra"):
        ToolRegistry([Tool(input_model=Loose)])


@pytest.mark.parametrize("field", ["user_id", "owner", "token", "Account_Owner", "accessToken"])
def test_an_input_model_must_not_have_an_identity_field(field):
    model = type(
        "Bad",
        (BaseModel,),
        {"__annotations__": {field: str | None}, field: None, "model_config": NoArgs.model_config},
    )

    with pytest.raises(ToolRegistrationError, match="identity"):
        ToolRegistry([Tool(input_model=model)])


def test_an_identity_field_in_a_nested_model_is_rejected_too():
    class Filter(BaseModel):
        model_config = ConfigDict(extra="forbid")
        user_id: str | None = None

    class Outer(BaseModel):
        model_config = ConfigDict(extra="forbid")
        filter: Filter | None = None

    with pytest.raises(ToolRegistrationError, match="identity"):
        ToolRegistry([Tool(input_model=Outer)])


def test_a_nested_model_must_forbid_extra_fields_too():
    class Loose(BaseModel):
        window: str | None = None

    class Outer(BaseModel):
        model_config = ConfigDict(extra="forbid")
        options: Loose | None = None

    with pytest.raises(ToolRegistrationError, match="extra"):
        ToolRegistry([Tool(input_model=Outer)])


def test_tool_context_never_shows_the_token():
    ctx = ToolContext(user_id=uuid4(), token=SecretStr("header.payload.signature"))

    assert "header.payload.signature" not in repr(ctx)
    assert "header.payload.signature" not in str(ctx)
    assert ctx.token.get_secret_value() == "header.payload.signature"


def test_a_failure_result_is_not_ok_and_says_why():
    result = ToolResult.failure("timeout", "The tool did not answer in time.")

    assert not result.ok
    assert result.error == "timeout"
    assert result.content == {"error": "timeout", "message": "The tool did not answer in time."}


def test_serialized_size_counts_utf8_bytes():
    assert serialized_size({"a": "é"}) == len('{"a":"é"}'.encode())


def test_the_result_cap_is_16_kib():
    assert RESULT_CAP_BYTES == 16 * 1024
