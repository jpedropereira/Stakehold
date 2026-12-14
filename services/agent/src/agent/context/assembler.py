"""The `ContextAssembler` port. `LabelledContextAssembler` (context/labelled.py) implements it.

The assembler is the one place that turns a turn into model input: it labels every piece of
content the app didn't write (.claude/rules/prompt-injection.md). The runner never builds prompt
text itself; it hands the assembler the turn so far and gets a `ModelRequest` back.
"""

from collections.abc import Sequence
from typing import Protocol

from agent.context.types import HistoryCut, Step, StoredPreload, ToolOutcome, TurnInput
from agent.models.types import ModelRequest, ToolSpec
from agent.personas.spec import AgentSpec


class ContextAssembler(Protocol):
    def history_cut(self, turn: TurnInput) -> HistoryCut | None:
        """Where replay starts from now on, when this turn's history overflows its budget, else
        None.

        The driver calls it once before the run and stores a cut it returns on the conversation,
        so later turns load the history from it. `assemble` applies the same cut on every step of
        this turn, so the two can't disagree. docs/architecture.md, "History replay".
        """
        ...

    def preload_to_show(
        self, turn: TurnInput, preloaded: Sequence[ToolOutcome]
    ) -> tuple[StoredPreload, ...]:
        """The preloaded results this turn shows with its message, in their stored form, or `()`
        when they equal the newest copy the history replays.

        The driver stores what it returns on the run (`runs.preloaded`), so later turns replay the
        copy in place. `assemble` shows the same on every step of this turn.
        docs/architecture.md, "A changed preload".
        """
        ...

    def assemble(
        self,
        *,
        spec: AgentSpec,
        turn: TurnInput,
        preloaded: Sequence[ToolOutcome],
        steps: Sequence[Step],
        tools: Sequence[ToolSpec],
    ) -> ModelRequest:
        """Build the request for the next model call.

        In order: the persona's system prompt, the history (append-only: each earlier message
        exactly as an earlier request sent it, preload copies and page contexts included, unless
        this turn cuts it), then the user's message with what `preload_to_show` returns and its
        page context ahead of it (after the history, since both change and would otherwise stop
        the cache holding the history), then this turn's steps. `tools` is what to offer: empty
        on the turn's last allowed call.
        """
        ...
