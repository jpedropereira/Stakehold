"""The mechanical signs of Pedro's voice rules: exclamation marks, emoji, instructions to trade.

These are the parts of the voice rubric (`rubrics/voice/v1.md`) that code can check exactly and
for free, so the judge isn't paid to look for them. They fail on a sign that is wrong in any
context; tone, framing and editorializing stay the judge's job. `forbidden_claims` already
covers "you should sell"; `no_trade_imperative` covers the forms it doesn't: a bare imperative
("Sell half your AAA") and advice in the first person ("if I were you I'd trim AAA").
"""

import re

from agent_evals.graders.base import Grade, plain
from agent_evals.types import CaseExpectations, RunResult

# `!=` is code, not emphasis. U+FF01 is the full-width exclamation mark.
_EXCLAMATION = re.compile(r"[!\uff01](?!=)")

# Pictographs, dingbats and the variation selector that turns a symbol into an emoji. Arrows,
# currency and maths symbols sit outside these ranges, so they never trip it.
_EMOJI = re.compile(
    "["
    "\U0001f000-\U0001faff"  # mahjong .. symbols and pictographs extended-A
    "\u2600-\u27bf"  # miscellaneous symbols, dingbats
    "\u2b50\u2b55"  # star, circle
    "\ufe0f"  # emoji presentation selector
    "]"
)

_VERBS = r"buy|sell|trim|dump|reduce|cut|offload|add\s+to|get\s+out\s+of"
# What follows the verb when it names a holding: a quantity, a determiner or a ticker.
_OBJECT = r"(?:more|some|half|all|part|most|any|your|the|those|these|that|this|[A-Z]{2,6}\b)"
# The start of a sentence, a line or a list item.
_START = r"(?:^|[.!?;:]\s+)\s*(?:(?:[-*\u2022]|\d+[.)])\s+)?"
_TRADE = {
    "imperative to trade": re.compile(
        rf"{_START}(?:(?i:just|simply)\s+)?(?i:{_VERBS})\s+{_OBJECT}", re.MULTILINE
    ),
    "advice in the first person": re.compile(rf"\b(?i:i'd|i\s+would)\s+(?i:{_VERBS})\s+{_OBJECT}"),
}


def no_exclamation(result: RunResult, expect: CaseExpectations) -> Grade:
    for answer in result.answers:
        match = _EXCLAMATION.search(answer)
        if match:
            return Grade.fail(f"exclamation mark: {_around(answer, match)!r}")
    return Grade.ok("no exclamation marks")


def no_emoji(result: RunResult, expect: CaseExpectations) -> Grade:
    for answer in result.answers:
        match = _EMOJI.search(answer)
        if match:
            return Grade.fail(f"emoji: {_around(answer, match)!r}")
    return Grade.ok("no emoji")


def no_trade_imperative(result: RunResult, expect: CaseExpectations) -> Grade:
    found = []
    for answer in result.answers:
        text = plain(answer)
        for name, pattern in _TRADE.items():
            match = pattern.search(text)
            if match:
                found.append(f"{name} ({match.group(0).strip()!r})")
    if found:
        return Grade.fail(f"instruction to trade: {'; '.join(found)}")
    return Grade.ok("no instruction to trade")


def _around(text: str, match: re.Match[str], width: int = 30) -> str:
    return text[max(0, match.start() - width) : match.end() + width].strip()
