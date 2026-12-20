"""`AgentRunner`: the agent loop both drivers run (docs/architecture.md, "Internal layering").

It's given a `ChatModel`, a tool registry, a persona's `AgentSpec`, a `ContextAssembler` and a
`UsageRecorder`, and yields `AgentEvent`s. It doesn't know HTTP, SSE or Postgres exist, so the
API and the eval harness run exactly the same loop.

A turn:

1. runs the persona's preloaded tools (v1: the holdings), through the same guard, span, timeout and
   size cap as a model's call;
2. calls the model, streaming its text, up to the step budget. The last allowed call is offered no
   tools, so a turn that runs out of steps still ends with an answer;
3. runs the calls the model asked for, concurrently up to the parallel limit, and shows it their
   results in the order it made the calls;
4. ends with exactly one terminal event.

Budgets are checked before every model call. Usage is reported per attempt, as each finishes,
so a crash can't lose spend already incurred. No content (prompts, model text, tool arguments
or results) is logged or put on a span.
"""

import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import anyio
from agent.context.assembler import ContextAssembler
from agent.context.types import Step, ToolOutcome, TurnInput
from agent.models import types as m
from agent.models.binding import ModelRef
from agent.models.port import ChatModel, ModelError, ProviderUnavailable
from agent.models.pricing import cost_usd, estimate_request_cost
from agent.observability import semconv as sc
from agent.observability.content import record_request, record_response
from agent.observability.usage import UsageRecord, UsageRecorder
from agent.personas.spec import AgentSpec
from agent.runtime import events as ev
from agent.runtime.guard import (
    PostToolHook,
    PreToolGuard,
    PreToolHook,
    Refusal,
    ToolInvocation,
)
from agent.tools.base import Tool, ToolContext, ToolResult, ToolStatus, labelled_content
from agent.tools.limits import RESULT_CAP_BYTES, serialized, serialized_size
from agent.tools.registry import ToolRegistry
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from pydantic import BaseModel

logger = logging.getLogger("agent.runtime")

# A route is logged only if it looks like one of web's paths; anything else is "other", so page
# context can't put arbitrary text in the logs.
_ROUTE = re.compile(r"/[a-z0-9/_-]{0,63}")
# The name logged, traced and sent to web for a call to a tool that isn't registered. The model
# chose that name, so it's content.
_UNKNOWN_TOOL = "unknown"


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _WallClockExpired(Exception):
    pass


@dataclass
class _ModelCall:
    """One logical model call, which may span several adapter attempts."""

    step: int
    span: Span
    attempt_started: float
    attempt_started_at: datetime
    # True while an attempt has begun and its final usage report hasn't arrived. It starts True:
    # a stream that fails before reporting anything still made an attempt.
    open: bool = True
    open_attempt: int | None = None
    open_usage: m.Usage = field(default_factory=m.Usage)
    last_attempt: int = 0
    attempts: int = 0
    text: list[str] = field(default_factory=list)
    calls: list[m.ToolCall] = field(default_factory=list)
    # The assistant's message in the order the model produced it, consecutive text merged.
    content: list[m.ContentBlock] = field(default_factory=list)
    stop: m.Stop | None = None
    usage: m.Usage = field(default_factory=m.Usage)
    cost: Decimal = Decimal(0)
    closed: bool = False


@dataclass
class _Turn:
    run_id: int
    user_id: UUID
    started: float
    usage: m.Usage = field(default_factory=m.Usage)
    cost: Decimal = Decimal(0)
    steps: int = 0
    attempts: int = 0
    # Calls counted toward the tool budget: the model's, not the preloads.
    tool_calls: int = 0
    tools_run: int = 0
    # Successful results by tool and canonical arguments, reused by a repeated call.
    reuse: dict[str, ToolResult] = field(default_factory=dict)
    call: _ModelCall | None = None
    outcome: str = "error:unfinished"
    error_type: str | None = None
    # `module:line` of the frame that raised an unexpected exception. No content: the message
    # might carry some, so it's never logged (docs/observability.md).
    error_at: str | None = None
    done: bool = False


@dataclass
class _Job:
    tool: Tool
    args: BaseModel
    result: ToolResult | None = None
    finished: float | None = None


@dataclass
class _Planned:
    """A tool call between the guard and its outcome."""

    name: str
    call_id: str | None
    display: str
    preloaded: bool
    step: int
    span: Span
    started: float
    refusal: Refusal | None = None
    tool: Tool | None = None
    invocation: ToolInvocation | None = None
    key: str | None = None
    reused: ToolResult | None = None
    job: _Job | None = None
    ended: bool = False


def _append_text(content: list[m.ContentBlock], text: str) -> None:
    """Add streamed text, merged into the text block it continues."""
    if not text:
        return
    if content and isinstance(content[-1], m.TextBlock):
        content[-1] = m.TextBlock(content[-1].text + text)
    else:
        content.append(m.TextBlock(text))


def _final_step(call: _ModelCall) -> Step:
    """The call that ended the turn, as a step with no tool calls. Calls it asked for anyway (on
    the last allowed call, or cut off by the output limit) were never run, and a call stored
    without its result can't be replayed, so they're left out."""
    content = tuple(b for b in call.content if not isinstance(b, m.ToolCallBlock))
    return Step("".join(call.text), (), (), content)


@asynccontextmanager
async def _closing(iterator: Any) -> AsyncIterator[Any]:
    try:
        yield iterator
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()


class AgentRunner:
    def __init__(
        self,
        *,
        model: ChatModel,
        model_ref: ModelRef,
        registry: ToolRegistry,
        spec: AgentSpec,
        assembler: ContextAssembler,
        recorder: UsageRecorder,
        pre_hooks: Sequence[PreToolHook] = (),
        post_hooks: Sequence[PostToolHook] = (),
        tracer: Tracer | None = None,
        record_content: bool = False,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._model = model
        self._model_ref = model_ref
        self._registry = registry
        self._spec = spec
        self._policy = spec.loop_policy
        self._assembler = assembler
        self._recorder = recorder
        self._guard = PreToolGuard(registry, spec)
        self._pre_hooks = tuple(pre_hooks)
        self._post_hooks = tuple(post_hooks)
        self._tracer = tracer or trace.get_tracer("agent.runtime")
        self._record_content = record_content
        self._clock = clock
        self._now = now
        # Fail at construction, not mid-turn, if the model isn't one the spec lists (an empty list
        # declares none) or the spec names a tool that isn't registered.
        listed = spec.model_policy.models
        if listed and model_ref.catalogue_id not in listed:
            raise ValueError(
                f"model {model_ref.catalogue_id} is not in {spec.name}'s model policy: "
                f"{', '.join(listed)}"
            )
        self._offered = registry.specs_for(spec.offered_tools)
        registry.specs_for(spec.preloaded_tools)

    async def run(
        self,
        turn: TurnInput,
        ctx: ToolContext,
        *,
        on_step: Callable[[Step], None] | None = None,
        on_preload: Callable[[tuple[ToolOutcome, ...]], None] | None = None,
        on_trace: Callable[[bytes | None], None] | None = None,
        trace_parent: Context | None = None,
    ) -> AsyncIterator[ev.AgentEvent]:
        """Run one turn. Closing the iterator early (the client went away) aborts the run: the
        attempt in progress is recorded as `aborted` and no terminal event is sent.

        `on_step` receives each finished step, in order, so the driver can save the turn's
        transcript: every tool step with its outcomes, then the answer that ended the turn as a
        step with no tool calls. A call that failed or was cut short by the wall clock or an abort
        hands over nothing; the driver keeps the text it streamed instead.

        `on_preload` receives the preloaded outcomes, failed ones included, once they've run and
        before the first model call, so the driver can store what the turn showed with its message
        (`ContextAssembler.preload_to_show`). A persona without preloads hands over nothing.

        `on_trace` receives the root span's trace ID before the first event, or None when no trace
        was created. A driver may group turns by supplying a parent trace context.
        """
        sink = on_step or (lambda _step: None)
        preload_sink = on_preload or (lambda _outcomes: None)
        state = _Turn(run_id=turn.run_id, user_id=ctx.user_id, started=self._clock())
        root = self._tracer.start_span(
            f"{sc.OPERATION_INVOKE_AGENT} {self._spec.name}",
            context=trace_parent if trace_parent is not None else Context(),
            kind=SpanKind.INTERNAL,
            attributes={
                sc.GEN_AI_OPERATION_NAME: sc.OPERATION_INVOKE_AGENT,
                sc.GEN_AI_AGENT_NAME: self._spec.name,
                sc.GEN_AI_CONVERSATION_ID: str(turn.conversation_id),
                sc.STAKEHOLD_RUN_ID: turn.run_id,
                sc.STAKEHOLD_CATALOGUE_MODEL_ID: self._model_ref.catalogue_id,
            },
        )
        if self._spec.prompt_hash is not None:
            root.set_attribute(sc.STAKEHOLD_PROMPT_HASH, self._spec.prompt_hash)
        parent = trace.set_span_in_context(root)
        self._log_started(turn, ctx)
        try:
            if on_trace is not None:
                on_trace(_ids(root)[0])
            async with _closing(self._turn(turn, ctx, state, parent, sink, preload_sink)) as body:
                async for event in body:
                    if isinstance(event, ev.TERMINAL_EVENTS):
                        state.done = True
                    yield event
        except BaseException:
            if not state.done:
                state.outcome = "aborted"
                with anyio.CancelScope(shield=True):
                    await self._close_call(state, m.AttemptStatus.ABORTED)
            raise
        finally:
            self._end_root(root, state)
            self._log_finished(state)

    async def _turn(
        self,
        turn: TurnInput,
        ctx: ToolContext,
        state: _Turn,
        parent: Context,
        sink: Callable[[Step], None],
        preload_sink: Callable[[tuple[ToolOutcome, ...]], None],
    ) -> AsyncIterator[ev.AgentEvent]:
        yield ev.RunStarted(
            run_id=turn.run_id,
            conversation_id=turn.conversation_id,
            persona=self._spec.name,
            model=self._model_ref.catalogue_id,
        )
        try:
            preloaded: tuple[ToolOutcome, ...] = ()
            if self._spec.preloaded_tools:
                requests = [(name, None, {}) for name in self._spec.preloaded_tools]
                for name, call_id, _ in requests:
                    yield ev.ToolStarted(name=self._display(name), call_id=call_id, preloaded=True)
                preloaded = await self._run_tools(
                    requests, step=0, preloaded=True, ctx=ctx, state=state, parent=parent
                )
                preload_sink(preloaded)
                for outcome in preloaded:
                    yield self._finished_event(outcome)

            steps: list[Step] = []
            terminal: ev.AgentEvent | None = None
            for step in range(1, self._policy.max_model_calls + 1):
                spent = self._spent_budget(state)
                if spent is not None:
                    terminal = self._budget_exceeded(state, spent)
                    break
                last = step == self._policy.max_model_calls
                request = self._assembler.assemble(
                    spec=self._spec,
                    turn=turn,
                    preloaded=preloaded,
                    steps=tuple(steps),
                    tools=() if last else self._offered,
                )
                estimate = estimate_request_cost(
                    request,
                    self._model_ref.pricing,
                    estimate_tokens=self._model_ref.estimate_input_tokens,
                )
                if state.cost + estimate > self._policy.max_cost_usd:
                    terminal = self._budget_exceeded(state, ev.Budget.COST)
                    break

                call = self._open_call(step, state, turn, parent)
                try:
                    if self._record_content and call.span.is_recording():
                        record_request(call.span, request)
                    async with _closing(self._stream(request, call, state)) as deltas:
                        async for delta in deltas:
                            yield delta
                except _WallClockExpired:
                    await self._close_call(state, m.AttemptStatus.ABORTED)
                    terminal = self._budget_exceeded(state, ev.Budget.WALL_CLOCK)
                    break
                ended_ok = call.stop is not None
                await self._close_call(
                    state, m.AttemptStatus.OK if ended_ok else m.AttemptStatus.ERROR
                )

                if last:
                    sink(_final_step(call))
                    terminal = self._budget_exceeded(state, ev.Budget.STEPS)
                    break
                if call.stop is not None and call.stop.reason is m.StopReason.MAX_TOKENS:
                    sink(_final_step(call))
                    terminal = self._completed(state, incomplete=True)
                    break
                if not call.calls:
                    sink(_final_step(call))
                    terminal = self._completed(state, incomplete=False)
                    break
                if self._remaining(state) <= 0:
                    terminal = self._budget_exceeded(state, ev.Budget.WALL_CLOCK)
                    break

                requests = [(c.name, c.id, c.args) for c in call.calls]
                for name, call_id, _ in requests:
                    yield ev.ToolStarted(name=self._display(name), call_id=call_id, preloaded=False)
                outcomes = await self._run_tools(
                    requests, step=step, preloaded=False, ctx=ctx, state=state, parent=parent
                )
                for outcome in outcomes:
                    yield self._finished_event(outcome)
                steps.append(
                    Step("".join(call.text), tuple(call.calls), outcomes, tuple(call.content))
                )
                sink(steps[-1])
        except ProviderUnavailable:
            yield await self._failed(state, "provider_unavailable", "provider_unavailable")
            return
        except ModelError as exc:
            yield await self._failed(state, f"error:{exc.code}", exc.code)
            return
        except Exception as exc:
            # The type and where it was raised only: an exception's message can carry content.
            name = type(exc).__name__
            state.error_at = raised_at(exc)
            yield await self._failed(state, f"error:{name}", name)
            return
        if terminal is None:  # unreachable: the last allowed step always ends the loop
            raise RuntimeError("the loop ended without a terminal event")
        yield terminal

    # -- model calls ----------------------------------------------------------------------------

    async def _stream(
        self, request: m.ModelRequest, call: _ModelCall, state: _Turn
    ) -> AsyncIterator[ev.TextDelta]:
        async with _closing(self._model.stream(request)) as stream:
            while True:
                remaining = self._remaining(state)
                if remaining <= 0:
                    raise _WallClockExpired
                event: m.ModelEvent | None = None
                with anyio.move_on_after(remaining) as scope:
                    try:
                        event = await anext(stream)
                    except StopAsyncIteration:
                        return
                if scope.cancelled_caught or event is None:
                    raise _WallClockExpired
                if isinstance(event, m.UsageReport):
                    await self._on_usage(state, call, event)
                    continue
                call.open = True
                if isinstance(event, m.TextDelta):
                    call.text.append(event.text)
                    _append_text(call.content, event.text)
                    yield ev.TextDelta(text=event.text)
                elif isinstance(event, m.ToolCall):
                    call.calls.append(event)
                    call.content.append(m.ToolCallBlock(event.id, event.name, event.args))
                elif isinstance(event, m.ReasoningBlock):
                    # Content: kept for the assembler to replay, never logged or traced.
                    call.content.append(event)
                elif isinstance(event, m.Stop):
                    call.stop = event

    def _open_call(self, step: int, state: _Turn, turn: TurnInput, parent: Context) -> _ModelCall:
        state.steps += 1
        span = self._tracer.start_span(
            f"{sc.OPERATION_CHAT} {self._model_ref.model_name}",
            context=parent,
            kind=SpanKind.CLIENT,
            attributes={
                sc.GEN_AI_OPERATION_NAME: sc.OPERATION_CHAT,
                sc.GEN_AI_PROVIDER_NAME: self._model_ref.provider,
                sc.GEN_AI_REQUEST_MODEL: self._model_ref.model_name,
                sc.GEN_AI_CONVERSATION_ID: str(turn.conversation_id),
                sc.STAKEHOLD_STEP: step,
                sc.STAKEHOLD_CATALOGUE_MODEL_ID: self._model_ref.catalogue_id,
            },
        )
        call = _ModelCall(
            step=step, span=span, attempt_started=self._clock(), attempt_started_at=self._now()
        )
        state.call = call
        return call

    async def _on_usage(self, state: _Turn, call: _ModelCall, report: m.UsageReport) -> None:
        if not report.final:
            call.open = True
            call.open_attempt = report.attempt
            call.open_usage = report.usage
            return
        await self._finish_attempt(state, call, report.attempt, report.status, report.usage)

    async def _finish_attempt(
        self,
        state: _Turn,
        call: _ModelCall,
        attempt: int,
        status: m.AttemptStatus,
        usage: m.Usage,
    ) -> None:
        finished = self._clock()
        finished_at = self._now()
        latency_ms = max(0, round((finished - call.attempt_started) * 1000))
        cost = cost_usd(usage, self._model_ref.pricing)
        call.usage += usage
        call.cost += cost
        call.attempts += 1
        call.last_attempt = attempt
        state.usage += usage
        state.cost += cost
        state.attempts += 1
        stop = call.stop.reason if status is m.AttemptStatus.OK and call.stop else None
        logger.log(
            logging.INFO if status is m.AttemptStatus.OK else logging.WARNING,
            "model_call run=%s step=%d attempt=%d model=%s status=%s in=%d out=%d cache_r=%d "
            "cache_w=%d cost_usd=%s ms=%d stop=%s",
            state.run_id,
            call.step,
            attempt,
            self._model_ref.catalogue_id,
            status,
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            f"{cost:.6f}",
            latency_ms,
            stop or "none",
        )
        trace_id, span_id = _ids(call.span)
        record = UsageRecord(
            run_id=state.run_id,
            user_id=state.user_id,
            step=call.step,
            attempt=attempt,
            catalogue_model_id=self._model_ref.catalogue_id,
            provider_model=self._model_ref.model_name,
            usage=usage,
            cost_usd=cost,
            pricing_version=self._model_ref.pricing.pricing_version,
            status=status,
            stop_reason=stop,
            latency_ms=latency_ms,
            started_at=call.attempt_started_at,
            finished_at=finished_at,
            trace_id=trace_id,
            span_id=span_id,
        )
        call.open = False
        call.open_attempt = None
        call.open_usage = m.Usage()
        call.attempt_started = finished
        call.attempt_started_at = finished_at
        try:
            await self._recorder.record(record)
        except Exception as exc:
            # The run carries on; run_finished still carries the totals counted here.
            logger.warning(
                "usage_record_failed run=%s step=%d attempt=%d error=%s",
                state.run_id,
                call.step,
                attempt,
                type(exc).__name__,
            )

    async def _close_call(
        self, state: _Turn, status: m.AttemptStatus, error_type: str | None = None
    ) -> None:
        call = state.call
        if call is None or call.closed:
            return
        call.closed = True
        state.call = None
        if call.open:
            attempt = call.open_attempt or call.last_attempt + 1
            await self._finish_attempt(state, call, attempt, status, call.open_usage)
        span = call.span
        if self._record_content and span.is_recording():
            reason = str(call.stop.reason) if call.stop is not None else str(status)
            record_response(span, call.content, reason)
        span.set_attributes(
            {
                sc.GEN_AI_USAGE_INPUT_TOKENS: call.usage.total_input_tokens,
                sc.GEN_AI_USAGE_OUTPUT_TOKENS: call.usage.output_tokens,
                sc.GEN_AI_USAGE_CACHE_READ_INPUT_TOKENS: call.usage.cache_read_tokens,
                sc.GEN_AI_USAGE_CACHE_WRITE_INPUT_TOKENS: call.usage.cache_write_tokens,
                sc.STAKEHOLD_COST_USD: str(call.cost),
                sc.STAKEHOLD_PRICING_VERSION: self._model_ref.pricing.pricing_version,
                sc.STAKEHOLD_ATTEMPTS: call.attempts,
            }
        )
        if call.stop is not None:
            span.set_attribute(sc.GEN_AI_RESPONSE_FINISH_REASONS, [str(call.stop.reason)])
            if call.stop.response_id:
                span.set_attribute(sc.GEN_AI_RESPONSE_ID, call.stop.response_id)
            if call.stop.response_model:
                span.set_attribute(sc.GEN_AI_RESPONSE_MODEL, call.stop.response_model)
        if error_type is not None:
            span.set_status(Status(StatusCode.ERROR))
            span.set_attribute(sc.ERROR_TYPE, error_type)
        span.end()

    # -- tools ----------------------------------------------------------------------------------

    async def _run_tools(
        self,
        requests: Sequence[tuple[str, str | None, Mapping[str, Any]]],
        *,
        step: int,
        preloaded: bool,
        ctx: ToolContext,
        state: _Turn,
        parent: Context,
    ) -> tuple[ToolOutcome, ...]:
        planned: list[_Planned] = []
        jobs: dict[str, _Job] = {}
        try:
            # In call order, so the guard's tool budget counts calls the way the model made them.
            for name, call_id, args in requests:
                p = self._plan(name, call_id, args, step, preloaded, state, parent)
                planned.append(p)
                if p.refusal is not None or p.invocation is None or p.tool is None:
                    continue
                for hook in self._pre_hooks:
                    refusal = await hook.before_tool(p.invocation)
                    if refusal is not None:
                        p.refusal = refusal
                        break
                if p.refusal is not None or p.key is None:
                    continue
                if p.key in state.reuse:
                    p.reused = state.reuse[p.key]
                else:
                    p.job = jobs.setdefault(p.key, _Job(p.tool, p.invocation.args))

            limiter = anyio.CapacityLimiter(self._parallelism())
            async with anyio.create_task_group() as tg:
                for job in jobs.values():
                    tg.start_soon(self._execute, job, ctx, limiter, state)

            return tuple([await self._finish_tool(p, state) for p in planned])
        finally:
            for p in planned:
                if not p.ended:
                    p.span.end()

    def _plan(
        self,
        name: str,
        call_id: str | None,
        args: Mapping[str, Any],
        step: int,
        preloaded: bool,
        state: _Turn,
        parent: Context,
    ) -> _Planned:
        display = self._display(name)
        attributes: dict[str, Any] = {
            sc.GEN_AI_OPERATION_NAME: sc.OPERATION_EXECUTE_TOOL,
            sc.GEN_AI_AGENT_NAME: self._spec.name,
            sc.GEN_AI_TOOL_NAME: display,
            sc.GEN_AI_TOOL_TYPE: "function",
            sc.STAKEHOLD_STEP: step,
            sc.STAKEHOLD_TOOL_PRELOADED: preloaded,
        }
        if call_id is not None:
            attributes[sc.GEN_AI_TOOL_CALL_ID] = call_id
        span = self._tracer.start_span(
            f"{sc.OPERATION_EXECUTE_TOOL} {display}",
            context=parent,
            kind=SpanKind.INTERNAL,
            attributes=attributes,
        )
        decision = self._guard.check(
            name, args, preloaded=preloaded, tool_calls_spent=state.tool_calls
        )
        if not preloaded:
            state.tool_calls += 1
        state.tools_run += 1
        p = _Planned(name, call_id, display, preloaded, step, span, self._clock())
        if isinstance(decision, Refusal):
            p.refusal = decision
            return p
        p.tool = decision.tool
        p.invocation = ToolInvocation(name, call_id, decision.args, preloaded, step)
        canonical = json.dumps(
            decision.args.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        )
        if self._record_content and span.is_recording():
            span.set_attribute(sc.GEN_AI_TOOL_ARGUMENTS, canonical)
        p.key = f"{name}:{canonical}"
        return p

    async def _execute(
        self, job: _Job, ctx: ToolContext, limiter: anyio.CapacityLimiter, state: _Turn
    ) -> None:
        async with limiter:
            timeout = max(0.0, min(self._policy.tool_timeout_seconds, self._remaining(state)))
            try:
                with anyio.fail_after(timeout):
                    result = await job.tool.run(ctx, job.args)
            except TimeoutError:
                result = ToolResult.failure("timeout", "The tool did not answer in time.")
            except Exception:
                # A tool failure is shown to the model as a result, never raised through the loop.
                result = ToolResult.failure("tool_error", "The tool failed.")
            # Measured on the labelled form, the one the model is shown: each label adds its
            # provenance, which on a long list is more than the raw content.
            labelled = labelled_content(result.content, result.untrusted_paths, job.tool.name)
            if serialized_size(labelled) > RESULT_CAP_BYTES:
                result = ToolResult.failure(
                    "result_too_large", "The result was larger than the size cap and wasn't shown."
                )
            job.result = result
            job.finished = self._clock()

    async def _finish_tool(self, p: _Planned, state: _Turn) -> ToolOutcome:
        reused = p.reused is not None
        if p.refusal is not None:
            status, result = ToolStatus.REFUSED, p.refusal.to_result()
        elif p.reused is not None:
            status, result = ToolStatus.OK, p.reused
        else:
            assert p.job is not None and p.job.result is not None
            result = p.job.result
            status = ToolStatus.OK if result.ok else ToolStatus.ERROR
        outcome = ToolOutcome(p.name, p.call_id, status, result, p.preloaded)
        if p.refusal is None and p.invocation is not None:
            for hook in self._post_hooks:
                outcome = await hook.after_tool(p.invocation, outcome)
        if status is ToolStatus.OK and not result.partial and not reused and p.key is not None:
            state.reuse[p.key] = result

        finished = p.job.finished if p.job is not None and p.job.finished else self._clock()
        error = outcome.result.error
        partial = outcome.result.partial
        logger.log(
            logging.INFO if outcome.status is ToolStatus.OK and not partial else logging.WARNING,
            "tool_call run=%s step=%d tool=%s preloaded=%s status=%s ms=%d result_chars=%d "
            "reused=%s%s%s",
            state.run_id,
            p.step,
            p.display,
            _flag(p.preloaded),
            outcome.status,
            max(0, round((finished - p.started) * 1000)),
            len(serialized(outcome.result.content)),
            _flag(reused),
            f" error={error}" if error else "",
            " partial=true" if partial else "",
        )
        if outcome.status is not ToolStatus.OK:
            p.span.set_status(Status(StatusCode.ERROR))
            p.span.set_attribute(
                sc.ERROR_TYPE,
                "tool_refused" if outcome.status is ToolStatus.REFUSED else (error or "tool_error"),
            )
        if self._record_content and p.span.is_recording():
            p.span.set_attribute(sc.GEN_AI_TOOL_RESULT, serialized(outcome.result.content))
        p.span.end()
        p.ended = True
        return outcome

    def _parallelism(self) -> int:
        if self._model.capabilities.parallel_tool_calls:
            return self._policy.max_parallel_tool_calls
        return 1

    def _display(self, name: str) -> str:
        return name if self._registry.get(name) is not None else _UNKNOWN_TOOL

    def _finished_event(self, outcome: ToolOutcome) -> ev.ToolFinished:
        return ev.ToolFinished(
            name=self._display(outcome.name),
            call_id=outcome.call_id,
            preloaded=outcome.preloaded,
            status=outcome.status,
        )

    # -- budgets and endings --------------------------------------------------------------------

    def _remaining(self, state: _Turn) -> float:
        return self._policy.wall_clock_seconds - (self._clock() - state.started)

    def _spent_budget(self, state: _Turn) -> ev.Budget | None:
        if self._remaining(state) <= 0:
            return ev.Budget.WALL_CLOCK
        if state.usage.total_input_tokens >= self._policy.max_input_tokens:
            return ev.Budget.INPUT_TOKENS
        if state.usage.output_tokens >= self._policy.max_output_tokens:
            return ev.Budget.OUTPUT_TOKENS
        if state.cost >= self._policy.max_cost_usd:
            return ev.Budget.COST
        return None

    def _budget_exceeded(self, state: _Turn, budget: ev.Budget) -> ev.BudgetExceeded:
        state.outcome = f"budget_exceeded:{budget}"
        return ev.BudgetExceeded(budget=budget, usage=state.usage, cost_usd=state.cost)

    def _completed(self, state: _Turn, *, incomplete: bool) -> ev.RunCompleted:
        state.outcome = "answered"
        return ev.RunCompleted(usage=state.usage, cost_usd=state.cost, incomplete=incomplete)

    async def _failed(self, state: _Turn, reason: str, error_type: str) -> ev.RunFailed:
        await self._close_call(state, m.AttemptStatus.ERROR, error_type)
        state.outcome = reason
        state.error_type = error_type
        return ev.RunFailed(reason=reason)

    def _end_root(self, root: Span, state: _Turn) -> None:
        root.set_attribute(sc.STAKEHOLD_OUTCOME, state.outcome)
        if state.error_type is not None:
            root.set_status(Status(StatusCode.ERROR))
            root.set_attribute(sc.ERROR_TYPE, state.error_type)
        root.end()

    # -- logs -----------------------------------------------------------------------------------

    def _log_started(self, turn: TurnInput, ctx: ToolContext) -> None:
        route = (turn.page_context or {}).get("route")
        if route is None:
            shown = "none"
        elif isinstance(route, str) and _ROUTE.fullmatch(route):
            shown = route
        else:
            shown = "other"
        logger.info(
            "run_started run=%s conversation=%s user=%s persona=%s model=%s prompt=%s route=%s "
            "preload=%d",
            turn.run_id,
            turn.conversation_id,
            ctx.user_id,
            self._spec.name,
            self._model_ref.catalogue_id,
            self._spec.prompt_hash or "none",
            shown,
            len(self._spec.preloaded_tools),
        )

    def _log_finished(self, state: _Turn) -> None:
        if state.outcome == "answered":
            level = logging.INFO
        elif state.outcome.startswith("budget_exceeded:") or state.outcome == "aborted":
            level = logging.WARNING
        else:
            level = logging.ERROR
        logger.log(
            level,
            "run_finished run=%s outcome=%s steps=%d calls=%d tools=%d in=%d out=%d cache_r=%d "
            "cache_w=%d cost_usd=%s ms=%d%s",
            state.run_id,
            state.outcome,
            state.steps,
            state.attempts,
            state.tools_run,
            state.usage.input_tokens,
            state.usage.output_tokens,
            state.usage.cache_read_tokens,
            state.usage.cache_write_tokens,
            f"{state.cost:.6f}",
            max(0, round((self._clock() - state.started) * 1000)),
            "" if state.error_at is None else f" at={state.error_at}",
        )


def raised_at(exc: BaseException) -> str:
    """`module:line` of the innermost frame `exc` passed through, for a log line that can't carry
    the exception's message."""
    tb = exc.__traceback__
    if tb is None:
        return "unknown"
    while tb.tb_next is not None:
        tb = tb.tb_next
    return f"{tb.tb_frame.f_globals.get('__name__', 'unknown')}:{tb.tb_lineno}"


def _flag(value: bool) -> str:
    return "true" if value else "false"


def _ids(span: Span) -> tuple[bytes | None, bytes | None]:
    context = span.get_span_context()
    if not context.is_valid:
        return None, None
    return context.trace_id.to_bytes(16, "big"), context.span_id.to_bytes(8, "big")
