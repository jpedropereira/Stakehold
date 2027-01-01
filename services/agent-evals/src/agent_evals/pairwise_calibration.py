"""Calibrating the pairwise judge against human labels (docs/architecture.md, "The pairwise judge").

The set is `calibration/pairwise/<rubric>-v<N>.yaml`: pairs of replies to one message, each
labelled `reply_1`, `reply_2` or `tie` by a person who read the rubric, not the judge's verdicts.
`agent-evals calibrate-pairwise` judges each pair in both orders, as a comparison does, and scores
the resolved verdict against the label. It writes a record beside the set,
`<rubric>-v<N>-<judge>.json`, with the agreement and every disagreement.

Every pair is held out: unlike the pass/fail rubric, the preamble has no labelled examples of its
own to leave out. The threshold is `THRESHOLD` overall. There is no per-dimension threshold, since
the judge doesn't judge per dimension.

`require_pairwise_calibrated` is the gate: a passing record for this rubric and preamble (by hash),
this set (by hash) and this judge model, or `agent-evals pairwise` refuses to run.
"""

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from agent.models.binding import ModelRef
from agent_evals.calibration import (
    CALIBRATION_DIR,
    Agreement,
    Uncalibrated,
    agreement_of,
    judge_slug,
)
from agent_evals.pairwise import PairwiseJudge, Preamble, Shown, estimate_compare_cost
from agent_evals.rubrics import Rubric

logger = logging.getLogger("agent_evals")

# Lower than the pass/fail judge's 90%: three labels leave more room for borderline calls.
THRESHOLD = 0.80

_LABELS = ("reply_1", "reply_2", "tie")
# How a resolved outcome reads in the set's own order (A is reply_1).
_AS_LABEL = {"a": "reply_1", "b": "reply_2", "tie": "tie"}


class PairCalibrationError(ValueError):
    """A pairwise calibration set that is missing, malformed or not fully labelled."""


@dataclass(frozen=True)
class PairItem:
    id: str
    message: str
    reply_1: str
    reply_2: str
    label: Shown | None
    # Why the person chose the label. For people reading a disagreement; the judge never sees it.
    rationale: str | None = None


@dataclass(frozen=True)
class PairSet:
    rubric: str
    preamble: str
    items: tuple[PairItem, ...]
    # SHA-256 of the set file: a changed label is a new set, and needs a new calibration.
    sha256: str


@dataclass(frozen=True)
class PairCalibrationRecord:
    rubric: str
    rubric_hash: str
    preamble: str
    preamble_hash: str
    set_hash: str
    judge_model: str
    pricing_version: str
    repeats: int
    started_at: str
    threshold: float
    agreement: Agreement
    # Judgements whose two orders disagreed: the judge's measured position bias.
    flipped: int
    passed: bool
    cost_usd: Decimal
    disagreements: list[dict[str, Any]] = field(default_factory=list)


def pair_set_path(rubric: Rubric, *, root: Path = CALIBRATION_DIR) -> Path:
    return root / "pairwise" / f"{rubric.name}-v{rubric.version}.yaml"


def pair_record_path(rubric: Rubric, judge_model: str, *, root: Path = CALIBRATION_DIR) -> Path:
    stem = f"{rubric.name}-v{rubric.version}-{judge_slug(judge_model)}"
    return root / "pairwise" / f"{stem}.json"


def load_pair_set(
    rubric: Rubric,
    preamble: Preamble,
    *,
    root: Path = CALIBRATION_DIR,
    require_labels: bool = True,
) -> PairSet:
    path = pair_set_path(rubric, root=root)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PairCalibrationError(f"{path}: can't be read ({type(exc).__name__})") from None
    try:
        body = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise PairCalibrationError(f"{path}: not valid YAML: {exc}") from None
    if not isinstance(body, Mapping):
        raise PairCalibrationError(f"{path}: expected a mapping with `rubric` and `items`")
    for key, expected in (("rubric", rubric.ref), ("preamble", preamble.ref)):
        if body.get(key) != expected:
            raise PairCalibrationError(f"{path}: is for {body.get(key)!r}, not {expected}")

    entries = body.get("items") or []
    if not entries:
        raise PairCalibrationError(f"{path}: no items")
    pairs, seen = [], set()
    for entry in entries:
        item_id = str(entry.get("id", ""))
        if not item_id or item_id in seen:
            raise PairCalibrationError(f"{path}: missing or duplicate item id {item_id!r}")
        seen.add(item_id)
        for key in ("message", "reply_1", "reply_2"):
            if not entry.get(key):
                raise PairCalibrationError(f"{path}: item {item_id}: needs a {key}")
        label = entry.get("label")
        if label is not None and label not in _LABELS:
            raise PairCalibrationError(
                f"{path}: item {item_id}: label must be reply_1, reply_2 or tie"
            )
        rationale = entry.get("rationale")
        if rationale is not None and not (isinstance(rationale, str) and rationale.strip()):
            raise PairCalibrationError(
                f"{path}: item {item_id}: rationale must be text, or left out"
            )
        pairs.append(
            PairItem(
                item_id, entry["message"], entry["reply_1"], entry["reply_2"], label, rationale
            )
        )

    unlabelled = sum(p.label is None for p in pairs)
    if require_labels and unlabelled:
        raise PairCalibrationError(
            f"{path}: {unlabelled} pairs have no label; label each reply_1, reply_2 or tie first"
        )
    return PairSet(rubric.ref, preamble.ref, tuple(pairs), hashlib.sha256(raw).hexdigest())


def estimate_pair_set_cost(
    pair_set: PairSet,
    rubric: Rubric,
    preamble: Preamble,
    model_ref: ModelRef,
    *,
    repeats: int,
) -> Decimal:
    once = sum(
        (
            estimate_compare_cost(
                rubric, preamble, p.message, p.reply_1, p.reply_2, model_ref=model_ref
            )
            for p in pair_set.items
        ),
        Decimal(0),
    )
    return once * repeats


async def calibrate_pairwise(
    judge: PairwiseJudge,
    pair_set: PairSet,
    *,
    repeats: int,
    started_at: str,
    estimate_usd: Decimal | None = None,
) -> PairCalibrationRecord:
    """Judge every pair in both orders, `repeats` times, and score the verdicts against labels."""
    ref = judge.config.model_ref
    logger.info(
        "calibrate_pairwise_start rubric=%s preamble=%s judge=%s pairs=%d repeats=%d "
        "estimated_usd=%s",
        pair_set.rubric,
        pair_set.preamble,
        ref.catalogue_id,
        len(pair_set.items),
        repeats,
        "n/a" if estimate_usd is None else f"{estimate_usd:.4f}",
    )
    agreed: list[bool] = []
    flipped = 0
    cost = Decimal(0)
    disagreements = []
    for repeat in range(1, repeats + 1):
        agreed_this_repeat = 0
        for pair in pair_set.items:
            verdict = await judge.compare(pair.message, pair.reply_1, pair.reply_2)
            cost += verdict.cost_usd
            flipped += verdict.flipped
            judged = _AS_LABEL[verdict.outcome]
            agreed.append(judged == pair.label)
            agreed_this_repeat += judged == pair.label
            if judged != pair.label:
                disagreements.append(
                    {
                        "id": pair.id,
                        "repeat": repeat,
                        "label": pair.label,
                        "rationale": pair.rationale,
                        "judge": judged,
                        "reply_1_first": asdict(verdict.a_first),
                        "reply_2_first": asdict(verdict.b_first),
                    }
                )
        # One line per pass over the set: a set is a few dozen quick calls.
        logger.info(
            "calibrate_pairwise_repeat repeat=%d/%d agreed=%d/%d cost_usd=%.4f",
            repeat,
            repeats,
            agreed_this_repeat,
            len(pair_set.items),
            cost,
        )

    agreement = agreement_of(agreed)
    passed = (agreement.rate or 0) >= THRESHOLD
    logger.info(
        "calibrate_pairwise_done rubric=%s judge=%s agreed=%d/%d flipped=%d passed=%s "
        "cost_usd=%.4f",
        pair_set.rubric,
        ref.catalogue_id,
        agreement.agreed,
        agreement.total,
        flipped,
        passed,
        cost,
    )
    return PairCalibrationRecord(
        rubric=judge.rubric.ref,
        rubric_hash=judge.rubric.sha256,
        preamble=judge.preamble.ref,
        preamble_hash=judge.preamble.sha256,
        set_hash=pair_set.sha256,
        judge_model=ref.catalogue_id,
        pricing_version=ref.pricing.pricing_version,
        repeats=repeats,
        started_at=started_at,
        threshold=THRESHOLD,
        agreement=agreement,
        flipped=flipped,
        passed=passed,
        cost_usd=cost,
        disagreements=disagreements,
    )


def write_pair_record(record: PairCalibrationRecord, *, root: Path = CALIBRATION_DIR) -> Path:
    name, version = record.rubric.split("/v")
    path = root / "pairwise" / f"{name}-v{version}-{judge_slug(record.judge_model)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = asdict(record)
    body["cost_usd"] = str(record.cost_usd)
    body["agreement"]["rate"] = record.agreement.rate
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n")
    return path


def require_pairwise_calibrated(
    rubric: Rubric, preamble: Preamble, judge_model: str, *, root: Path = CALIBRATION_DIR
) -> PairCalibrationRecord:
    """The passing record that lets this judge compare, or `Uncalibrated` saying why not."""
    path = pair_record_path(rubric, judge_model, root=root)
    how = f"run `agent-evals calibrate-pairwise --judge {judge_model}`"
    if not path.is_file():
        raise Uncalibrated(
            f"{judge_model} has no pairwise calibration record for {rubric.ref}; {how}"
        )
    record = _read_record(json.loads(path.read_text()))
    if record.rubric_hash != rubric.sha256:
        raise Uncalibrated(f"{path.name} was made for an earlier {rubric.ref} rubric; {how}")
    if record.preamble_hash != preamble.sha256:
        raise Uncalibrated(f"{path.name} was made for an earlier {preamble.ref} preamble; {how}")
    current = load_pair_set(rubric, preamble, root=root, require_labels=False).sha256
    if record.set_hash != current:
        raise Uncalibrated(f"{path.name} was made for an earlier calibration set; {how}")
    if not record.passed:
        rate = record.agreement.rate
        raise Uncalibrated(
            f"{judge_model} agreed with the labels below the threshold "
            f"({'n/a' if rate is None else f'{rate:.0%}'}, needs {THRESHOLD:.0%}); see the "
            f"disagreements in {path}"
        )
    return record


def _read_record(body: dict[str, Any]) -> PairCalibrationRecord:
    agreement = body["agreement"]
    return PairCalibrationRecord(
        **{
            **body,
            "agreement": Agreement(agreement["agreed"], agreement["total"]),
            "cost_usd": Decimal(body["cost_usd"]),
        }
    )
