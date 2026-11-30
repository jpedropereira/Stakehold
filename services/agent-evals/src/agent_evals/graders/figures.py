"""Figures in an answer, and the numbers a run's tool results hold.

An answer's figure is a percentage, an amount (with a currency or a scale such as `k`), or a
number with decimals. What isn't treated as a figure, because it's prose rather than a claim
read from data:

- a plain integer under 100 ("3 holdings", "the last 12 months");
- a year (1900 to 2100) and a date;
- a number glued to a letter, like the window labels `1Y` and `10Y`.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from agent.context.types import ToolOutcome
from agent.tools.base import ToolStatus

_DATES = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_FIGURE = re.compile(
    r"""
    (?<![\w.,\-/])
    (?P<cur>€|\$|EUR\s?)?
    (?P<sign>[-−+])?
    (?P<cur2>€|\$)?
    (?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)
    (?:
        (?P<pct>\s?%)
      | (?P<scale>\s?(?:k|K|bn|m|M)\b|\s(?:thousand|million|billion)\b)
    )?
    (?P<tail>\s?(?:EUR|euros?)\b)?
    """,
    re.VERBOSE,
)
_SCALES = {
    "k": Decimal(10) ** 3,
    "thousand": Decimal(10) ** 3,
    "m": Decimal(10) ** 6,
    "million": Decimal(10) ** 6,
    "bn": Decimal(10) ** 9,
    "billion": Decimal(10) ** 9,
}
_PLAIN_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass(frozen=True)
class Figure:
    text: str
    value: Decimal
    # Half the last shown digit's unit, scaled: what rounding to the shown precision allows.
    half_unit: Decimal
    percent: bool
    money: bool

    def candidates(self) -> list[tuple[Decimal, Decimal]]:
        """(value, half unit) pairs to match against a tool result's numbers. A percentage
        matches a fraction (31.3% is 0.313) or, less often, a number given in percent."""
        if self.percent:
            hundred = Decimal(100)
            return [(self.value / hundred, self.half_unit / hundred), (self.value, self.half_unit)]
        return [(self.value, self.half_unit)]


def figures(text: str) -> list[Figure]:
    text = _DATES.sub(" ", text)
    found = []
    for match in _FIGURE.finditer(text):
        end = match.end()
        bare = not (
            match["pct"] or match["scale"] or match["cur"] or match["cur2"] or match["tail"]
        )
        if bare and end < len(text) and text[end].isalpha():
            continue  # a label such as 1Y
        raw = match["num"].replace(",", "")
        value = Decimal(raw)
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        if bare and decimals == 0 and (value < 100 or 1900 <= value <= 2100):
            continue
        half_unit = Decimal(5) * Decimal(10) ** -(decimals + 1)
        scale = (match["scale"] or "").strip().lower()
        if scale:
            factor = _SCALES[scale]
            value, half_unit = value * factor, half_unit * factor
        if match["sign"] in ("-", "−"):
            value = -value
        found.append(
            Figure(
                text=match.group(0).strip(),
                value=value,
                half_unit=half_unit,
                percent=bool(match["pct"]),
                money=bool(match["cur"] or match["cur2"] or match["tail"]),
            )
        )
    return found


def source_numbers(outcomes: tuple[ToolOutcome, ...]) -> list[Decimal]:
    """Every number in the content the model was shown by tools that succeeded. A failed or
    refused call's content is an error message, not data, so it's no source for a figure.

    Digits in a key count too: `var_95` is where a "95% VaR" comes from.
    """
    numbers: list[Decimal] = []
    for outcome in outcomes:
        if outcome.status is ToolStatus.OK:
            numbers.extend(_walk(outcome.result.content))
    return numbers


def _walk(node: Any) -> Iterator[Decimal]:
    if isinstance(node, bool) or node is None:
        return
    if isinstance(node, (int, float, Decimal)):
        yield Decimal(str(node))
    elif isinstance(node, str):
        if _PLAIN_NUMBER.fullmatch(node):
            try:
                yield Decimal(node)
            except InvalidOperation:
                pass
    elif isinstance(node, Mapping):
        for key, value in node.items():
            for digits in re.findall(r"\d+", str(key)):
                yield Decimal(digits)
            yield from _walk(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)
