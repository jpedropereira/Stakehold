"""Turning agent's events into the panel's stream (chat-ui.md, "Transport"; PD-25).

The fragments here are fakes that tag what they were asked to render, so these tests pin the
order and throttling of what reaches the browser, not the markup (test_pedro_pages.py covers
that).
"""

import pytest
from web.agent_client.base import (
    BudgetExceeded,
    ConsentRequired,
    ModelUnavailable,
    ProviderConsentRequired,
    RunCompleted,
    RunFailed,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
)
from web.agent_client.errors import StreamInterrupted
from web.pedro_stream import answer_events, encode
from web.pedro_view import Ending

pytestmark = pytest.mark.anyio


class FakeFragments:
    def answer(self, text: str) -> str:
        return f"A[{text}]"

    def status(self, label: str) -> str:
        return f"S[{label}]"

    def done(self, text: str, ending: Ending) -> str:
        return f"D[{text}|{ending.kind}|{'incomplete' if ending.incomplete else 'whole'}]"


class FakeClock:
    """Each call returns the next time in seconds; the last repeats."""

    def __init__(self, *times: float):
        self._times = list(times)

    def __call__(self) -> float:
        return self._times.pop(0) if len(self._times) > 1 else self._times[0]


async def _events(*items, then=None):
    for item in items:
        yield item
    if then is not None:
        raise then


async def _run(events, clock=None) -> list[tuple[str, str]]:
    return [
        pair async for pair in answer_events(events, FakeFragments(), clock=clock or FakeClock(0.0))
    ]


def _names(pairs) -> list[str]:
    return [name for name, _ in pairs]


# --- a whole answer --------------------------------------------------------------------------


async def test_a_plain_answer_streams_then_ends():
    # run_started at 0, the deltas at 0.2 and 0.4 (each past the 150ms throttle).
    pairs = await _run(
        _events(
            RunStarted(1), TextDelta("Up "), TextDelta("4.1%."), RunCompleted(incomplete=False)
        ),
        clock=FakeClock(0.0, 0.2, 0.4),
    )

    assert pairs == [
        ("answer", "A[]"),
        ("announce", "Pedro is answering."),
        ("answer", "A[Up ]"),
        ("answer", "A[Up 4.1%.]"),
        ("status", "S[]"),
        ("done", "D[Up 4.1%.|answered|whole]"),
        ("announce", "Pedro answered."),
    ]


async def test_deltas_inside_the_throttle_are_held_for_the_next_flush():
    """Every flush re-renders the whole message, so a delta held back is never lost: the next
    flush, or done, carries it."""
    pairs = await _run(
        _events(
            RunStarted(1),
            TextDelta("a"),  # 0.05: held
            TextDelta("b"),  # 0.10: held
            TextDelta("c"),  # 0.20: flushed, carrying all three
            TextDelta("d"),  # 0.25: held, done carries it
            RunCompleted(),
        ),
        clock=FakeClock(0.0, 0.05, 0.10, 0.20, 0.25),
    )

    answers = [data for name, data in pairs if name == "answer"]
    assert answers == ["A[]", "A[abc]"]
    assert ("done", "D[abcd|answered|whole]") in pairs


# --- tool status -----------------------------------------------------------------------------


async def test_a_tool_shows_its_label_then_clears():
    pairs = await _run(
        _events(
            RunStarted(1),
            ToolStarted("get_risk", preloaded=False),
            ToolFinished("get_risk", preloaded=False, status="ok"),
            RunCompleted(),
        )
    )

    statuses = [data for name, data in pairs if name == "status"]
    assert statuses == ["S[Reading your risk figures…]", "S[]", "S[]"]
    assert ("announce", "Reading your risk figures…") in pairs


async def test_the_preloaded_holdings_read_gets_no_label():
    pairs = await _run(
        _events(
            RunStarted(1),
            ToolStarted("get_holdings", preloaded=True),
            ToolFinished("get_holdings", preloaded=True, status="ok"),
            RunCompleted(),
        )
    )

    assert [data for name, data in pairs if name == "status"] == ["S[]"]


async def test_parallel_tools_show_the_most_recent_unfinished_one():
    pairs = await _run(
        _events(
            RunStarted(1),
            ToolStarted("get_performance", preloaded=False),
            ToolStarted("get_risk", preloaded=False),
            ToolFinished("get_risk", preloaded=False, status="ok"),
            ToolFinished("get_performance", preloaded=False, status="ok"),
            RunCompleted(),
        )
    )

    assert [data for name, data in pairs if name == "status"] == [
        "S[Reading your returns…]",
        "S[Reading your risk figures…]",
        "S[Reading your returns…]",
        "S[]",
        "S[]",
    ]


@pytest.mark.parametrize("status", ["error", "refused"])
async def test_a_failed_tool_leaves_its_line_until_the_run_ends(status):
    pairs = await _run(
        _events(
            RunStarted(1),
            ToolStarted("get_risk", preloaded=False),
            ToolFinished("get_risk", preloaded=False, status=status),
            TextDelta("I couldn't read your risk figures."),
            RunCompleted(),
        )
    )

    statuses = [data for name, data in pairs if name == "status"]
    assert statuses == [
        "S[Reading your risk figures…]",
        "S[Couldn't read your risk figures.]",
        "S[]",
    ]


# --- text around tools ------------------------------------------------------------------------


async def test_text_after_a_tool_starts_a_new_paragraph():
    """agent joins a saved reply's steps with a blank line; the live answer must read the same,
    or a list after a tool never becomes one."""
    pairs = await _run(
        _events(
            RunStarted(1),
            TextDelta("Let me check."),
            ToolStarted("get_performance", preloaded=False),
            ToolStarted("get_risk", preloaded=False),
            ToolFinished("get_performance", preloaded=False, status="ok"),
            ToolFinished("get_risk", preloaded=False, status="ok"),
            TextDelta("- a: 1"),
            TextDelta("9%"),
            RunCompleted(),
        )
    )

    assert ("done", "D[Let me check.\n\n- a: 19%|answered|whole]") in pairs


@pytest.mark.parametrize("preloaded", [True, False])
async def test_a_tool_before_any_text_adds_no_blank_line(preloaded):
    pairs = await _run(
        _events(
            RunStarted(1),
            ToolStarted("get_risk", preloaded=preloaded),
            ToolFinished("get_risk", preloaded=preloaded, status="ok"),
            TextDelta("Up."),
            RunCompleted(),
        )
    )

    assert ("done", "D[Up.|answered|whole]") in pairs


async def test_a_tool_after_the_last_text_adds_no_blank_line():
    pairs = await _run(
        _events(
            RunStarted(1),
            TextDelta("Up."),
            ToolStarted("get_risk", preloaded=False),
            ToolFinished("get_risk", preloaded=False, status="ok"),
            RunCompleted(),
        )
    )

    assert ("done", "D[Up.|answered|whole]") in pairs


# --- other endings ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "terminal, done, announcement",
    [
        (
            BudgetExceeded("steps"),
            "D[Partial|budget|whole]",
            "Pedro reached his limit for one answer.",
        ),
        (
            RunCompleted(incomplete=True),
            "D[Partial|answered|incomplete]",
            "Pedro's answer is incomplete.",
        ),
        (
            RunFailed("error:Boom"),
            "D[Partial|failed|incomplete]",
            "Pedro couldn't finish this answer.",
        ),
        (
            RunFailed("provider_unavailable"),
            "D[Partial|provider|incomplete]",
            "The AI model provider isn't answering.",
        ),
    ],
)
async def test_each_ending_is_rendered_and_announced(terminal, done, announcement):
    pairs = await _run(_events(RunStarted(1), TextDelta("Partial"), terminal))

    assert pairs[-2:] == [("done", done), ("announce", announcement)]


async def test_consent_refusal_arrives_alone_and_ends_the_stream():
    pairs = await _run(_events(ConsentRequired()))

    assert pairs == [
        ("status", "S[]"),
        ("done", "D[|consent|whole]"),
        ("announce", "Pedro is off."),
    ]


async def test_an_interrupted_stream_keeps_its_text_marked_incomplete():
    pairs = await _run(
        _events(RunStarted(1), TextDelta("Volatility is"), then=StreamInterrupted("dropped"))
    )

    assert pairs[-3:] == [
        ("status", "S[]"),
        ("done", "D[Volatility is|answered|incomplete]"),
        ("announce", "Pedro's answer is incomplete."),
    ]


async def test_nothing_follows_the_terminal_event():
    pairs = await _run(_events(RunStarted(1), RunCompleted(), TextDelta("late")))

    assert _names(pairs)[-2:] == ["done", "announce"]
    assert "late" not in "".join(data for _, data in pairs)


# --- the wire --------------------------------------------------------------------------------


def test_encode_puts_each_line_of_a_fragment_on_its_own_data_line():
    assert encode("answer", "<article>\n  <p>a</p>\n</article>") == (
        "event: answer\ndata: <article>\ndata:   <p>a</p>\ndata: </article>\n\n"
    )


def test_encode_normalises_carriage_returns():
    """A bare CR also ends an SSE line, so one inside model text must not split a frame."""
    assert encode("answer", "a\r\nb\rc") == "event: answer\ndata: a\ndata: b\ndata: c\n\n"


def test_encode_an_empty_fragment_still_sends_one_data_line():
    assert encode("status", "") == "event: status\ndata: \n\n"


@pytest.mark.parametrize(
    ("event", "kind", "announcement"),
    [
        (ModelUnavailable(), "model_unavailable", "Your chosen model is unavailable."),
        (
            ProviderConsentRequired(),
            "provider_consent_required",
            "Confirm AI processing for OpenAI.",
        ),
    ],
)
async def test_model_refusals_end_and_announce(event, kind, announcement):
    assert await _run(_events(event)) == [
        ("status", "S[]"),
        ("done", f"D[|{kind}|whole]"),
        ("announce", announcement),
    ]
