"""Turning the runner's `Step`s into the messages a run stores (docs/schema.md, "The `tool_result`
block" and "The `reasoning` block")."""

from agent.context.types import Step, ToolOutcome
from agent.conversations.transcript import step_messages
from agent.models.types import (
    Message,
    ReasoningBlock,
    Role,
    TextBlock,
    ToolCall,
    ToolCallBlock,
    ToolResultBlock,
)
from agent.tools.base import ToolResult, ToolStatus
from agent.tools.limits import serialized

PERFORMANCE = ToolResult(
    content={"period": "1y", "return": "0.071", "accounts": [{"account_label": "Main ISA"}]},
    data={"grader": "only"},
    untrusted_paths=("accounts[].account_label",),
    truncated=True,
)


def _step(outcomes, *, assistant_content=None):
    calls = tuple(ToolCall(o.call_id, o.name, {}) for o in outcomes if o.call_id)
    if assistant_content is None:
        assistant_content = (
            ReasoningBlock("anthropic", {"type": "thinking", "signature": "sig"}),
            TextBlock("Checking."),
            *(ToolCallBlock(c.id, c.name, c.args) for c in calls),
        )
    return Step("Checking.", calls, tuple(outcomes), assistant_content)


def test_the_assistant_message_is_exactly_what_the_model_produced():
    step = _step([ToolOutcome("get_performance", "call_1", ToolStatus.OK, PERFORMANCE)])

    assistant, _ = step_messages(step)

    assert assistant == Message(Role.ASSISTANT, step.assistant_content)


def test_a_tool_result_stores_the_tools_own_content_never_the_envelope():
    step = _step([ToolOutcome("get_performance", "call_1", ToolStatus.OK, PERFORMANCE)])

    _, results = step_messages(step)

    assert results == Message(
        Role.USER,
        (
            ToolResultBlock(
                call_id="call_1",
                content=serialized(PERFORMANCE.content),
                is_error=False,
                untrusted_paths=("accounts[].account_label",),
                truncated=True,
            ),
        ),
    )
    # Nothing the assembler adds when it renders the result for the model.
    assert "untrusted" not in results.content[0].content
    assert "grader" not in results.content[0].content


def test_a_failed_or_refused_tool_is_stored_as_an_error():
    failed = ToolResult.failure("upstream_unavailable", "portfolio did not answer")
    refused = ToolResult.failure("not_allowed", "That tool isn't available.")
    step = _step(
        [
            ToolOutcome("get_risk", "call_1", ToolStatus.ERROR, failed),
            ToolOutcome("get_holdings", "call_2", ToolStatus.REFUSED, refused),
        ]
    )

    _, results = step_messages(step)

    assert [b.is_error for b in results.content] == [True, True]
    assert results.content[0].content == serialized(failed.content)


def test_results_keep_the_order_the_calls_were_made_in():
    step = _step(
        [
            ToolOutcome("get_risk", "call_b", ToolStatus.OK, ToolResult(content={"r": 1})),
            ToolOutcome("get_performance", "call_a", ToolStatus.OK, PERFORMANCE),
        ]
    )

    _, results = step_messages(step)

    assert [b.call_id for b in results.content] == ["call_b", "call_a"]


def test_preloaded_outcomes_are_not_stored():
    step = _step(
        [
            ToolOutcome(
                "get_holdings", None, ToolStatus.OK, ToolResult(content={"h": []}), preloaded=True
            ),
            ToolOutcome("get_performance", "call_1", ToolStatus.OK, PERFORMANCE),
        ]
    )

    _, results = step_messages(step)

    assert [b.call_id for b in results.content] == ["call_1"]


def test_a_step_without_tool_results_stores_only_the_assistant_message():
    step = _step([])

    assert step_messages(step) == (Message(Role.ASSISTANT, step.assistant_content),)


def test_a_step_without_its_produced_content_is_rebuilt_from_text_and_calls():
    # As the assembler does (context/labelled.py), for a step built without assistant_content.
    call = ToolCall("call_1", "get_performance", {"period": "1y"})
    step = Step(
        "Checking.",
        (call,),
        (ToolOutcome("get_performance", "call_1", ToolStatus.OK, PERFORMANCE),),
    )

    assistant, _ = step_messages(step)

    assert assistant == Message(
        Role.ASSISTANT,
        (TextBlock("Checking."), ToolCallBlock("call_1", "get_performance", {"period": "1y"})),
    )
