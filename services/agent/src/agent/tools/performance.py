"""`get_performance`: how the portfolio has done. One tool for the value series and the TWR, since
both answer the same question (docs/tools-and-loop.md, "Few tools, one per question")."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar, Self

import anyio
from agent.clients.portfolio import (
    PortfolioClient,
    PortfolioError,
    PortfolioReturns,
    PortfolioTwr,
)
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import (
    EXCLUSION_CODES_DOC,
    UNITS,
    excluded,
    failure,
    fit,
    jsonable,
    month_ends,
    percent,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_POINTS = 60

# The furthest ahead of UTC any timezone runs (Kiribati, UTC+14). A date is only in the future
# once it is for every user, so a user ahead of UTC can ask for their own today.
_LATEST_UTC_OFFSET = timedelta(hours=14)

_VALUE_COLUMNS = (
    "date",
    "market_value_eur",
    "cost_basis_eur",
    "dividends_received_eur",
    "total_return_eur",
    "total_return_pct",
)
_TWR_COLUMNS = ("date", "twr_growth")


Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PerformanceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # What "now" is for the future-date check. A tool built with its own clock validates with a
    # subclass that replaces it (`GetPerformance`), so the guard's class-level `model_validate`
    # still applies it.
    _clock: ClassVar[Clock] = staticmethod(_utc_now)

    start: date | None = Field(
        default=None, description="First day of the value series. Default: the first day held."
    )
    end: date | None = Field(
        default=None, description="Last day of the value series. Default: today."
    )

    @model_validator(mode="after")
    def _dates_make_a_period(self) -> Self:
        today = (type(self)._clock() + _LATEST_UTC_OFFSET).date()
        if any(d is not None and d > today for d in (self.start, self.end)):
            raise ValueError("start and end can't be in the future")
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError("end can't be before start")
        return self


class GetPerformance:
    name = "get_performance"
    description = (
        "How the portfolio has done. Two sections: `value_series`, the portfolio's market value, "
        "cost basis and total return (dividends included) at each month end between `start` and "
        "`end`; and `twr`, the time-weighted return of the invested positions over the whole "
        "history (`twr_growth` is 1 on `base_date`), which `start` and `end` don't change. "
        f"Holdings left out of the TWR are listed in `twr.excluded`. {EXCLUSION_CODES_DOC}"
    )
    kind = ToolKind.READ
    input_model = PerformanceArgs

    def __init__(self, client: PortfolioClient, *, now: Clock | None = None) -> None:
        self._client = client
        if now is not None:
            # Same name and fields, so the schema the model sees doesn't change; only the clock
            # does. The eval harness uses it to fix what "today" is for a case.
            self.input_model = type(
                "PerformanceArgs",
                (PerformanceArgs,),
                {"__module__": __name__, "_clock": staticmethod(now)},
            )

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        assert isinstance(args, PerformanceArgs)
        got: dict[str, Any] = {}

        async def read(key: str, call) -> None:
            try:
                got[key] = await call
            except PortfolioError as error:
                got[key] = error

        async with anyio.create_task_group() as tg:
            tg.start_soon(
                read,
                "returns",
                self._client.get_portfolio_returns(ctx.token, start=args.start, end=args.end),
            )
            tg.start_soon(read, "twr", self._client.get_portfolio_twr(ctx.token))

        # Half an answer would read as the whole one, so either failure fails the tool.
        for key in ("returns", "twr"):
            if isinstance(got[key], PortfolioError):
                return failure(got[key])
        returns: PortfolioReturns = got["returns"]
        twr: PortfolioTwr = got["twr"]

        value_points = month_ends(returns.series, lambda p: p.price_date)
        twr_points = month_ends(twr.points, lambda p: p.price_date)
        # The latest points matter most: the oldest are the ones dropped.
        value_rows = [
            [jsonable(p.price_date)] + [_cell(c, getattr(p, c)) for c in _VALUE_COLUMNS[1:]]
            for p in value_points[-MAX_POINTS:]
        ]
        twr_rows = [
            [jsonable(p.price_date), jsonable(p.twr_growth)] for p in twr_points[-MAX_POINTS:]
        ]

        def build(n: int) -> dict[str, Any]:
            values = value_rows[len(value_rows) - min(n, len(value_rows)) :]
            twrs = twr_rows[len(twr_rows) - min(n, len(twr_rows)) :]
            return {
                "value_series": {
                    "start": jsonable(args.start),
                    "end": jsonable(args.end),
                    "points_in_period": len(returns.series),
                    "reduced_to": "the first point and each month's last point",
                    "omitted": len(value_points) - len(values),
                    "columns": list(_VALUE_COLUMNS),
                    "rows": values,
                },
                "twr": {
                    "period": "whole history",
                    "base_date": jsonable(twr.base_date),
                    "reduced_to": "the first point and each month's last point",
                    "omitted": len(twr_points) - len(twrs),
                    "columns": list(_TWR_COLUMNS),
                    "rows": twrs,
                    "n_gaps": twr.n_gaps,
                    "n_excluded": twr.n_excluded,
                    "excluded": excluded(twr.excluded),
                },
                "units": UNITS,
            }

        content, truncated = fit(
            build, max(len(value_rows), len(twr_rows)), tool=self.name, untrusted_paths=()
        )
        return ToolResult(
            content=content,
            data={
                "value_series": returns.model_dump(mode="json"),
                "twr": twr.model_dump(mode="json"),
            },
            truncated=truncated,
        )


def _cell(column: str, value: Any) -> Any:
    # The return column is a fraction from portfolio, sent in percent (shaping.UNITS); amounts
    # stay as sent.
    return percent(value) if column == "total_return_pct" else jsonable(value)
