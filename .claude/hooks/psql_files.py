"""Find psql file arguments in shell text without evaluating shell expansions."""

import shlex
import sys
from os.path import basename


def psql_files(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    in_psql = False
    words = list(lexer)
    for index, word in enumerate(words):
        if word and not word.strip(";&|\n"):
            in_psql = False
        elif basename(word) in {"sh", "bash"} and index + 2 < len(words):
            option = words[index + 1]
            if option.startswith("-") and option.endswith("c"):
                yield from psql_files(words[index + 2])
        elif basename(word) == "psql":
            in_psql = True
        elif in_psql and word in {"-f", "--file"} and index + 1 < len(words):
            yield words[index + 1]
        elif in_psql and word.startswith(("-f", "--file=")):
            yield (
                word.partition("=")[2] if word.startswith("--file=") else word[2:].removeprefix("=")
            )


if __name__ == "__main__":
    try:
        paths = list(psql_files(sys.stdin.read()))
    except ValueError, RecursionError:
        sys.exit(1)
    for path in paths:
        print(path)
