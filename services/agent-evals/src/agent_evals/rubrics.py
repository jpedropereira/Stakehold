"""Loading a versioned judge rubric (docs/architecture.md, "Graders").

Rubrics live in `rubrics/<name>/v<N>.md`. A rubric is a preamble (the judge's instructions) and
numbered dimensions, `## N. Title`, each graded pass/fail in its own judge call. Each dimension
lists labelled examples as bullets, `- **Pass:** "the reply" commentary`, with `Fail`,
`Borderline, pass` and `Borderline, fail` alike. The judge reads them as anchors, and calibration
uses them as labelled items.

The hash covers the file's full bytes, like a persona prompt's (`agent.personas.prompt`): every
judged result records it, and the first committed baseline that does freezes the file. The text
the judge is sent drops one leading HTML comment, which holds notes for maintainers.
"""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

RUBRICS_DIR = Path(__file__).resolve().parents[2] / "rubrics"

# The name becomes a directory name, so only a plain identifier is accepted.
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_LEADING_COMMENT = re.compile(r"\s*<!--.*?-->\s*", re.DOTALL)
_DIMENSION = re.compile(r"^## (\d+)\. (.+?)\s*$", re.MULTILINE)
_BULLET = re.compile(r"^- \*\*([^*]+):\*\*[ \t]*(.*)$")
_LABELS: dict[str, tuple[Literal["pass", "fail"], bool]] = {
    "Pass": ("pass", False),
    "Fail": ("fail", False),
    "Borderline, pass": ("pass", True),
    "Borderline, fail": ("fail", True),
}
# The quoted replies a bullet opens with: one, or several joined by "or". A quote after the
# first sentence of commentary is commentary.
_FIRST_QUOTE = re.compile(r'"([^"]+)"')
_NEXT_QUOTE = re.compile(r'\s+or\s+"([^"]+)"')


class RubricError(ValueError):
    """A rubric file that is missing or malformed."""


@dataclass(frozen=True)
class Dimension:
    number: int
    title: str
    # The grader-name form of the title: "No panic, no hype" -> "no_panic_no_hype".
    slug: str
    # The section as the judge is sent it, heading and examples included.
    text: str


@dataclass(frozen=True)
class Example:
    dimension: str
    label: Literal["pass", "fail"]
    borderline: bool
    reply: str


@dataclass(frozen=True)
class Rubric:
    name: str
    version: int
    preamble: str
    dimensions: tuple[Dimension, ...]
    examples: tuple[Example, ...]
    # SHA-256 hex of the whole file, comment included.
    sha256: str

    @property
    def ref(self) -> str:
        return f"{self.name}/v{self.version}"

    def instructions(self, dimension: Dimension) -> str:
        """What the judge is told when grading `dimension`: the preamble, then that section."""
        return f"{self.preamble.strip()}\n\n{dimension.text.strip()}\n"


def load_rubric(name: str, version: int, *, root: Path = RUBRICS_DIR) -> Rubric:
    if not _NAME.fullmatch(name):
        raise RubricError(f"rubric {name!r} must be a lowercase identifier")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise RubricError(f"version {version!r} must be an integer of at least 1")
    ref = f"{name}/v{version}"
    try:
        raw = (root / name / f"v{version}.md").read_bytes()
    except OSError as exc:
        raise RubricError(f"{ref}: can't be read ({type(exc).__name__})") from None
    try:
        text = _strip_leading_comment(raw.decode("utf-8-sig"), ref)
    except UnicodeDecodeError:
        raise RubricError(f"{ref}: not valid UTF-8") from None

    headings = list(_DIMENSION.finditer(text))
    if not headings:
        raise RubricError(f"{ref}: no dimensions (`## N. Title` headings)")
    numbers = [int(h.group(1)) for h in headings]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RubricError(f"{ref}: dimensions must be numbered 1, 2, ... in order, got {numbers}")
    dimensions = []
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        title = heading.group(2)
        dimensions.append(Dimension(numbers[i], title, _slug(title), text[heading.start() : end]))
    slugs = [d.slug for d in dimensions]
    if len(set(slugs)) != len(slugs):
        raise RubricError(f"{ref}: duplicate dimension titles {slugs}")

    examples = tuple(e for d in dimensions for e in _examples(d, ref))
    return Rubric(
        name,
        version,
        text[: headings[0].start()],
        tuple(dimensions),
        examples,
        hashlib.sha256(raw).hexdigest(),
    )


def _examples(dimension: Dimension, ref: str) -> list[Example]:
    examples = []
    for marker, body in _bullets(dimension.text):
        if marker not in _LABELS:
            raise RubricError(f"{ref}: unknown label {marker!r} in dimension {dimension.number}")
        label, borderline = _LABELS[marker]
        for reply in _leading_quotes(body):
            examples.append(Example(dimension.slug, label, borderline, reply))
    return examples


def _bullets(section: str) -> list[tuple[str, str]]:
    """Each `- **Label:** text` bullet, with its indented continuation lines joined on."""
    bullets: list[tuple[str, list[str]]] = []
    open_bullet = False
    for line in section.splitlines():
        match = _BULLET.match(line)
        if match:
            bullets.append((match.group(1), [match.group(2)]))
            open_bullet = True
        elif open_bullet and line[:1].isspace() and line.strip():
            bullets[-1][1].append(line.strip())
        else:
            open_bullet = False
    return [(marker, " ".join(lines)) for marker, lines in bullets]


def _leading_quotes(body: str) -> list[str]:
    match = _FIRST_QUOTE.match(body)
    if match is None:
        return []
    quotes = [match.group(1)]
    end = match.end()
    while (more := _NEXT_QUOTE.match(body, end)) is not None:
        quotes.append(more.group(1))
        end = more.end()
    return quotes


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")


def _strip_leading_comment(text: str, ref: str) -> str:
    if not text.lstrip().startswith("<!--"):
        return text
    match = _LEADING_COMMENT.match(text)
    if match is None:
        raise RubricError(f"{ref}: the leading comment is never closed")
    return text[match.end() :]
