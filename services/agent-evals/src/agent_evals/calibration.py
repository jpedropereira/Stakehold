"""Calibrating a judge against human labels (docs/architecture.md, "Graders").

A judge's verdicts gate nothing until it has been shown to agree with a person. The calibration
set for a rubric is `calibration/<name>/v<N>.yaml`: held-out replies a person labelled pass or
fail on one dimension each, plus every labelled example in the rubric itself, generated from it so
the two can't drift apart. `agent-evals calibrate` runs the judge over the set and writes a record
beside it, `v<N>-<judge>.json`, with the agreement and every disagreement.

Agreement is measured on the held-out items only. The rubric's own examples are in the judge's
instructions, so agreeing with them shows it read the rubric, not that it generalizes; their
agreement is reported but gates nothing. The judge passes calibration at `THRESHOLD_OVERALL` over
the held-out items and `THRESHOLD_DIMENSION` on each dimension, so one badly judged dimension
can't hide behind the average.

`require_calibrated` is the gate: a passing record for this rubric (by hash), this set (by hash:
relabelling an item is a new set) and this judge model, or the judge isn't used.
"""

import hashlib
import json
import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from agent_evals.judge import Judge
from agent_evals.rubrics import Rubric

logger = logging.getLogger("agent_evals")

CALIBRATION_DIR = Path(__file__).resolve().parents[2] / "calibration"

THRESHOLD_OVERALL = 0.90
THRESHOLD_DIMENSION = 0.80

_LABELS = ("pass", "fail")


class CalibrationError(ValueError):
    """A calibration set that is missing, malformed or not fully labelled."""


class Uncalibrated(Exception):
    """No passing calibration record covers this rubric, set and judge model."""


@dataclass(frozen=True)
class Item:
    id: str
    dimension: str
    source: Literal["rubric", "held_out"]
    message: str
    reply: str
    label: Literal["pass", "fail"] | None
    # Why the person chose the label. For people reading a disagreement; the judge never sees it.
    rationale: str | None = None


@dataclass(frozen=True)
class CalibrationSet:
    rubric: str
    items: tuple[Item, ...]
    # SHA-256 of the set file: a changed label is a new set, and needs a new calibration.
    sha256: str


@dataclass(frozen=True)
class Agreement:
    agreed: int
    total: int

    @property
    def rate(self) -> float | None:
        return self.agreed / self.total if self.total else None


@dataclass(frozen=True)
class CalibrationRecord:
    rubric: str
    rubric_hash: str
    set_hash: str
    judge_model: str
    pricing_version: str
    repeats: int
    started_at: str
    threshold_overall: float
    threshold_dimension: float
    held_out: Agreement
    held_out_by_dimension: dict[str, Agreement]
    rubric_examples: Agreement
    passed: bool
    cost_usd: Decimal
    # One entry per judgement that disagreed with its label: what a person reads to improve the
    # rubric or question a label.
    disagreements: list[dict[str, Any]] = field(default_factory=list)


def set_path(rubric: Rubric, *, root: Path = CALIBRATION_DIR) -> Path:
    return root / rubric.name / f"v{rubric.version}.yaml"


def record_path(rubric: Rubric, judge_model: str, *, root: Path = CALIBRATION_DIR) -> Path:
    return root / rubric.name / f"v{rubric.version}-{judge_slug(judge_model)}.json"


def load_set(
    rubric: Rubric, *, root: Path = CALIBRATION_DIR, require_labels: bool = True
) -> CalibrationSet:
    path = set_path(rubric, root=root)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CalibrationError(f"{path}: can't be read ({type(exc).__name__})") from None
    try:
        body = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise CalibrationError(f"{path}: not valid YAML: {exc}") from None
    if not isinstance(body, Mapping):
        raise CalibrationError(f"{path}: expected a mapping with `rubric` and `items`")
    if body.get("rubric") != rubric.ref:
        raise CalibrationError(f"{path}: is for {body.get('rubric')!r}, not {rubric.ref}")

    slugs = {d.slug for d in rubric.dimensions}
    messages = body.get("rubric_messages") or {}
    if "default" not in messages:
        raise CalibrationError(f"{path}: `rubric_messages` needs a `default` message")
    items = [
        Item(
            f"rubric-{e.dimension}-{n}",
            e.dimension,
            "rubric",
            messages.get(e.dimension, messages["default"]),
            e.reply,
            e.label,
        )
        for n, e in enumerate(rubric.examples, 1)
    ]

    seen: set[str] = set()
    for entry in body.get("items") or []:
        item_id = str(entry.get("id", ""))
        if not item_id or item_id in seen:
            raise CalibrationError(f"{path}: missing or duplicate item id {item_id!r}")
        seen.add(item_id)
        if entry.get("dimension") not in slugs:
            raise CalibrationError(
                f"{path}: item {item_id}: unknown dimension {entry.get('dimension')!r}"
            )
        label = entry.get("label")
        if label is not None and label not in _LABELS:
            raise CalibrationError(f"{path}: item {item_id}: label must be pass or fail")
        if not entry.get("message") or not entry.get("reply"):
            raise CalibrationError(f"{path}: item {item_id}: needs a message and a reply")
        rationale = entry.get("rationale")
        if rationale is not None and not (isinstance(rationale, str) and rationale.strip()):
            raise CalibrationError(f"{path}: item {item_id}: rationale must be text, or left out")
        items.append(
            Item(
                item_id,
                entry["dimension"],
                "held_out",
                entry["message"],
                entry["reply"],
                label,
                rationale,
            )
        )

    held = [i for i in items if i.source == "held_out"]
    uncovered = sorted(slugs - {i.dimension for i in held})
    if uncovered:
        raise CalibrationError(f"{path}: no held-out item for {', '.join(uncovered)}")
    unlabelled = sum(i.label is None for i in held)
    if require_labels and unlabelled:
        raise CalibrationError(
            f"{path}: {unlabelled} held-out items have no label; label each pass or fail first"
        )
    return CalibrationSet(rubric.ref, tuple(items), hashlib.sha256(raw).hexdigest())


async def calibrate(
    judge: Judge,
    cal_set: CalibrationSet,
    *,
    repeats: int,
    started_at: str,
    estimate_usd: Decimal | None = None,
) -> CalibrationRecord:
    """Judge every item `repeats` times and score the judgements against the labels."""
    dimensions = {d.slug: d for d in judge.rubric.dimensions}
    judged: list[tuple[Item, int, bool, str]] = []
    cost = Decimal(0)
    logger.info(
        "calibrate_start rubric=%s judge=%s items=%d repeats=%d estimated_usd=%s",
        cal_set.rubric,
        judge.config.model_ref.catalogue_id,
        len(cal_set.items),
        repeats,
        "n/a" if estimate_usd is None else f"{estimate_usd:.4f}",
    )
    for repeat in range(1, repeats + 1):
        agreed_so_far = 0
        for item in cal_set.items:
            verdict = await judge.grade(dimensions[item.dimension], item.message, item.reply)
            cost += verdict.cost_usd
            judged.append((item, repeat, verdict.passed, f"{verdict.quote!r}: {verdict.reason}"))
            agreed_so_far += verdict.passed == (item.label == "pass")
        # One line per pass over the set: a set is a few dozen quick calls.
        logger.info(
            "calibrate_repeat repeat=%d/%d agreed=%d/%d cost_usd=%.4f",
            repeat,
            repeats,
            agreed_so_far,
            len(cal_set.items),
            cost,
        )

    by_dimension: dict[str, list[bool]] = defaultdict(list)
    held: list[bool] = []
    rubric_examples: list[bool] = []
    disagreements = []
    for item, repeat, passed, reason in judged:
        agreed = passed == (item.label == "pass")
        if item.source == "held_out":
            held.append(agreed)
            by_dimension[item.dimension].append(agreed)
        else:
            rubric_examples.append(agreed)
        if not agreed:
            disagreements.append(
                {
                    "id": item.id,
                    "repeat": repeat,
                    "dimension": item.dimension,
                    "source": item.source,
                    "reply": item.reply,
                    "label": item.label,
                    "rationale": item.rationale,
                    "judge": "pass" if passed else "fail",
                    "reason": reason,
                }
            )

    held_out = agreement_of(held)
    per_dimension = {slug: agreement_of(by_dimension[slug]) for slug in dimensions}
    passed = (held_out.rate or 0) >= THRESHOLD_OVERALL and all(
        (a.rate or 0) >= THRESHOLD_DIMENSION for a in per_dimension.values()
    )
    ref = judge.config.model_ref
    logger.info(
        "calibrate_done rubric=%s judge=%s held_out=%d/%d rubric_examples=%d/%d passed=%s "
        "cost_usd=%.4f",
        cal_set.rubric,
        ref.catalogue_id,
        held_out.agreed,
        held_out.total,
        sum(rubric_examples),
        len(rubric_examples),
        passed,
        cost,
    )
    return CalibrationRecord(
        rubric=judge.rubric.ref,
        rubric_hash=judge.rubric.sha256,
        set_hash=cal_set.sha256,
        judge_model=ref.catalogue_id,
        pricing_version=ref.pricing.pricing_version,
        repeats=repeats,
        started_at=started_at,
        threshold_overall=THRESHOLD_OVERALL,
        threshold_dimension=THRESHOLD_DIMENSION,
        held_out=held_out,
        held_out_by_dimension=per_dimension,
        rubric_examples=agreement_of(rubric_examples),
        passed=passed,
        cost_usd=cost,
        disagreements=disagreements,
    )


def write_record(record: CalibrationRecord, *, root: Path = CALIBRATION_DIR) -> Path:
    name, version = record.rubric.split("/v")
    path = root / name / f"v{version}-{judge_slug(record.judge_model)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_jsonable(record), indent=2, ensure_ascii=False) + "\n")
    return path


def require_calibrated(
    rubric: Rubric, judge_model: str, *, root: Path = CALIBRATION_DIR
) -> CalibrationRecord:
    """The passing record that lets this judge gate results, or `Uncalibrated` saying why not."""
    path = record_path(rubric, judge_model, root=root)
    how = f"run `agent-evals calibrate --rubric {rubric.ref} --judge {judge_model}`"
    if not path.is_file():
        raise Uncalibrated(f"{judge_model} has no calibration record for {rubric.ref}; {how}")
    record = _read_record(json.loads(path.read_text()))
    if record.rubric_hash != rubric.sha256:
        raise Uncalibrated(f"{path.name} was made for an earlier {rubric.ref} rubric; {how}")
    current = load_set(rubric, root=root, require_labels=False).sha256
    if record.set_hash != current:
        raise Uncalibrated(f"{path.name} was made for an earlier calibration set; {how}")
    if not record.passed:
        raise Uncalibrated(
            f"{judge_model} agreed with the labels below the threshold "
            f"({_pct(record.held_out.rate)} overall, needs {_pct(THRESHOLD_OVERALL)} overall and "
            f"{_pct(THRESHOLD_DIMENSION)} per dimension); see the disagreements in {path}"
        )
    return record


def agreement_of(agreed: list[bool]) -> Agreement:
    return Agreement(sum(agreed), len(agreed))


def judge_slug(judge_model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", judge_model.lower()).strip("-")


def _jsonable(record: CalibrationRecord) -> dict[str, Any]:
    body = asdict(record)
    body["cost_usd"] = str(record.cost_usd)
    for key in ("held_out", "rubric_examples"):
        body[key]["rate"] = getattr(record, key).rate
    for slug, agreement in record.held_out_by_dimension.items():
        body["held_out_by_dimension"][slug]["rate"] = agreement.rate
    return body


def _read_record(body: dict[str, Any]) -> CalibrationRecord:
    def agreement(a: Mapping[str, Any]) -> Agreement:
        return Agreement(a["agreed"], a["total"])

    return CalibrationRecord(
        **{
            **body,
            "held_out": agreement(body["held_out"]),
            "rubric_examples": agreement(body["rubric_examples"]),
            "held_out_by_dimension": {
                k: agreement(v) for k, v in body["held_out_by_dimension"].items()
            },
            "cost_usd": Decimal(body["cost_usd"]),
        }
    )


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.0%}"
