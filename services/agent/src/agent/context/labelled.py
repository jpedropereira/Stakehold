"""`LabelledContextAssembler`: the `ContextAssembler` that puts every piece of outside content in a
labelled JSON envelope (context/blocks.py)."""

from collections.abc import Sequence
from dataclasses import replace

from agent.context.blocks import (
    CONTENT_RULES,
    history_tool_result_block,
    page_context_block,
    tool_result_block,
    user_message_block,
)
from agent.context.history import HistoryPolicy
from agent.context.types import Step, ToolOutcome, TurnInput
from agent.models.types import (
    ContentBlock,
    Message,
    ModelRequest,
    Role,
    SystemBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolSpec,
)
from agent.personas.spec import AgentSpec
from agent.tools.base import ToolStatus


class LabelledContextAssembler:
    """Builds each request in this order:

    1. system: the persona's prompt, then `CONTENT_RULES`, which says what the envelopes mean. It
       ends the first cached prefix. No outside content is ever put here.
    2. the preloaded results, at the head of the first user message;
    3. the history the `HistoryPolicy` keeps, whose last message ends the second cached prefix;
    4. the page context, then the user's message;
    5. this turn's steps: what the model said and called, and the tools' results.

    Page context sits with the current message, not before the history, because it changes as the
    user moves between pages, and anything before the history that changes stops the provider's
    cache from holding the history.

    `history_budget_tokens` is what the history may take. The driver derives it from the model's
    context window (`ModelCapabilities.context_window`), less room for everything else.
    """

    def __init__(self, history_policy: HistoryPolicy, *, history_budget_tokens: int) -> None:
        self._history_policy = history_policy
        self._history_budget_tokens = history_budget_tokens

    def assemble(
        self,
        *,
        spec: AgentSpec,
        turn: TurnInput,
        preloaded: Sequence[ToolOutcome],
        steps: Sequence[Step],
        tools: Sequence[ToolSpec],
    ) -> ModelRequest:
        known = (*spec.offered_tools, *spec.preloaded_tools)

        system = [SystemBlock(spec.system_prompt)] if spec.system_prompt else []
        system.append(SystemBlock(CONTENT_RULES, cache_breakpoint=True))

        history = self._history_policy.select(turn.history, self._history_budget_tokens)
        messages = _replay(history, known)
        if messages:
            messages[-1] = replace(messages[-1], cache_breakpoint=True)

        current: list[ContentBlock] = []
        if turn.page_context is not None:
            current.append(TextBlock(page_context_block(turn.page_context)))
        current.append(TextBlock(user_message_block(turn.user_message)))
        messages.append(Message(Role.USER, tuple(current)))

        if preloaded:
            blocks = tuple(TextBlock(tool_result_block(o, known)) for o in preloaded)
            first = messages[0]
            if first.role is Role.USER:
                messages[0] = replace(first, content=(*blocks, *first.content))
            else:
                messages.insert(0, Message(Role.USER, blocks))

        for step in steps:
            messages.extend(_step(step, known))

        return ModelRequest(system=tuple(system), messages=tuple(messages), tools=tuple(tools))


def _replay(history: Sequence[Message], known: Sequence[str]) -> list[Message]:
    names = {
        block.id: block.name
        for message in history
        for block in message.content
        if isinstance(block, ToolCallBlock)
    }
    replayed = []
    for message in history:
        if message.role is Role.USER:
            content = tuple(_replay_user_block(b, names, known) for b in message.content)
            message = replace(message, content=content)
        # The assistant's own text and calls are model output, so they're replayed as they are.
        replayed.append(replace(message, cache_breakpoint=False))
    return replayed


def _replay_user_block(
    block: ContentBlock, names: dict[str, str], known: Sequence[str]
) -> ContentBlock:
    if isinstance(block, TextBlock):
        return TextBlock(user_message_block(block.text))
    if isinstance(block, ToolResultBlock):
        content = history_tool_result_block(
            names.get(block.call_id), block.content, known, block.untrusted_paths
        )
        # The labels are in the envelope now; the request's block carries no paths of its own.
        return replace(block, content=content, untrusted_paths=())
    return block


def _step(step: Step, known: Sequence[str]) -> list[Message]:
    said: tuple[ContentBlock, ...] = (TextBlock(step.text),) if step.text else ()
    calls = tuple(ToolCallBlock(c.id, c.name, c.args) for c in step.tool_calls)
    messages = [Message(Role.ASSISTANT, (*said, *calls))]
    if step.outcomes:
        results = tuple(
            ToolResultBlock(
                call_id=o.call_id or "",
                content=tool_result_block(o, known),
                is_error=o.status is not ToolStatus.OK,
            )
            for o in step.outcomes
        )
        messages.append(Message(Role.USER, results))
    return messages
