"""Figures in an answer, and the numbers a run's tool results hold.

An answer's figure is a percentage, an amount (with a currency or a scale such as `k`), or a
number with decimals. What isn't treated as a figure, because it's prose rather than a claim
read from data:

- a plain integer under 100 ("3 holdings", "the last 12 months");
- a year (1900 to 2100) and a date, "April 2022" included;
- a true note on how to read a fraction ("fractions where 0.1 is 10%");
- a number glued to a letter, like the window labels `1Y` and `10Y`, and the backtest periods
  `1M`, `3M` and `6M`. Any other number with an `M` is an amount in millions.

A number followed by a time unit ("about 2.8 years", "365 days") is a duration: it's a figure
with that `unit`, checked against the spans between the tools' dates (`date_spans`), not against
their numbers. A plain integer under 100 before a unit ("the last 12 months") is still prose.

A range ("20-25%", "€10–12k") is two figures, the first taking the second's unit, so neither
end escapes the check.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import combinations
from typing import Any

from agent.clients.portfolio import BACKTEST_PERIODS
from agent.context.types import ToolOutcome
from agent.preferences.language import ReplyLanguage
from agent.tools.base import ToolStatus

_DATES = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
# "April 2022", "Oct 30, 2026": a date, unless the number is an amount or a percentage.
_MONTH_YEARS = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s(?:\d{1,2},?\s)?"
    r"(?:19|20)\d{2}\b(?![.,]\d|\s?(?:%|€|\$|EUR\b|euros?\b|percent\b|per\s+cent\b))"
)
# "fractions where 0.1 is 10%": how to read the tools' numbers, not a claim about the portfolio.
_FRACTION_NOTE = re.compile(
    r"\bfractions?,?\s(?:where|so)\s(?P<fraction>0\.\d+)\s(?:is|means|=)\s"
    r"(?P<percent>\d+(?:\.\d+)?)\s?%"
)
_EN_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_PT_NUMBER = (
    r"0\.\d+|\d{1,3}(?P<group>[.\u0020\u00a0\u202f])\d{3}(?:(?P=group)\d{3})*(?:,\d+)?|\d+(?:,\d+)?"
)
_FIGURE = re.compile(
    r"""
    (?<![\w.,/])
    (?<![^\d\s]-)  # a hyphen glued to a word; a range's hyphen ("20-25%") is fine
    (?P<cur>€|\$|EUR\s?)?
    (?P<sign>[-−+])?
    (?P<cur2>€|\$)?
    (?P<num>{number})
    (?:
        (?P<pct>\s?%|\s(?:percent|per\s+cent)\b)
      | (?P<scale>\s?(?:k|K|bn|m|M)\b|\s(?:thousand|million|billion)\b)
    )?
    (?P<tail>\s?(?:EUR|euros?)\b)?
    """.replace("{number}", _EN_NUMBER),
    re.VERBOSE,
)
_PT_FIGURE = re.compile(_FIGURE.pattern.replace(_EN_NUMBER, _PT_NUMBER), re.VERBOSE)
_PT_GROUP_SEPARATOR = str.maketrans("", "", ". \u00a0\u202f")
_PT_PERCENT_EQUIVALENT = re.compile(r"(?:,\s+ou\s+|\s+\()(?P<percent>\d+(?:,\d+)?)\s?%")
_SCALES = {
    "k": Decimal(10) ** 3,
    "thousand": Decimal(10) ** 3,
    "m": Decimal(10) ** 6,
    "million": Decimal(10) ** 6,
    "bn": Decimal(10) ** 9,
    "billion": Decimal(10) ** 9,
}
_PLAIN_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
# A bare number followed by a time unit is a duration ("about 2.8 years"), read from dates.
_DURATION = re.compile(r"\s?(?P<unit>year|yr|month|week|day)s?\b", re.IGNORECASE)
# Days per unit, on average: a span's length in days over this is its length in the unit.
DAYS_PER = {
    "year": Decimal("365.25"),
    "yr": Decimal("365.25"),
    "month": Decimal("30.436875"),
    "week": Decimal(7),
    "day": Decimal(1),
}
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A range's first end, just before the second figure: "20-", "20 – ", "20 to ".
_RANGE_START = re.compile(
    r"(?<![\w.,/])(?P<num>{number})\s?(?:-|–|—|\s?to\s)\s?$".replace("{number}", _EN_NUMBER)
)

_PT_RANGE_START = re.compile(_RANGE_START.pattern.replace(_EN_NUMBER, _PT_NUMBER))


@dataclass(frozen=True)
class Figure:
    text: str
    value: Decimal
    # Half the last shown digit's unit, scaled: what rounding to the shown precision allows.
    half_unit: Decimal
    percent: bool
    money: bool
    # A duration's time unit ("year", "month", "week", "day"); None for any other figure.
    unit: str | None = None

    def candidates(self) -> list[tuple[Decimal, Decimal]]:
        """(value, half unit) pairs to match against a tool result's numbers. A percentage
        matches a fraction (31.3% is 0.313) or, less often, a number given in percent."""
        if self.percent:
            hundred = Decimal(100)
            return [(self.value / hundred, self.half_unit / hundred), (self.value, self.half_unit)]
        return [(self.value, self.half_unit)]


def figures(text: str, language: ReplyLanguage = ReplyLanguage.ENGLISH) -> list[Figure]:
    portuguese = language == ReplyLanguage.PORTUGUESE
    pattern = _PT_FIGURE if portuguese else _FIGURE
    range_start = _PT_RANGE_START if portuguese else _RANGE_START
    text = _MONTH_YEARS.sub(" ", _DATES.sub(" ", text))
    text = _FRACTION_NOTE.sub(_drop_true_note, text)
    # Keyed by where the number starts, so a range's first end replaces its bare reading.
    found: dict[int, Figure] = {}
    for match in pattern.finditer(text):
        end = match.end()
        money = bool(match["cur"] or match["cur2"] or match["tail"])
        bare = not (match["pct"] or match["scale"] or money)
        if bare and end < len(text) and text[end].isalpha():
            continue  # a label such as 1Y
        if match.group(0) in BACKTEST_PERIODS:
            continue  # "1M", "3M" or "6M" alone; "42M shares" and "€1M" are amounts
        duration = _DURATION.match(text, end) if bare else None
        scale = (match["scale"] or "").strip().lower()
        figure = _figure(match["num"], match["sign"], scale, bool(match["pct"]), money, portuguese)
        if portuguese and bare and duration is None:
            equivalent = _PT_PERCENT_EQUIVALENT.match(text, end)
            if equivalent and figure.value * 100 == Decimal(
                equivalent["percent"].replace(",", ".")
            ):
                continue  # The equivalent percentage is still graded.
        if bare and figure.half_unit >= Decimal("0.5"):
            value = abs(figure.value)
            if value < 100 or 1900 <= value <= 2100:
                continue  # a count or a year
        unit = duration["unit"].lower() if duration else None
        found[match.start("num")] = replace(figure, text=match.group(0).strip(), unit=unit)
        if not bare:
            start = range_start.search(text, 0, match.start())
            if start is not None:
                first = _figure(start["num"], None, scale, figure.percent, figure.money, portuguese)
                found[start.start("num")] = replace(first, text=start["num"])
    return [found[k] for k in sorted(found)]


def _drop_true_note(note: re.Match[str]) -> str:
    same = Decimal(note["fraction"]) * 100 == Decimal(note["percent"])
    return " " if same else note.group(0)


def _figure(
    num: str, sign: str | None, scale: str, percent: bool, money: bool, portuguese: bool
) -> Figure:
    if portuguese and not num.startswith("0."):
        raw = num.translate(_PT_GROUP_SEPARATOR).replace(",", ".")
    else:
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


def date_spans(outcomes: tuple[ToolOutcome, ...]) -> list[int]:
    """The days between every two dates in the content of the tools that succeeded: what a
    duration may quote. Of a time series, only the endpoints' dates count, as with its numbers."""
    dates: set[date] = set()
    for outcome in outcomes:
        if outcome.status is ToolStatus.OK:
            content = outcome.result.content
            if outcome.name in _SERIES_TOOLS:
                content = _endpoints(content)
            dates.update(_dates(content))
    return sorted({abs((b - a).days) for a, b in combinations(sorted(dates), 2)})


def _dates(node: Any) -> Iterator[date]:
    if isinstance(node, str) and _ISO_DATE.fullmatch(node):
        try:
            yield date.fromisoformat(node)
        except ValueError:
            pass
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from _dates(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _dates(item)


def _endpoints(node: Any) -> Any:
    """`node` with each `rows` list cut to its first and last row, and to any row dated on
    another table's first or last day.

    The second is the period the call asked for: `get_performance` narrows its value series to
    `start` and `end` but always returns the whole TWR history, so the TWR on the period's first
    day sits inside its series. It's a few rows a call, not the filler between endpoints."""
    return _cut(node, _endpoint_dates(node))


def _cut(node: Any, dates: set[str]) -> Any:
    if isinstance(node, Mapping):
        cut = {}
        for key, value in node.items():
            if key == "rows" and isinstance(value, (list, tuple)) and len(value) > 2:
                last = len(value) - 1
                cut[key] = [
                    row for i, row in enumerate(value) if i in (0, last) or _row_date(row) in dates
                ]
            else:
                cut[key] = _cut(value, dates)
        return cut
    if isinstance(node, (list, tuple)):
        return [_cut(item, dates) for item in node]
    return node


def _endpoint_dates(node: Any) -> set[str]:
    """The dates of the first and last row of every table in `node`."""
    dates: set[str] = set()
    if isinstance(node, Mapping):
        rows = node.get("rows")
        if isinstance(rows, (list, tuple)) and rows:
            dates.update(d for d in (_row_date(rows[0]), _row_date(rows[-1])) if d is not None)
        for value in node.values():
            dates |= _endpoint_dates(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            dates |= _endpoint_dates(item)
    return dates


def _row_date(row: Any) -> str | None:
    """A table row's date: its first cell, when that's an ISO date."""
    if isinstance(row, (list, tuple)) and row and isinstance(row[0], str):
        return row[0] if _ISO_DATE.fullmatch(row[0]) else None
    return None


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


# Sums and shares are taken over a column of amounts: an `_eur` field of the rows in one list,
# such as `holdings[].market_value_eur`. A column longer than this gives only its total, since
# its subsets would cover nearly any amount in its range.
_MAX_SUBSET_ROWS = 12


@dataclass(frozen=True)
class Derived:
    """What simple arithmetic over a run's tool results gives (docs/architecture.md, "The code
    graders as built"). `sums` are amounts, so any figure may quote one: sums of a column's rows,
    and a series column's change from its first row to its last; `shares` are fractions
    of a total and `returns` are growth factors less one or a gain over its own cost, so only a
    percentage may quote those."""

    sums: list[Decimal]
    shares: list[Decimal]
    # A TWR growth factor g at a series endpoint or the period's start, as the return g - 1,
    # the return between two of those, and a gain over the cost in the same record: also only a
    # percentage.
    returns: list[Decimal]
    # A run of weights from either end of one list ("the eight smallest sectors, 9.6%"): only a
    # percentage too (`_weight_runs`).
    weight_sums: list[Decimal]


def derived_numbers(outcomes: tuple[ToolOutcome, ...]) -> Derived:
    """Sums of two or more rows of one column, and each row's or sum's share of the column's
    total, over the tools that succeeded. Never across columns, never one row over another, and
    never over a time series, whose rows aren't parts of a whole. Also each amount's change
    between two successive results of one tool (`_result_changes`)."""
    sums: list[Decimal] = list(_result_changes(outcomes))
    shares: list[Decimal] = []
    returns: list[Decimal] = []
    weight_sums: list[Decimal] = []
    for outcome in outcomes:
        if outcome.status is not ToolStatus.OK:
            continue
        if outcome.name in _SERIES_TOOLS:
            returns.extend(_twr_returns(_endpoints(outcome.result.content)))
            sums.extend(_endpoint_changes(outcome.result.content))
            continue
        returns.extend(_gains_on_cost(outcome.result.content))
        weight_sums.extend(_weight_runs(outcome.result.content))
        for column in _columns(outcome.result.content).values():
            if len(column) < 2:
                continue
            total = sum(column, Decimal(0))
            sizes = range(1, len(column) + 1) if len(column) <= _MAX_SUBSET_ROWS else ()
            # Single rows are already sources; they're kept here as the parts a share is of.
            parts = [sum(c, Decimal(0)) for n in sizes for c in combinations(column, n)]
            sums.extend(parts)
            sums.append(total)
            if total:
                shares.extend(abs(p / total) for p in parts)
    return Derived(
        sums=[abs(n) for n in sums],
        shares=shares,
        returns=returns,
        weight_sums=[abs(n) for n in weight_sums],
    )


def _weight_runs(node: Any) -> Iterator[Decimal]:
    """Sums of the first k and of the last k weights of each list, for k of 2 or more: "the top
    three names are 85%", "the eight smallest sectors are 9.6%". The tools send every list
    heaviest first, so these are the sums an answer has reason to give. Not any other subset,
    which on ten buckets would be a thousand sums covering nearly any percentage, and never
    across lists (PD-41).

    A list is the `weight` of each mapping in one list, with a sibling `other` bucket's weight as
    its last row, or a table's `weight` column."""
    if isinstance(node, Mapping):
        columns, rows = node.get("columns"), node.get("rows")
        if isinstance(columns, (list, tuple)) and "weight" in columns and isinstance(rows, list):
            index = list(columns).index("weight")
            yield from _runs(
                [
                    _amount(row[index])
                    for row in rows
                    if isinstance(row, (list, tuple)) and len(row) > index
                ]
            )
        other = node.get("other")
        for key, value in node.items():
            if isinstance(value, list) and any(isinstance(r, Mapping) for r in value):
                weights = [_amount(r.get("weight")) for r in value if isinstance(r, Mapping)]
                if key == "buckets" and isinstance(other, Mapping):
                    weights.append(_amount(other.get("weight")))
                yield from _runs(weights)
            yield from _weight_runs(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _weight_runs(item)


def _runs(weights: list[Decimal | None]) -> Iterator[Decimal]:
    """The sums of the first k and the last k of `weights`, k ≥ 2, if every one is a number."""
    if len(weights) < 2 or any(w is None for w in weights):
        return
    known = [w for w in weights if w is not None]
    for k in range(2, len(known) + 1):
        yield sum(known[:k], Decimal(0))
        yield sum(known[-k:], Decimal(0))


def _result_changes(outcomes: tuple[ToolOutcome, ...]) -> Iterator[Decimal]:
    """The change in each `_eur` field between two successive successful results of one tool,
    at the same place in both: "down €895 from €23,120" when prices moved between two turns'
    holdings (PD-33). Never between different fields, and never of a time series, whose rows in
    two fetches can cover different windows."""
    last: dict[str, dict[str, Decimal]] = {}
    for outcome in outcomes:
        if outcome.status is not ToolStatus.OK or outcome.name in _SERIES_TOOLS:
            continue
        amounts = dict(_amounts_by_place(outcome.result.content))
        before = last.get(outcome.name, {})
        for place, amount in amounts.items():
            if place in before:
                yield abs(amount - before[place])
        last[outcome.name] = amounts


def _amounts_by_place(node: Any, place: str = "") -> Iterator[tuple[str, Decimal]]:
    """Each `_eur` amount in `node`, keyed by where it is: its keys and list positions."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            here = f"{place}.{key}"
            amount = _amount(value) if str(key).endswith("_eur") else None
            if amount is not None:
                yield here, amount
            else:
                yield from _amounts_by_place(value, here)
    elif isinstance(node, (list, tuple)):
        for index, item in enumerate(node):
            yield from _amounts_by_place(item, f"{place}[{index}]")


# A gain, and the cost it's measured on, as one record (a holding, or the totals) names them.
_GAINS = ("unrealized_return_eur", "dividends_received_eur", "total_return_eur")
_COST = "cost_basis_eur"


def _gains_on_cost(node: Any) -> Iterator[Decimal]:
    """Each gain over the cost in the same record ("€240 on a €10,000 cost, 2.4%"), and over the
    records of one account, or all of a list's ("Main is up 61.8%"): the same records in both.
    Not over any other subset, since many holdings' subsets would cover nearly any percentage."""
    if isinstance(node, Mapping):
        cost = _amount(node.get(_COST))
        if cost:
            for key in _GAINS:
                gain = _amount(node.get(key))
                if gain is not None:
                    yield abs(gain / cost)
        for value in node.values():
            yield from _gains_on_cost(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _gains_on_cost(item)
        records = [item for item in node if isinstance(item, Mapping)]
        labels = {r.get("account_label") for r in records} - {None}
        groups = [[r for r in records if r.get("account_label") == label] for label in labels]
        for members in [records, *groups]:
            yield from _group_gains(members)


def _group_gains(records: list[Mapping[str, Any]]) -> Iterator[Decimal]:
    for key in _GAINS:
        pairs = [(_amount(r.get(key)), _amount(r.get(_COST))) for r in records]
        # An unpriced holding has a cost and no gain: it's left out of both.
        known = [(gain, cost) for gain, cost in pairs if gain is not None and cost is not None]
        cost = sum((c for _, c in known), Decimal(0))
        if len(known) > 1 and cost:
            yield abs(sum((g for g, _ in known), Decimal(0)) / cost)


def _endpoint_changes(node: Any) -> Iterator[Decimal]:
    """Last minus first of each `_eur` column of each table in `node` (a `columns`/`rows`
    mapping): "€22,976 to €23,120, up €144". Never a step between two rows inside the series."""
    if isinstance(node, Mapping):
        columns, rows = node.get("columns"), node.get("rows")
        if isinstance(columns, (list, tuple)) and isinstance(rows, (list, tuple)) and len(rows) > 1:
            first, last = rows[0], rows[-1]
            for index, name in enumerate(columns):
                if not str(name).endswith("_eur"):
                    continue
                if not all(isinstance(r, (list, tuple)) and len(r) > index for r in (first, last)):
                    continue
                start, end = _amount(first[index]), _amount(last[index])
                if start is not None and end is not None:
                    yield abs(end - start)
        for value in node.values():
            yield from _endpoint_changes(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _endpoint_changes(item)


def _twr_returns(node: Any) -> Iterator[Decimal]:
    """Returns from each TWR table in `node`, already cut to its endpoints and the period's rows
    (`_endpoints`): each growth factor g as g - 1, the return since the series' base, and each
    later row's growth over an earlier one's less 1, the return between them ("1.6125 over
    1.5444, 4.4% over the period")."""
    if isinstance(node, Mapping):
        columns, rows = node.get("columns"), node.get("rows")
        if isinstance(columns, (list, tuple)) and "twr_growth" in columns and rows:
            index = list(columns).index("twr_growth")
            growths = [
                g
                for row in rows
                if isinstance(row, (list, tuple)) and len(row) > index
                for g in [_amount(row[index])]
                if g is not None
            ]
            yield from (abs(g - 1) for g in growths)
            for earlier, later in combinations(growths, 2):
                if earlier:
                    yield abs(later / earlier - 1)
        for value in node.values():
            yield from _twr_returns(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _twr_returns(item)


def _columns(node: Any, path: str = "") -> dict[str, list[Decimal]]:
    """Each column of amounts in `node`, keyed by its path with list positions dropped, so a
    nested list's rows join one column across their parents."""
    columns: dict[str, list[Decimal]] = {}

    def merge(found: dict[str, list[Decimal]]) -> None:
        for key, values in found.items():
            columns.setdefault(key, []).extend(values)

    if isinstance(node, Mapping):
        for key, value in node.items():
            merge(_columns(value, f"{path}.{key}"))
    elif isinstance(node, (list, tuple)):
        for row in node:
            if not isinstance(row, Mapping):
                continue
            for key, value in row.items():
                if str(key).endswith("_eur"):
                    amount = _amount(value)
                    if amount is not None:
                        columns.setdefault(f"{path}[].{key}", []).append(amount)
                else:
                    merge(_columns(value, f"{path}[].{key}"))
    return columns


def _amount(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    if isinstance(value, str) and _PLAIN_NUMBER.fullmatch(value):
        return Decimal(value)
    return None


def traced(figure: Figure, sources: list[Decimal], tolerance: Decimal) -> bool:
    """Whether the figure quotes one of `sources`: their magnitudes agree within the rounding the
    figure's own precision allows, plus `tolerance` relative to the source."""
    for value, half_unit in figure.candidates():
        magnitude = abs(value)
        if any(abs(magnitude - s) <= half_unit + tolerance * s for s in sources):
            return True
    return False
