"""`AgentSpec`: the unit a conversation runs under (docs/architecture.md, "Personas").

PD-11 defines the parts the runner reads: the persona's name, its tools and its loop policy. PD-12
adds the prompt text the context assembler puts first. PD-15 loads that text from the versioned
prompt file, records its hash, adds the model policy, and builds Pedro's spec.
"""

from dataclasses import dataclass, field
from decimal import Decimal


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
class AgentSpec:
    name: str
    # The tools the model is offered.
    offered_tools: tuple[str, ...]
    # The tools the runner calls at the start of every turn, before the first model call. They're
    # never offered too: a tool that's both would overlap the preload.
    preloaded_tools: tuple[str, ...] = ()
    loop_policy: LoopPolicy = field(default_factory=LoopPolicy)
    # The persona's own prompt, written by us. Never formatted with content from outside the app:
    # that goes in the context assembler's labelled blocks (.claude/rules/prompt-injection.md).
    system_prompt: str = ""

    def __post_init__(self) -> None:
        both = sorted(set(self.offered_tools) & set(self.preloaded_tools))
        if both:
            raise ValueError(f"tools both offered and preloaded: {', '.join(both)}")
