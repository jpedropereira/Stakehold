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
SETTINGS_CALL = re.compile(rb"^    (return |settings = )(?:Portfolio)?Settings\(\n", re.M)
REFERENCE_SETTING = (
    b'        cross_user_database_url=os.environ["PORTFOLIO_CROSS_USER_DATABASE_URL"],\n'
)


def git(*args):
    return subprocess.check_output(["git", *args])


def revision(ref):
    return git("rev-parse", ref).decode().strip()


def load_cards():
    cards = tomllib.loads((ROOT / "cards.toml").read_text(encoding="utf-8"))
    for name in PILOTS:
        cards[name]["prompt"] = (ROOT / "prompts" / f"{name}.md").read_bytes().decode("utf-8")
    return cards


def builds_portfolio_settings(content):
    return b"from portfolio.settings import" in content and SETTINGS_CALL.search(content)


def replay_fixtures(parent, fix):
    """Parent integration tests a correct candidate could break: those the fix had to change,
    and those that build portfolio's settings themselves, so would miss a new required field."""
    modified = git("diff", "--diff-filter=M", "--name-only", parent, fix).decode().splitlines()
    paths = {path for path in modified if "/tests/integration/" in path}
    for path in git("ls-tree", "-r", "--name-only", parent, "services").decode().splitlines():
        if "/tests/integration/" in path and path.endswith(".py"):
            if builds_portfolio_settings(git("show", f"{parent}:{path}")):
                paths.add(path)
    return sorted(paths)


def reference_tests(card):
    """Build trusted replay files on the controller after validating the manifest."""
    files = {}
    for path in card.get("reference_test_overlays", []):
        content = git("show", f"{card['fix']}:{path}")
        if builds_portfolio_settings(content):
            content, count = SETTINGS_CALL.subn(
                rb"    from dataclasses import replace\n\n"
                rb"    from portfolio.settings import load_settings\n\n"
                rb"    \1replace(\n        load_settings(),\n",
                content.replace(REFERENCE_SETTING, b""),
            )
            if count != 1:
                raise ValueError(f"Unexpected settings fixture in {path}")
        files[path] = content
    return files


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
        changed = git("diff", "--name-only", parent, ref).decode().splitlines()
        required = {
            path
            for path in changed
            if not {"tests", "docs", "baselines"}.intersection(Path(path).parts)
        }
        missing = required.difference(card["allowed_paths"])
        if missing:
            raise ValueError(f"{name}: missing allowed paths {sorted(missing)}")
        if name == "isolation":
            if card.get("reference_test_overlays") != replay_fixtures(parent, ref):
                raise ValueError("isolation: incorrect reference_test_overlays")
            reference_tests(card)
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
        raw = (ROOT / "prompts" / f"{name}.md").read_bytes()
        if raw.decode("utf-8") != prompt or hashlib.sha256(raw).hexdigest() != card.get(
            "prompt_sha256"
        ):
            raise ValueError(f"{name}: incorrect prompt_sha256")


if __name__ == "__main__":
    validate(load_cards())
