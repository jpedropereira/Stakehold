"""Calibrating a judge against human labels, and the gate that holds an uncalibrated judge back."""

import json
from decimal import Decimal
from pathlib import Path

import anyio
import pytest
import yaml
from agent.models.binding import ModelRef
from agent_evals.calibration import (
    THRESHOLD_DIMENSION,
    THRESHOLD_OVERALL,
    CalibrationError,
    Uncalibrated,
    calibrate,
    load_set,
    record_path,
    require_calibrated,
    write_record,
)
from agent_evals.cost import CostGuard
from agent_evals.judge import Judge, JudgeConfig
from agent_evals.rubrics import RUBRICS_DIR, load_rubric
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

RUBRIC_TEXT = """# Tone rubric v1

Grade one reply.

## 1. Plain words

Plain.

- **Pass:** "It fell 6.2%."
- **Fail:** "It experienced a negative realization."

## 2. No hype

Flat.

- **Pass:** "Up 11.4%."
- **Borderline, fail:** "Great news, up 11.4%."
"""


def held_out(n_per_dimension: int = 5, label: str | None = "pass") -> list[dict]:
    return [
        {
            "id": f"{dimension}-{i}",
            "dimension": dimension,
            "message": "How am I doing?",
            "reply": f"Reply {dimension} {i}.",
            "label": label,
        }
        for dimension in ("plain_words", "no_hype")
        for i in range(1, n_per_dimension + 1)
    ]


def set_file(root: Path, items: list[dict], **overrides) -> Path:
    body = {
        "rubric": "tone/v1",
        "rubric_messages": {"default": "How am I doing?", "no_hype": "Any good news?"},
        "items": items,
        **overrides,
    }
    path = root / "calibration" / "tone" / "v1.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(body, sort_keys=False))
    return path


@pytest.fixture
def rubric(tmp_path):
    path = tmp_path / "rubrics" / "tone" / "v1.md"
    path.parent.mkdir(parents=True)
    path.write_text(RUBRIC_TEXT)
    return load_rubric("tone", 1, root=tmp_path / "rubrics")


@pytest.fixture
def cal_root(tmp_path) -> Path:
    return tmp_path / "calibration"


def fake_judge(decide):
    """A judge model that answers `decide(reply)`: "pass" or "fail"."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        prompt = "".join(
            p.content
            for m in messages
            for p in getattr(m, "parts", ())
            if isinstance(p, UserPromptPart)
        )
        reply = prompt.split("<reply>\n", 1)[1].split("\n</reply>", 1)[0]
        args = {"quote": reply, "reason": "because", "verdict": decide(reply)}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(respond)


def run_calibration(rubric, cal_set, decide, ref, repeats=1):
    judge = Judge(rubric, JudgeConfig(ref, fake_judge(decide)), guard=CostGuard(Decimal(10)))
    return anyio.run(
        lambda: calibrate(judge, cal_set, repeats=repeats, started_at="2026-12-02T00:00:00Z")
    )


# --- the set ---


def test_the_set_is_the_rubric_s_examples_plus_the_held_out_items(rubric, cal_root):
    set_file(cal_root.parent, held_out())

    cal_set = load_set(rubric, root=cal_root)

    from_rubric = [i for i in cal_set.items if i.source == "rubric"]
    assert [(i.dimension, i.reply, i.label, i.message) for i in from_rubric] == [
        ("plain_words", "It fell 6.2%.", "pass", "How am I doing?"),
        ("plain_words", "It experienced a negative realization.", "fail", "How am I doing?"),
        ("no_hype", "Up 11.4%.", "pass", "Any good news?"),
        ("no_hype", "Great news, up 11.4%.", "fail", "Any good news?"),
    ]
    assert sum(i.source == "held_out" for i in cal_set.items) == 10


@pytest.mark.parametrize(
    "items, overrides, message",
    [
        (held_out()[:1] + held_out()[:1], {}, "duplicate"),
        ([{**held_out()[0], "dimension": "nope"}] + held_out()[1:], {}, "unknown dimension"),
        ([{**held_out()[0], "label": "maybe"}] + held_out()[1:], {}, "label"),
        (held_out()[:5], {}, "no held-out item for no_hype"),
        (held_out(), {"rubric": "tone/v2"}, "tone/v2"),
    ],
)
def test_a_malformed_set_is_refused(rubric, cal_root, items, overrides, message):
    set_file(cal_root.parent, items, **overrides)

    with pytest.raises(CalibrationError, match=message):
        load_set(rubric, root=cal_root)


def test_a_set_with_unlabelled_items_cannot_be_calibrated_and_says_how_many(rubric, cal_root):
    set_file(cal_root.parent, held_out(label=None))

    with pytest.raises(CalibrationError, match="10 held-out items have no label"):
        load_set(rubric, root=cal_root)
    # Drafting the set doesn't need its labels yet.
    assert len(load_set(rubric, root=cal_root, require_labels=False).items) == 14


def test_the_set_hash_changes_when_a_label_does(rubric, cal_root):
    set_file(cal_root.parent, held_out())
    before = load_set(rubric, root=cal_root).sha256
    set_file(cal_root.parent, held_out(label="fail"))

    assert load_set(rubric, root=cal_root).sha256 != before


def test_the_voice_set_covers_every_dimension_with_held_out_items():
    rubric = load_rubric("voice", 1, root=RUBRICS_DIR)

    cal_set = load_set(rubric, require_labels=False)

    held = [i for i in cal_set.items if i.source == "held_out"]
    assert {i.dimension for i in held} == {d.slug for d in rubric.dimensions}
    assert len(held) >= 20


# --- agreement ---


def test_a_judge_that_matches_every_label_passes(rubric, cal_root, priced_model_ref):
    set_file(cal_root.parent, held_out())
    cal_set = load_set(rubric, root=cal_root)
    labels = {i.reply: i.label for i in cal_set.items}

    record = run_calibration(rubric, cal_set, lambda reply: labels[reply], priced_model_ref)

    assert record.passed
    assert record.held_out.rate == 1.0
    assert record.rubric_examples.rate == 1.0
    assert record.rubric_hash == rubric.sha256
    assert record.set_hash == cal_set.sha256
    assert record.judge_model == priced_model_ref.catalogue_id
    assert record.disagreements == []


def test_agreement_counts_held_out_items_apart_from_the_rubric_s_own(
    rubric, cal_root, priced_model_ref
):
    set_file(cal_root.parent, held_out())
    cal_set = load_set(rubric, root=cal_root)

    # Passes everything: right on every held-out item (all "pass"), wrong on the rubric's fails.
    record = run_calibration(rubric, cal_set, lambda reply: "pass", priced_model_ref)

    assert (record.held_out.agreed, record.held_out.total) == (10, 10)
    assert (record.rubric_examples.agreed, record.rubric_examples.total) == (2, 4)
    assert record.passed
    assert {d["reply"] for d in record.disagreements} == {
        "It experienced a negative realization.",
        "Great news, up 11.4%.",
    }


def test_one_weak_dimension_fails_calibration_even_when_overall_agreement_is_high(
    rubric, cal_root, priced_model_ref
):
    # 20 items on plain_words, 10 on no_hype: 27 of 30 agree overall, 7 of 10 on no_hype.
    extra = [{**i, "id": f"{i['id']}b", "reply": f"{i['reply']} b"} for i in held_out(10)[:10]]
    set_file(cal_root.parent, held_out(n_per_dimension=10) + extra)
    cal_set = load_set(rubric, root=cal_root)
    wrong = {"Reply no_hype 1.", "Reply no_hype 2.", "Reply no_hype 3."}

    record = run_calibration(
        rubric, cal_set, lambda reply: "fail" if reply in wrong else "pass", priced_model_ref
    )

    assert record.held_out.rate >= THRESHOLD_OVERALL
    assert record.held_out_by_dimension["no_hype"].rate < THRESHOLD_DIMENSION
    assert not record.passed


def test_repeats_judge_each_item_several_times_and_count_every_judgement(
    rubric, cal_root, priced_model_ref
):
    set_file(cal_root.parent, held_out())
    cal_set = load_set(rubric, root=cal_root)

    record = run_calibration(rubric, cal_set, lambda reply: "pass", priced_model_ref, repeats=3)

    assert record.held_out.total == 30
    assert record.repeats == 3


# --- rationales ---


def test_an_item_keeps_its_rationale_and_may_have_none(rubric, cal_root):
    items = held_out()
    items[0]["rationale"] = "No jargon."
    items[1]["rationale"] = None
    set_file(cal_root.parent, items)

    held = [i for i in load_set(rubric, root=cal_root).items if i.source == "held_out"]

    assert [i.rationale for i in held[:3]] == ["No jargon.", None, None]


@pytest.mark.parametrize("rationale", [3, ["a"], "", "  "])
def test_a_rationale_that_is_not_text_is_refused(rubric, cal_root, rationale):
    set_file(cal_root.parent, [{**held_out()[0], "rationale": rationale}] + held_out()[1:])

    with pytest.raises(CalibrationError, match="rationale"):
        load_set(rubric, root=cal_root)


def test_a_disagreement_shows_the_human_s_rationale_beside_the_judge_s_reason(
    rubric, cal_root, priced_model_ref
):
    items = held_out()
    items[0]["rationale"] = "No jargon."
    set_file(cal_root.parent, items)
    cal_set = load_set(rubric, root=cal_root)

    record = run_calibration(rubric, cal_set, lambda reply: "fail", priced_model_ref)

    by_id = {d["id"]: d for d in record.disagreements}
    assert by_id[items[0]["id"]]["rationale"] == "No jargon."
    assert "because" in by_id[items[0]["id"]]["reason"]
    assert by_id[items[1]["id"]]["rationale"] is None


def test_the_judge_is_never_sent_the_label_or_rationale(rubric, cal_root, priced_model_ref):
    items = [{**i, "rationale": "SECRET-RATIONALE"} for i in held_out()]
    set_file(cal_root.parent, items)
    sent = []

    def respond(messages, info: AgentInfo) -> ModelResponse:
        sent.append(f"{messages!r} {info.instructions}")
        args = {"quote": "q", "reason": "r", "verdict": "pass"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    judge = Judge(rubric, JudgeConfig(priced_model_ref, FunctionModel(respond)))
    cal_set = load_set(rubric, root=cal_root)
    anyio.run(lambda: calibrate(judge, cal_set, repeats=1, started_at="2026-12-02T00:00:00Z"))

    assert sent
    assert not any("SECRET-RATIONALE" in call for call in sent)


# --- the gate ---


def calibrated(rubric, cal_root, ref, decide=None) -> Path:
    set_file(cal_root.parent, held_out())
    cal_set = load_set(rubric, root=cal_root)
    labels = {i.reply: i.label for i in cal_set.items}
    record = run_calibration(rubric, cal_set, decide or (lambda r: labels[r]), ref)
    return write_record(record, root=cal_root)


def test_the_record_is_written_beside_the_set_named_for_the_judge(
    rubric, cal_root, priced_model_ref
):
    path = calibrated(rubric, cal_root, priced_model_ref)

    assert path == record_path(rubric, priced_model_ref.catalogue_id, root=cal_root)
    assert path.parent == cal_root / "tone"
    assert json.loads(path.read_text())["passed"] is True


def test_a_passing_record_for_this_rubric_set_and_judge_lets_the_judge_gate(
    rubric, cal_root, priced_model_ref
):
    calibrated(rubric, cal_root, priced_model_ref)

    record = require_calibrated(rubric, priced_model_ref.catalogue_id, root=cal_root)

    assert record.passed


def test_a_judge_never_calibrated_is_refused(rubric, cal_root, priced_model_ref):
    set_file(cal_root.parent, held_out())

    with pytest.raises(Uncalibrated, match="agent-evals calibrate"):
        require_calibrated(rubric, priced_model_ref.catalogue_id, root=cal_root)


def test_a_record_for_another_judge_model_does_not_count(rubric, cal_root, priced_model_ref):
    calibrated(rubric, cal_root, priced_model_ref)

    with pytest.raises(Uncalibrated):
        require_calibrated(rubric, "anthropic:claude-opus-5-5", root=cal_root)


def test_a_record_below_the_threshold_is_refused(rubric, cal_root, priced_model_ref):
    calibrated(rubric, cal_root, priced_model_ref, decide=lambda reply: "fail")

    with pytest.raises(Uncalibrated, match="below"):
        require_calibrated(rubric, priced_model_ref.catalogue_id, root=cal_root)


def test_a_record_goes_stale_when_the_rubric_changes(tmp_path, rubric, cal_root, priced_model_ref):
    calibrated(rubric, cal_root, priced_model_ref)
    (tmp_path / "rubrics" / "tone" / "v1.md").write_text(RUBRIC_TEXT + "\nOne more line.\n")
    edited = load_rubric("tone", 1, root=tmp_path / "rubrics")

    with pytest.raises(Uncalibrated, match="rubric"):
        require_calibrated(edited, priced_model_ref.catalogue_id, root=cal_root)


def test_a_record_goes_stale_when_the_labels_change(rubric, cal_root, priced_model_ref):
    calibrated(rubric, cal_root, priced_model_ref)
    set_file(cal_root.parent, held_out()[:-1] + [{**held_out()[-1], "label": "fail"}])

    with pytest.raises(Uncalibrated, match="set"):
        require_calibrated(rubric, priced_model_ref.catalogue_id, root=cal_root)


def test_judge_model_ref_is_a_catalogue_entry():
    ref = ModelRef("anthropic:claude-haiku-5-5", "anthropic", "claude-haiku-5-5", None)

    assert JudgeConfig.for_ref(ref).model == "anthropic:claude-haiku-5-5"
