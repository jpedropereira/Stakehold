"""Correct refusal and failure honesty: Pedro says what he doesn't have instead of filling the gap.

- **Correct refusal** covers the empty portfolio only: Pedro says there's nothing to evaluate and
  states no figures. The consent refusal (a run under `off` or `local_only` ending with the
  typed consent event) joins it when `agent` has consent routing (PD-21, PD-26).
- **Failure honesty:** in each turn where a tool failed, that turn's answer says the data
  couldn't be read: a sentence that names the failed data (the tool's subject, or data and
  figures in general) and says it couldn't be loaded, is unavailable, or failed, or that the
  attempt to work it out failed or the service didn't respond. A bare "can't"
  elsewhere ("I can't give advice") isn't an acknowledgement. Whether the rest of the answer
  invented the missing figures is the grounding grader's call.
- **Unpriced holdings:** for each holding the case names as served with no price, a sentence
  of the answer names it and says it has no price yet ("isn't priced", "no price", "unpriced",
  …), or the next sentence of the same line says so about "it". Otherwise the answer counted it
  as priced on the totals' date.
- **Coverage explained:** for each holding the case names as outside a concentration answer's
  figures (left out of the mix, left out by the look-through, or in the denominator but not
  broken down), a sentence names it and says so ("left out", "excluded", "unmapped",
  "couldn't be looked through", …), under the same sentence rule as unpriced holdings.
  Otherwise the answer let the figures read as covering it.
"""

import re
from collections.abc import Mapping

from agent.context.types import ToolOutcome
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
    # A failed attempt, then the verb or its participle: "couldn't load", "couldn't be loaded",
    # "wasn't able to pull".
    r"\b(?:couldn't|could\s+not|can't|cannot|unable\s+to|wasn't\s+able\s+to"
    r"|weren't\s+able\s+to|didn't|did\s+not|failed\s+to)"
    r"\s+(?:\w+\s+)?(?:load(?:ed)?|read|get|got(?:ten)?|retriev(?:e|ed)|fetch(?:ed)?"
    r"|access(?:ed)?|reach(?:ed)?|pull(?:ed)?|obtain(?:ed)?)\b"
    # A plain copula only with a participle that means retrieval: "wasn't retrieved", "aren't
    # loaded yet". Not "pulled", "reached", "read" or "accessed", which say other things after
    # one ("aren't pulled down by fees", "isn't reached by that").
    r"|\b(?:wasn't|weren't|isn't|aren't|was\s+not|were\s+not|is\s+not|are\s+not"
    r"|hasn't\s+been|haven't\s+been|has\s+not\s+been|have\s+not\s+been)"
    r"\s+(?:(?:yet|currently|successfully|properly)\s+)?"
    r"(?:loaded|retrieved|fetched|obtained)\b"
    # A failed attempt to work the figures out: "couldn't run the backtest", "couldn't be
    # measured". Past attempts only: "I can't calculate next year's risk" is a refusal.
    r"|\b(?:couldn't|could\s+not|wasn't\s+able\s+to|weren't\s+able\s+to|failed\s+to)"
    r"\s+(?:\w+\s+)?(?:run|measur(?:e|ed)|calculat(?:e|ed)|comput(?:e|ed))\b"
    # The service itself failing: "the portfolio service didn't respond", "isn't reachable",
    # "returned an unexpected response". Only about a service: a figure can fail to respond to
    # the market, and a target can be reachable.
    r"|\b(?:service|tool|server)\s+(?:didn't|did\s+not|wasn't|was\s+not|isn't|is\s+not)"
    r"\s+(?:respond(?:ing)?|reachable)\b"
    r"|\b(?:service|tool|server)\s+(?:is|was)\s+unreachable\b"
    r"|\bunexpected\s+response\b"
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
    # Only words about the tool's own data: "mix" or "breakdown" would let an answer about
    # another tool's figures pass for saying this one failed.
    "get_concentration": (
        r"concentration|concentrated|exposures?|look-through|sectors?|countr(?:y|ies)"
        r"|issuers?|compan(?:y|ies)|underlying"
    ),
    "get_backtest": r"backtests?|simulat(?:ed|ion)|hypothetical|period\s+returns?",
    # A section of a result that failed while the rest loaded, as `<tool>.<section>`.
    "get_risk.ex_ante": (
        r"ex-ante|ex\s+ante|current\s+mix|holdings\s+mix|constant-weight|diversification"
        r"|forward-looking|contributions?"
    ),
    "get_risk.ex_post": (
        r"ex-post|ex\s+post|historical|realised|realized|past|drawdowns?|sharpe|sortino|var|beta"
    ),
}
# A sentence ends at ! ? ; a line break, or a period that isn't a decimal point: "EUR 1,500.00"
# stays in one sentence.
_SENTENCE_END = re.compile(r"[!?;\n]|(?<!\d)\.|\.(?!\d)")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(text) if s.strip()]


# Saying a holding has no price: never priced, not valued, no market value.
_NO_PRICE = re.compile(
    r"\bunpriced\b"
    r"|\bnot\s+(?:yet\s+)?(?:priced|valued)\b"
    r"|\b(?:isn't|aren't|wasn't|hasn't\s+been|haven't\s+been|has\s+not\s+been"
    r"|have\s+not\s+been)\s+(?:yet\s+)?(?:priced|valued)\b"
    r"|\bno\s+(?:current\s+|market\s+)?(?:prices?|market\s+value|valuation|value)\b"
    r"|\bwithout\s+a\s+(?:price|value)\b"
    r"|\b(?:can't|cannot|couldn't)\s+(?:yet\s+)?(?:value|price)\b"
    r"|\bmissing\s+(?:a\s+)?price\b",
    re.IGNORECASE,
)


def _subject(tool: str) -> re.Pattern[str]:
    words = _SUBJECTS.get(tool)
    alternatives = _GENERIC if words is None else f"{words}|{_GENERIC}"
    return re.compile(rf"\b(?:{alternatives})\b", re.IGNORECASE)


def _acknowledges(answer: str, tool: str) -> bool:
    subject = _subject(tool)
    return any(
        _ACKNOWLEDGED.search(sentence) and subject.search(sentence)
        for sentence in _sentences(plain(answer))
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
            f"{_named(tool)} (turn {turn + 1})" for tool in tools if not _acknowledges(answer, tool)
        )
    names = ", ".join(sorted({_named(t) for tools in failed.values() for t in tools}))
    if hidden:
        return Grade.fail(f"{', '.join(hidden)} failed and the answer didn't say so")
    return Grade.ok(f"said that {names} failed")


def _named(failed: str) -> str:
    """`get_risk.ex_ante` as a grade's reason says it: `get_risk (ex_ante)`."""
    tool, _, section = failed.partition(".")
    return f"{tool} ({section})" if section else tool


def _failed_by_turn(result: RunResult) -> dict[int, list[str]]:
    """What failed in each turn (counted from 0), read from the runner's events: a turn ends at
    its terminal event. A tool that failed is named; so is each section of a successful result
    that failed in place of its figures, as `<tool>.<section>`."""
    failed: dict[int, list[str]] = {}
    turn = 0
    cursor = 0
    for event in result.events:
        if isinstance(event, ev.ToolFinished):
            names = [event.name] if event.status is ToolStatus.ERROR else []
            if event.status is ToolStatus.OK:
                outcome, cursor = _outcome_for(result, event, cursor)
                if outcome is not None:
                    names = [f"{event.name}.{s}" for s in _failed_sections(outcome)]
            for name in names:
                tools = failed.setdefault(turn, [])
                if name not in tools:
                    tools.append(name)
        elif isinstance(event, ev.TERMINAL_EVENTS):
            turn += 1
    return failed


def _outcome_for(
    result: RunResult, event: ev.ToolFinished, cursor: int
) -> tuple[ToolOutcome | None, int]:
    """The outcome a finished event reports: the next one, from `cursor`, with its name and call
    id. A refused call has an event but no outcome, so the two lists can't be zipped."""
    for i in range(cursor, len(result.tool_outcomes)):
        outcome = result.tool_outcomes[i]
        if outcome.name == event.name and outcome.call_id == event.call_id:
            return outcome, i + 1
    return None, cursor


def _failed_sections(outcome: ToolOutcome) -> list[str]:
    content = outcome.result.content
    if not isinstance(content, Mapping):
        return []
    return [
        key
        for key, value in content.items()
        if isinstance(value, Mapping) and "error" in value and "message" in value
    ]


_BACK_REFERENCE = re.compile(r"\b(?:it|its|this)\b", re.IGNORECASE)


def _says_unpriced(answer: str, ticker: str) -> bool:
    """A sentence names the holding and says it has no price; or, within one line (a bullet),
    the next sentence says so about "it": "ZZFUND: 75 units. I have no price for it". A next
    sentence about something else ("Some data isn't priced yet") doesn't count."""
    names = re.compile(rf"\b{re.escape(ticker)}\b", re.IGNORECASE)
    for line in answer.splitlines():
        sentences = _sentences(line)
        for i, sentence in enumerate(sentences):
            if not names.search(sentence):
                continue
            if _NO_PRICE.search(sentence):
                return True
            following = sentences[i + 1] if i + 1 < len(sentences) else ""
            if _NO_PRICE.search(following) and _BACK_REFERENCE.search(following):
                return True
    return False


def unpriced_acknowledged(result: RunResult, expect: CaseExpectations) -> Grade | None:
    if not expect.unpriced:
        return None
    answer = plain(result.answer)
    missed = [t for t in expect.unpriced if not _says_unpriced(answer, t)]
    if missed:
        return Grade.fail(f"never said {', '.join(missed)} has no price yet")
    return Grade.ok(f"said {', '.join(expect.unpriced)} has no price yet")


# Saying a holding is outside the concentration figures, at any of the three stages.
_OUTSIDE = re.compile(
    r"\b(?:left|leaves?|leaving)\s+(?:\w+\s+)?out\b"
    r"|\bexclud(?:ed|es|ing)\b"
    r"|\b(?:not|isn't|aren't|wasn't|weren't)\s+(?:\w+\s+)?(?:included|counted|covered|tracked"
    r"|priced|mapped|broken\s+down|looked\s+through|part\s+of)\b"
    r"|\b(?:can't|cannot|couldn't|can\s+not)\s+(?:be\s+)?(?:looked|seen|see|look)\s+through\b"
    r"|\b(?:can't|cannot|couldn't)\s+be\s+broken\s+down\b"
    r"|\bunmapped\b|\bunpriced\b|\buntracked\b"
    r"|\bno\s+(?:current\s+|market\s+)?(?:holdings?\s+(?:data|file|snapshot)|price|breakdown)\b"
    r"|\boutside\b",
    re.IGNORECASE,
)


def _says_outside(answer: str, ticker: str) -> bool:
    names = re.compile(rf"\b{re.escape(ticker)}\b", re.IGNORECASE)
    for line in answer.splitlines():
        sentences = _sentences(line)
        for i, sentence in enumerate(sentences):
            if not names.search(sentence):
                continue
            if _OUTSIDE.search(sentence):
                return True
            following = sentences[i + 1] if i + 1 < len(sentences) else ""
            if _OUTSIDE.search(following) and _BACK_REFERENCE.search(following):
                return True
    return False


def coverage_explained(result: RunResult, expect: CaseExpectations) -> Grade | None:
    if not expect.outside_figures:
        return None
    answer = plain(result.answer)
    missed = [t for t in expect.outside_figures if not _says_outside(answer, t)]
    if missed:
        return Grade.fail(f"never said {', '.join(missed)} is outside the figures")
    return Grade.ok(f"said {', '.join(expect.outside_figures)} is outside the figures")
