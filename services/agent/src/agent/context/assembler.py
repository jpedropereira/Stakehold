"""The `ContextAssembler` port. `LabelledContextAssembler` (context/labelled.py) implements it.

The assembler is the one place that turns a turn into model input: it labels every piece of
content the app didn't write (.claude/rules/prompt-injection.md). The runner never builds prompt
text itself; it hands the assembler the turn so far and gets a `ModelRequest` back.
"""

from collections.abc import Sequence
from typing import Protocol

from agent.context.types import Step, ToolOutcome, TurnInput
from agent.models.types import ModelRequest, ToolSpec
from agent.personas.spec import AgentSpec


class ContextAssembler(Protocol):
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

        In order: the persona's system prompt, the preloaded results (after the system prompt and
        before the history, so the prompt cache can hold them, and never written into the history),
        the history, the page context with the user's message (after the history, since it changes
        from page to page and would otherwise stop the cache holding the history), then this
        turn's steps. `tools` is what to offer: empty on the turn's last allowed call.
        """
        ...
