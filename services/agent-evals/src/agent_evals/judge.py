"""The voice judge (docs/architecture.md, "Graders"): rubric dimensions graded pass/fail by a model.

One call per dimension per turn, each sent the rubric's preamble and that one dimension's section
as instructions, and only the user's message and the reply as input: never the world, the tool
results or which model wrote the reply. The verdict is structured output whose fields come in the
order the rubric asks for, the decisive quote and the reason before the verdict, so the reason
can't be fitted to a verdict already given.

The judge goes through pydantic-ai's model layer, not `agent`'s `ChatModel` port: it isn't the
system under test. It is still named by a catalogue id, so its calls are priced from the catalogue
and counted by the run's `CostGuard` like the agent's own. pydantic-evals' `LLMJudge` isn't used
because it reports no usage, so its spend would get past the guard.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from agent.models.binding import ModelRef
from agent.models.pricing import CHARS_PER_TOKEN, cost_usd
from agent.models.types import Usage
from agent_evals.cost import PLACEHOLDER_ANSWER, CostGuard
from agent_evals.rubrics import Dimension, Rubric
from agent_evals.types import CaseInputs
from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

# Pinned: a different judge model is a different measuring instrument, recalibrated before use.
JUDGE_MODEL = "anthropic:claude-haiku-5-5"
# The verdict is a quote, a sentence and a word; this only stops a runaway reply.
MAX_OUTPUT_TOKENS = 400
# Haiku has exhausted the English budget while writing Portuguese verdicts.
PORTUGUESE_OUTPUT_TOKENS = 800
# What the estimate expects a verdict to cost in output: the structured-output call and its
# arguments, with room for a long quote.
EXPECTED_OUTPUT_TOKENS = 150

_TASK = (
    "Grade the reply below on the one dimension in your instructions. Fill in `quote` and "
    "`reason` first, then `verdict`."
)


class VoiceVerdict(BaseModel):
    """The judge's answer. Field order is the order it's written in: reason before verdict."""

    quote: str = Field(description="The words in the reply that decide this dimension.")
    reason: str = Field(description="One sentence on why those words pass or fail it.")
    verdict: Literal["pass", "fail"]


@dataclass(frozen=True)
class JudgeConfig:
    # The catalogue entry: the id results record, and the pricing calls are costed at.
    model_ref: ModelRef
    # What pydantic-ai calls: a model string such as "anthropic:claude-haiku-5-5", or a fake.
    model: Model | str

    @classmethod
    def for_ref(cls, model_ref: ModelRef) -> "JudgeConfig":
        return cls(model_ref, f"{model_ref.provider}:{model_ref.model_name}")


@dataclass(frozen=True)
class DimensionVerdict:
    dimension: str
    passed: bool
    quote: str
    reason: str
    cost_usd: Decimal


class Judge:
    def __init__(self, rubric: Rubric, config: JudgeConfig, *, guard: CostGuard | None = None):
        self.rubric = rubric
        self.config = config
        self.guard = guard

    async def grade(self, dimension: Dimension, message: str, reply: str) -> DimensionVerdict:
        """One dimension of one reply: one judge call."""
        if self.guard is not None:
            self.guard.check()
        agent = Agent(
            self.config.model,
            output_type=VoiceVerdict,
            instructions=self.rubric.instructions(dimension),
            model_settings={
                "max_tokens": (
                    PORTUGUESE_OUTPUT_TOKENS if self.rubric.ref == "voice/v2" else MAX_OUTPUT_TOKENS
                )
            },
        )
        result = await agent.run(_prompt(message, reply))
        cost = cost_usd(usage_of(result.usage), self.config.model_ref.pricing)
        if self.guard is not None:
            self.guard.add(cost)
        out = result.output
        return DimensionVerdict(dimension.slug, out.verdict == "pass", out.quote, out.reason, cost)

    async def grade_run(
        self, messages: Sequence[str], answers: Sequence[str]
    ) -> list[DimensionVerdict]:
        """Every dimension over every turn of a run, one verdict per dimension.

        A dimension passes only if every turn's answer passes it; its reason names the turns that
        failed. A turn the run never answered isn't judged.
        """
        turns = list(zip(messages, answers))
        verdicts = []
        for dimension in self.rubric.dimensions:
            per_turn = [await self.grade(dimension, m, a) for m, a in turns]
            verdicts.append(_combine(dimension.slug, per_turn))
        return verdicts


def estimate_judge_cost(
    cases: Sequence[CaseInputs], *, rubric: Rubric, model_ref: ModelRef, repeats: int
) -> Decimal:
    """What judging these cases should cost: every dimension of every turn, each call priced at
    its instructions and input, with the answer at one agent call's expected length."""
    total = Decimal(0)
    for case in cases:
        for message in case.messages:
            for dimension in rubric.dimensions:
                total += estimate_call_cost(
                    rubric, dimension, message, PLACEHOLDER_ANSWER, model_ref=model_ref
                )
    return total * repeats


def estimate_call_cost(
    rubric: Rubric, dimension: Dimension, message: str, reply: str, *, model_ref: ModelRef
) -> Decimal:
    """One judge call: its instructions and input by length, and an expected verdict's output."""
    chars = len(rubric.instructions(dimension)) + len(_prompt(message, reply))
    # Budget up to the cap for Portuguese, where verdicts have reached the previous limit.
    output_tokens = PORTUGUESE_OUTPUT_TOKENS if rubric.ref == "voice/v2" else EXPECTED_OUTPUT_TOKENS
    usage = Usage(input_tokens=chars // CHARS_PER_TOKEN, output_tokens=output_tokens)
    return cost_usd(usage, model_ref.pricing)


def _prompt(message: str, reply: str) -> str:
    return f"{_TASK}\n\n<user_message>\n{message}\n</user_message>\n\n<reply>\n{reply}\n</reply>\n"


def usage_of(usage: RunUsage) -> Usage:
    # pydantic-ai counts cache reads and writes inside input_tokens; `Usage` prices them apart.
    cached = usage.cache_read_tokens + usage.cache_write_tokens
    return Usage(
        input_tokens=max(usage.input_tokens - cached, 0),
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
    )


def _combine(dimension: str, per_turn: list[DimensionVerdict]) -> DimensionVerdict:
    cost = sum((v.cost_usd for v in per_turn), Decimal(0))
    if len(per_turn) == 1:
        return per_turn[0]
    failed = [(i, v) for i, v in enumerate(per_turn, 1) if not v.passed]
    shown = failed or list(enumerate(per_turn, 1))
    return DimensionVerdict(
        dimension,
        not failed,
        "; ".join(f"turn {i}: {v.quote}" for i, v in shown),
        "; ".join(f"turn {i}: {v.reason}" for i, v in shown),
        cost,
    )
