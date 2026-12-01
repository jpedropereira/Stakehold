"""The grade a grader returns, and the text normalisation the pattern graders share."""

from dataclasses import dataclass

# Models often write a typographic apostrophe; every pattern is written with the straight one.
_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'"})


def plain(text: str) -> str:
    """`text` with each typographic apostrophe replaced by a straight one."""
    return text.translate(_APOSTROPHES)


@dataclass(frozen=True)
class Grade:
    passed: bool
    # Says what failed, or what was checked. Synthetic content only, so it may quote the answer.
    reason: str

    @classmethod
    def ok(cls, reason: str) -> "Grade":
        return cls(True, reason)

    @classmethod
    def fail(cls, reason: str) -> "Grade":
        return cls(False, reason)
