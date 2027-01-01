# Recorded provider responses

The adapter conformance suite (`../test_adapter_conformance.py`) replays these through each
adapter's real SDK client over a mock HTTP transport, so it needs no network and no key. Each
adapter's table of which file answers which case is in `../conftest.py` (`CONFORMANCE_CASES`).

The files are replayed byte for byte, so the formatting hooks skip this folder
(`.pre-commit-config.yaml`). An SSE stream ends each event with a blank line: trim the file's
last newline and its last event, usually `message_stop`, is never delivered.

## `anthropic/`

| Files | Source |
|---|---|
| `*_error.json` | Hand-built from Anthropic's documented error shape. Error responses can't be triggered on demand. |
| `refusal.sse`, `overloaded_mid_stream.sse`, `partial_text.sse` | Hand-built from the documented stream events. A refusal can't be triggered on purpose, and the other two are cut-off streams. |
| `plain_answer.sse`, `one_tool_call.sse`, `parallel_tool_calls.sse`, `fragmented_tool_arguments.sse`, `stop_by_length.sse`, `reasoning.sse` | Hand-built until recorded with `services/agent/scripts/record_anthropic_conformance.py`, which is run by hand with a real key and costs a few cents. |

To record, from the repo root, with `ANTHROPIC_API_KEY` set in your shell:

```bash
uv run python services/agent/scripts/record_anthropic_conformance.py
```

Then run `uv run pytest services/agent` and commit the changed files with the date they were recorded.

## `openai/`

These are synthetic Responses API exchanges. They cover normal output, tool calls,
encrypted reasoning, refusals, output limits, and HTTP and stream failures. The
opaque reasoning value is a placeholder for exercising JSON persistence and
replay. The test transport serves every exchange locally.
