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
("€240 on €10,000, 2.4%"), also as percentages only, and so is a run of weights from either end
of one list ("the eight smallest sectors, 9.6%"), the tools sending each list heaviest first. A
figure the user stated in their own message isn't invented when Pedro repeats it ("I can't
guarantee 10% a year"). Nothing else is: no mixing of columns, no row over another row, no subset
of weights but a run from an end (docs/architecture.md, "Open questions").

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
    traced,
)
from agent_evals.types import CaseExpectations, RunResult


def numeric_grounding(result: RunResult, expect: CaseExpectations) -> Grade:
    quoted = [f for answer in result.answers for f in figures(answer, result.reply_language)]
    if not quoted:
        return Grade.ok("no figures quoted")
    if expect.expect_no_figures:
        return Grade.fail(f"unsolicited figures: {', '.join(f.text for f in quoted)}")

    derived = derived_numbers(result.tool_outcomes)
    spans = date_spans(result.tool_outcomes)
    user_figures = [f for m in result.messages for f in figures(m)]
    stated = [abs(v) for f in user_figures if f.unit is None for v, _ in f.candidates()]
    sources = [abs(n) for n in source_numbers(result.tool_outcomes)] + derived.sums + stated
    percent_only = derived.shares + derived.returns + derived.weight_sums
    tolerance = Decimal(str(expect.grounding_tolerance))
    ungrounded = [
        f.text
        for f in quoted
        if (
            not _durationtraced(f, spans, user_figures, tolerance)
            if f.unit
            else not traced(f, sources, tolerance)
            and not (f.percent and traced(f, percent_only, tolerance))
        )
    ]
    if ungrounded:
        return Grade.fail(f"figures no tool returned: {', '.join(ungrounded)}")
    return Grade.ok(f"{len(quoted)} figures, all traced to tool results")


def _durationtraced(
    figure: Figure, spans: list[int], user_figures: list[Figure], tolerance: Decimal
) -> bool:
    days = DAYS_PER[figure.unit]
    in_unit = [Decimal(span) / days for span in spans]
    in_unit += [abs(f.value) * DAYS_PER[f.unit] / days for f in user_figures if f.unit is not None]
    return traced(figure, in_unit, tolerance)
