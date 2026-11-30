"""Fakes for driving `AgentRunner`: tools, an assembler, a clock and a span exporter.

Test files can't import from each other (root CLAUDE.md), so everything shared is a fixture.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import anyio
import pytest
from agent.context.types import TurnInput
from agent.models.binding import ModelRef
from agent.models.pricing import Pricing
from agent.models.types import (
    Message,
    ModelRequest,
    Role,
    SystemBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
)
from agent.observability.usage import InMemoryUsageRecorder
from agent.personas.spec import AgentSpec
from agent.runtime.runner import AgentRunner
from agent.tools.base import ToolContext, ToolKind, ToolResult
from agent.tools.registry import ToolRegistry
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, ConfigDict, SecretStr

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
CONVERSATION_ID = UUID("00000000-0000-4000-8000-0000000000c1")
TOKEN = "SENTINEL-TOKEN-HEADER.SENTINEL-TOKEN-PAYLOAD.SENTINEL-TOKEN-SIGNATURE"
USER_MESSAGE = "SENTINEL-USER-MESSAGE how risky is my portfolio?"

PRICING = Pricing(
    pricing_version="test-1",
    input=Decimal("3"),
    output=Decimal("15"),
    cache_read=Decimal("0.30"),
    cache_write_5m=Decimal("3.75"),
    cache_write_1h=Decimal("6"),
)
MODEL_REF = ModelRef("anthropic:test-model", "anthropic", "test-model", PRICING)


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window: str = "3Y"


class FakeTool:
    """A read tool whose behaviour is set per test. It records every call it receives."""

    def __init__(
        self,
        name: str,
        *,
        input_model: type[BaseModel] = NoArgs,
        content: dict[str, Any] | None = None,
        raises: BaseException | None = None,
        fail_times: int = 0,
        delay: float = 0.0,
        error: str | None = None,
        kind: ToolKind = ToolKind.READ,
        on_run=None,
        untrusted_paths: tuple[str, ...] = (),
    ) -> None:
        self.name = name
        self.description = f"The {name} tool."
        self.kind = kind
        self.input_model = input_model
        self.content = content if content is not None else {"tool": name, "figure": 1.5}
        self.raises = raises
        self.fail_times = fail_times
        self.delay = delay
        self.error = error
        self.on_run = on_run
        self.untrusted_paths = untrusted_paths
        self.calls: list[tuple[ToolContext, BaseModel]] = []

    async def run(self, ctx: ToolContext, args: BaseModel) -> ToolResult:
        self.calls.append((ctx, args))
        if self.on_run is not None:
            await self.on_run()
        if self.delay:
            await anyio.sleep(self.delay)
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("transient")
        if self.raises is not None:
            raise self.raises
        if self.error is not None:
            return ToolResult.failure(self.error, "The tool failed.")
        return ToolResult(content=self.content, untrusted_paths=self.untrusted_paths)


class RecordingAssembler:
    """Builds a plain request and records what the runner gave it, for tests about the loop rather
    than about labelling. `LabelledContextAssembler` is the real one (test_assembler.py)."""

    def __init__(self, raises: BaseException | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.raises = raises

    def assemble(self, *, spec, turn, preloaded, steps, tools) -> ModelRequest:
        self.calls.append(
            {"preloaded": tuple(preloaded), "steps": tuple(steps), "tools": tuple(tools)}
        )
        if self.raises is not None:
            raise self.raises
        messages = [*turn.history]
        first = [TextBlock(json.dumps(o.result.content)) for o in preloaded]
        messages.append(Message(Role.USER, (*first, TextBlock(turn.user_message))))
        for step in steps:
            text = (TextBlock(step.text),) if step.text else ()
            calls = tuple(ToolCallBlock(c.id, c.name, c.args) for c in step.tool_calls)
            messages.append(Message(Role.ASSISTANT, (*text, *calls)))
            results = tuple(
                ToolResultBlock(o.call_id, json.dumps(o.result.content), not o.result.ok)
                for o in step.outcomes
            )
            messages.append(Message(Role.USER, results))
        return ModelRequest(
            system=(SystemBlock("You are a test persona."),),
            messages=tuple(messages),
            tools=tuple(tools),
        )


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FailingRecorder:
    async def record(self, record) -> None:
        raise ConnectionError("database down")


@dataclass
class Harness:
    runner: AgentRunner
    model: Any
    assembler: RecordingAssembler
    recorder: Any
    turn: TurnInput
    ctx: ToolContext
    events: list[Any] = field(default_factory=list)

    async def run(self) -> list[Any]:
        self.events = [event async for event in self.runner.run(self.turn, self.ctx)]
        return self.events

    @property
    def records(self):
        return self.recorder.records

    def of(self, event_type) -> list[Any]:
        return [e for e in self.events if isinstance(e, event_type)]


@pytest.fixture
def harness():
    def build(
        model,
        *,
        tools=(),
        spec: AgentSpec | None = None,
        assembler=None,
        recorder=None,
        clock=None,
        tracer=None,
        pre_hooks=(),
        post_hooks=(),
        page_context=None,
    ) -> Harness:
        spec = spec or AgentSpec(name="pedro", offered_tools=tuple(t.name for t in tools))
        assembler = assembler or RecordingAssembler()
        recorder = recorder if recorder is not None else InMemoryUsageRecorder()
        kwargs = {}
        if clock is not None:
            kwargs["clock"] = clock
        runner = AgentRunner(
            model=model,
            model_ref=MODEL_REF,
            registry=ToolRegistry(tools),
            spec=spec,
            assembler=assembler,
            recorder=recorder,
            tracer=tracer,
            pre_hooks=pre_hooks,
            post_hooks=post_hooks,
            now=lambda: datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
            **kwargs,
        )
        turn = TurnInput(
            run_id=42,
            conversation_id=CONVERSATION_ID,
            user_message=USER_MESSAGE,
            page_context=page_context,
        )
        ctx = ToolContext(user_id=USER_ID, token=SecretStr(TOKEN), page_context=page_context)
        return Harness(runner, model, assembler, recorder, turn, ctx)

    return build


@pytest.fixture
def spans():
    """A tracer that keeps finished spans in memory, local to the test (no global provider)."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    @dataclass
    class Spans:
        tracer: Any
        exporter: InMemorySpanExporter

        def finished(self):
            return list(self.exporter.get_finished_spans())

        def named(self, name):
            return [s for s in self.finished() if s.name == name]

    yield Spans(provider.get_tracer("test"), exporter)
    provider.shutdown()


@pytest.fixture
def fake_tool():
    return FakeTool


@pytest.fixture
def window_model():
    return Window


@pytest.fixture
def fake_clock():
    return FakeClock()


@pytest.fixture
def failing_recorder():
    return FailingRecorder()


@pytest.fixture
def sentinels():
    return {"token": TOKEN, "user_message": USER_MESSAGE, "user_id": USER_ID}
