"""What a case runs in: a world's tools, the context assembler, and a synthetic identity.

Shared by the task function and the cost estimate, so the estimate prices the requests a run
would actually send.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from agent.context.history import AppendOnlyPolicy
from agent.context.labelled import LabelledContextAssembler
from agent.context.types import StoredPreload, ToolOutcome, TurnInput
from agent.models.binding import ModelRef
from agent.models.types import Message, Role, TextBlock
from agent.preferences.language import ReplyLanguage
from agent.tools.base import ToolContext
from agent.tools.portfolio_read import portfolio_read_tools
from agent.tools.registry import ToolRegistry
from agent_evals.worlds import load_world
from pydantic import SecretStr

# Nobody's: worlds are synthetic, and the fake client ignores who asks.
EVAL_USER_ID = UUID("00000000-0000-4000-8000-0000000e7a15")
EVAL_TOKEN = SecretStr("agent-evals-synthetic-token")

# What the history may take. The API derives it from the model's context window; a case's script
# is a few short turns, far under any model's window, so a fixed budget keeps runs comparable
# across models.
HISTORY_BUDGET_TOKENS = 20_000


def registry_for(world_id: str, now: datetime | None = None) -> ToolRegistry:
    """The PD-14 read tools over a fresh fake serving the world, on the case's clock if it has
    one."""
    clock = None if now is None else (lambda: now)
    return ToolRegistry(portfolio_read_tools(load_world(world_id).client(), now=clock))


def assembler(model_ref: ModelRef | None = None) -> LabelledContextAssembler:
    policy = (
        AppendOnlyPolicy()
        if model_ref is None
        else AppendOnlyPolicy(model_ref.estimate_input_tokens)
    )
    return LabelledContextAssembler(policy, history_budget_tokens=HISTORY_BUDGET_TOKENS)


class EvalConversation:
    """One case's conversation, kept the way the API driver keeps one (agent's
    docs/architecture.md, "History replay"), in memory instead of in `agent`'s tables: a cut the
    assembler reports is stored, later turns load history from it with its reasoning boundary,
    and each user message keeps the page context and the preloaded results it was sent with. So
    a long case sees the history the API would send, not a window re-cut from the whole
    conversation on every turn.
    """

    def __init__(self, assembler: LabelledContextAssembler) -> None:
        self._assembler = assembler
        self.conversation_id = uuid4()
        self._messages: list[Message] = []  # by seq: a message's seq is its index
        self._page_contexts: dict[int, Mapping[str, Any]] = {}
        self._preloads: dict[int, tuple[StoredPreload, ...]] = {}
        self._cut_seq = 0
        self._reasoning_from_seq: int | None = None

    def turn(
        self,
        *,
        run_id: int,
        message: str,
        page_context: Mapping[str, Any] | None,
        reply_language: ReplyLanguage = ReplyLanguage.ENGLISH,
    ) -> TurnInput:
        """The next turn's input, from the stored cut on. A cut it makes is stored for the turns
        after it, as the driver does; this turn is run on the history it was given."""
        turn = TurnInput(
            run_id=run_id,
            conversation_id=self.conversation_id,
            user_message=message,
            reply_language=reply_language,
            history=tuple(self._messages[self._cut_seq :]),
            page_context=page_context,
            history_first_seq=self._cut_seq,
            reasoning_from_seq=self._reasoning_from_seq,
            history_page_contexts={
                seq: page for seq, page in self._page_contexts.items() if seq >= self._cut_seq
            },
            history_preloads={
                seq: shown for seq, shown in self._preloads.items() if seq >= self._cut_seq
            },
        )
        cut = self._assembler.history_cut(turn)
        if cut is not None:
            self._cut_seq, self._reasoning_from_seq = cut.cut_seq, cut.reasoning_from_seq
        return turn

    def end_turn(
        self,
        turn: TurnInput,
        produced: Sequence[Message],
        preloaded: Sequence[ToolOutcome] = (),
    ) -> None:
        """Store the turn's message, then what the turn produced, as the API stores it: each
        step's messages, tool calls and results included, and any text after the last step.
        `preloaded` is what the runner preloaded; the turn keeps what the assembler showed of it."""
        if turn.page_context is not None:
            self._page_contexts[len(self._messages)] = turn.page_context
        shown = self._assembler.preload_to_show(turn, preloaded)
        if shown:
            self._preloads[len(self._messages)] = shown
        self._messages.append(Message(Role.USER, (TextBlock(turn.user_message),)))
        self._messages.extend(produced)


def tool_context(page_context=None) -> ToolContext:
    return ToolContext(user_id=EVAL_USER_ID, token=EVAL_TOKEN, page_context=page_context)
