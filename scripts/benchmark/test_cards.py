from pathlib import Path

import pytest

from scripts.benchmark.cards import load_cards, validate

ROOT = Path(__file__).parent


def test_pilot():
    cards = load_cards()
    assert set(cards) == {"returns", "navigation", "isolation"}
    validate(cards)


@pytest.mark.parametrize(
    "field", ["parent", "tree", "fix", "allowed_paths", "command", "lock_sha256"]
)
def test_missing_field(field):
    cards = load_cards()
    del cards["returns"][field]
    with pytest.raises(ValueError):
        validate(cards)


def test_wrong_parent():
    cards = load_cards()
    cards["returns"]["parent"] = cards["navigation"]["parent"]
    with pytest.raises(ValueError):
        validate(cards)


@pytest.mark.parametrize(
    "leak", ["#278", "dd2d84c", "test_grounding_traces_no_other_twr_row_or_ratio"]
)
def test_contamination(leak):
    cards = load_cards()
    cards["returns"]["prompt"] += leak
    with pytest.raises(ValueError):
        validate(cards)


def test_unreviewed_wording():
    cards = load_cards()
    cards["isolation"]["prompt"] += "Use a separate policy for every table."
    with pytest.raises(ValueError, match="prompt_sha256"):
        validate(cards)


def test_missing_setup_path():
    cards = load_cards()
    paths = cards["isolation"]["allowed_paths"]
    cards["isolation"]["allowed_paths"] = [path for path in paths if path != "conftest.py"]
    with pytest.raises(ValueError, match="conftest.py"):
        validate(cards)


def test_isolation_regressions():
    command = load_cards()["isolation"]["command"].split()
    assert "services/portfolio/tests/integration" in command
    assert "services/web/tests/integration" in command


def test_isolation_replay_fixtures():
    cards = load_cards()
    card = cards["isolation"]
    assert set(card["reference_test_overlays"]) == {
        "services/portfolio/tests/integration/conftest.py",
        "services/portfolio/tests/integration/test_api.py",
        "services/web/tests/integration/test_portfolio_flow.py",
    }
    card["reference_test_overlays"].pop()
    with pytest.raises(ValueError, match="reference_test_overlays"):
        validate(cards)


def test_replay_uses_application_settings():
    from scripts.benchmark.cards import reference_tests

    files = reference_tests(load_cards()["isolation"])
    for path, content in files.items():
        assert b"CROSS_USER_DATABASE_URL" not in content
        assert b"cross_user_database_url" not in content
        if path.endswith(("test_api.py", "test_portfolio_flow.py")):
            assert b"load_settings()" in content
