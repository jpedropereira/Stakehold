"""`LabelledContextAssembler`: the `ContextAssembler` that puts every piece of outside content in a
labelled JSON envelope (context/blocks.py)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from agent.context.blocks import (
    CONTENT_RULES,
    page_context_block,
    preloaded_block,
    stored_preload,
    stored_tool_result_block,
    tool_result_block,
    user_message_block,
)
from agent.context.history import HistoryPolicy, first_turn
from agent.context.types import HistoryCut, Step, StoredPreload, ToolOutcome, TurnInput
from agent.models.types import (
    ContentBlock,
    Message,
    ModelRequest,
    ReasoningBlock,
    Role,
    SystemBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolSpec,
)
from agent.personas.spec import AgentSpec
from agent.preferences.language import ReplyLanguage
from agent.tools.base import ToolStatus

_REPLY_LANGUAGE_INSTRUCTIONS = {
    ReplyLanguage.ENGLISH: "Reply language: English.",
    ReplyLanguage.PORTUGUESE: "Reply language: Portuguese. Use neutral Portuguese.",
}


class LabelledContextAssembler:
    """Builds each request in this order:

    1. system: the persona's prompt, then `CONTENT_RULES`, which says what the envelopes mean. It
       ends the first cached prefix. No outside content is ever put here.
    2. the history from where the `HistoryPolicy` starts it, whose last message ends the second
       cached prefix;
    3. the preloaded results, when they differ from the newest copy the history replays, then the
       page context, then the user's message;
    4. this turn's steps: what the model said and called, and the tools' results.

    Page context sits with the current message, not before the history, because it changes as the
    user moves between pages, and anything before the history that changes stops the provider's
    cache from holding the history.

    History is append-only: every message an earlier request sent is sent again unchanged, in place,
    so the model's signed reasoning stays valid and the cache holds. A user message is replayed with
    the preloaded results and the page context it was sent with, and a step's results are rendered
    exactly as their replay will be. The preload goes with the current message for the same reason:
    the holdings change every trading day, and a copy at the head of the conversation would change
    a message before every replayed reasoning block (docs/architecture.md, "A changed preload").
    Only a cut changes earlier history: it drops the oldest turns and, from then on, the reasoning
    of the turns it kept (docs/architecture.md, "History replay").

    `history_budget_tokens` is what the history may take. The driver derives it from the model's
    context window (`ModelCapabilities.context_window`), less room for everything else.
    """

    def __init__(self, history_policy: HistoryPolicy, *, history_budget_tokens: int) -> None:
        self._history_policy = history_policy
        self._history_budget_tokens = history_budget_tokens

    def history_cut(self, turn: TurnInput) -> HistoryCut | None:
        return self._window(turn).cut

    def preload_to_show(
        self, turn: TurnInput, preloaded: Sequence[ToolOutcome]
    ) -> tuple[StoredPreload, ...]:
        """The preloaded results this turn shows with its message, in the form the driver stores
        them (`runs.preloaded`), or `()` when they equal the newest copy the history replays.

        It's a function of the turn and the results alone, so every step of the turn shows the
        same thing and the driver stores what was shown. When a cut has dropped every copy, or the
        holdings changed, the turn shows them again.
        """
        if not preloaded:
            return ()
        current = tuple(stored_preload(o) for o in preloaded)
        copies = turn.history_preloads
        newest = next(
            (copies[seq] for seq, _ in reversed(self._window(turn).history) if seq in copies),
            None,
        )
        return () if newest == current else current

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
        if spec.uses_reply_language:
            system.append(SystemBlock(_REPLY_LANGUAGE_INSTRUCTIONS[turn.reply_language]))
        system.append(SystemBlock(CONTENT_RULES, cache_breakpoint=True))

        messages = _replay(
            self._window(turn).history, turn.history_page_contexts, turn.history_preloads, known
        )
        if messages:
            messages[-1] = replace(messages[-1], cache_breakpoint=True)

        current = Message(Role.USER, (TextBlock(user_message_block(turn.user_message)),))
        messages.append(
            _as_sent(current, turn.page_context, self.preload_to_show(turn, preloaded), known)
        )

        for step in steps:
            messages.extend(_step(step, known))

        return ModelRequest(
            system=tuple(system),
            messages=tuple(messages),
            tools=tuple(tools),
            sampling=spec.model_policy.sampling,
        )

    def _window(self, turn: TurnInput) -> _Window:
        """The history to replay. It's a function of the turn alone, so every step of the turn, and
        the driver's `history_cut` call before them, get the same one.

        Messages before the stored reasoning boundary go without their reasoning. When the rest
        overflows the budget, the policy cuts it, and the kept messages lose their reasoning too:
        the cut changed what came before them, which invalidates it, and leaving out the oldest
        reasoning is what a provider allows. The current message is the new boundary.
        """
        first = turn.history_first_seq
        boundary = turn.reasoning_from_seq
        history = [
            (seq, _without_reasoning(m) if boundary is not None and seq < boundary else m)
            for seq, m in enumerate(turn.history, start=first)
        ]
        messages = [m for _, m in history]
        # Measured as replayed: each user message with the preload copy and the page context it goes
        # back with, so a long conversation whose holdings changed often, or on a page with a large
        # context, can't pass the budget N times over.
        measured = [
            _as_sent(
                m,
                turn.history_page_contexts.get(seq),
                turn.history_preloads.get(seq, ()),
                known=None,
            )
            for seq, m in history
        ]
        start = self._history_policy.select(measured, self._history_budget_tokens)
        if start <= first_turn(messages):
            # Everything fits. An orphan prefix the policy left out is the same on every turn, so
            # leaving it out isn't a cut: nothing kept loses its reasoning, and nothing is stored.
            return _Window(tuple(history[start:]), cut=None)
        kept = tuple((seq, _without_reasoning(m)) for seq, m in history[start:])
        cut = HistoryCut(cut_seq=first + start, reasoning_from_seq=first + len(turn.history))
        return _Window(kept, cut)


@dataclass(frozen=True)
class _Window:
    """The history a turn replays, each message with its seq, and the cut it makes, if any."""

    history: tuple[tuple[int, Message], ...]
    cut: HistoryCut | None


# What an assistant message that held only reasoning is replayed as once its reasoning is left
# out (a turn that hit the output limit while thinking, or a stream aborted mid-thought). A
# provider rejects an empty assistant message anywhere but last, and dropping it would put two
# user messages in a row.
NO_REPLY = "(No reply: this turn ended before any text.)"


def _without_reasoning(message: Message) -> Message:
    if not any(isinstance(b, ReasoningBlock) for b in message.content):
        return message
    rest = tuple(b for b in message.content if not isinstance(b, ReasoningBlock))
    # Whether a message gets the placeholder depends only on it and the boundary, so it's the
    # same on every later turn and the prefix holds.
    return replace(message, content=rest or (TextBlock(NO_REPLY),))


# What a call that nothing answers is closed with. A turn can end while its tools run (a
# disconnect, the wall clock or a step budget), leaving a stored call with no result, and a
# provider rejects a request that replays a call without one.
NOT_RUN = '{"error":"not_run","message":"The turn ended before this tool returned a result."}'


def _replay(
    history: Sequence[tuple[int, Message]],
    page_contexts: Mapping[int, Mapping[str, Any]],
    preloads: Mapping[int, tuple[StoredPreload, ...]],
    known: Sequence[str],
) -> list[Message]:
    closed = _close_unanswered_calls(history)
    # A call id is only unique within a response: some providers and local models reuse ids
    # ("call_0") across turns. Each result is named by the nearest call before it with its id.
    names: dict[str, str] = {}
    replayed = []
    for seq, message in closed:
        if message.role is Role.USER:
            content = tuple(_replay_user_block(b, names, known) for b in message.content)
            page = page_contexts.get(seq) if seq is not None else None
            shown = preloads.get(seq, ()) if seq is not None else ()
            message = _as_sent(replace(message, content=content), page, shown, known)
        else:
            names.update(
                (block.id, block.name)
                for block in message.content
                if isinstance(block, ToolCallBlock)
            )
        # The assistant's own text, calls and reasoning are model output, so they're replayed as
        # they are: never wrapped, escaped or rebuilt.
        replayed.append(replace(message, cache_breakpoint=False))
    return replayed


def _as_sent(
    message: Message,
    page: Mapping[str, Any] | None,
    preloads: Sequence[StoredPreload],
    known: Sequence[str] | None,
) -> Message:
    """The user message with what the turn that sent it put just before the user's text: the
    preloaded results it showed, then its page context. Any tool results stay ahead of all of
    them, since a provider wants them first.

    `known` is None when the message is only measured: each preload is then named as its own tool,
    which is what the persona's preloads are.
    """
    text_at = next((i for i, b in enumerate(message.content) if isinstance(b, TextBlock)), None)
    if message.role is not Role.USER or text_at is None:
        return message
    blocks = [
        TextBlock(preloaded_block(p, (p.name,) if known is None else known)) for p in preloads
    ]
    if page is not None:
        blocks.append(TextBlock(page_context_block(page)))
    if not blocks:
        return message
    content = message.content
    return replace(message, content=(*content[:text_at], *blocks, *content[text_at:]))


def _close_unanswered_calls(
    history: Sequence[tuple[int, Message]],
) -> list[tuple[int | None, Message]]:
    """Answer each call that the message after it doesn't answer with a failed `NOT_RUN` result.

    A result has to be in the user message right after its call, before any text there, so the
    missing ones join that message's results, or go in a message of their own (with no seq) when
    the next message holds no results.
    """
    closed: list[tuple[int | None, Message]] = []
    i = 0
    while i < len(history):
        seq, message = history[i]
        closed.append((seq, message))
        i += 1
        call_ids = [b.id for b in message.content if isinstance(b, ToolCallBlock)]
        if message.role is not Role.ASSISTANT or not call_ids:
            continue
        following = history[i][1] if i < len(history) else None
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
            closed.append((history[i][0], replace(following, content=(*results, *missing, *rest))))
            i += 1
        else:
            closed.append((None, Message(Role.USER, missing)))
    return closed


def _replay_user_block(
    block: ContentBlock, names: dict[str, str], known: Sequence[str]
) -> ContentBlock:
    if isinstance(block, TextBlock):
        return TextBlock(user_message_block(block.text))
    if isinstance(block, ToolResultBlock):
        content = stored_tool_result_block(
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
