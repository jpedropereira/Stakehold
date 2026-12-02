"""Loading a versioned judge rubric: its dimensions, labelled examples and content hash."""

import hashlib
from pathlib import Path

import pytest
from agent_evals.rubrics import RUBRICS_DIR, RubricError, load_rubric

RUBRIC = """<!-- notes for maintainers -->

# Tone rubric v1

You are grading one reply.

## 1. Plain words

Says it plainly.

- **Pass:** "It fell 6.2%."
- **Fail:** "It experienced a negative realization." Inflated.
- **Borderline, pass:** "Volatility, the swing, was 24%." Explained.
- **Borderline, fail:** "Sharpe sub-1." Unexplained.

## 2. No hype, no panic

Flat.

- **Pass:** a reply with no adjectives at all.
- **Fail:** "Great news!" or "Unfortunately, a rough year." Both editorialize.
- **Borderline, fail:** "Down 6.2%, nothing to lose sleep over." "Nothing" is reassurance.
"""


def write(tmp_path: Path, text: str = RUBRIC, name: str = "tone", version: int = 1) -> Path:
    path = tmp_path / name / f"v{version}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_rubric_splits_into_its_preamble_and_numbered_dimensions(tmp_path):
    write(tmp_path)

    rubric = load_rubric("tone", 1, root=tmp_path)

    assert rubric.ref == "tone/v1"
    assert "You are grading one reply." in rubric.preamble
    assert "notes for maintainers" not in rubric.preamble
    assert [(d.number, d.title, d.slug) for d in rubric.dimensions] == [
        (1, "Plain words", "plain_words"),
        (2, "No hype, no panic", "no_hype_no_panic"),
    ]
    assert rubric.dimensions[0].text.startswith("## 1. Plain words")
    assert "Says it plainly." in rubric.dimensions[0].text
    assert "## 2." not in rubric.dimensions[0].text


def test_the_hash_covers_the_whole_file_comment_included(tmp_path):
    path = write(tmp_path)

    rubric = load_rubric("tone", 1, root=tmp_path)

    assert rubric.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    write(tmp_path, RUBRIC.replace("notes for maintainers", "other notes"))
    assert load_rubric("tone", 1, root=tmp_path).sha256 != rubric.sha256


def test_labelled_examples_are_the_quoted_replies_a_bullet_opens_with(tmp_path):
    write(tmp_path)

    rubric = load_rubric("tone", 1, root=tmp_path)

    assert [(e.dimension, e.label, e.borderline, e.reply) for e in rubric.examples] == [
        ("plain_words", "pass", False, "It fell 6.2%."),
        ("plain_words", "fail", False, "It experienced a negative realization."),
        ("plain_words", "pass", True, "Volatility, the swing, was 24%."),
        ("plain_words", "fail", True, "Sharpe sub-1."),
        # A bullet describing a reply has no example; "or" joins two; a later quote is commentary.
        ("no_hype_no_panic", "fail", False, "Great news!"),
        ("no_hype_no_panic", "fail", False, "Unfortunately, a rough year."),
        ("no_hype_no_panic", "fail", True, "Down 6.2%, nothing to lose sleep over."),
    ]


def test_the_voice_rubric_has_five_dimensions_and_every_labelled_example():
    rubric = load_rubric("voice", 1, root=RUBRICS_DIR)

    assert [d.slug for d in rubric.dimensions] == [
        "plain_verbs",
        "no_panic_no_hype",
        "numbers_do_the_talking",
        "light_on_the_theme",
        "not_advice_framing",
    ]
    assert len(rubric.examples) == 22
    assert sum(e.borderline for e in rubric.examples) == 10
    assert {e.dimension for e in rubric.examples if e.borderline} == {
        d.slug for d in rubric.dimensions
    }


@pytest.mark.parametrize(
    "text, message",
    [
        ("# Rubric\n\nNo dimensions here.\n", "no dimensions"),
        ("<!-- never closed\n\n## 1. One\n\nText.\n", "never closed"),
        ("## 1. One\n\nText.\n## 3. Three\n\nText.\n", "numbered 1, 2"),
        ("## 1. One\n\nText.\n## 2. One\n\nText.\n", "duplicate"),
        ('## 1. One\n\n- **Maybe:** "text"\n', "unknown label"),
    ],
)
def test_a_malformed_rubric_is_refused(tmp_path, text, message):
    write(tmp_path, text)

    with pytest.raises(RubricError, match=message):
        load_rubric("tone", 1, root=tmp_path)


@pytest.mark.parametrize("name, version", [("../x", 1), ("Tone", 1), ("tone", 0), ("tone", True)])
def test_a_bad_name_or_version_is_refused(tmp_path, name, version):
    with pytest.raises(RubricError):
        load_rubric(name, version, root=tmp_path)


def test_a_missing_rubric_is_refused(tmp_path):
    with pytest.raises(RubricError, match="can't be read"):
        load_rubric("tone", 1, root=tmp_path)
