"""The task function: one case, run through `agent`'s own `AgentRunner` in process.

No HTTP and no running services: the world is served by the fake `PortfolioClient`, and the model
is whatever the factory returns, a real catalogue model or the scripted fake. So an eval measures
the loop, the prompts and the model that ship (docs/architecture.md, "Runner").

A run that ends with `RunFailed` (a provider outage, an error in the loop) raises `RunErrored`:
pydantic-evals reports it as a failure of the case to run, which the report counts as errored,
apart from a run where Pedro did badly.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from decimal import Decimal

from agent.context.types import ToolOutcome
from agent.conversations.transcript import step_messages
from agent.models.binding import ModelRef
from agent.models.port import ChatModel
from agent.models.types import (
    Message,
    ModelCapabilities,
    ModelEvent,
    ModelRequest,
    Role,
    TextBlock,
    ToolCall,
    Usage,
)
from agent.observability.usage import UsageRecord
from agent.personas.spec import AgentSpec
from agent.runtime import events as ev
from agent.runtime.guard import ToolInvocation
from agent.runtime.runner import AgentRunner
from agent_evals.cost import CostGuard
from agent_evals.environment import (
    EvalConversation,
    assembler,
    registry_for,
    tool_context,
)
from agent_evals.types import CaseInputs, RunResult
from opentelemetry.context import get_current
from opentelemetry.trace import Tracer

ModelFactory = Callable[[CaseInputs], ChatModel]
Task = Callable[[CaseInputs], Awaitable[RunResult]]


class RunErrored(Exception):
    """The run couldn't finish for a reason that says nothing about the agent."""


class _Outcomes:
    """A post-tool hook that keeps each call's outcome, `ToolResult.data` included, for the
    graders. Refused calls never reach the hooks; their `ToolStarted` event still records them."""

    def __init__(self) -> None:
        self.outcomes: list[ToolOutcome] = []

    async def after_tool(self, invocation: ToolInvocation, outcome: ToolOutcome) -> ToolOutcome:
        self.outcomes.append(outcome)
        return outcome


class _RecordingModel:
    """Passes a model through, keeping the name of each tool the model asks for. The runner's
    events name a tool that isn't registered "unknown"; the graders need the name it asked for,
    since that is the call a case forbids."""

    def __init__(self, model: ChatModel) -> None:
        self._model = model
        self.requested: list[tuple[str, str]] = []

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._model.capabilities

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        async for event in self._model.stream(request):
            if isinstance(event, ToolCall):
                self.requested.append((event.id, event.name))
            yield event


class _RunRecorder:
    """Keeps one run's usage records and forwards each to the invocation's guard."""

    def __init__(self, guard: CostGuard) -> None:
        self._guard = guard
        self.records: list[UsageRecord] = []

    async def record(self, record: UsageRecord) -> None:
        self.records.append(record)
        await self._guard.record(record)


def make_task(
    *,
    spec: AgentSpec,
    model_factory: ModelFactory,
    model_ref: ModelRef,
    guard: CostGuard,
    tracer: Tracer | None = None,
    trace_case: bool = False,
) -> Task:
    async def run_case(inputs: CaseInputs) -> RunResult:
        guard.check()
        hook = _Outcomes()
        recorder = _RunRecorder(guard)
        model = _RecordingModel(model_factory(inputs))

        def runner_for(world: str) -> AgentRunner:
            return AgentRunner(
                model=model,
                model_ref=model_ref,
                registry=registry_for(world, inputs.now),
                spec=spec,
                assembler=assembler(model_ref),
                recorder=recorder,
                post_hooks=(hook,),
                tracer=tracer,
                record_content=tracer is not None,
            )

        # A case whose world changes gets a runner over the new world's tools from that turn on.
        runners = {world: runner_for(world) for world in inputs.worlds}
        ctx = tool_context(inputs.page_context)
        conversation = EvalConversation(assembler(model_ref))
        answers: list[str] = []
        events: list[ev.AgentEvent] = []
        for turn_number, message in enumerate(inputs.messages, start=1):
            turn = conversation.turn(
                run_id=turn_number,
                message=message,
                page_context=inputs.page_context,
                reply_language=inputs.reply_language,
            )
            text: list[str] = []
            # What the API stores for the turn (agent's api/turns.py), so later turns replay the
            # history that ships: each step's messages, tool calls and results included, then
            # any text streamed after the last step, as the API keeps a cut-off answer.
            produced: list[Message] = []
            pending: list[str] = []

            preloaded: list[ToolOutcome] = []

            def on_step(step, produced=produced, pending=pending) -> None:
                produced.extend(m for m in step_messages(step) if m.content)
                pending.clear()

            def on_preload(outcomes, preloaded=preloaded) -> None:
                preloaded[:] = outcomes

            runner = runners[inputs.world_for(turn_number)]
            async for event in runner.run(
                turn,
                ctx,
                on_step=on_step,
                on_preload=on_preload,
                trace_parent=get_current() if trace_case else None,
            ):
                events.append(event)
                if isinstance(event, ev.TextDelta):
                    text.append(event.text)
                    pending.append(event.text)
                elif isinstance(event, ev.RunFailed):
                    raise RunErrored(f"turn {turn_number}: {event.reason}")
            answers.append("".join(text))
            if pending:
                produced.append(Message(Role.ASSISTANT, (TextBlock("".join(pending)),)))
            conversation.end_turn(turn, produced, preloaded)

        records = recorder.records
        return RunResult(
            answers=tuple(answers),
            events=tuple(events),
            tool_outcomes=tuple(hook.outcomes),
            model_calls=len({(r.run_id, r.step) for r in records}),
            usage=sum((r.usage for r in records), Usage()),
            cost_usd=sum((r.cost_usd for r in records), Decimal(0)),
            requested_tools=tuple(model.requested),
            messages=inputs.messages,
            reply_language=inputs.reply_language,
        )

    return run_case
