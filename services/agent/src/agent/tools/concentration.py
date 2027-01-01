"""`get_concentration`: what the user is really exposed to, by looking through the funds of the
current holdings mix to what they hold (docs/tools-and-loop.md, "The tools").

This is the first tool whose result carries text from outside the app: issuer names, locations
and bucket labels from the providers' holdings files. Each is held to the per-field allowlist
before the model sees it, and still listed as untrusted (docs/architecture.md, "Imitation").
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from agent.clients.portfolio import (
    HoldingsMix,
    LookThrough,
    LookThroughAsset,
    LookThroughBucket,
    LookThroughConcentration,
    LookThroughDimension,
    LookThroughExposures,
    LookThroughName,
    PortfolioClient,
    PortfolioError,
)
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import (
    NOT_MEASURED_DOC,
    NOTHING_MEASURABLE,
    UNITS,
    AssetKindCode,
    AssetStatusCode,
    BucketKindCode,
    allowlisted,
    code,
    concentration_reason_code,
    failure,
    fit,
    jsonable,
    left_out_of_mix,
    no_priced_holdings,
    note_code,
    percent,
)
from pydantic import BaseModel, ConfigDict

# Per dimension, the heaviest buckets; the rest are summed into one `other`.
MAX_BUCKETS = 10

# What every weight is a share of (portfolio's look_through/flows.py and calculator.py).
DENOMINATOR = (
    "the market value of the holdings in `holdings.included` and `holdings.included_unmapped`, "
    "rescaled to 100% over them; `left_out_by_look_through` and `left_out_of_mix` aren't in it"
)

ISSUER_PATH = "names.top[].issuer"
LOCATION_PATH = "names.top[].location"
BUCKET_LABEL_PATH = "dimensions[].buckets[].label"
UNTRUSTED_PATHS = (ISSUER_PATH, LOCATION_PATH, BUCKET_LABEL_PATH)


class ConcentrationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetConcentration:
    name = "get_concentration"
    description = (
        "What the portfolio is really exposed to: the current holdings mix with each fund looked"
        " through to what it holds. `denominator` says what every weight is a share of. "
        "`holdings` sorts each holding: `included` (in the figures: look_through, a fund broken "
        "down to its lines; direct, a stock, with `matched_in` naming a fund whose line "
        "describes it; commodity), `included_unmapped` (in the denominator but not broken down, "
        "so it sits in an unmapped bucket of every dimension except trading currency, which "
        "counts its own listing currency (unknown if that isn't known), and isn't among the "
        "names; `note` says why: no_holdings_data, never_ingested, no_snapshot, "
        "snapshot_unavailable (the "
        "data couldn't be fetched), unknown_etc or other), `left_out_by_look_through` (sent but "
        "left out, and the others' weights rescaled to 100% without it; code not_tracked, failed"
        " or other) and `left_out_of_mix` (never sent; code unpriced, non_positive_weight, "
        "over_cap or other). `coverage` gives the denominator's share by how it was resolved: "
        "look_through, direct_matched, direct_unmatched, commodity and unmapped. `dimensions` "
        "splits the exposure by listing currency of holdings, trading currency, sector, country "
        "and asset class: each has its heaviest buckets (a bucket with no `kind` is the "
        "provider's own label; otherwise its kind is unknown (the provider gave none), unmapped "
        "or other), the rest summed as `other`, and its concentration (the shares of the top 1, "
        "5 and 10 buckets, the share that is known, the Herfindahl index and the effective "
        "number of buckets; when those two are null, `reason` says why: nothing_known or other)."
        " `names` has the heaviest underlying companies, each with its weight of the whole "
        "denominator and `sources`, the held tickers it comes through: the stock itself when "
        "held directly and each fund that holds it. The split of its weight between those "
        "sources isn't given. `snapshots` gives the date each fund's holdings file was "
        "downloaded (`scraped_on`), not the fund's own as-of date. "
        f"{NOT_MEASURED_DOC}"
    )
    kind = ToolKind.READ
    input_model = ConcentrationArgs

    def __init__(self, client: PortfolioClient) -> None:
        self._client = client

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        try:
            # The mix is portfolio's, never the model's (docs/tools-and-loop.md, "Where a mix
            # comes from"). An empty one isn't sent: the route refuses it.
            mix = await self._client.get_holdings_mix(ctx.token)
            if not mix.assets:
                return _result(no_priced_holdings(mix), mix, None)
            look = await self._client.get_look_through(ctx.token, mix=mix.mix())
        except PortfolioError as error:
            return failure(error)

        holdings = _holdings(look.assets, mix)
        if look.exposures is None:
            content = {"measured": False, "code": NOTHING_MEASURABLE, "holdings": holdings}
            return _result(content, mix, look)

        exposures = look.exposures
        dimensions = [_dimension(key, d) for key, d in exposures.dimensions.items()]
        names = [
            {
                "issuer": _issuer(n),
                "location": (
                    None if n.location is None else allowlisted(n.location, field=LOCATION_PATH)
                ),
                "weight": percent(n.weight),
                "sources": list(n.sources),
            }
            for n in exposures.names.top
        ]

        def build(n: int) -> dict[str, Any]:
            return {
                "measured": True,
                "denominator": DENOMINATOR,
                "holdings": holdings,
                "coverage": {k: percent(v) for k, v in exposures.coverage.items()},
                "dimensions": dimensions,
                "names": {
                    "top": names[:n],
                    "omitted": len(names) - min(n, len(names)),
                    "n_names": exposures.names.n_names,
                    "concentration": _concentration(exposures.names.concentration),
                },
                "snapshots": _snapshots(exposures),
                "units": UNITS,
            }

        # The names are the part that gives way: the lightest of them first.
        content, truncated = fit(build, len(names), tool=self.name, untrusted_paths=UNTRUSTED_PATHS)
        return _result(content, mix, look, truncated)


def _result(
    content: dict[str, Any], mix: HoldingsMix, look: LookThrough | None, truncated: bool = False
) -> ToolResult:
    return ToolResult(
        content=content,
        data={
            "holdings_mix": mix.model_dump(mode="json"),
            "look_through": None if look is None else look.model_dump(mode="json"),
        },
        untrusted_paths=UNTRUSTED_PATHS,
        truncated=truncated,
    )


def _holdings(assets: Sequence[LookThroughAsset], mix: HoldingsMix) -> dict[str, Any]:
    """Each holding by whether it's in the denominator, so an answer can say what the figures
    cover: in it and broken down, in it but unmapped, or left out at one of two stages."""
    included, unmapped, left_out = [], [], []
    for a in assets:
        status = code(AssetStatusCode, a.status)
        if status is not AssetStatusCode.INCLUDED:
            left_out.append({"ticker": a.ticker, "code": status.value})
            continue
        kind = code(AssetKindCode, a.kind)
        if kind is AssetKindCode.UNMAPPED:
            note = note_code(a.note)
            unmapped.append(
                {
                    "ticker": a.ticker,
                    "weight": percent(a.weight),
                    "note": None if note is None else note.value,
                }
            )
            continue
        asset: dict[str, Any] = {"ticker": a.ticker, "kind": kind.value}
        if a.weight is not None:
            asset["weight"] = percent(a.weight)
        if a.matched_in is not None:
            asset["matched_in"] = a.matched_in
        included.append(asset)
    return {
        "included": included,
        "included_unmapped": unmapped,
        "left_out_by_look_through": left_out,
        "left_out_of_mix": left_out_of_mix(mix),
    }


def _dimension(key: str, d: LookThroughDimension) -> dict[str, Any]:
    # portfolio sends the buckets heaviest first.
    kept, rest = d.buckets[:MAX_BUCKETS], d.buckets[MAX_BUCKETS:]
    return {
        # `key` and `label` are portfolio's own names for the dimension, not provider text.
        "key": key,
        "label": d.label,
        "buckets": [_bucket(b) for b in kept],
        "other": (
            None
            if not rest
            else {
                "n_buckets": len(rest),
                "weight": percent(sum((b.weight for b in rest), Decimal(0))),
            }
        ),
        "concentration": _concentration(d.concentration),
    }


def _issuer(n: LookThroughName) -> str:
    """A stock no fund holds is named by its own ticker, which may hold `=` or `^` (GC=F). That
    text is the user's held ticker, already sent in `sources`, so it skips the allowlist."""
    return n.issuer if n.issuer in n.sources else allowlisted(n.issuer, field=ISSUER_PATH)


def _bucket(b: LookThroughBucket) -> dict[str, Any]:
    bucket = {"label": allowlisted(b.label, field=BUCKET_LABEL_PATH), "weight": percent(b.weight)}
    # Nearly every bucket is a provider's own label, so only another kind is stated: on fifty
    # labelled buckets that's room for more names under the cap.
    kind = code(BucketKindCode, b.kind)
    if kind is not BucketKindCode.KNOWN:
        bucket["kind"] = kind.value
    return bucket


def _concentration(c: LookThroughConcentration) -> dict[str, Any]:
    reason = concentration_reason_code(c.reason)
    return {
        "top_shares": {str(k): percent(v) for k, v in c.top_shares.items()},
        "known_share": percent(c.known_share),
        "herfindahl": jsonable(c.herfindahl),
        "effective_n": jsonable(c.effective_n),
        "reason": None if reason is None else reason.value,
    }


def _snapshots(exposures: LookThroughExposures) -> list[dict[str, Any]]:
    # data-store stores the day it downloaded a fund's holdings file as the snapshot's date
    # (its docs/schema.md, `as_of_date`), so that's what it is called here.
    return [{"ticker": s.ticker, "scraped_on": jsonable(s.as_of_date)} for s in exposures.snapshots]
