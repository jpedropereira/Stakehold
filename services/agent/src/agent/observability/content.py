"""Explicit GenAI content fields for synthetic eval traces."""

import json
from collections.abc import Sequence

from agent.models.types import (
    ContentBlock,
    ModelRequest,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from agent.observability import semconv as sc
from opentelemetry.trace import Span


def _parts(blocks: Sequence[ContentBlock]) -> list[dict]:
    parts = []
    for block in blocks:
        if isinstance(block, TextBlock):
            parts.append({"type": "text", "content": block.text})
        elif isinstance(block, ToolCallBlock):
            parts.append(
                {
                    "type": "tool_call",
                    "id": block.id,
                    "name": block.name,
                    "arguments": dict(block.args),
                }
            )
        elif isinstance(block, ToolResultBlock):
            parts.append(
                {"type": "tool_call_response", "id": block.call_id, "result": block.content}
            )
    return parts


def record_request(span: Span, request: ModelRequest) -> None:
    messages = []
    for message in request.messages:
        for part in _parts(message.content):
            role = "tool" if part["type"] == "tool_call_response" else message.role
            if messages and messages[-1]["role"] == role:
                messages[-1]["parts"].append(part)
            else:
                messages.append({"role": role, "parts": [part]})
    span.set_attribute(sc.GEN_AI_INPUT_MESSAGES, json.dumps(messages))
    span.set_attribute(
        sc.GEN_AI_SYSTEM_INSTRUCTIONS,
        json.dumps([{"type": "text", "content": block.text} for block in request.system]),
    )


def record_response(span: Span, blocks: Sequence[ContentBlock], finish_reason: str) -> None:
    parts = _parts(blocks)
    if parts:
        span.set_attribute(
            sc.GEN_AI_OUTPUT_MESSAGES,
            json.dumps([{"role": "assistant", "parts": parts, "finish_reason": finish_reason}]),
        )
