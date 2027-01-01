import re
from pathlib import Path

import pytest

from scripts.benchmark.cards import load_cards, reference_tests, validate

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
    portfolio = "services/portfolio/tests/integration"
    assert set(card["reference_test_overlays"]) == {
        f"{portfolio}/conftest.py",
        f"{portfolio}/test_api.py",
        f"{portfolio}/test_delete_account.py",
        f"{portfolio}/test_delete_transaction.py",
        f"{portfolio}/test_ex_post_risk.py",
        f"{portfolio}/test_holdings.py",
        f"{portfolio}/test_portfolio_returns.py",
        f"{portfolio}/test_portfolio_twr.py",
        f"{portfolio}/test_update_transaction.py",
        "services/web/tests/integration/test_portfolio_flow.py",
    }
    card["reference_test_overlays"].pop()
    with pytest.raises(ValueError, match="reference_test_overlays"):
        validate(cards)


def test_replay_uses_application_settings():
    """A candidate may name its maintenance setting freely and may make it required, so no
    replayed fixture may name the reference's setting or build portfolio's settings itself."""
    files = reference_tests(load_cards()["isolation"])
    for path, content in files.items():
        compile(content, path, "exec")
        assert b"cross_user_database_url" not in content.lower()
        assert not re.search(rb"\b(Portfolio)?Settings\(", content), path
        if not path.endswith("/conftest.py"):
            assert b"load_settings()," in content, path


def test_isolation_allows_required_docs():
    """The repo's rules require these updates with any schema or architecture change."""
    assert {
        "services/portfolio/docs/architecture.md",
        "services/portfolio/docs/schema.md",
    } <= set(load_cards()["isolation"]["allowed_paths"])
