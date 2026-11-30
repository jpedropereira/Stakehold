"""`ToolResult.untrusted_paths`: the syntax a tool uses to name its untrusted fields, and how the
assembler labels the values those paths reach."""

import json

import pytest
from agent.context.blocks import tool_result_block
from agent.context.types import ToolOutcome
from agent.tools.base import ToolResult, ToolStatus

KNOWN = ("get_holdings",)


def render(content, *paths):
    outcome = ToolOutcome(
        name="get_holdings",
        call_id="c1",
        status=ToolStatus.OK,
        result=ToolResult(content=content, untrusted_paths=paths),
    )
    return json.loads(tool_result_block(outcome, KNOWN))["content"]


def field(path, value):
    return {"untrusted": f"tool:get_holdings:{path}", "value": value}


@pytest.mark.parametrize(
    "path", ["note", "a.b", "holdings[].account_label", "tags[]", "a[].b[].c", "_x.y_1"]
)
def test_a_well_formed_path_is_accepted(path):
    ToolResult(content={}, untrusted_paths=(path,))


@pytest.mark.parametrize(
    "path",
    ["", ".a", "a.", "a..b", "a[0].b", "a[]b", "a.[]", "[]", "a b", "a-b", "a/b", "a[].", "1a"],
)
def test_a_malformed_path_is_refused_when_the_result_is_built(path):
    with pytest.raises(ValueError, match="untrusted path"):
        ToolResult(content={}, untrusted_paths=(path,))


def test_a_top_level_field_is_wrapped_with_its_provenance():
    assert render({"note": "hi", "total": 3}, "note") == {
        "note": field("note", "hi"),
        "total": 3,
    }


def test_each_element_of_a_list_is_wrapped():
    content = {
        "holdings": [
            {"ticker": "AAA", "account_label": "ISA"},
            {"ticker": "BBB", "account_label": "Pension"},
        ]
    }

    assert render(content, "holdings[].account_label") == {
        "holdings": [
            {"ticker": "AAA", "account_label": field("holdings[].account_label", "ISA")},
            {"ticker": "BBB", "account_label": field("holdings[].account_label", "Pension")},
        ]
    }


def test_a_list_of_strings_is_wrapped_item_by_item():
    assert render({"tags": ["x", "y"]}, "tags[]") == {
        "tags": [field("tags[]", "x"), field("tags[]", "y")]
    }


def test_a_path_that_matches_nothing_leaves_the_content_alone():
    content = {"holdings": [], "excluded": None}

    assert render(content, "holdings[].account_label", "missing", "excluded[].reason") == content


def test_a_path_that_reaches_a_non_string_wraps_the_value_as_it_is():
    assert render({"meta": {"n": 2}, "count": 4}, "meta", "count") == {
        "meta": field("meta", {"n": 2}),
        "count": field("count", 4),
    }


def test_a_path_through_a_value_of_the_wrong_shape_is_ignored():
    content = {"holdings": "not a list", "a": [1, 2]}

    assert render(content, "holdings[].account_label", "a.b") == content


def test_labelling_never_changes_the_tools_own_content():
    content = {"holdings": [{"account_label": "ISA"}]}

    render(content, "holdings[].account_label")

    assert content == {"holdings": [{"account_label": "ISA"}]}
