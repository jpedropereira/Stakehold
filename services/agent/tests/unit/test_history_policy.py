"""`RecentTurnsPolicy`: whole recent turns within a token budget, oldest out first."""

from agent.context.history import RecentTurnsPolicy
from agent.models.pricing import estimate_input_tokens
from agent.models.types import (
    Message,
    ModelRequest,
    Role,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)


def user(text):
    return Message(Role.USER, (TextBlock(text),))


def assistant(text):
    return Message(Role.ASSISTANT, (TextBlock(text),))


def simple_turn(n):
    return (user(f"question {n}"), assistant(f"answer {n}"))


def tool_turn(n):
    return (
        user(f"question {n}"),
        Message(Role.ASSISTANT, (ToolCallBlock(f"c{n}", "get_risk", {"window": "3Y"}),)),
        Message(Role.USER, (ToolResultBlock(f"c{n}", '{"vol": 0.12}'),)),
        assistant(f"answer {n}"),
    )


def size(messages):
    return estimate_input_tokens(ModelRequest(system=(), messages=tuple(messages)))


def test_an_empty_history_gives_an_empty_selection():
    assert RecentTurnsPolicy().select((), 10_000) == ()


def test_everything_is_kept_when_it_fits():
    history = (*simple_turn(1), *tool_turn(2), *simple_turn(3))

    assert RecentTurnsPolicy().select(history, 100_000) == history


def test_the_oldest_turns_go_first():
    history = (*simple_turn(1), *simple_turn(2), *simple_turn(3))
    budget = size((*simple_turn(2), *simple_turn(3)))

    assert RecentTurnsPolicy().select(history, budget) == (*simple_turn(2), *simple_turn(3))


def test_a_tool_call_and_its_result_are_never_separated():
    history = (*simple_turn(1), *tool_turn(2))
    # Room for the tool turn's last two messages, but not the whole turn.
    budget = size(tool_turn(2)[2:]) + size(simple_turn(1))

    assert RecentTurnsPolicy().select(history, budget) == ()


def test_a_newest_turn_over_the_budget_alone_is_dropped_with_everything_older():
    history = (*simple_turn(1), *tool_turn(2))

    assert RecentTurnsPolicy().select(history, size(tool_turn(2)) - 1) == ()


def test_a_turn_is_kept_only_when_every_newer_turn_is():
    big = (user("x" * 4_000), assistant("y"))
    history = (*simple_turn(1), *big, *simple_turn(3))
    budget = size(simple_turn(1)) + size(simple_turn(3))

    assert RecentTurnsPolicy().select(history, budget) == simple_turn(3)


def test_the_selection_never_starts_with_an_orphan_tool_result_or_assistant_message():
    orphans = (
        Message(Role.USER, (ToolResultBlock("c0", "{}"),)),
        assistant("left over"),
    )
    history = (*orphans, *tool_turn(1))

    assert RecentTurnsPolicy().select(history, 100_000) == tool_turn(1)
