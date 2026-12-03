"""Adapt the repository's Claude shell checks to Codex."""

import fnmatch
from functools import lru_cache
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLAUDE = ROOT / ".claude"


@lru_cache(maxsize=1)
def claude_denials():
    settings = json.loads((CLAUDE / "settings.json").read_text())
    denials = []
    for rule in settings["permissions"]["deny"]:
        tool, _, pattern = rule.removesuffix(")").partition("(")
        denials.append((tool, pattern))
        if pattern.endswith("/**"):
            denials.append((tool, pattern.removesuffix("/**")))
    return tuple(denials)


def protected_path(path, cwd, write):
    path = Path(cwd) / path
    for candidate in (path, path.resolve()):
        for tool, pattern in claude_denials():
            if tool != "Read" and not (write and tool in {"Write", "Edit"}):
                continue
            if fnmatch.fnmatchcase(candidate.as_posix(), pattern):
                return True
    return False


def shell_decision(command, cwd):
    # The sandbox handles indirect filesystem access in Codex. Reject direct references
    # here as well, including for Codex calls outside the sandbox.
    quoted_paths = re.findall(r"[^\s'\"<>;&|()`=]+", command)
    for path in quoted_paths:
        if protected_path(path, cwd, write=False):
            return "deny", "Command references a protected credential path."

    payload = json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}
    )
    for name in ("guard-credential-files.sh", "guard-destructive-commands.sh"):
        result = subprocess.run(
            ["bash", str(CLAUDE / "hooks" / name)],
            input=payload,
            capture_output=True,
            text=True,
            check=True,
        )
        if result.stdout.strip():
            decision = json.loads(result.stdout)["hookSpecificOutput"]
            reason = decision["permissionDecisionReason"].split(" Command: ", 1)[0]
            reason = reason.split(" (command: ", 1)[0]
            return decision["permissionDecision"], reason
    return "allow", ""


def required_string(data, key):
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected a nonempty string for {key}")
    return value


def decide(payload):
    cwd = required_string(payload, "cwd")
    command = required_string(payload["tool_input"], "command")
    if payload["tool_name"] == "Bash":
        return shell_decision(command, cwd)
    if payload["tool_name"] != "apply_patch":
        raise ValueError("Unexpected Codex tool")
    paths = re.findall(
        r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$",
        command,
        flags=re.MULTILINE,
    )

    if not paths:
        raise ValueError("Hook received no file paths")
    if any(protected_path(path, cwd, write=True) for path in paths):
        return "deny", "File operation targets a protected repository path."
    return "allow", ""


def main():
    try:
        decision, reason = decide(json.load(sys.stdin))
    except (
        AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError,
        subprocess.SubprocessError,
    ):
        decision, reason = "deny", "Repository guard could not validate the tool request."

    if decision == "allow":
        response = {}
    else:
        if decision == "ask":
            reason += " Run the command manually after reviewing the impact."
        response = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    print(json.dumps(response))


if __name__ == "__main__":
    main()
