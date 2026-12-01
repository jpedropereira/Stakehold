"""Figures in an answer, and the numbers a run's tool results hold.

An answer's figure is a percentage, an amount (with a currency or a scale such as `k`), or a
number with decimals. What isn't treated as a figure, because it's prose rather than a claim
read from data:

- a plain integer under 100 ("3 holdings", "the last 12 months");
- a year (1900 to 2100) and a date;
- a number glued to a letter, like the window labels `1Y` and `10Y`.

A range ("20-25%", "€10–12k") is two figures, the first taking the second's unit, so neither
end escapes the check.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from agent.context.types import ToolOutcome
from agent.tools.base import ToolStatus

_DATES = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_FIGURE = re.compile(
    r"""
    (?<![\w.,/])
    (?<![^\d\s]-)  # a hyphen glued to a word; a range's hyphen ("20-25%") is fine
    (?P<cur>€|\$|EUR\s?)?
    (?P<sign>[-−+])?
    (?P<cur2>€|\$)?
    (?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)
    (?:
        (?P<pct>\s?%|\s(?:percent|per\s+cent)\b)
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
# A range's first end, just before the second figure: "20-", "20 – ", "20 to ".
_RANGE_START = re.compile(
    r"(?<![\w.,/])(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(?:-|–|—|\s?to\s)\s?$"
)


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
    # Keyed by where the number starts, so a range's first end replaces its bare reading.
    found: dict[int, Figure] = {}
    for match in _FIGURE.finditer(text):
        end = match.end()
        money = bool(match["cur"] or match["cur2"] or match["tail"])
        bare = not (match["pct"] or match["scale"] or money)
        if bare and end < len(text) and text[end].isalpha():
            continue  # a label such as 1Y
        scale = (match["scale"] or "").strip().lower()
        figure = _figure(match["num"], match["sign"], scale, bool(match["pct"]), money)
        if bare and figure.half_unit >= Decimal("0.5"):
            value = abs(figure.value)
            if value < 100 or 1900 <= value <= 2100:
                continue  # a count or a year
        found[match.start("num")] = replace(figure, text=match.group(0).strip())
        if not bare:
            start = _RANGE_START.search(text, 0, match.start())
            if start is not None:
                first = _figure(start["num"], None, scale, figure.percent, figure.money)
                found[start.start("num")] = replace(first, text=start["num"])
    return [found[k] for k in sorted(found)]


def _figure(num: str, sign: str | None, scale: str, percent: bool, money: bool) -> Figure:
    raw = num.replace(",", "")
    value = Decimal(raw)
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    half_unit = Decimal(5) * Decimal(10) ** -(decimals + 1)
    if scale:
        factor = _SCALES[scale]
        value, half_unit = value * factor, half_unit * factor
    if sign in ("-", "−"):
        value = -value
    return Figure(text=num, value=value, half_unit=half_unit, percent=percent, money=money)


# Tools whose `rows` are a time series. Only a series' first and last rows are sources: in the
# synthetic worlds the rows between are straight-line filler that covers every value from the
# first to the last, so any invented amount in that span would match one of them.
_SERIES_TOOLS = frozenset({"get_performance"})


def source_numbers(outcomes: tuple[ToolOutcome, ...]) -> list[Decimal]:
    """Every number in the content the model was shown by tools that succeeded. A failed or
    refused call's content is an error message, not data, so it's no source for a figure.

    Digits in a key count too: `var_95` is where a "95% VaR" comes from. Of a time series, only
    the endpoints count (`_SERIES_TOOLS`).
    """
    numbers: list[Decimal] = []
    for outcome in outcomes:
        if outcome.status is ToolStatus.OK:
            content = outcome.result.content
            if outcome.name in _SERIES_TOOLS:
                content = _endpoints(content)
            numbers.extend(_walk(content))
    return numbers


def _endpoints(node: Any) -> Any:
    """`node` with each `rows` list cut to its first and last row."""
    if isinstance(node, Mapping):
        cut = {}
        for key, value in node.items():
            if key == "rows" and isinstance(value, (list, tuple)) and len(value) > 2:
                cut[key] = [value[0], value[-1]]
            else:
                cut[key] = _endpoints(value)
        return cut
    if isinstance(node, (list, tuple)):
        return [_endpoints(item) for item in node]
    return node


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
