"""The messages a run stores for each of the runner's steps (docs/schema.md, `messages`).

The assistant message is what the model produced, in order, reasoning included: Claude's thinking
blocks are signed and must be replayed unchanged. Tool results are stored as the tool's own content
with its untrusted paths and truncation flag, never as the labelled envelope the model was shown,
so replay labels them again (context/labelled.py). Preloaded results aren't messages: a turn that
showed them stores them on its run (`runs.preloaded`).
"""

from agent.context.types import Step
from agent.models.types import (
    ContentBlock,
    Message,
    Role,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from agent.tools.base import ToolStatus
from agent.tools.limits import serialized


def step_messages(step: Step) -> tuple[Message, ...]:
    """The assistant message, then a message holding its tool results when it has any."""
    if step.assistant_content:
        produced = step.assistant_content
    else:
        # A step built without the produced content is rebuilt as the assembler rebuilds it.
        said: tuple[ContentBlock, ...] = (TextBlock(step.text),) if step.text else ()
        produced = (*said, *(ToolCallBlock(c.id, c.name, c.args) for c in step.tool_calls))
    messages = [Message(Role.ASSISTANT, produced)]

    results = tuple(
        ToolResultBlock(
            call_id=outcome.call_id,
            content=serialized(outcome.result.content),
            is_error=outcome.status is not ToolStatus.OK,
            untrusted_paths=outcome.result.untrusted_paths,
            truncated=outcome.result.truncated,
        )
        for outcome in step.outcomes
        if not outcome.preloaded and outcome.call_id is not None
    )
    if results:
        messages.append(Message(Role.USER, results))
    return tuple(messages)
