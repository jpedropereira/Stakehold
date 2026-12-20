"""The run-wide cost ceiling (docs/architecture.md, "Runner"; .claude/rules/cost.md).

Two checks, because neither alone is enough:

- **Before starting,** `estimate_cost` prices the run from the catalogue: for each turn of each
  case, the first request's input as it would be sent (system prompt, preloaded holdings, tool
  specs, history, message), times an expected number of model calls, plus an expected output per
  call. `run_suite` refuses to start when the estimate is over the ceiling.
- **While running,** `CostGuard` is the `UsageRecorder` every run reports to. It sums actual
  spend, and once the ceiling is reached no new case starts: it ends as errored, never as passed
  or failed. A case already running finishes, so a run can pass the ceiling by what the cases
  in flight spend, each held to its own per-turn `LoopPolicy.max_cost_usd`.

The estimate is rough on purpose. It exists to stop a run that would plainly overspend before it
spends anything; the guard is what holds the line.
"""

from collections.abc import Sequence
from decimal import Decimal

from agent.context.types import ToolOutcome
from agent.models.binding import ModelRef
from agent.models.pricing import CHARS_PER_TOKEN, cost_usd, estimate_request_cost
from agent.models.types import Message, Role, TextBlock, Usage
from agent.observability.usage import UsageRecord
from agent.personas.spec import AgentSpec
from agent.tools.base import ToolStatus
from agent_evals.environment import (
    EvalConversation,
    assembler,
    registry_for,
    tool_context,
)
from agent_evals.types import CaseInputs

# Sized for a `smoke` run on one cloud model. Raised only by an explicit flag, for one run.
DEFAULT_MAX_COST_USD = Decimal("1.00")

# A turn usually reads one or two tools, then answers.
EXPECTED_MODEL_CALLS = 3
EXPECTED_OUTPUT_TOKENS_PER_CALL = 800

# What each answer is stored as for the later turns' history: unknown before the run, so one
# call's expected output. Without it the history would be the user's messages alone, and the
# estimate would cut later and price smaller prompts than the run it guards.
PLACEHOLDER_ANSWER = "x" * (EXPECTED_OUTPUT_TOKENS_PER_CALL * CHARS_PER_TOKEN)


class CeilingReached(Exception):
    pass


class CostGuard:
    """Sums the spend every run reports, against the invocation's ceiling."""

    def __init__(self, ceiling_usd: Decimal) -> None:
        self.ceiling_usd = ceiling_usd
        self.spent = Decimal(0)

    async def record(self, record: UsageRecord) -> None:
        self.add(record.cost_usd)

    def add(self, cost_usd: Decimal) -> None:
        """Spend that isn't an agent run's model call, such as a judge call."""
        self.spent += cost_usd

    @property
    def reached(self) -> bool:
        return self.spent >= self.ceiling_usd

    def check(self) -> None:
        if self.reached:
            raise CeilingReached(
                f"cost ceiling of ${self.ceiling_usd} reached (spent ${self.spent})"
            )


async def estimate_cost(
    cases: Sequence[CaseInputs], *, repeats: int, spec: AgentSpec, model_ref: ModelRef
) -> Decimal:
    output_per_call = cost_usd(
        Usage(output_tokens=EXPECTED_OUTPUT_TOKENS_PER_CALL), model_ref.pricing
    )
    total = Decimal(0)
    for case in cases:
        # Each world the case serves, with its preloaded results: a world change sends the new
        # holdings with its turn, and that copy is history from then on.
        served = {}
        for world in case.worlds:
            registry = registry_for(world, case.now)
            served[world] = (registry, await _preload(registry, spec, case))
        context = assembler(model_ref)
        conversation = EvalConversation(context)
        for turn_number, message in enumerate(case.messages, start=1):
            registry, preloaded = served[case.world_for(turn_number)]
            tools = registry.specs_for(spec.offered_tools)
            turn = conversation.turn(
                run_id=0,
                message=message,
                page_context=case.page_context,
                reply_language=case.reply_language,
            )
            request = context.assemble(
                spec=spec,
                turn=turn,
                preloaded=preloaded,
                steps=(),
                tools=tools,
            )
            per_call = (
                estimate_request_cost(
                    request, model_ref.pricing, estimate_tokens=model_ref.estimate_input_tokens
                )
                + output_per_call
            )
            total += per_call * EXPECTED_MODEL_CALLS
            conversation.end_turn(
                turn, (Message(Role.ASSISTANT, (TextBlock(PLACEHOLDER_ANSWER),)),), preloaded
            )
    return total * repeats


async def _preload(registry, spec: AgentSpec, case: CaseInputs) -> tuple[ToolOutcome, ...]:
    """The preloaded tools' results, as the runner would put them in the first request."""
    outcomes = []
    for name in spec.preloaded_tools:
        tool = registry.get(name)
        if tool is None:
            continue
        result = await tool.run(tool_context(case.page_context), tool.input_model())
        status = ToolStatus.OK if result.ok else ToolStatus.ERROR
        outcomes.append(ToolOutcome(name, None, status, result, preloaded=True))
    return tuple(outcomes)
