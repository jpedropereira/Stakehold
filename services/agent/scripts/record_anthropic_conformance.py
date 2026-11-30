"""Record the Anthropic adapter's conformance responses from the real API.

Run by hand, never in tests or CI. It makes six small calls to Claude Haiku 5.5 and costs a few
cents. Needs ANTHROPIC_API_KEY in your shell:

    uv run python services/agent/scripts/record_anthropic_conformance.py [--only CASE ...]

Each response is saved byte for byte as `tests/unit/recordings/anthropic/<case>.sse`, but only if
it has the shape its conformance case expects (text, tool calls, stop reason). A model can answer
a prompt differently from one run to the next. A response that doesn't fit is reported and not
saved, and the existing file stays. Then run `uv run pytest services/agent`.

Error cases, the refusal and the cut-off streams are hand-built and never recorded
(tests/unit/recordings/README.md).
"""

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anthropic

MODEL = "claude-haiku-5-5"
OUT = Path(__file__).resolve().parents[1] / "tests" / "unit" / "recordings" / "anthropic"

WINDOW = {"type": "string", "enum": ["1Y", "3Y"]}
TOOLS = [
    {
        "name": "get_risk",
        "description": "The portfolio's risk figures over a window.",
        "input_schema": {
            "type": "object",
            "properties": {"window": WINDOW},
            "required": ["window"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_return",
        "description": "The portfolio's return over a window.",
        "input_schema": {
            "type": "object",
            "properties": {"window": WINDOW},
            "required": ["window"],
            "additionalProperties": False,
        },
    },
]
# The cases that don't test reasoning turn it off, so they stay short and their shape is stable.
NO_THINKING = {"thinking": {"type": "disabled"}}


@dataclass(frozen=True)
class Case:
    name: str
    params: dict[str, Any]
    # The shape test_adapter_conformance.py expects of this case.
    text: bool
    calls: tuple[tuple[str, dict], ...]
    stop: str
    reasoning: bool = False
    min_fragments: int = 0


RISK = ("get_risk", {"window": "3Y"})
RETURN = ("get_return", {"window": "1Y"})

CASES = [
    Case(
        "plain_answer",
        {
            **NO_THINKING,
            "max_tokens": 200,
            "messages": [{"role": "user", "content": "Reply with one short sentence: hello."}],
        },
        text=True,
        calls=(),
        stop="end_turn",
    ),
    Case(
        "one_tool_call",
        {
            **NO_THINKING,
            "max_tokens": 300,
            "tools": TOOLS,
            "messages": [
                {
                    "role": "user",
                    "content": "First write exactly 'Let me check.', then call get_risk with "
                    "window 3Y. Call no other tool.",
                }
            ],
        },
        text=True,
        calls=(RISK,),
        stop="tool_use",
    ),
    Case(
        "parallel_tool_calls",
        {
            **NO_THINKING,
            "max_tokens": 300,
            "tools": TOOLS,
            "messages": [
                {
                    "role": "user",
                    "content": "In one reply, call get_risk with window 3Y and get_return with "
                    "window 1Y, in that order. Write no text.",
                }
            ],
        },
        text=False,
        calls=(RISK, RETURN),
        stop="tool_use",
    ),
    Case(
        "fragmented_tool_arguments",
        {
            **NO_THINKING,
            "max_tokens": 300,
            "tools": TOOLS,
            "messages": [
                {"role": "user", "content": "Call get_risk with window 3Y. Write no text."}
            ],
        },
        text=False,
        calls=(RISK,),
        stop="tool_use",
        min_fragments=2,
    ),
    Case(
        "stop_by_length",
        {
            **NO_THINKING,
            "max_tokens": 5,
            "messages": [
                {"role": "user", "content": "Describe a balanced portfolio in three paragraphs."}
            ],
        },
        text=True,
        calls=(),
        stop="max_tokens",
    ),
    Case(
        "reasoning",
        {
            "max_tokens": 4000,
            "output_config": {"effort": "high"},
            "messages": [
                {
                    "role": "user",
                    "content": "A portfolio is 60% stocks with 18% volatility and 40% bonds with "
                    "6% volatility, correlation 0.2. Think it through, then give only its "
                    "volatility to one decimal place.",
                }
            ],
        },
        text=True,
        calls=(),
        stop="end_turn",
        reasoning=True,
    ),
]


def record(client: anthropic.Anthropic, case: Case) -> bytes:
    with client.messages.with_streaming_response.create(
        model=MODEL, stream=True, **case.params
    ) as response:
        return b"".join(response.iter_bytes())


def problems(case: Case, body: bytes) -> list[str]:
    """How the response differs from the shape its conformance case expects."""
    events = [
        json.loads(line[len("data: ") :])
        for line in body.decode().splitlines()
        if line.startswith("data: ")
    ]
    text, blocks, fragments, stop = "", {}, {}, None
    for event in events:
        kind = event["type"]
        if kind == "content_block_start":
            blocks[event["index"]] = event["content_block"]
        elif kind == "content_block_delta":
            delta = event["delta"]
            if delta["type"] == "text_delta":
                text += delta["text"]
            elif delta["type"] == "input_json_delta":
                fragments.setdefault(event["index"], []).append(delta["partial_json"])
        elif kind == "message_delta":
            stop = event["delta"]["stop_reason"]
    calls = tuple(
        (block["name"], json.loads("".join(fragments.get(index, [])) or "{}"))
        for index, block in sorted(blocks.items())
        if block["type"] == "tool_use"
    )
    reasoning = any(b["type"] in ("thinking", "redacted_thinking") for b in blocks.values())
    found = []
    if bool(text) is not case.text:
        found.append(f"text {'missing' if case.text else 'present'}")
    if calls != case.calls:
        found.append(f"tool calls {calls}, expected {case.calls}")
    if stop != case.stop:
        found.append(f"stop {stop}, expected {case.stop}")
    if reasoning is not case.reasoning:
        found.append(f"reasoning {'missing' if case.reasoning else 'present'}")
    if (
        case.min_fragments
        and min((len(f) for f in fragments.values()), default=0) < case.min_fragments
    ):
        found.append(f"tool arguments arrived in fewer than {case.min_fragments} fragments")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", nargs="+", choices=[c.name for c in CASES])
    args = parser.parse_args()
    cases = [c for c in CASES if not args.only or c.name in args.only]

    # The key comes from ANTHROPIC_API_KEY. The SDK's own retries are fine here.
    client = anthropic.Anthropic()
    print(f"Recording {len(cases)} case(s) from {MODEL} into {OUT}")
    saved, skipped = 0, 0
    for case in cases:
        body = record(client, case)
        found = problems(case, body)
        if found:
            skipped += 1
            print(f"  {case.name}: not saved, {'; '.join(found)}")
            continue
        (OUT / f"{case.name}.sse").write_bytes(body)
        saved += 1
        print(f"  {case.name}: saved ({len(body)} bytes)")
    print(f"Done: {saved} saved, {skipped} not saved.")
    if skipped:
        print("Re-run with --only for the ones not saved; their existing files are unchanged.")
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
