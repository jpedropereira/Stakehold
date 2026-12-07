"""Adapt the repository's Claude shell checks to Codex."""

import fnmatch
import json
import re
import shlex
import subprocess
import sys
from functools import lru_cache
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


FILE_COMMANDS = frozenset(
    "basename cat cmp cp diff dirname file head less ls md5sum more mv realpath rm "
    "sha256sum stat tail tee touch wc".split()
)
SEARCH_COMMANDS = {"grep", "egrep", "fgrep", "rg", "ag"}
# Options whose value is always a separate word when no "=" is used. Leaving one out only
# risks a false denial. Listing a flag that takes no value would hide a file operand.
GREP_VALUE_OPTIONS = frozenset(
    "-A -B -C -m -d -D --after-context --before-context --context --max-count --include "
    "--exclude --exclude-dir --exclude-from --label --binary-files --directories "
    "--devices".split()
)
SEARCH_VALUE_OPTIONS = {
    "grep": GREP_VALUE_OPTIONS,
    "egrep": GREP_VALUE_OPTIONS,
    "fgrep": GREP_VALUE_OPTIONS,
    "rg": frozenset(
        "-A -B -C -m -M -g -t -T -j --after-context --before-context --context "
        "--max-count --max-columns --max-depth --glob --iglob --type --type-not "
        "--threads --color --encoding".split()
    ),
    "ag": frozenset("-G -m -p -W --max-count --depth --ignore --ignore-dir".split()),
}
COMMAND_SEPARATORS = frozenset(";&|()\n")
REDIRECTIONS = frozenset("< > >> <> >| &> &>> >& <&".split())
SHELL_OPERATOR = re.compile(r"&>>|&>|<<<|<<|<>|>>|>\||>&|<&|[<>;&|()\n]")
# One quoted string, escaped character, or comment at a time, so a "#" inside quotes or
# after an escape is kept.
SHELL_TEXT = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.#*|(?:^|(?<=[ \t\n;&|()<>]))#[^\n]*""", re.DOTALL
)


def join_lines_and_drop_comments(command):
    def clean(match):
        text = match[0]
        if text.startswith("#"):
            return ""
        if text.startswith("'"):
            return text
        # Consume escapes in pairs so an escaped backslash does not join lines.
        return re.sub(r"\\(.)", lambda m: "" if m[1] == "\n" else m[0], text, flags=re.DOTALL)

    return SHELL_TEXT.sub(clean, command)


HEREDOC_DELIMITER = re.compile(r"""[ \t]*((?:'[^'\n]*'|"[^"\n]*"|\\.|[^\s;&|()<>'"\\])+)""")
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")


def reads_heredoc_as_text(command):
    """Recognize commands that copy their input rather than run or apply it."""
    words = [word for word in command.split() if not re.fullmatch(r"\w+=\S*", word)]
    name = Path(words[0]).name if words else ""
    return name in {"cat", "tee"} or (name == "git" and words[1:2] == ["commit"])


def heredoc_body(body, quoted, as_text):
    """Keep the parts of a heredoc body that can run a command or name a file."""
    if not as_text:
        # An interpreter such as bash or python runs the body, and git apply applies it.
        return body
    if quoted:
        return ""
    commands = [inner or quoted_inner for inner, quoted_inner in SUBSTITUTION.findall(body)]
    if body.count("$(") + body.count("`") // 2 != len(commands) or body.count("`") % 2:
        # Nested or unusual substitutions: check the whole body as before.
        return body
    return "".join(command + "\n" for command in commands)


def drop_heredoc_text(command):
    """Remove heredoc text that the shell treats as data rather than commands."""
    output = []
    pending = []
    quote = None
    arithmetic = 0
    segment_start = 0
    pipeline = False
    i = 0
    while i < len(command):
        char = command[i]
        if quote == "'":
            quote = None if char == "'" else quote
        elif char == "\\":
            output.append(command[i : i + 2])
            i += 2
            continue
        elif quote == '"':
            quote = None if char == '"' else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and (i == 0 or command[i - 1] in " \t\n;&|()<>"):
            end = command.find("\n", i)
            end = len(command) if end < 0 else end
            output.append(command[i:end])
            i = end
            continue
        elif command.startswith("((", i):
            arithmetic += 1
        elif command.startswith("))", i) and arithmetic:
            arithmetic -= 1
        elif command.startswith("<<<", i):
            output.append("<<<")
            i += 3
            continue
        elif command.startswith(("||", ">|"), i):
            operator = command[i : i + 2]
            output.append(operator)
            i += 2
            if operator == "||":
                segment_start = i
            continue
        elif command.startswith("<<", i) and not arithmetic:
            strip_tabs = command.startswith("<<-", i)
            start = i + (3 if strip_tabs else 2)
            match = HEREDOC_DELIMITER.match(command, start)
            if match:
                word = match[1]
                delimiter = re.sub(r"""\\(.)|['"]""", r"\1", word)
                # Inside $(...), <(...) or a subshell, another command may run the copied text.
                substituted = segment_start > 0 and command[segment_start - 1] == "("
                as_text = not substituted and reads_heredoc_as_text(command[segment_start:i])
                pending.append((delimiter, word != delimiter, strip_tabs, as_text))
                output.append(command[i : match.end()])
                i = match.end()
                continue
        elif char in ";&|()":
            segment_start = i + 1
            if char == "|" and not arithmetic:
                pipeline = True
        elif char == "\n":
            output.append(char)
            i += 1
            segment_start = i
            for delimiter, quoted, strip_tabs, as_text in pending:
                lines = command[i:].split("\n")
                ends = [
                    n
                    for n, line in enumerate(lines)
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter
                ]
                if not ends:
                    # Without a closing line, leave the text to be checked as commands.
                    break
                body = "\n".join(lines[: ends[0]])
                # A downstream command can interpret text that the first command copies.
                output.append(heredoc_body(body, quoted, as_text and not pipeline))
                i += len(body) + len(lines[ends[0]]) + (1 if ends[0] else 0) + 1
                i = min(i, len(command))
                segment_start = i
            pending = []
            pipeline = False
            continue
        output.append(char)
        i += 1
    return "".join(output)


def shell_words(command):
    lexer = shlex.shlex(
        join_lines_and_drop_comments(drop_heredoc_text(command)),
        posix=True,
        punctuation_chars=";&|()\n<>",
    )
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    for word in lexer:
        # shlex groups adjacent operators, such as "<(", into one word.
        if word and all(char in ";&|()\n<>" for char in word):
            words.extend(SHELL_OPERATOR.findall(word))
        else:
            words.append(word)
    return words


def command_paths(words):
    """Recognize common file operands without interpreting shell expansions."""
    name = Path(words[0]).name
    search = name in SEARCH_COMMANDS
    takes_expression = search or name == "jq"
    needs_expression = takes_expression
    options = True
    arguments = iter(words[1:])
    for word in arguments:
        if word in REDIRECTIONS:
            yield next(arguments, "")
            continue
        if word in {"<<", "<<<"}:
            next(arguments, None)
            continue
        if options and word == "--":
            options = False
            continue
        if options and word.startswith("-") and word != "-":
            option, equals, value = word.partition("=")
            if search:
                # The common no-argument search flags can precede -e or -f in a bundle.
                short = re.fullmatch(r"-[EFGPFivwxcqrsnHhlLoUZz]*([ef])(.*)", word)
                if short:
                    option = "-" + short[1]
                    value = short[2]
                    equals = value != ""
                if option in {"-e", "--regexp", "-f", "--file"}:
                    value = value if equals else next(arguments, "")
                    if option in {"-f", "--file"}:
                        yield value
                    needs_expression = False
                    continue
                if option in SEARCH_VALUE_OPTIONS[name]:
                    if not equals:
                        next(arguments, None)
                    continue
            if name == "jq":
                if option in {"-f", "--from-file"}:
                    yield value if equals else next(arguments, "")
                    needs_expression = False
                    continue
                if option in {"--arg", "--argjson", "--argfile", "--rawfile", "--slurpfile"}:
                    next(arguments, None)  # Variable name
                    value = next(arguments, "")
                    if option in {"--argfile", "--rawfile", "--slurpfile"}:
                        yield value
                    continue
            if equals and "/" in value:
                yield value
            continue
        if needs_expression:
            needs_expression = False
        elif takes_expression or name in FILE_COMMANDS or "/" in word:
            yield word


def shell_paths(command, cwd):
    words = shell_words(command)

    segment = []
    for word in words:
        if word in COMMAND_SEPARATORS:
            if segment:
                yield from command_paths(segment)
                segment = []
        else:
            segment.append(word)
    if segment:
        yield from command_paths(segment)


def shell_decision(command, cwd):
    if any(protected_path(path, cwd, write=False) for path in shell_paths(command, cwd) if path):
        return "deny", "Command references a protected credential path."

    # The shared hooks match on command text, so give them only the text the shell runs.
    # Bodies that an interpreter runs stay in place.
    command = drop_heredoc_text(command)
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd})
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
        r"^\*\*\* (?:Add File|Update File|Delete File|Move to): +(.+)$",
        "\n".join(line.strip() for line in command.splitlines()),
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
        AttributeError,
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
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
