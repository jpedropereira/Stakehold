"""Loading a persona's versioned prompt file (docs/architecture.md, "Personas").

Prompts live in `prompts/<persona>/v<N>.md`, inside the package so they ship in the image with the
code that loads them. Every run records the file's SHA-256, so a trace or an eval result says
exactly which prompt produced it.

The hash covers the file's full bytes, as `runs.prompt_hash` is defined (docs/schema.md). The text
sent to the model drops one leading HTML comment, which holds notes for maintainers, not for the
model. Editing that comment still changes the hash, so a frozen file stays frozen. A leading
UTF-8 byte-order mark is dropped from the text too (an editor may add one), but not from the hash.
Git checks the files out with LF line endings whatever the platform (`.gitattributes`), so the
same file hashes the same everywhere.
"""

import hashlib
import re
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

PROMPTS_ROOT: Traversable = files("agent.personas") / "prompts"

# The persona name becomes a directory name, so only a plain identifier is accepted.
_PERSONA = re.compile(r"[a-z][a-z0-9_]{0,63}")
_LEADING_COMMENT = re.compile(r"<!--.*?-->\s*", re.DOTALL)


class PromptError(ValueError):
    """A prompt file that is missing, malformed or empty."""


@dataclass(frozen=True)
class PersonaPrompt:
    persona: str
    version: int
    # What the model is sent.
    text: str
    # SHA-256 hex of the whole file, comment included.
    sha256: str


def load_prompt(
    persona: str, version: int, *, root: Traversable | Path = PROMPTS_ROOT
) -> PersonaPrompt:
    if not _PERSONA.fullmatch(persona):
        raise PromptError(f"persona {persona!r} must be a lowercase identifier")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise PromptError(f"version {version!r} must be an integer of at least 1")
    name = f"{persona}/v{version}.md"
    try:
        raw = (root / persona / f"v{version}.md").read_bytes()
    except OSError as exc:
        raise PromptError(f"{name}: can't be read ({type(exc).__name__})") from None
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise PromptError(f"{name}: not valid UTF-8") from None
    text = _strip_leading_comment(decoded, name)
    if not text.strip():
        raise PromptError(f"{name}: the prompt is empty")
    return PersonaPrompt(persona, version, text, hashlib.sha256(raw).hexdigest())


def _strip_leading_comment(text: str, name: str) -> str:
    if not text.lstrip().startswith("<!--"):
        return text
    match = _LEADING_COMMENT.match(text.lstrip())
    if match is None:
        raise PromptError(f"{name}: the leading comment is never closed")
    return text.lstrip()[match.end() :]
