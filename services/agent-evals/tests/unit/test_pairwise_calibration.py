"""Calibrating the pairwise judge against human-labelled pairs, and the gate it must pass."""

import json
import re
from decimal import Decimal
from pathlib import Path

import anyio
import pytest
import yaml
from agent_evals.calibration import Uncalibrated
from agent_evals.cost import CostGuard
from agent_evals.judge import JudgeConfig
from agent_evals.pairwise import PairwiseJudge, load_preamble
from agent_evals.pairwise_calibration import (
    THRESHOLD,
    PairCalibrationError,
    calibrate_pairwise,
    estimate_pair_set_cost,
    load_pair_set,
    pair_record_path,
    pair_set_path,
    require_pairwise_calibrated,
    write_pair_record,
)
from agent_evals.rubrics import load_rubric
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

RUBRIC = load_rubric("voice", 1)
PREAMBLE = load_preamble(1)


def items(labels=("reply_1", "reply_2", "tie", "reply_1", "reply_2")) -> list[dict]:
    """Pairs whose better reply says "plain"; a tie has neither."""
    out = []
    for n, label in enumerate(labels, 1):
        first, second = {
            "reply_1": ("plain one", "hyped one"),
            "reply_2": ("hyped two", "plain two"),
            "tie": ("flat a", "flat b"),
            None: ("flat a", "flat b"),
        }[label]
        out.append(
            {
                "id": f"pair-{n}",
                "message": "How am I doing?",
                "reply_1": f"{first} {n}",
                "reply_2": f"{second} {n}",
                "label": label,
            }
        )
    return out


def set_file(root: Path, pairs: list[dict], **overrides) -> Path:
    body = {"rubric": "voice/v1", "preamble": "pairwise/v1", "items": pairs, **overrides}
    path = pair_set_path(RUBRIC, root=root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(body, sort_keys=False))
    return path


def honest(r1: str, r2: str) -> str:
    return "reply_1" if "plain" in r1 else "reply_2" if "plain" in r2 else "tie"


def fake_model(decide):
    calls = []

    def respond(messages, info: AgentInfo) -> ModelResponse:
        prompt = "".join(
            p.content
            for m in messages
            for p in getattr(m, "parts", ())
            if isinstance(p, UserPromptPart)
        )
        calls.append(prompt)
        r1 = re.search(r"<reply_1>\n(.*?)\n</reply_1>", prompt, re.DOTALL).group(1)
        r2 = re.search(r"<reply_2>\n(.*?)\n</reply_2>", prompt, re.DOTALL).group(1)
        args = {"reason": "because", "verdict": decide(r1, r2)}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(respond), calls


def run_calibration(pair_set, decide, ref, repeats=1):
    model, calls = fake_model(decide)
    judge = PairwiseJudge(RUBRIC, PREAMBLE, JudgeConfig(ref, model), guard=CostGuard(Decimal(10)))
    record = anyio.run(
        lambda: calibrate_pairwise(
            judge, pair_set, repeats=repeats, started_at="2026-12-08T00:00:00Z"
        )
    )
    return record, calls


def calibrated(root: Path, ref, decide=honest) -> Path:
    set_file(root, items())
    record, _ = run_calibration(load_pair_set(RUBRIC, PREAMBLE, root=root), decide, ref)
    return write_pair_record(record, root=root)


# --- The set ---


def test_the_set_loads_its_pairs_with_their_labels_and_rationale(tmp_path):
    pairs = items()
    pairs[0]["rationale"] = "The second celebrates."
    set_file(tmp_path, pairs)

    pair_set = load_pair_set(RUBRIC, PREAMBLE, root=tmp_path)

    assert [i.label for i in pair_set.items] == ["reply_1", "reply_2", "tie", "reply_1", "reply_2"]
    assert pair_set.items[0].rationale == "The second celebrates."
    assert pair_set.items[1].rationale is None
    assert pair_set_path(RUBRIC, root=tmp_path) == tmp_path / "pairwise" / "voice-v1.yaml"


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda b: b.update(rubric="voice/v2"), "voice/v2"),
        (lambda b: b.update(preamble="pairwise/v9"), "pairwise/v9"),
        (lambda b: b["items"][0].update(label="a"), "label"),
        (lambda b: b["items"][1].update(id="pair-1"), "duplicate"),
        (lambda b: b["items"][0].pop("reply_2"), "reply_2"),
        (lambda b: b["items"][0].update(rationale=""), "rationale"),
        (lambda b: b.update(items=[]), "no items"),
    ],
)
def test_a_malformed_set_is_refused(tmp_path, change, message):
    body = {"rubric": "voice/v1", "preamble": "pairwise/v1", "items": items()}
    change(body)
    path = pair_set_path(RUBRIC, root=tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(body, sort_keys=False))

    with pytest.raises(PairCalibrationError, match=message):
        load_pair_set(RUBRIC, PREAMBLE, root=tmp_path)


def test_unlabelled_pairs_cannot_be_calibrated_and_say_how_many(tmp_path):
    set_file(tmp_path, items(labels=("reply_1", None, None)))

    with pytest.raises(PairCalibrationError, match="2 pairs have no label"):
        load_pair_set(RUBRIC, PREAMBLE, root=tmp_path)
    assert len(load_pair_set(RUBRIC, PREAMBLE, root=tmp_path, require_labels=False).items) == 3


def test_the_estimate_prices_every_pair_in_both_orders_per_repeat(tmp_path, priced_model_ref):
    set_file(tmp_path, items())
    pair_set = load_pair_set(RUBRIC, PREAMBLE, root=tmp_path)

    once = estimate_pair_set_cost(pair_set, RUBRIC, PREAMBLE, priced_model_ref, repeats=1)
    thrice = estimate_pair_set_cost(pair_set, RUBRIC, PREAMBLE, priced_model_ref, repeats=3)

    assert once > 0 and thrice == 3 * once


# --- Agreement ---


def test_a_judge_that_matches_every_label_passes(tmp_path, priced_model_ref):
    set_file(tmp_path, items())

    record, calls = run_calibration(
        load_pair_set(RUBRIC, PREAMBLE, root=tmp_path), honest, priced_model_ref
    )

    assert record.passed
    assert (record.agreement.agreed, record.agreement.total) == (5, 5)
    assert len(calls) == 10  # both orders of each pair
    assert record.disagreements == []


def test_a_judge_with_pure_position_bias_agrees_only_on_ties_and_fails(tmp_path, priced_model_ref):
    set_file(tmp_path, items())

    record, _ = run_calibration(
        load_pair_set(RUBRIC, PREAMBLE, root=tmp_path),
        lambda r1, r2: "reply_1",
        priced_model_ref,
    )

    assert (record.agreement.agreed, record.agreement.total) == (1, 5)
    assert record.flipped == 5
    assert not record.passed
    first = record.disagreements[0]
    assert first["id"] == "pair-1" and first["label"] == "reply_1" and first["judge"] == "tie"
    assert first["reply_1_first"]["verdict"] == "reply_1"
    assert first["reply_2_first"]["verdict"] == "reply_1"


def test_agreement_at_the_threshold_passes_and_below_it_fails(tmp_path, priced_model_ref):
    # 4 of 5 is 80%: exactly the threshold.
    assert THRESHOLD == 0.80
    set_file(tmp_path, items())
    pair_set = load_pair_set(RUBRIC, PREAMBLE, root=tmp_path)

    def misses(n):
        return lambda r1, r2: "tie" if any(f" {k}" in r1 for k in n) else honest(r1, r2)

    assert run_calibration(pair_set, misses({"1"}), priced_model_ref)[0].passed
    assert not run_calibration(pair_set, misses({"1", "2"}), priced_model_ref)[0].passed


def test_repeats_judge_each_pair_several_times_and_count_every_judgement(
    tmp_path, priced_model_ref
):
    set_file(tmp_path, items())

    record, calls = run_calibration(
        load_pair_set(RUBRIC, PREAMBLE, root=tmp_path), honest, priced_model_ref, repeats=3
    )

    assert record.agreement.total == 15 and record.repeats == 3
    assert len(calls) == 30


def test_the_judge_is_never_sent_the_label_or_rationale(tmp_path, priced_model_ref):
    pairs = items()
    pairs[0]["rationale"] = "A SECRET RATIONALE"
    set_file(tmp_path, pairs)

    _, calls = run_calibration(
        load_pair_set(RUBRIC, PREAMBLE, root=tmp_path), honest, priced_model_ref
    )

    assert not any("SECRET" in c or "label" in c for c in calls)


# --- The record and the gate ---


def test_the_record_is_written_beside_the_set_named_for_the_judge(tmp_path, priced_model_ref):
    path = calibrated(tmp_path, priced_model_ref)

    assert path == pair_record_path(RUBRIC, priced_model_ref.catalogue_id, root=tmp_path)
    body = json.loads(path.read_text())
    assert body["passed"] is True
    assert body["rubric_hash"] == RUBRIC.sha256 and body["preamble_hash"] == PREAMBLE.sha256
    assert body["agreement"]["rate"] == 1.0


def test_a_passing_record_lets_the_judge_compare(tmp_path, priced_model_ref):
    calibrated(tmp_path, priced_model_ref)

    record = require_pairwise_calibrated(
        RUBRIC, PREAMBLE, priced_model_ref.catalogue_id, root=tmp_path
    )

    assert record.passed


def test_a_judge_never_calibrated_is_refused(tmp_path, priced_model_ref):
    set_file(tmp_path, items())

    with pytest.raises(Uncalibrated, match="calibrate-pairwise"):
        require_pairwise_calibrated(RUBRIC, PREAMBLE, priced_model_ref.catalogue_id, root=tmp_path)


def test_a_record_below_the_threshold_is_refused(tmp_path, priced_model_ref):
    calibrated(tmp_path, priced_model_ref, decide=lambda r1, r2: "reply_1")

    with pytest.raises(Uncalibrated, match="below the threshold"):
        require_pairwise_calibrated(RUBRIC, PREAMBLE, priced_model_ref.catalogue_id, root=tmp_path)


def test_a_record_goes_stale_when_the_labels_change(tmp_path, priced_model_ref):
    calibrated(tmp_path, priced_model_ref)
    set_file(tmp_path, items(labels=("reply_1", "reply_2", "tie", "reply_1", "tie")))

    with pytest.raises(Uncalibrated, match="earlier calibration set"):
        require_pairwise_calibrated(RUBRIC, PREAMBLE, priced_model_ref.catalogue_id, root=tmp_path)


def test_a_record_goes_stale_when_the_preamble_or_the_rubric_changes(tmp_path, priced_model_ref):
    from dataclasses import replace

    calibrated(tmp_path, priced_model_ref)
    judge = priced_model_ref.catalogue_id

    with pytest.raises(Uncalibrated, match="pairwise/v1"):
        require_pairwise_calibrated(
            RUBRIC, replace(PREAMBLE, sha256="0" * 64), judge, root=tmp_path
        )
    with pytest.raises(Uncalibrated, match="voice/v1"):
        require_pairwise_calibrated(
            replace(RUBRIC, sha256="0" * 64), PREAMBLE, judge, root=tmp_path
        )


def test_the_committed_set_loads_with_hand_written_and_real_pairs():
    pair_set = load_pair_set(RUBRIC, PREAMBLE, require_labels=False)

    ids = [i.id for i in pair_set.items]
    assert any(i.startswith("hand-") for i in ids) and any(i.startswith("real-") for i in ids)
    assert all(i.reply_1 != i.reply_2 for i in pair_set.items)
