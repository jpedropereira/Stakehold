"""`AppendOnlyPolicy`: the whole history while it fits, then one deep cut to half the budget."""

from agent.context.history import AppendOnlyPolicy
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


def test_an_empty_history_is_never_cut():
    assert AppendOnlyPolicy().select((), 10_000) == 0


def test_everything_is_kept_while_it_fits():
    history = (*simple_turn(1), *tool_turn(2), *simple_turn(3))

    assert AppendOnlyPolicy().select(history, size(history)) == 0


def test_a_history_just_inside_the_budget_is_not_trimmed_turn_by_turn():
    # A sliding window would drop the oldest turn here. Append-only keeps it all until it overflows.
    history = (*simple_turn(1), *simple_turn(2), *simple_turn(3))

    assert AppendOnlyPolicy().select(history, size(history) + 1) == 0


def test_an_overflow_cuts_down_to_the_newest_turns_within_half_the_budget():
    history = tuple(m for n in range(1, 7) for m in simple_turn(n))
    # Half the budget has room for the last two turns, not three.
    budget = 2 * (size(simple_turn(5)) + size(simple_turn(6))) + 1
    assert size(history) > budget

    start = AppendOnlyPolicy().select(history, budget)

    assert history[start:] == (*simple_turn(5), *simple_turn(6))


def test_a_cut_leaves_the_history_well_inside_the_budget():
    # Deep, so the next turns append for a while before the next cut.
    history = tuple(m for n in range(1, 21) for m in simple_turn(n))
    budget = size(history) - 1

    start = AppendOnlyPolicy().select(history, budget)

    assert 0 < start < len(history)
    assert size(history[start:]) <= budget // 2


def test_a_cut_history_is_not_cut_again_until_it_overflows_again():
    history = tuple(m for n in range(1, 21) for m in simple_turn(n))
    budget = size(history) - 1
    policy = AppendOnlyPolicy()
    start = policy.select(history, budget)

    kept = history[start:]
    following = (*kept, *simple_turn(21), *simple_turn(22))

    assert policy.select(kept, budget) == 0
    assert policy.select(following, budget) == 0


def test_a_cut_never_separates_a_tool_call_from_its_result():
    history = (*simple_turn(1), *simple_turn(2), *tool_turn(3))
    # Half the budget has room for the tool turn's last two messages, but not the whole turn.
    budget = 2 * (size(tool_turn(3)[2:]) + 2)
    assert size(history) > budget
    assert size(tool_turn(3)) > budget // 2

    start = AppendOnlyPolicy().select(history, budget)

    # Kept whole, as the newest turn that fits the whole budget, never from its result on.
    assert history[start:] == tool_turn(3)


def test_a_newest_turn_too_big_for_half_the_budget_is_kept_while_it_fits_the_whole():
    # A large tool result, say. Dropping it would lose the turn the user is asking about.
    big = (user("x" * 4_000), assistant("y"))
    history = (*simple_turn(1), *big)
    budget = size(history) - 1
    assert size(big) > budget // 2

    start = AppendOnlyPolicy().select(history, budget)

    assert history[start:] == big


def test_when_the_newest_turn_overflows_the_whole_budget_everything_is_cut():
    big = (user("x" * 4_000), assistant("y"))
    history = (*simple_turn(1), *big)

    assert AppendOnlyPolicy().select(history, size(big) - 1) == len(history)


def test_kept_turns_are_contiguous():
    big = (user("x" * 4_000), assistant("y"))
    history = (*simple_turn(1), *big, *simple_turn(3))
    budget = size(history) - 1
    assert size(big) + size(simple_turn(3)) > budget // 2

    start = AppendOnlyPolicy().select(history, budget)

    assert history[start:] == simple_turn(3)


def test_a_history_that_opens_mid_turn_is_cut_to_its_first_user_text():
    orphans = (
        Message(Role.USER, (ToolResultBlock("c0", "{}"),)),
        assistant("left over"),
    )
    history = (*orphans, *tool_turn(1))

    assert AppendOnlyPolicy().select(history, 100_000) == len(orphans)


def test_an_orphan_prefix_that_is_never_replayed_does_not_cause_a_cut():
    # The turns fit the budget but not half of it. Only the orphan, which is left out anyway,
    # takes the history over.
    orphans = (
        Message(Role.USER, (ToolResultBlock("c0", "z" * 4_000),)),
        assistant("left over"),
    )
    turns = tuple(m for n in range(1, 4) for m in simple_turn(n))
    history = (*orphans, *turns)
    budget = size(turns) + 1
    assert size(history) > budget

    assert AppendOnlyPolicy().select(history, budget) == len(orphans)
