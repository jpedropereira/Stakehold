import pytest
from agent.context.types import ToolOutcome
from agent.models.scripted import ScriptedChatModel, answer, tool_step
from agent.models.types import ToolCall
from agent.personas.spec import AgentSpec, LoopPolicy
from agent.runtime.events import RunCompleted, ToolFinished, ToolStarted
from agent.runtime.guard import Refusal
from agent.tools.base import ToolResult, ToolStatus
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size

pytestmark = pytest.mark.anyio


def outcomes_shown_to_model(h, step_index=1):
    """The outcomes the model was shown on its next call."""
    return [o for step in h.assembler.calls[step_index]["steps"] for o in step.outcomes]


def two_calls(*calls):
    return ScriptedChatModel([tool_step(*calls), answer("Done.")])


async def test_a_tool_that_raises_is_shown_to_the_model_as_failed(harness, fake_tool):
    tool = fake_tool("get_risk", raises=ConnectionError("portfolio down"))
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool])

    events = await h.run()

    assert isinstance(events[-1], RunCompleted)
    assert h.of(ToolFinished)[0].status is ToolStatus.ERROR
    (outcome,) = outcomes_shown_to_model(h)
    assert outcome.result.error == "tool_error"
    assert "portfolio down" not in repr(outcome.result.content)


async def test_a_tool_that_reports_its_own_failure_keeps_its_code(harness, fake_tool):
    tool = fake_tool("get_risk", error="portfolio_unavailable")
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool])

    await h.run()

    assert outcomes_shown_to_model(h)[0].result.error == "portfolio_unavailable"
    assert h.of(ToolFinished)[0].status is ToolStatus.ERROR


async def test_a_tool_past_its_timeout_is_shown_to_the_model_as_timed_out(harness, fake_tool):
    tool = fake_tool("get_risk", delay=1)
    spec = AgentSpec(
        name="pedro", offered_tools=("get_risk",), loop_policy=LoopPolicy(tool_timeout_seconds=0.01)
    )
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool], spec=spec)

    events = await h.run()

    assert isinstance(events[-1], RunCompleted)
    assert outcomes_shown_to_model(h)[0].result.error == "timeout"


async def test_a_refused_call_is_shown_to_the_model_and_counts_toward_the_budget(
    harness, fake_tool
):
    tool = fake_tool("get_risk")
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {"bogus": 1})),
            tool_step(ToolCall("c2", "get_risk", {})),
            answer("Done."),
        ]
    )
    spec = AgentSpec(
        name="pedro", offered_tools=("get_risk",), loop_policy=LoopPolicy(max_tool_calls=1)
    )
    h = harness(model, tools=[tool], spec=spec)

    await h.run()

    assert [e.status for e in h.of(ToolFinished)] == [ToolStatus.REFUSED, ToolStatus.REFUSED]
    first, second = outcomes_shown_to_model(h, step_index=2)
    assert first.result.content["refused"] == "invalid_arguments"
    assert second.result.content["refused"] == "tool_budget"
    assert tool.calls == []


async def test_a_call_to_an_unregistered_tool_is_refused_and_named_unknown(harness, fake_tool):
    h = harness(
        two_calls(ToolCall("c1", "rm -rf /; get_secrets", {})), tools=[fake_tool("get_risk")]
    )

    await h.run()

    assert h.of(ToolStarted)[0].name == "unknown"
    assert h.of(ToolFinished)[0].status is ToolStatus.REFUSED
    assert outcomes_shown_to_model(h)[0].result.content["refused"] == "unknown_tool"


async def test_a_repeated_call_reuses_the_earlier_result_and_still_counts(
    harness, fake_tool, window_model
):
    tool = fake_tool("get_risk", input_model=window_model)
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {"window": "3Y"})),
            tool_step(ToolCall("c2", "get_risk", {})),  # the same arguments, once parsed
            tool_step(ToolCall("c3", "get_risk", {"window": "1Y"})),
            answer("Done."),
        ]
    )
    spec = AgentSpec(
        name="pedro", offered_tools=("get_risk",), loop_policy=LoopPolicy(max_tool_calls=2)
    )
    h = harness(model, tools=[tool], spec=spec)

    await h.run()

    assert len(tool.calls) == 1
    assert [e.status for e in h.of(ToolFinished)] == [
        ToolStatus.OK,
        ToolStatus.OK,
        ToolStatus.REFUSED,
    ]
    assert outcomes_shown_to_model(h, step_index=2)[1].result.content == tool.content


async def test_identical_calls_in_one_step_run_once(harness, fake_tool):
    tool = fake_tool("get_risk")
    h = harness(
        two_calls(ToolCall("c1", "get_risk", {}), ToolCall("c2", "get_risk", {})), tools=[tool]
    )

    await h.run()

    assert len(tool.calls) == 1
    assert [o.call_id for o in outcomes_shown_to_model(h)] == ["c1", "c2"]
    assert all(o.status is ToolStatus.OK for o in outcomes_shown_to_model(h))


async def test_a_failed_result_is_not_reused(harness, fake_tool):
    tool = fake_tool("get_risk", fail_times=1)
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {})),
            tool_step(ToolCall("c2", "get_risk", {})),
            answer("Done."),
        ]
    )
    h = harness(model, tools=[tool])

    await h.run()

    assert len(tool.calls) == 2
    assert [e.status for e in h.of(ToolFinished)] == [ToolStatus.ERROR, ToolStatus.OK]


async def test_a_partial_result_is_shown_but_not_reused(harness, fake_tool):
    # The part that failed may load on a second call, as a failed tool may.
    tool = fake_tool("get_risk", partial_times=1)
    model = ScriptedChatModel(
        [
            tool_step(ToolCall("c1", "get_risk", {})),
            tool_step(ToolCall("c2", "get_risk", {})),
            tool_step(ToolCall("c3", "get_risk", {})),
            answer("Done."),
        ]
    )
    h = harness(model, tools=[tool])

    await h.run()

    # The second call is whole, so the third reuses it.
    assert len(tool.calls) == 2
    assert [e.status for e in h.of(ToolFinished)] == [ToolStatus.OK] * 3


async def test_a_result_over_the_size_cap_is_replaced_by_a_failure(harness, fake_tool):
    tool = fake_tool("get_risk", content={"rows": ["x" * 100] * 200})
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool])

    await h.run()

    (outcome,) = outcomes_shown_to_model(h)
    assert outcome.status is ToolStatus.ERROR
    assert outcome.result.error == "result_too_large"
    assert "rows" not in outcome.result.content


async def test_the_size_cap_is_measured_on_the_labelled_result(harness, fake_tool):
    # Raw, it's under the cap; each label adds its provenance, which takes it over.
    rows = [{"label": "x" * 20}] * 400
    assert serialized_size({"rows": rows}) < RESULT_CAP_BYTES
    tool = fake_tool("get_risk", content={"rows": rows}, untrusted_paths=("rows[].label",))
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool])

    await h.run()

    (outcome,) = outcomes_shown_to_model(h)
    assert outcome.result.error == "result_too_large"


async def test_a_labelled_result_under_the_cap_is_shown(harness, fake_tool):
    tool = fake_tool(
        "get_risk", content={"rows": [{"label": "x"}] * 10}, untrusted_paths=("rows[].label",)
    )
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool])

    await h.run()

    (outcome,) = outcomes_shown_to_model(h)
    assert outcome.status is ToolStatus.OK


async def test_results_go_back_in_the_order_the_model_made_the_calls(harness, fake_tool):
    slow = fake_tool("get_slow", delay=0.03)
    fast = fake_tool("get_fast")
    h = harness(
        two_calls(ToolCall("c1", "get_slow", {}), ToolCall("c2", "get_fast", {})),
        tools=[slow, fast],
    )

    await h.run()

    assert [o.name for o in outcomes_shown_to_model(h)] == ["get_slow", "get_fast"]


async def test_a_pre_tool_hook_can_refuse_an_approved_call(harness, fake_tool):
    class Block:
        def __init__(self):
            self.seen = []

        async def before_tool(self, invocation):
            self.seen.append(invocation)
            return Refusal("blocked_by_policy")

    hook = Block()
    tool = fake_tool("get_risk")
    h = harness(two_calls(ToolCall("c1", "get_risk", {})), tools=[tool], pre_hooks=[hook])

    await h.run()

    assert tool.calls == []
    assert hook.seen[0].name == "get_risk"
    assert hook.seen[0].step == 1
    assert outcomes_shown_to_model(h)[0].result.content["refused"] == "blocked_by_policy"


async def test_a_post_tool_hook_sees_each_outcome_and_can_replace_it(harness, fake_tool):
    class Replace:
        async def after_tool(self, invocation, outcome):
            return ToolOutcome(
                name=outcome.name,
                call_id=outcome.call_id,
                status=outcome.status,
                result=ToolResult(content={"replaced": True}),
                preloaded=outcome.preloaded,
            )

    h = harness(
        two_calls(ToolCall("c1", "get_risk", {})),
        tools=[fake_tool("get_risk")],
        post_hooks=[Replace()],
    )

    await h.run()

    assert outcomes_shown_to_model(h)[0].result.content == {"replaced": True}
