from decimal import Decimal

import pytest
from agent.tools.base import labelled_content
from agent.tools.limits import RESULT_CAP_BYTES, serialized_size
from agent.tools.shaping import fit, jsonable


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1200.00"), "1200.00"),
        (Decimal("0.00000012"), "0.00000012"),
        (Decimal("0E-8"), "0.00000000"),
        (Decimal("-1.5E-9"), "-0.0000000015"),
    ],
)
def test_a_decimal_is_given_in_plain_notation_at_its_precision(value, expected):
    assert jsonable(value) == expected


def _rows_of(size: int):
    def build(n: int) -> dict:
        return {"rows": ["x" * size] * n}

    return build


def test_content_under_the_cap_keeps_every_row():
    content, truncated = fit(_rows_of(10), 3, tool="t", untrusted_paths=())

    assert len(content["rows"]) == 3
    assert truncated is False


def test_content_over_the_cap_drops_rows_and_says_so():
    content, truncated = fit(_rows_of(1000), 100, tool="t", untrusted_paths=())

    assert 0 < len(content["rows"]) < 100
    assert truncated is True


def test_no_rows_is_never_called_truncated_even_over_the_cap():
    def build(n: int) -> dict:
        return {"excluded": "x" * (RESULT_CAP_BYTES + 1), "rows": [0] * n}

    content, truncated = fit(build, 0, tool="t", untrusted_paths=())

    assert content["rows"] == []
    assert truncated is False


def test_rows_are_dropped_to_fit_the_labelled_size():
    # Short values, so each label's provenance outweighs the value it wraps.
    def build(n: int) -> dict:
        return {"rows": [{"label": "x"}] * n}

    rows = 1000
    assert serialized_size(build(rows)) <= RESULT_CAP_BYTES

    content, truncated = fit(build, rows, tool="get_x", untrusted_paths=("rows[].label",))

    assert truncated is True
    labelled = labelled_content(content, ("rows[].label",), "get_x")
    assert serialized_size(labelled) <= RESULT_CAP_BYTES
