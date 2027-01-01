import anyio
import pytest
from agent.models.port import ProviderUnavailable
from agent.models.scripted import HANG, ScriptedChatModel, answer, tool_step
from agent.models.types import (
    AttemptStatus,
    Message,
    ModelRequest,
    Role,
    Stop,
    StopReason,
    SystemBlock,
    TextBlock,
    TextDelta,
    ToolCall,
    Usage,
    UsageReport,
)

pytestmark = pytest.mark.anyio

REQUEST = ModelRequest(
    system=(SystemBlock("s"),),
    messages=(Message(Role.USER, (TextBlock("hello"),)),),
)


async def _collect(model, request=REQUEST):
    return [event async for event in model.stream(request)]


async def test_replays_one_script_per_call_and_records_each_request():
    model = ScriptedChatModel([answer("one"), answer("two")])

    first = await _collect(model)
    second = await _collect(model)

    assert [e.text for e in first if isinstance(e, TextDelta)] == ["one"]
    assert [e.text for e in second if isinstance(e, TextDelta)] == ["two"]
    assert model.requests == [REQUEST, REQUEST]


async def test_answer_ends_with_a_stop_then_the_attempts_final_usage():
    events = await _collect(ScriptedChatModel([answer("hi", usage=Usage(input_tokens=3))]))

    assert events[-2] == Stop(StopReason.END_TURN)
    assert events[-1] == UsageReport(attempt=1, status=AttemptStatus.OK, usage=Usage(3))


async def test_tool_step_emits_complete_calls_and_stops_for_tool_use():
    call = ToolCall("c1", "get_risk", {})
    events = await _collect(ScriptedChatModel([tool_step(call)]))

    assert call in events
    assert Stop(StopReason.TOOL_USE) in events


async def test_raises_an_exception_placed_in_the_script():
    model = ScriptedChatModel([[ProviderUnavailable("overloaded")]])

    with pytest.raises(ProviderUnavailable):
        await _collect(model)


async def test_hang_blocks_until_cancelled():
    model = ScriptedChatModel([[TextDelta("partial"), HANG]])
    seen = []

    with anyio.move_on_after(0.05) as scope:
        async for event in model.stream(REQUEST):
            seen.append(event)

    assert scope.cancelled_caught
    assert seen == [TextDelta("partial")]


async def test_a_call_past_the_last_script_fails_loudly():
    model = ScriptedChatModel([])

    with pytest.raises(AssertionError, match="no script left"):
        await _collect(model)
