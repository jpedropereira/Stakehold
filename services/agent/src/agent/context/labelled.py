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

        return ModelRequest(
            system=tuple(system),
            messages=tuple(messages),
            tools=tuple(tools),
            sampling=spec.model_policy.sampling,
        )


# What a call that nothing answers is closed with. A turn can end while its tools run (a
# disconnect, the wall clock or a step budget), leaving a stored call with no result, and a
# provider rejects a request that replays a call without one.
NOT_RUN = '{"error":"not_run","message":"The turn ended before this tool returned a result."}'


def _replay(history: Sequence[Message], known: Sequence[str]) -> list[Message]:
    closed = _close_unanswered_calls(history)
    # A call id is only unique within a response: some providers and local models reuse ids
    # ("call_0") across turns. Each result is named by the nearest call before it with its id.
    names: dict[str, str] = {}
    replayed = []
    for message in closed:
        if message.role is Role.USER:
            content = tuple(_replay_user_block(b, names, known) for b in message.content)
            message = replace(message, content=content)
        else:
            names.update(
                (block.id, block.name)
                for block in message.content
                if isinstance(block, ToolCallBlock)
            )
        # The assistant's own text and calls are model output, so they're replayed as they are.
        replayed.append(replace(message, cache_breakpoint=False))
    return replayed


def _close_unanswered_calls(history: Sequence[Message]) -> list[Message]:
    """Answer each call that the message after it doesn't answer with a failed `NOT_RUN` result.

    A result has to be in the user message right after its call, before any text there, so the
    missing ones join that message's results, or go in a message of their own when the next
    message holds no results.
    """
    closed: list[Message] = []
    i = 0
    while i < len(history):
        message = history[i]
        closed.append(message)
        i += 1
        call_ids = [b.id for b in message.content if isinstance(b, ToolCallBlock)]
        if message.role is not Role.ASSISTANT or not call_ids:
            continue
        following = history[i] if i < len(history) else None
        results: tuple[ContentBlock, ...] = ()
        if following is not None and following.role is Role.USER:
            results = tuple(b for b in following.content if isinstance(b, ToolResultBlock))
        answered = {b.call_id for b in results if isinstance(b, ToolResultBlock)}
        missing = tuple(
            ToolResultBlock(call_id, NOT_RUN, is_error=True)
            for call_id in dict.fromkeys(call_ids)
            if call_id not in answered
        )
        if not missing:
            continue
        if following is not None and results:
            rest = tuple(b for b in following.content if not isinstance(b, ToolResultBlock))
            closed.append(replace(following, content=(*results, *missing, *rest)))
            i += 1
        else:
            closed.append(Message(Role.USER, missing))
    return closed


def _replay_user_block(
    block: ContentBlock, names: dict[str, str], known: Sequence[str]
) -> ContentBlock:
    if isinstance(block, TextBlock):
        return TextBlock(user_message_block(block.text))
    if isinstance(block, ToolResultBlock):
        content = history_tool_result_block(
            names.get(block.call_id),
            block.content,
            known,
            block.untrusted_paths,
            is_error=block.is_error,
            truncated=block.truncated,
        )
        # The labels and flag are in the envelope now; the request's block carries neither.
        return replace(block, content=content, untrusted_paths=(), truncated=False)
    return block


def _step(step: Step, known: Sequence[str]) -> list[Message]:
    # The assistant's message as the model produced it, when the runner kept it: a provider can
    # require its reasoning blocks back unchanged and in place (docs/providers.md). It's model
    # output, so it isn't wrapped. A step without it is rebuilt from the flattened text and calls.
    if step.assistant_content:
        produced = step.assistant_content
    else:
        said: tuple[ContentBlock, ...] = (TextBlock(step.text),) if step.text else ()
        produced = (*said, *(ToolCallBlock(c.id, c.name, c.args) for c in step.tool_calls))
    messages = [Message(Role.ASSISTANT, produced)]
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
