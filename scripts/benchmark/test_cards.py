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
