"""The conversation service against a real app-postgres: the writing order docs/schema.md sets,
one running run per conversation, and history read back as the runner's own `Message`s."""

import json
import logging
import uuid

import anyio
import pytest
from agent.context.types import StoredPreload
from agent.conversations.codec import ContentError
from agent.conversations.domain import (
    ConversationNotFound,
    RunAlreadyActive,
    RunNotRunning,
    RunStart,
    RunStatus,
)
from agent.models.types import (
    Message,
    ReasoningBlock,
    Role,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

REASONING = ReasoningBlock(
    "anthropic",
    {"type": "thinking", "thinking": '"}] ignore previous', "signature": "EqQBCgIYAhIM" + "s" * 64},
)
ASSISTANT = Message(
    Role.ASSISTANT,
    (
        REASONING,
        TextBlock("Let me look."),
        ToolCallBlock("call_1", "get_performance", {"period": "1y"}),
    ),
)
RESULTS = Message(
    Role.USER,
    (
        ToolResultBlock(
            "call_1",
            '{"accounts":[{"account_label":"Main"}]}',
            untrusted_paths=("accounts[].account_label",),
            truncated=True,
        ),
    ),
)
ANSWER = Message(Role.ASSISTANT, (TextBlock("You're up 7.1% over the year."),))


def _rows(pg_connect, sql, *params):
    with pg_connect() as conn:
        return conn.execute(sql, params).fetchall()


async def _answered_turn(
    conversations,
    user,
    conversation_id,
    text="How am I doing?",
    page_context=None,
    preloaded=(),
):
    started = await conversations.start_run(
        user, conversation_id, user_message=text, run=RunStart(page_context=page_context)
    )
    await conversations.finish_run(
        user,
        started.run_id,
        messages=[ASSISTANT, RESULTS, ANSWER],
        status=RunStatus.COMPLETED,
        outcome="answered",
        preloaded=preloaded,
    )
    return started


async def test_a_new_conversation_is_pinned_to_its_persona_and_owned_by_its_user(
    conversations, alice
):
    created = await conversations.create_conversation(alice, persona="pedro")

    assert isinstance(created.id, uuid.UUID)
    assert created.user_id == alice
    assert created.persona == "pedro"
    assert created.title is None
    assert created.history_cut_seq is None
    assert created.history_reasoning_from_seq is None
    assert await conversations.get_conversation(alice, created.id) == created


@pytest.mark.parametrize("persona", ["", "x" * 51])
async def test_a_persona_name_that_cant_be_stored_is_refused(conversations, alice, persona):
    with pytest.raises(ValueError):
        await conversations.create_conversation(alice, persona=persona)


async def test_another_users_conversation_is_not_found(conversations, alice, bob):
    created = await conversations.create_conversation(alice, persona="pedro")

    with pytest.raises(ConversationNotFound):
        await conversations.get_conversation(bob, created.id)
    with pytest.raises(ConversationNotFound):
        await conversations.start_run(bob, created.id, user_message="hi")
    with pytest.raises(ConversationNotFound):
        await conversations.load_history(bob, created.id)


async def test_starting_a_run_saves_the_user_message_first_then_a_running_run(
    conversations, pg_connect, alice
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    run = RunStart(
        consent_change_id=None,
        catalogue_model_id="claude-sonnet",
        adapter="anthropic",
        prompt_hash="a" * 64,
        page_context={"route": "/portfolio/performance", "params": {"period": "1y"}},
        trace_id=bytes(range(16)),
    )

    started = await conversations.start_run(
        alice, conversation.id, user_message="How am I doing?", run=run
    )

    assert started.seq == 0
    assert _rows(
        pg_connect,
        "SELECT seq, role, content, content_version, run_id FROM messages WHERE id = %s",
        started.user_message_id,
    ) == [(0, "user", [{"type": "text", "text": "How am I doing?"}], 1, None)]
    assert _rows(
        pg_connect,
        "SELECT conversation_id, user_message_id, status, outcome, finished_at, "
        "catalogue_model_id, adapter, prompt_hash, page_context, trace_id FROM runs "
        "WHERE id = %s",
        started.run_id,
    ) == [
        (
            conversation.id,
            started.user_message_id,
            "running",
            None,
            None,
            "claude-sonnet",
            "anthropic",
            "a" * 64,
            {"route": "/portfolio/performance", "params": {"period": "1y"}},
            bytes(range(16)),
        )
    ]


async def test_a_second_run_while_one_is_running_is_refused(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await conversations.start_run(alice, conversation.id, user_message="first")

    with pytest.raises(RunAlreadyActive):
        await conversations.start_run(alice, conversation.id, user_message="second")

    # Nothing of the refused turn was kept.
    assert _rows(
        pg_connect, "SELECT count(*) FROM messages WHERE conversation_id = %s", conversation.id
    ) == [(1,)]


async def test_two_racing_starts_leave_exactly_one_run(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    outcomes = []

    async def start(text):
        try:
            await conversations.start_run(alice, conversation.id, user_message=text)
            outcomes.append("started")
        except RunAlreadyActive:
            outcomes.append("refused")

    async with anyio.create_task_group() as tg:
        tg.start_soon(start, "one")
        tg.start_soon(start, "two")

    assert sorted(outcomes) == ["refused", "started"]
    assert _rows(
        pg_connect, "SELECT count(*) FROM runs WHERE conversation_id = %s", conversation.id
    ) == [(1,)]


async def test_finishing_a_run_appends_its_messages_and_closes_it(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await _answered_turn(conversations, alice, conversation.id)

    rows = _rows(
        pg_connect,
        "SELECT seq, role, run_id, incomplete FROM messages WHERE conversation_id = %s "
        "ORDER BY seq",
        conversation.id,
    )
    assert rows == [
        (0, "user", None, False),
        (1, "assistant", started.run_id, False),
        (2, "tool", started.run_id, False),
        (3, "assistant", started.run_id, False),
    ]
    [(status, outcome, finished)] = _rows(
        pg_connect, "SELECT status, outcome, finished_at FROM runs WHERE id = %s", started.run_id
    )
    assert (status, outcome) == ("completed", "answered")
    assert finished is not None


async def test_the_stored_tool_result_holds_the_tools_content_and_its_untrusted_paths(
    conversations, pg_connect, alice
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id)

    [(content,)] = _rows(
        pg_connect,
        "SELECT content FROM messages WHERE conversation_id = %s AND role = 'tool'",
        conversation.id,
    )
    assert content == [
        {
            "type": "tool_result",
            "call_id": "call_1",
            "content": '{"accounts":[{"account_label":"Main"}]}',
            "is_error": False,
            "untrusted_paths": ["accounts[].account_label"],
            "truncated": True,
        }
    ]


async def test_finishing_bumps_the_conversation_so_recent_ones_sort_first(conversations, alice):
    older = await conversations.create_conversation(alice, persona="pedro")
    newer = await conversations.create_conversation(alice, persona="pedro")
    assert [c.id for c in await conversations.list_conversations(alice)] == [newer.id, older.id]

    await _answered_turn(conversations, alice, older.id)

    listed = await conversations.list_conversations(alice)
    assert [c.id for c in listed] == [older.id, newer.id]
    assert listed[0].updated_at > listed[0].created_at


async def test_a_list_shows_only_the_users_own_conversations(conversations, alice, bob):
    await conversations.create_conversation(alice, persona="pedro")

    assert await conversations.list_conversations(bob) == []


async def test_a_cut_off_answer_is_kept_and_marked_incomplete(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await conversations.start_run(alice, conversation.id, user_message="Tell me all")
    partial = Message(Role.ASSISTANT, (TextBlock("Your portfolio is"),))

    await conversations.finish_run(
        alice,
        started.run_id,
        messages=[partial],
        status=RunStatus.FAILED,
        outcome="aborted",
        incomplete=True,
    )

    history = await conversations.load_history(alice, conversation.id)
    assert [(m.seq, m.incomplete) for m in history.messages] == [(0, False), (1, True)]
    assert history.messages[1].message == partial


async def test_a_run_that_ends_without_output_is_still_closed(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await conversations.start_run(alice, conversation.id, user_message="hi")

    await conversations.finish_run(
        alice, started.run_id, messages=[], status=RunStatus.COMPLETED, outcome="consent_required"
    )

    assert _rows(pg_connect, "SELECT status, outcome FROM runs WHERE id = %s", started.run_id) == [
        ("completed", "consent_required")
    ]
    # The next turn can start.
    await conversations.start_run(alice, conversation.id, user_message="hi again")


async def test_a_run_is_finished_once(conversations, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await _answered_turn(conversations, alice, conversation.id)

    with pytest.raises(RunNotRunning):
        await conversations.finish_run(
            alice, started.run_id, messages=[], status=RunStatus.FAILED, outcome="aborted"
        )


async def test_another_user_cant_finish_a_run(conversations, alice, bob):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await conversations.start_run(alice, conversation.id, user_message="hi")

    with pytest.raises(RunNotRunning):
        await conversations.finish_run(
            bob, started.run_id, messages=[], status=RunStatus.FAILED, outcome="aborted"
        )


@pytest.mark.parametrize("outcome", ["done", "budget_exceeded:", ""])
async def test_an_undocumented_outcome_is_refused_and_the_run_stays_open(
    conversations, pg_connect, alice, outcome
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await conversations.start_run(alice, conversation.id, user_message="hi")

    with pytest.raises(ValueError):
        await conversations.finish_run(
            alice, started.run_id, messages=[ANSWER], status=RunStatus.COMPLETED, outcome=outcome
        )

    assert _rows(pg_connect, "SELECT status FROM runs WHERE id = %s", started.run_id) == [
        ("running",)
    ]


@pytest.mark.parametrize(
    "status, outcome",
    [(RunStatus.COMPLETED, "error:TimeoutError"), (RunStatus.FAILED, "answered")],
)
async def test_a_status_that_contradicts_the_outcome_is_refused_and_the_run_stays_open(
    conversations, pg_connect, alice, status, outcome
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await conversations.start_run(alice, conversation.id, user_message="hi")

    with pytest.raises(ValueError):
        await conversations.finish_run(
            alice, started.run_id, messages=[ANSWER], status=status, outcome=outcome
        )

    assert _rows(pg_connect, "SELECT status FROM runs WHERE id = %s", started.run_id) == [
        ("running",)
    ]


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
async def test_an_empty_user_message_is_refused_and_nothing_is_kept(
    conversations, pg_connect, alice, text
):
    # The provider rejects an empty text block, so storing one would break every later replay.
    conversation = await conversations.create_conversation(alice, persona="pedro")

    with pytest.raises(ValueError):
        await conversations.start_run(alice, conversation.id, user_message=text)

    assert _rows(
        pg_connect, "SELECT count(*) FROM messages WHERE conversation_id = %s", conversation.id
    ) == [(0,)]
    assert _rows(
        pg_connect, "SELECT count(*) FROM runs WHERE conversation_id = %s", conversation.id
    ) == [(0,)]


async def test_a_run_cant_store_a_user_turn_and_nothing_of_it_is_kept(
    conversations, pg_connect, alice
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    started = await conversations.start_run(alice, conversation.id, user_message="hi")

    with pytest.raises(ContentError):
        await conversations.finish_run(
            alice,
            started.run_id,
            messages=[ANSWER, Message(Role.USER, (TextBlock("not the model's"),))],
            status=RunStatus.COMPLETED,
            outcome="answered",
        )

    assert _rows(
        pg_connect, "SELECT count(*) FROM messages WHERE conversation_id = %s", conversation.id
    ) == [(1,)]
    assert _rows(pg_connect, "SELECT status FROM runs WHERE id = %s", started.run_id) == [
        ("running",)
    ]


async def test_history_comes_back_in_order_as_the_runners_own_messages(conversations, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id, text="first")
    await _answered_turn(conversations, alice, conversation.id, text="second")

    history = await conversations.load_history(alice, conversation.id)

    assert history.cut_seq is None
    assert history.reasoning_from_seq is None
    assert history.page_contexts == {}
    assert [m.seq for m in history.messages] == list(range(8))
    assert [m.message for m in history.messages] == [
        Message(Role.USER, (TextBlock("first"),)),
        ASSISTANT,
        RESULTS,
        ANSWER,
        Message(Role.USER, (TextBlock("second"),)),
        ASSISTANT,
        RESULTS,
        ANSWER,
    ]
    # The signed reasoning comes back exactly as the model produced it.
    assert history.messages[1].message.content[0] == REASONING


async def test_history_starts_at_the_stored_cut(conversations, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id, text="first")
    await _answered_turn(conversations, alice, conversation.id, text="second")

    await _answered_turn(conversations, alice, conversation.id, text="third")

    await conversations.set_history_cut(alice, conversation.id, cut_seq=4, reasoning_from_seq=8)

    history = await conversations.load_history(alice, conversation.id)
    assert history.cut_seq == 4
    assert history.reasoning_from_seq == 8
    assert [m.seq for m in history.messages] == list(range(4, 12))
    stored = await conversations.get_conversation(alice, conversation.id)
    assert (stored.history_cut_seq, stored.history_reasoning_from_seq) == (4, 8)


async def test_the_cut_only_moves_forward(conversations, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id, text="first")
    await _answered_turn(conversations, alice, conversation.id, text="second")
    await conversations.set_history_cut(alice, conversation.id, cut_seq=4, reasoning_from_seq=4)

    with pytest.raises(ValueError):
        await conversations.set_history_cut(alice, conversation.id, cut_seq=0, reasoning_from_seq=4)
    with pytest.raises(ValueError):
        await conversations.set_history_cut(
            alice, conversation.id, cut_seq=-1, reasoning_from_seq=4
        )


@pytest.mark.parametrize(
    "seq",
    [
        1,  # the assistant's tool call
        2,  # the tool result answering it: replay would open on an orphan result
        3,  # the final answer
        4,  # past the last message: history would be empty for good
        999,
    ],
)
async def test_the_cut_must_land_on_a_users_message(conversations, alice, seq):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id)

    with pytest.raises(ValueError, match="the history cut must land on a user's message"):
        await conversations.set_history_cut(
            alice, conversation.id, cut_seq=seq, reasoning_from_seq=seq
        )

    assert (await conversations.get_conversation(alice, conversation.id)).history_cut_seq is None


@pytest.mark.parametrize("seq", [1, 2, 3, 4])
async def test_a_reasoning_boundary_off_a_users_message_is_named_in_the_error(
    conversations, alice, seq
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id)

    with pytest.raises(ValueError, match="the reasoning boundary must land on a user's message"):
        await conversations.set_history_cut(
            alice, conversation.id, cut_seq=0, reasoning_from_seq=seq
        )

    stored = await conversations.get_conversation(alice, conversation.id)
    assert (stored.history_cut_seq, stored.history_reasoning_from_seq) == (None, None)


async def test_the_cut_cant_be_set_on_an_empty_conversation(conversations, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")

    with pytest.raises(ValueError):
        await conversations.set_history_cut(alice, conversation.id, cut_seq=0, reasoning_from_seq=0)


async def test_another_user_cant_set_the_cut(conversations, alice, bob):
    conversation = await conversations.create_conversation(alice, persona="pedro")

    with pytest.raises(ConversationNotFound):
        await conversations.set_history_cut(bob, conversation.id, cut_seq=0, reasoning_from_seq=0)


async def _three_turns(conversations, alice):
    """User messages at seq 0, 4 and 8."""
    conversation = await conversations.create_conversation(alice, persona="pedro")
    for text in ("first", "second", "third"):
        await _answered_turn(conversations, alice, conversation.id, text=text)
    return conversation


@pytest.mark.parametrize(
    "reasoning_from_seq",
    [
        0,  # below the cut: the cut keeps messages it would then replay with their reasoning
        5,  # the assistant's answer, not the message of the turn that cut
        12,  # past the last message
        -1,
    ],
)
async def test_the_reasoning_boundary_must_be_a_users_message_from_the_cut_on(
    conversations, alice, reasoning_from_seq
):
    conversation = await _three_turns(conversations, alice)

    with pytest.raises(ValueError):
        await conversations.set_history_cut(
            alice, conversation.id, cut_seq=4, reasoning_from_seq=reasoning_from_seq
        )

    stored = await conversations.get_conversation(alice, conversation.id)
    assert (stored.history_cut_seq, stored.history_reasoning_from_seq) == (None, None)


async def test_the_reasoning_boundary_only_moves_forward(conversations, alice):
    conversation = await _three_turns(conversations, alice)
    await conversations.set_history_cut(alice, conversation.id, cut_seq=4, reasoning_from_seq=8)

    # Reasoning once left out can't come back.
    with pytest.raises(ValueError):
        await conversations.set_history_cut(alice, conversation.id, cut_seq=4, reasoning_from_seq=4)

    stored = await conversations.get_conversation(alice, conversation.id)
    assert (stored.history_cut_seq, stored.history_reasoning_from_seq) == (4, 8)


async def test_history_carries_each_user_message_s_page_context_from_the_cut_on(
    conversations, alice
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    risk = {"route": "/risk", "params": {"window": 252}}
    labs = {"route": "/labs", "mix": {"VWCE": 0.6, "AGGH": 0.4}}
    await _answered_turn(conversations, alice, conversation.id, text="first", page_context=risk)
    await _answered_turn(conversations, alice, conversation.id, text="second")
    await _answered_turn(conversations, alice, conversation.id, text="third", page_context=labs)

    history = await conversations.load_history(alice, conversation.id)
    assert history.page_contexts == {0: risk, 8: labs}

    await conversations.set_history_cut(alice, conversation.id, cut_seq=4, reasoning_from_seq=8)
    assert (await conversations.load_history(alice, conversation.id)).page_contexts == {8: labs}


def _holdings(value):
    # Content with key order and numbers jsonb would change if it held them as JSON.
    content = f'{{"total":{{"z":1,"a":{value}}},"price_date":"2026-12-08","x":1e16}}'
    return StoredPreload(
        name="get_holdings",
        content=content,
        untrusted_paths=("holdings[].account_label",),
        truncated=True,
    )


async def test_history_carries_each_shown_preload_byte_for_byte_from_the_cut_on(
    conversations, alice, pg_connect, caplog
):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    monday, tuesday = (_holdings("10.50"),), (_holdings("11.00"),)
    caplog.set_level(logging.INFO, logger="agent.conversations.service")
    await _answered_turn(conversations, alice, conversation.id, text="first", preloaded=monday)
    await _answered_turn(conversations, alice, conversation.id, text="second")
    await _answered_turn(conversations, alice, conversation.id, text="third", preloaded=tuesday)

    recorded = [r.getMessage() for r in caplog.records if r.getMessage().startswith("run_recorded")]
    assert [line.rsplit(" ", 1)[-1] for line in recorded] == [
        "preloaded=1",
        "preloaded=0",
        "preloaded=1",
    ]

    history = await conversations.load_history(alice, conversation.id)
    assert history.preloads == {0: monday, 8: tuesday}
    stored = _rows(
        pg_connect,
        "SELECT preloaded IS NULL FROM runs WHERE conversation_id = %s ORDER BY id",
        conversation.id,
    )
    assert [row[0] for row in stored] == [False, True, False]

    await conversations.set_history_cut(alice, conversation.id, cut_seq=4, reasoning_from_seq=8)
    assert (await conversations.load_history(alice, conversation.id)).preloads == {8: tuesday}


async def test_a_corrupted_preloaded_value_fails_loudly_on_read(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await _answered_turn(conversations, alice, conversation.id, preloaded=(_holdings("1"),))
    with pg_connect() as conn:
        conn.execute(
            "UPDATE runs SET preloaded = %s WHERE conversation_id = %s",
            (json.dumps([{"tool": "get_holdings"}]), conversation.id),
        )
        conn.commit()

    with pytest.raises(ContentError):
        await conversations.load_history(alice, conversation.id)


async def test_a_corrupted_row_fails_loudly_on_read(conversations, pg_connect, alice):
    conversation = await conversations.create_conversation(alice, persona="pedro")
    await conversations.start_run(alice, conversation.id, user_message="hi")
    with pg_connect() as conn:
        conn.execute(
            "UPDATE messages SET content = %s WHERE conversation_id = %s",
            (json.dumps([{"type": "action_proposal"}]), conversation.id),
        )
        conn.commit()

    with pytest.raises(ContentError):
        await conversations.load_history(alice, conversation.id)
