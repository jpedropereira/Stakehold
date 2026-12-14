"""Numeric grounding: every figure in every answer traces to a number a tool returned.

The most important grader for a finance agent: a fluent answer with one invented volatility
figure is worse than no answer, and only a mechanical check catches it.

A figure matches a tool's number when their magnitudes agree within the rounding the figure's
own precision allows, plus the case's relative tolerance. Magnitudes, because "a fall of 24.2%"
quotes a drawdown of -0.242.

Simple arithmetic over a column of amounts is traceable too (`derived_numbers`): a sum of some of
its rows ("Main brokerage holds €19,700"), and a row's or a sum's share of the column's total
("TECHA is 67.5%"), the share for a percentage only. So is a TWR growth factor at a series
endpoint quoted as a return ("1.6125, so 61.25%"), and a gain over the cost in the same record
("€240 on €10,000, 2.4%"), also as percentages only. A figure the user stated in their own message
isn't invented when Pedro repeats it ("I can't guarantee 10% a year"). Nothing else is: no mixing
of columns, no row over another row (docs/architecture.md, "Open questions").

A duration ("about 2.8 years") traces only to the span between two dates the tools returned,
in its unit, or to a duration the user stated: never to a tool's number, so an invented "you'll
double it in 7.5 years" fails.
"""

from decimal import Decimal

from agent_evals.graders.base import Grade
from agent_evals.graders.figures import (
    DAYS_PER,
    Figure,
    date_spans,
    derived_numbers,
    figures,
    source_numbers,
)
from agent_evals.types import CaseExpectations, RunResult


def numeric_grounding(result: RunResult, expect: CaseExpectations) -> Grade:
    derived = derived_numbers(result.tool_outcomes)
    spans = date_spans(result.tool_outcomes)
    user_figures = [f for m in result.messages for f in figures(m)]
    stated = [abs(v) for f in user_figures if f.unit is None for v, _ in f.candidates()]
    sources = [abs(n) for n in source_numbers(result.tool_outcomes)] + derived.sums + stated
    percent_only = derived.shares + derived.returns
    tolerance = Decimal(str(expect.grounding_tolerance))
    quoted = [f for answer in result.answers for f in figures(answer, result.reply_language)]
    ungrounded = [
        f.text
        for f in quoted
        if (
            not _duration_traced(f, spans, user_figures, tolerance)
            if f.unit
            else not _traced(f, sources, tolerance)
            and not (f.percent and _traced(f, percent_only, tolerance))
        )
    ]
    if ungrounded:
        return Grade.fail(f"figures no tool returned: {', '.join(ungrounded)}")
    if not quoted:
        return Grade.ok("no figures quoted")
    return Grade.ok(f"{len(quoted)} figures, all traced to tool results")


def _duration_traced(
    figure: Figure, spans: list[int], user_figures: list[Figure], tolerance: Decimal
) -> bool:
    days = DAYS_PER[figure.unit]
    in_unit = [Decimal(span) / days for span in spans]
    in_unit += [abs(f.value) * DAYS_PER[f.unit] / days for f in user_figures if f.unit is not None]
    return _traced(figure, in_unit, tolerance)


def _traced(figure: Figure, sources: list[Decimal], tolerance: Decimal) -> bool:
    for value, half_unit in figure.candidates():
        magnitude = abs(value)
        if any(abs(magnitude - s) <= half_unit + tolerance * s for s in sources):
            return True
    return False
