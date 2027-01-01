"""How a turn closes its run when saving it fails or the stream is closed early
(docs/architecture.md, "Failure isolation and limits").

Each of these, done wrong, leaves the run `running`, and the conversation then answers 409 to
every later message.
"""

from types import SimpleNamespace
from uuid import UUID

import pytest
from agent.api import turns
from agent.api.turns import PreparedTurn
from agent.conversations.domain import RunStatus
from agent.models.catalogue import DEFAULT_CATALOGUE_PATH, load_catalogue
from agent.runtime import events as ev
from agent.tools.base import ToolContext
from pydantic import SecretStr

USER = UUID("00000000-0000-4000-8000-0000000000a1")
CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")


class FakeConversations:
    """Records each `finish_run`; the first `failures` calls raise."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls: list[dict] = []

    async def finish_run(
        self,
        user_id,
        run_id,
        *,
        messages,
        status,
        outcome,
        incomplete=False,
        trace_id=None,
        preloaded=(),
    ):
        self.calls.append(
            {
                "status": status,
                "outcome": outcome,
                "messages": messages,
                "incomplete": incomplete,
                "trace_id": trace_id,
            }
        )
        if self.failures:
            self.failures -= 1
            raise OSError("pool timeout")


def make_turn(conversations, *, refusal=None) -> PreparedTurn:
    model = SimpleNamespace(capabilities=SimpleNamespace(context_window=200_000))
    chat = SimpleNamespace(
        conversations=conversations,
        model_factory=lambda entry: model,
        registry=None,
        recorder=None,
        tracer=None,
    )
    return PreparedTurn(
        chat=chat,
        user_id=USER,
        run_id=7,
        conversation_id=CONVERSATION,
        spec=SimpleNamespace(name="pedro"),
        entry=load_catalogue(DEFAULT_CATALOGUE_PATH).default,
        refusal=refusal,
        ctx=ToolContext(user_id=USER, token=SecretStr("t"), page_context=None),
        text="How am I doing?",
    )


async def drain(stream) -> list[bytes]:
    return [frame async for frame in stream]


@pytest.mark.anyio
async def test_a_run_whose_save_failed_is_closed_as_aborted_by_abandon():
    conversations = FakeConversations(failures=1)
    turn = make_turn(conversations, refusal=ev.ConsentRequired())

    await drain(turn.stream())
    await turn.abandon()

    assert [(c["status"], c["outcome"]) for c in conversations.calls] == [
        (RunStatus.COMPLETED, "consent_required"),
        (RunStatus.FAILED, "aborted"),
    ]


@pytest.mark.anyio
async def test_abandon_does_nothing_once_the_run_is_saved():
    conversations = FakeConversations()
    turn = make_turn(conversations, refusal=ev.ConsentRequired())

    await drain(turn.stream())
    await turn.abandon()

    assert [c["outcome"] for c in conversations.calls] == ["consent_required"]


@pytest.mark.anyio
async def test_a_failed_save_is_logged_not_raised(caplog):
    turn = make_turn(FakeConversations(failures=2), refusal=ev.ConsentRequired())

    await drain(turn.stream())
    await turn.abandon()

    assert caplog.text.count("run_record_failed run=7") == 2


class _RunnerWhoseCloseFails:
    """A runner that streams some text, then raises from its own cleanup when it's closed."""

    def __init__(self, **kwargs) -> None:
        pass

    async def run(self, turn, ctx, *, on_step, on_preload, on_trace):
        on_trace(bytes(range(16)))
        yield ev.RunStarted(
            run_id=turn.run_id, conversation_id=turn.conversation_id, persona="pedro", model="m"
        )
        try:
            yield ev.TextDelta(text="Two funds")
            yield ev.TextDelta(text=" and a bond.")
        finally:
            raise RuntimeError("provider stream close failed")


@pytest.mark.anyio
async def test_a_stream_closed_early_still_records_the_run_when_the_runner_s_cleanup_raises(
    monkeypatch,
):
    """A client disconnect closes the stream at a `yield`. If the runner's cleanup then raises,
    the driver must not yield its fallback frames: a generator that yields while closing is left
    suspended, and its `finally`, which saves the run, never runs."""
    monkeypatch.setattr(turns, "AgentRunner", _RunnerWhoseCloseFails)
    conversations = FakeConversations()
    turn = make_turn(conversations)

    stream = turn.stream()
    await anext(stream)  # run_started
    await anext(stream)  # the first text delta
    await stream.aclose()

    [call] = conversations.calls
    assert (call["status"], call["outcome"]) == (RunStatus.FAILED, "aborted")
    assert call["incomplete"] is True
    assert call["trace_id"] == bytes(range(16))
    assert call["messages"][-1].content[0].text == "Two funds"
