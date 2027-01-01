"""`AgentSpec`: the unit a conversation runs under (docs/architecture.md, "Personas").

A spec is a persona's prompt, its tools, its loop policy (the per-turn budgets) and its model
policy (which catalogue models it runs on, and the sampling defaults). `personas/pedro.py` builds
Pedro's, loading the prompt text and its hash from one read of the versioned file
(`personas/prompt.py`).
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal

from agent.models.types import Sampling

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class LoopPolicy:
    """Per-turn limits. The defaults are PD-4's starting points (docs/tools-and-loop.md, "Loop
    policy"), to be tuned against the first eval baseline."""

    max_model_calls: int = 8
    # The preloaded tools don't count toward this.
    max_tool_calls: int = 12
    max_parallel_tool_calls: int = 4
    # Total input, cached or not, summed over the turn's model calls.
    max_input_tokens: int = 150_000
    max_output_tokens: int = 8_000
    # Below the delegated token's 5-minute life, with room for adapter retries.
    wall_clock_seconds: float = 120.0
    tool_timeout_seconds: float = 20.0
    max_cost_usd: Decimal = Decimal("0.25")

    def __post_init__(self) -> None:
        if self.max_model_calls < 1:
            raise ValueError("max_model_calls must be at least 1")
        if self.max_parallel_tool_calls < 1:
            raise ValueError("max_parallel_tool_calls must be at least 1")


@dataclass(frozen=True)
class ModelPolicy:
    """Which models a persona runs on, and how it samples them.

    `models` are catalogue ids in order of preference. The driver filters them by the user's
    consent against each entry's residency, and runs the first that remains (docs/architecture.md,
    "Consent and model routing"). An empty tuple declares none. The budgets are `LoopPolicy`'s,
    beside this on the spec, since the runner reads them whatever the model is.

    `sampling` is a request, not a guarantee: an adapter drops what its models refuse. The
    Anthropic adapter never sends `temperature` (docs/providers.md), so setting it there has no
    effect. `sampling.max_output_tokens` can't exceed the turn's output budget (`AgentSpec`).
    """

    models: tuple[str, ...] = ()
    sampling: Sampling = field(default_factory=Sampling)

    def __post_init__(self) -> None:
        repeated = sorted({m for m in self.models if self.models.count(m) > 1})
        if repeated:
            raise ValueError(f"models listed more than once: {', '.join(repeated)}")


@dataclass(frozen=True)
class AgentSpec:
    name: str
    # The tools the model is offered.
    offered_tools: tuple[str, ...]
    # The tools the runner calls at the start of every turn, before the first model call. They're
    # never offered too: a tool that's both would overlap the preload.
    preloaded_tools: tuple[str, ...] = ()
    loop_policy: LoopPolicy = field(default_factory=LoopPolicy)
    model_policy: ModelPolicy = field(default_factory=ModelPolicy)
    # The persona's own prompt, written by us. Never formatted with content from outside the app:
    # that goes in the context assembler's labelled blocks (.claude/rules/prompt-injection.md).
    system_prompt: str = ""
    # SHA-256 hex of the prompt file the text came from. Every run records it (on its root span
    # and its start log line now, in `runs.prompt_hash` once runs are persisted).
    prompt_hash: str | None = None
    uses_reply_language: bool = False

    def __post_init__(self) -> None:
        both = sorted(set(self.offered_tools) & set(self.preloaded_tools))
        if both:
            raise ValueError(f"tools both offered and preloaded: {', '.join(both)}")
        if self.prompt_hash is not None and not _SHA256_HEX.fullmatch(self.prompt_hash):
            raise ValueError("prompt_hash must be a lowercase SHA-256 hex digest")
        per_call = self.model_policy.sampling.max_output_tokens
        if per_call is not None and per_call > self.loop_policy.max_output_tokens:
            raise ValueError(
                f"sampling max_output_tokens {per_call} exceeds the turn's output budget "
                f"{self.loop_policy.max_output_tokens}"
            )
