"""`get_concentration`: what the user is really exposed to, by looking through the funds of the
current holdings mix to what they hold (docs/tools-and-loop.md, "The tools").

This is the first tool whose result carries text from outside the app: issuer names, locations
and bucket labels from the providers' holdings files. Each is held to the per-field allowlist
before the model sees it, and still listed as untrusted (docs/architecture.md, "Imitation").
"""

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
    PortfolioClient,
    PortfolioError,
)
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.shaping import (
    MIX_EXCLUSION_DOC,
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
)
from pydantic import BaseModel, ConfigDict

# Per dimension, the heaviest buckets; the rest are summed into one `other`.
MAX_BUCKETS = 10

ISSUER_PATH = "names.top[].issuer"
LOCATION_PATH = "names.top[].location"
BUCKET_LABEL_PATH = "dimensions[].buckets[].label"
UNTRUSTED_PATHS = (ISSUER_PATH, LOCATION_PATH, BUCKET_LABEL_PATH)


class ConcentrationArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetConcentration:
    name = "get_concentration"
    description = (
        "What the portfolio is really exposed to: the current holdings mix (each priced holding"
        " weighted by its market value) with each fund looked through to what it holds. "
        "`dimensions` splits the exposure by currency, trading currency, sector, country and "
        "asset class: each has its heaviest buckets (a bucket with no `kind` is the provider's "
        "own label; otherwise its kind is unknown (the provider gave none), unmapped (a holding"
        " that couldn't be looked through) or other), the rest summed as `other`, and its "
        "concentration (the shares of the top 1, 5 and 10 buckets, the share that is known, the"
        " Herfindahl index and the effective number of buckets; when those two are null, "
        "`reason` says why: nothing_known (no bucket is known) or other). `names` has the heaviest "
        "underlying companies across all funds, each with the held funds it comes from, and the"
        " same concentration figures. `coverage` says how much of the mix was looked through, "
        "held directly, a commodity, or couldn't be mapped. Each held asset has a status "
        "(included, not_tracked, failed or other) and a kind (look_through, direct, commodity, "
        "unmapped or other); an unmapped one has a `note`: no_holdings_data, never_ingested, "
        "no_snapshot, snapshot_unavailable (the data couldn't be fetched), unknown_etc or "
        "other. `snapshots` gives each fund's holdings date. "
        f"{MIX_EXCLUSION_DOC} {NOT_MEASURED_DOC}"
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

        assets = [_asset(a) for a in look.assets]
        if look.exposures is None:
            content = {
                "measured": False,
                "code": NOTHING_MEASURABLE,
                "assets": assets,
                "left_out_of_mix": left_out_of_mix(mix),
            }
            return _result(content, mix, look)

        exposures = look.exposures
        dimensions = [_dimension(key, d) for key, d in exposures.dimensions.items()]
        names = [
            {
                "issuer": allowlisted(n.issuer, field=ISSUER_PATH),
                "location": (
                    None if n.location is None else allowlisted(n.location, field=LOCATION_PATH)
                ),
                "weight": jsonable(n.weight),
                "sources": list(n.sources),
            }
            for n in exposures.names.top
        ]

        def build(n: int) -> dict[str, Any]:
            return {
                "measured": True,
                "mix": "the current holdings, weighted by market value",
                "coverage": {k: jsonable(v) for k, v in exposures.coverage.items()},
                "dimensions": dimensions,
                "names": {
                    "top": names[:n],
                    "omitted": len(names) - min(n, len(names)),
                    "n_names": exposures.names.n_names,
                    "concentration": _concentration(exposures.names.concentration),
                },
                "assets": assets,
                "snapshots": _snapshots(exposures),
                "left_out_of_mix": left_out_of_mix(mix),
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


def _asset(a: LookThroughAsset) -> dict[str, Any]:
    # Only what's set: a left-out asset has no kind or weight.
    asset: dict[str, Any] = {"ticker": a.ticker, "status": code(AssetStatusCode, a.status).value}
    if a.kind is not None:
        asset["kind"] = code(AssetKindCode, a.kind).value
    if a.weight is not None:
        asset["weight"] = jsonable(a.weight)
    if a.matched_in is not None:
        asset["matched_in"] = a.matched_in
    note = note_code(a.note)
    if note is not None:
        asset["note"] = note.value
    return asset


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
                "weight": jsonable(sum((b.weight for b in rest), Decimal(0))),
            }
        ),
        "concentration": _concentration(d.concentration),
    }


def _bucket(b: LookThroughBucket) -> dict[str, Any]:
    bucket = {"label": allowlisted(b.label, field=BUCKET_LABEL_PATH), "weight": jsonable(b.weight)}
    # Nearly every bucket is a provider's own label, so only another kind is stated: on fifty
    # labelled buckets that's room for more names under the cap.
    kind = code(BucketKindCode, b.kind)
    if kind is not BucketKindCode.KNOWN:
        bucket["kind"] = kind.value
    return bucket


def _concentration(c: LookThroughConcentration) -> dict[str, Any]:
    reason = concentration_reason_code(c.reason)
    return {
        "top_shares": {str(k): jsonable(v) for k, v in c.top_shares.items()},
        "known_share": jsonable(c.known_share),
        "herfindahl": jsonable(c.herfindahl),
        "effective_n": jsonable(c.effective_n),
        "reason": None if reason is None else reason.value,
    }


def _snapshots(exposures: LookThroughExposures) -> list[dict[str, Any]]:
    return [{"ticker": s.ticker, "as_of_date": jsonable(s.as_of_date)} for s in exposures.snapshots]
