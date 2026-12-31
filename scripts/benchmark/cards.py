"""Controller-only checks for historical task material."""

import hashlib
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent
PILOTS = {
    "returns": (278, "5612c96"),
    "navigation": (313, "dd2d84c"),
    "isolation": (213, "39e03a9"),
}


def git(*args):
    return subprocess.check_output(["git", *args])


def revision(ref):
    return git("rev-parse", ref).decode().strip()


def load_cards():
    cards = tomllib.loads((ROOT / "cards.toml").read_text())
    for name in PILOTS:
        cards[name]["prompt"] = (ROOT / "prompts" / f"{name}.md").read_text()
    return cards


def validate(cards):
    forbidden = set()
    for name, (pr, ref) in PILOTS.items():
        card = cards[name]
        parent = revision(ref + "^")
        expected = {
            "pr": pr,
            "fix": revision(ref),
            "parent": parent,
            "tree": revision(parent + "^{tree}"),
            "lock_sha256": hashlib.sha256(git("show", parent + ":uv.lock")).hexdigest(),
        }
        for field, value in expected.items():
            if card.get(field) != value:
                raise ValueError(f"{name}: incorrect {field}")
        for field in ("allowed_paths", "requirements", "command", "invariant", "prompt"):
            if not card.get(field):
                raise ValueError(f"{name}: missing {field}")
        diff = git("diff", parent, ref).decode()
        for line in diff.splitlines():
            if line.startswith("+") and len(line[1:].strip()) >= 24:
                forbidden.add(line[1:].strip())
        forbidden.update(re.findall(r"^\+def (test_\w+)", diff, re.M))
        forbidden.update(re.findall(r"^\+\+\+ b/.*/(test_\w+\.py)", diff, re.M))

    for name, card in cards.items():
        prompt = card["prompt"]
        if re.search(r"(?i)\b(?:278|313|213|[a-f0-9]{7,40})\b", prompt) or any(
            fragment in prompt for fragment in forbidden
        ):
            raise ValueError(f"{name}: solution reference")


if __name__ == "__main__":
    validate(load_cards())
