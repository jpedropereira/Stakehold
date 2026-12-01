"""Loading a persona's versioned prompt file, and the hash every run records."""

import hashlib
from pathlib import Path

import pytest
from agent.personas.prompt import PromptError, load_prompt

PEDRO_V1 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "agent"
    / "personas"
    / "prompts"
    / "pedro"
    / "v1.md"
)


def write(root: Path, persona: str, version: int, raw: bytes) -> None:
    (root / persona).mkdir(parents=True, exist_ok=True)
    (root / persona / f"v{version}.md").write_bytes(raw)


def test_pedro_v1_is_hashed_over_the_whole_file():
    prompt = load_prompt("pedro", 1)

    assert prompt.persona == "pedro"
    assert prompt.version == 1
    assert prompt.sha256 == hashlib.sha256(PEDRO_V1.read_bytes()).hexdigest()


def test_the_maintainers_comment_is_not_sent_to_the_model():
    prompt = load_prompt("pedro", 1)

    assert prompt.text.startswith("You are Pedro")
    assert "<!--" not in prompt.text


def test_the_comment_is_stripped_but_still_counts_toward_the_hash(tmp_path):
    write(tmp_path, "p", 1, b"<!-- note A -->\n\nBe brief.\n")
    write(tmp_path, "q", 1, b"<!-- note B -->\n\nBe brief.\n")

    a = load_prompt("p", 1, root=tmp_path)
    b = load_prompt("q", 1, root=tmp_path)

    assert a.text == b.text == "Be brief.\n"
    assert a.sha256 != b.sha256


def test_a_file_without_a_comment_is_sent_verbatim(tmp_path):
    write(tmp_path, "p", 2, b"Be brief.\n<!-- not leading, so kept -->\n")

    prompt = load_prompt("p", 2, root=tmp_path)

    assert prompt.text == "Be brief.\n<!-- not leading, so kept -->\n"


def test_a_missing_version_is_an_error(tmp_path):
    with pytest.raises(PromptError, match="v9"):
        load_prompt("pedro", 9)


@pytest.mark.parametrize("persona", ["../pedro", "pedro/../x", "Pedro", "", "1pedro", "pe dro"])
def test_a_persona_name_that_is_not_an_identifier_is_refused(persona, tmp_path):
    with pytest.raises(PromptError, match="persona"):
        load_prompt(persona, 1, root=tmp_path)


@pytest.mark.parametrize("version", [0, -1, True])
def test_a_version_below_one_is_refused(version, tmp_path):
    with pytest.raises(PromptError, match="version"):
        load_prompt("p", version, root=tmp_path)


def test_an_unterminated_comment_is_an_error(tmp_path):
    write(tmp_path, "p", 1, b"<!-- never closed\n\nBe brief.\n")

    with pytest.raises(PromptError, match="comment"):
        load_prompt("p", 1, root=tmp_path)


@pytest.mark.parametrize("raw", [b"", b"  \n", b"<!-- only a note -->\n\n"])
def test_a_prompt_with_no_text_is_an_error(raw, tmp_path):
    write(tmp_path, "p", 1, raw)

    with pytest.raises(PromptError, match="empty"):
        load_prompt("p", 1, root=tmp_path)


def test_a_prompt_that_is_not_utf8_is_an_error(tmp_path):
    write(tmp_path, "p", 1, b"\xff\xfe")

    with pytest.raises(PromptError, match="UTF-8"):
        load_prompt("p", 1, root=tmp_path)


def test_a_byte_order_mark_does_not_keep_the_comment_in_the_text(tmp_path):
    raw = b"\xef\xbb\xbf<!-- internal notes -->\n\nBe brief.\n"
    write(tmp_path, "p", 3, raw)

    prompt = load_prompt("p", 3, root=tmp_path)

    assert prompt.text == "Be brief.\n"
    assert prompt.sha256 == hashlib.sha256(raw).hexdigest()


def test_a_byte_order_mark_is_not_sent_to_the_model(tmp_path):
    write(tmp_path, "p", 4, b"\xef\xbb\xbfBe brief.\n")

    assert load_prompt("p", 4, root=tmp_path).text == "Be brief.\n"
