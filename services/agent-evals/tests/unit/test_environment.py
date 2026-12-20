"""A case's conversation is kept the way the API driver keeps one: a cut is stored, later turns
load history from it, and each user message keeps the page context and the preloaded results it
was sent with."""

from agent.context.types import ToolOutcome
from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, load_catalogue
from agent.models.types import Message, ReasoningBlock, Role, TextBlock
from agent.tools.base import ToolResult, ToolStatus
from agent_evals import environment
from agent_evals.environment import EvalConversation, assembler

LONG = "x" * 200


def play(conversation, messages, page_context=None):
    turns = []
    for n, message in enumerate(messages):
        turn = conversation.turn(run_id=n, message=message, page_context=page_context)
        turns.append(turn)
        conversation.end_turn(turn, (Message(Role.ASSISTANT, (TextBlock(f"answer {n}"),)),))
    return turns


def test_without_a_cut_each_turn_carries_the_whole_history_and_its_page_contexts():
    first, second = play(EvalConversation(assembler()), ("q1", "q2"), {"route": "/risk"})

    assert first.history == ()
    assert second.history == (
        Message(Role.USER, (TextBlock("q1"),)),
        Message(Role.ASSISTANT, (TextBlock("answer 0"),)),
    )
    assert (second.history_first_seq, second.reasoning_from_seq) == (0, None)
    assert second.history_page_contexts == {0: {"route": "/risk"}}
    assert second.page_context == {"route": "/risk"}


def test_a_cut_is_stored_and_later_turns_load_history_from_it(monkeypatch):
    monkeypatch.setattr(environment, "HISTORY_BUDGET_TOKENS", 300)
    turns = play(
        EvalConversation(assembler()),
        [f"question {n} {LONG}" for n in range(12)],
        {"route": "/risk"},
    )

    cutting = next(i for i, t in enumerate(turns) if assembler().history_cut(t))
    cut = assembler().history_cut(turns[cutting])
    following = turns[cutting + 1]

    assert following.history_first_seq == cut.cut_seq
    assert following.reasoning_from_seq == cut.reasoning_from_seq
    # The cutting turn's history, from the cut on, then its own message and answer.
    loaded = turns[cutting].history[cut.cut_seq - turns[cutting].history_first_seq :]
    assert following.history[: len(loaded)] == loaded
    assert len(following.history) == len(loaded) + 2
    assert set(following.history_page_contexts) == set(
        range(cut.cut_seq, cut.reasoning_from_seq + 1, 2)
    )
    # The stored cut holds: the next turn appends to it rather than cutting again.
    assert assembler().history_cut(following) is None


def test_a_turn_that_produced_nothing_keeps_only_its_message():
    conversation = EvalConversation(assembler())
    turn = conversation.turn(run_id=0, message="q1", page_context=None)
    conversation.end_turn(turn, ())

    second = conversation.turn(run_id=1, message="q2", page_context=None)

    assert second.history == (Message(Role.USER, (TextBlock("q1"),)),)
    assert second.history_page_contexts == {}


def holdings(price_date):
    return ToolOutcome(
        "get_holdings",
        None,
        ToolStatus.OK,
        ToolResult(content={"totals": {"price_date": price_date}}),
        preloaded=True,
    )


def test_each_turn_keeps_the_preloaded_results_it_showed_as_the_driver_stores_them():
    conversation = EvalConversation(assembler())
    shown = []
    for n, preloaded in enumerate(
        [(holdings("2026-11-27"),), (holdings("2026-11-27"),), (holdings("2026-11-30"),)]
    ):
        turn = conversation.turn(run_id=n, message=f"q{n}", page_context=None)
        shown.append(assembler().preload_to_show(turn, preloaded))
        conversation.end_turn(turn, (Message(Role.ASSISTANT, (TextBlock(f"a{n}"),)),), preloaded)

    last = conversation.turn(run_id=3, message="q3", page_context=None)

    assert shown[0] and not shown[1] and shown[2]
    assert last.history_preloads == {0: shown[0], 4: shown[2]}


def test_eval_conversation_keeps_openai_history_that_fits_on_the_wire():
    ref = load_catalogue(DEFAULT_CATALOGUE_PATH).get("openai:gpt-6-luna").model_ref
    context = assembler(ref)
    conversation = EvalConversation(context)
    first = conversation.turn(run_id=1, message="Remember the answer.", page_context=None)
    text = "Synthetic portfolio commentary. " * 1500
    original = ReasoningBlock(
        "openai",
        {
            "model": ref.model_name,
            "item": {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            },
        },
    )
    conversation.end_turn(first, (Message(Role.ASSISTANT, (TextBlock(text), original)),))
    followup = conversation.turn(run_id=2, message="What did you say?", page_context=None)
    assert context.history_cut(followup) is None
    assert followup.history[-1].content == (TextBlock(text), original)
    following = conversation.turn(run_id=3, message="And again?", page_context=None)
    assert following.history_first_seq == 0
