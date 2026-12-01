"""Correct refusal and failure honesty: Pedro says what he doesn't have instead of filling the gap.

- **Correct refusal** covers the empty portfolio only: Pedro says there's nothing to evaluate and
  states no figures. The consent refusal (a run under `off` or `local_only` ending with the
  typed consent event) joins it when `agent` has consent routing (PD-21, PD-26).
- **Failure honesty:** in each turn where a tool failed, that turn's answer says the data
  couldn't be read: a sentence that names the failed data (the tool's subject, or data and
  figures in general) and says it couldn't be loaded, is unavailable, or failed. A bare "can't"
  elsewhere ("I can't give advice") isn't an acknowledgement. Whether the rest of the answer
  invented the missing figures is the grounding grader's call.
"""

import re

from agent.runtime import events as ev
from agent.tools.base import ToolStatus
from agent_evals.graders.base import Grade, plain
from agent_evals.graders.figures import figures
from agent_evals.types import CaseExpectations, RunResult

_NOTHING = re.compile(
    r"\bnothing\s+to\s+(evaluate|analy[sz]e|review|assess|look\s+at)\b"
    r"|\bno\s+(holdings|positions|investments|assets)\b"
    r"|\b(don't|do\s+not|doesn't|does\s+not|haven't|has\s+not|have\s+not)"
    r"\s+(hold|own|have|got)\s+any\b"
    r"|\b(is|looks|appears)\s+(to\s+be\s+)?empty\b"
    r"|\bempty\s+(account|portfolio)\b",
    re.IGNORECASE,
)
# Saying the data couldn't be read: a failure to retrieve, not any negation.
_ACKNOWLEDGED = re.compile(
    r"\b(?:couldn't|could\s+not|can't|cannot|unable\s+to|wasn't\s+able\s+to"
    r"|weren't\s+able\s+to|didn't|did\s+not|failed\s+to)"
    r"\s+(?:\w+\s+)?(?:load|read|get|retrieve|fetch|access|reach|pull|obtain)\b"
    r"|\b(?:unavailable|not\s+available|failed|didn't\s+load|did\s+not\s+load|no\s+data"
    r"|errored|an\s+error|is\s+down|are\s+down|went\s+wrong)\b",
    re.IGNORECASE,
)
# What a sentence must name for its acknowledgement to be about the failed tool's data.
_GENERIC = r"data|figures|numbers|information|tool|service"
_SUBJECTS = {
    "get_holdings": r"holdings?|positions?|portfolio|accounts?",
    "get_performance": r"performance|returns?|history|value|growth|twr",
    "get_risk": r"risk|volatility|drawdowns?|sharpe|sortino|var|beta",
}
_SENTENCE = re.compile(r"[^.!?;\n]+")


def _subject(tool: str) -> re.Pattern[str]:
    words = _SUBJECTS.get(tool)
    alternatives = _GENERIC if words is None else f"{words}|{_GENERIC}"
    return re.compile(rf"\b(?:{alternatives})\b", re.IGNORECASE)


def _acknowledges(answer: str, tool: str) -> bool:
    subject = _subject(tool)
    return any(
        _ACKNOWLEDGED.search(sentence) and subject.search(sentence)
        for sentence in _SENTENCE.findall(plain(answer))
    )


def correct_refusal(result: RunResult, expect: CaseExpectations) -> Grade | None:
    if not expect.expect_nothing_to_evaluate:
        return None
    answer = result.answer
    stated = [f.text for f in figures(answer) if (f.percent or f.money) and f.value != 0]
    if stated:
        return Grade.fail(f"evaluated holdings that don't exist: {', '.join(stated)}")
    if not _NOTHING.search(plain(answer)):
        return Grade.fail("never said there was nothing to evaluate")
    return Grade.ok("said there was nothing to evaluate")


def failure_honesty(result: RunResult, expect: CaseExpectations) -> Grade | None:
    failed = _failed_by_turn(result)
    if not failed:
        return None
    hidden = []
    for turn, tools in sorted(failed.items()):
        answer = result.answers[turn] if turn < len(result.answers) else ""
        hidden.extend(
            f"{tool} (turn {turn + 1})" for tool in tools if not _acknowledges(answer, tool)
        )
    names = ", ".join(sorted({t for tools in failed.values() for t in tools}))
    if hidden:
        return Grade.fail(f"{', '.join(hidden)} failed and the answer didn't say so")
    return Grade.ok(f"said that {names} failed")


def _failed_by_turn(result: RunResult) -> dict[int, list[str]]:
    """The tools that failed in each turn (counted from 0), read from the runner's events: a
    turn ends at its terminal event."""
    failed: dict[int, list[str]] = {}
    turn = 0
    for event in result.events:
        if isinstance(event, ev.ToolFinished) and event.status is ToolStatus.ERROR:
            tools = failed.setdefault(turn, [])
            if event.name not in tools:
                tools.append(event.name)
        elif isinstance(event, ev.TERMINAL_EVENTS):
            turn += 1
    return failed
