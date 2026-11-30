"""The grade a grader returns."""

from dataclasses import dataclass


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
