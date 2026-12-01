"""Fakes for agent's unit tests.

- For driving `AgentRunner`: tools, an assembler, a clock and a span exporter.
- For the API (PD-20): a clean environment, a signer standing in for `auth`, and a fake JWKS
  fetch. The signer repeats the small one in `shared`'s delegated-token tests, since a conftest
  from another service can't be imported.

Test files can't import from each other (root CLAUDE.md), so everything shared is a fixture.
"""

import base64
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import anthropic
import anyio
import httpx2
import jwt
import pytest
from agent import settings as settings_module
from agent.context.types import TurnInput
from agent.models.binding import ModelRef
from agent.models.pricing import Pricing
from agent.models.scripted import DEFAULT_CAPABILITIES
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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, ConfigDict, SecretStr

USER_ID = UUID("00000000-0000-4000-8000-000000000001")
CONVERSATION_ID = UUID("00000000-0000-4000-8000-0000000000c1")
TOKEN = "SENTINEL-TOKEN-HEADER.SENTINEL-TOKEN-PAYLOAD.SENTINEL-TOKEN-SIGNATURE"
USER_MESSAGE = "SENTINEL-USER-MESSAGE how risky is my portfolio?"
# Not a real key: the conformance cases never leave the process.
FAKE_PROVIDER_KEY = "sk-ant-SENTINEL-NOT-A-REAL-KEY"  # pragma: allowlist secret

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

    def history_cut(self, turn):
        return None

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
        model_ref: ModelRef = MODEL_REF,
    ) -> Harness:
        spec = spec or AgentSpec(name="pedro", offered_tools=tuple(t.name for t in tools))
        assembler = assembler or RecordingAssembler()
        recorder = recorder if recorder is not None else InMemoryUsageRecorder()
        kwargs = {}
        if clock is not None:
            kwargs["clock"] = clock
        runner = AgentRunner(
            model=model,
            model_ref=model_ref,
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


# The delegated token's `sub` in the API tests.
TOKEN_USER_ID = uuid.UUID("01900000-0000-7000-8000-000000000001")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # A real services/agent/.env, or a developer's shell, must not leak into these tests.
    monkeypatch.setattr(settings_module, "load_dotenv", lambda *args, **kwargs: None)
    for name in list(os.environ):
        if name.startswith("AGENT_") or name == "APP_POSTGRES_ADMIN_DATABASE_URL":
            monkeypatch.delenv(name)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class Signer:
    def __init__(self) -> None:
        self.private_key = ed25519.Ed25519PrivateKey.generate()
        raw = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
        )
        self.x = _b64url(raw)
        canonical = json.dumps(
            {"crv": "Ed25519", "kty": "OKP", "x": self.x}, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        self.kid = _b64url(hashlib.sha256(canonical).digest())

    def jwks(self) -> dict:
        return {
            "keys": [
                {
                    "kty": "OKP",
                    "crv": "Ed25519",
                    "x": self.x,
                    "kid": self.kid,
                    "alg": "EdDSA",
                    "use": "sig",
                }
            ]
        }

    def mint(self, **overrides) -> str:
        now = int(time.time())
        claims = {
            "iss": "auth",
            "sub": str(TOKEN_USER_ID),
            "aud": ["agent", "portfolio"],
            "azp": "agent",
            "scope": "portfolio:read",
            "iat": now,
            "exp": now + 300,
            "jti": uuid.uuid4().hex,
        }
        for name, value in overrides.items():
            if value is None:
                claims.pop(name, None)
            else:
                claims[name] = value
        return jwt.encode(
            claims, self.private_key, algorithm="EdDSA", headers={"kid": self.kid, "typ": "JWT"}
        )


class FakeFetch:
    """Returns the signer's JWKS; counts calls; can be told to fail."""

    def __init__(self, jwks: dict) -> None:
        self.jwks = jwks
        self.calls = 0
        self.error: Exception | None = None

    def __call__(self) -> dict:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.jwks


@pytest.fixture
def user_id() -> uuid.UUID:
    return TOKEN_USER_ID


@pytest.fixture
def signer() -> Signer:
    return Signer()


@pytest.fixture
def other_signer() -> Signer:
    return Signer()


@pytest.fixture
def fetch(signer) -> FakeFetch:
    return FakeFetch(signer.jwks())


# -- adapter conformance (docs/providers.md) --------------------------

RECORDINGS = Path(__file__).parent / "recordings"


@dataclass(frozen=True)
class Exchange:
    """One HTTP exchange an adapter's client makes during a conformance case.

    `kind` is "sse" (a 200 stream from `file`), "http" (an error status with `file`'s JSON body),
    "drop" (a 200 stream from `file`, then the connection resets), "hang" (a 200 stream from
    `file`, then nothing more until it's closed), "connect_error" or "timeout".
    """

    kind: str
    file: str | None = None
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()


def sse(file):
    return Exchange("sse", file)


def http(status, file, **headers):
    return Exchange("http", file, status, tuple(headers.items()))


# The Anthropic recordings for each provider-neutral case. Another adapter adds its own table
# with the same case names, and the same expectations in test_adapter_conformance.py apply.
ANTHROPIC_CASES = {
    "plain_answer": [sse("plain_answer.sse")],
    "one_tool_call": [sse("one_tool_call.sse")],
    "parallel_tool_calls": [sse("parallel_tool_calls.sse")],
    "fragmented_tool_arguments": [sse("fragmented_tool_arguments.sse")],
    "stop_by_length": [sse("stop_by_length.sse")],
    "refusal": [sse("refusal.sse")],
    "reasoning": [sse("reasoning.sse")],
    "rate_limited_then_answers": [
        http(429, "rate_limit_error.json", **{"retry-after": "2"}),
        sse("plain_answer.sse"),
    ],
    "server_error_then_answers": [http(500, "api_error.json"), sse("plain_answer.sse")],
    "overloaded_then_answers": [http(529, "overloaded_error.json"), sse("plain_answer.sse")],
    "connection_error_then_answers": [Exchange("connect_error"), sse("plain_answer.sse")],
    "timeout_then_answers": [Exchange("timeout"), sse("plain_answer.sse")],
    "overloaded_mid_stream_then_answers": [
        sse("overloaded_mid_stream.sse"),
        sse("plain_answer.sse"),
    ],
    "retries_exhausted": [http(529, "overloaded_error.json")] * 3,
    "dropped_after_text": [Exchange("drop", "partial_text.sse"), sse("plain_answer.sse")],
    "bad_request": [http(400, "invalid_request_error.json"), sse("plain_answer.sse")],
}

CONFORMANCE_CASES = {"anthropic": ANTHROPIC_CASES}


class _Dropped(httpx2.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self):
        yield self._body
        raise httpx2.ReadError("connection reset")


class _Hanging(httpx2.AsyncByteStream):
    """Sends `body`, then waits forever. Counts its closes in `closed`.

    The close has a checkpoint, as a real one does, shielded as httpcore2's pooled stream shields
    it, so a close started in a cancelled scope still finishes."""

    def __init__(self, body: bytes, closed: list[bool]) -> None:
        self._body = body
        self._closed = closed

    async def __aiter__(self):
        yield self._body
        await anyio.sleep_forever()

    async def aclose(self) -> None:
        with anyio.CancelScope(shield=True):
            await anyio.sleep(0)
        self._closed.append(True)


class ReplayTransport(httpx2.MockTransport):
    """Answers each request with the next exchange, and keeps the requests' JSON bodies.

    `closed` gets one entry for each "hang" response whose body was closed."""

    def __init__(self, adapter: str, exchanges) -> None:
        self._adapter = adapter
        self._exchanges = list(exchanges)
        self.requests: list[dict[str, Any]] = []
        self.closed: list[bool] = []
        super().__init__(self._handle)

    def _read(self, file: str) -> bytes:
        return (RECORDINGS / self._adapter / file).read_bytes()

    def _handle(self, request):
        self.requests.append(json.loads(request.content))
        if not self._exchanges:
            raise AssertionError(f"unexpected request {len(self.requests)}")
        exchange = self._exchanges.pop(0)
        stream_headers = {"content-type": "text/event-stream"}
        if exchange.kind == "sse":
            return httpx2.Response(200, headers=stream_headers, content=self._read(exchange.file))
        if exchange.kind == "drop":
            body = _Dropped(self._read(exchange.file))
            return httpx2.Response(200, headers=stream_headers, stream=body)
        if exchange.kind == "hang":
            body = _Hanging(self._read(exchange.file), self.closed)
            return httpx2.Response(200, headers=stream_headers, stream=body)
        if exchange.kind == "http":
            return httpx2.Response(
                exchange.status,
                headers={"content-type": "application/json", **dict(exchange.headers)},
                content=self._read(exchange.file),
            )
        if exchange.kind == "connect_error":
            raise httpx2.ConnectError("connection refused")
        if exchange.kind == "timeout":
            raise httpx2.ReadTimeout("read timed out")
        raise AssertionError(f"unknown exchange kind {exchange.kind}")


@dataclass
class Replay:
    """A `ChatModel` replaying a case, the requests it sent and the backoff delays it slept."""

    model: Any
    transport: ReplayTransport
    sleeps: list[float]


def _anthropic_replay(transport: ReplayTransport, sleeps: list[float], **overrides) -> Any:
    from agent.models.adapters.anthropic import (
        AnthropicChatModel,
        AnthropicOptions,
        RetryPolicy,
    )

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = anthropic.AsyncAnthropic(
        api_key=FAKE_PROVIDER_KEY,
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=transport),
    )
    kwargs = {
        "model_name": "claude-haiku-5-5",
        "capabilities": DEFAULT_CAPABILITIES,
        "options": AnthropicOptions(),
        "default_max_output_tokens": 8_000,
        "client": client,
        "retry": RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0),
        "sleep": sleep,
        # Fixed jitter: every backoff is exactly its base delay.
        "jitter": lambda: 1.0,
    }
    kwargs.update(overrides)
    return AnthropicChatModel(**kwargs)


_REPLAY_BUILDERS = {"anthropic": _anthropic_replay}


@pytest.fixture
def replay():
    """`replay(adapter, case)` or `replay(adapter, exchanges=[...])`: a model over recordings."""

    def build(adapter: str, case: str | None = None, *, exchanges=None, **overrides) -> Replay:
        if exchanges is None:
            exchanges = CONFORMANCE_CASES[adapter][case]
        transport = ReplayTransport(adapter, exchanges)
        sleeps: list[float] = []
        model = _REPLAY_BUILDERS[adapter](transport, sleeps, **overrides)
        return Replay(model, transport, sleeps)

    return build


@pytest.fixture
def exchange():
    """Builders for one-off exchanges, e.g. `exchange.sse(file)` or `exchange.http(429, file)`."""
    return SimpleNamespace(
        sse=sse,
        http=http,
        drop=lambda file: Exchange("drop", file),
        hang=lambda file: Exchange("hang", file),
        connect_error=lambda: Exchange("connect_error"),
        timeout=lambda: Exchange("timeout"),
    )


@pytest.fixture
def conformance_cases():
    return CONFORMANCE_CASES


@pytest.fixture
def fake_provider_key():
    return FAKE_PROVIDER_KEY


# --- portfolio's response shapes (PD-14) ---
# Raw JSON as portfolio serves it (services/portfolio/src/portfolio/api/models.py): Decimals as
# strings, risk figures as floats. Each builder takes overrides so a test states only what it
# checks.


def _figure(value: float | None = 0.12, **overrides) -> dict[str, Any]:
    figure = {
        "value": value,
        "window_start": "2023-11-30",
        "window_end": "2026-11-27",
        "frequency": "daily",
        "q": 252.0,
        "n_obs": 750,
        "n_gaps": 0,
        "flags": [],
        "reason": None if value is not None else "insufficient history",
        "standard_error": None,
    }
    figure.update(overrides)
    return figure


class Payloads:
    @staticmethod
    def figure(value: float | None = 0.12, **overrides) -> dict[str, Any]:
        return _figure(value, **overrides)

    @staticmethod
    def account(**overrides) -> dict[str, Any]:
        account = {
            "account_label": "Main broker",
            "quantity": "10",
            "native_currency": "EUR",
            "average_cost_native": "100.00",
            "cost_basis_eur": "1000.00",
            "market_value_native": "1200.00",
            "market_value_eur": "1200.00",
            "unrealized_return_eur": "200.00",
        }
        account.update(overrides)
        return account

    @staticmethod
    def holding(ticker: str = "VWCE.DE", market_value_eur: str | None = "1200.00", **overrides):
        priced = market_value_eur is not None
        holding = {
            "canonical_ticker": ticker,
            "quantity": "10",
            "average_cost_eur": "100.00",
            "cost_basis_eur": "1000.00",
            "native_currency": "EUR",
            "mixed_currency": False,
            "average_cost_native": "100.00",
            "market_value_native": market_value_eur,
            "priced": priced,
            "price_date": "2026-11-27" if priced else None,
            "market_value_eur": market_value_eur,
            "unrealized_return_eur": "200.00" if priced else None,
            "unrealized_return_pct": "0.2000" if priced else None,
            "dividends_received_eur": "12.34" if priced else None,
            "total_return_eur": "212.34" if priced else None,
            "total_return_pct": "0.2123" if priced else None,
            "accounts": [Payloads.account(market_value_eur=market_value_eur)],
        }
        holding.update(overrides)
        return holding

    @staticmethod
    def holdings(holdings: list[dict] | None = None, totals: Any = "default") -> dict[str, Any]:
        if totals == "default":
            totals = {
                "price_date": "2026-11-27",
                "market_value_eur": "1200.00",
                "cost_basis_eur": "1000.00",
                "dividends_received_eur": "12.34",
                "total_return_eur": "212.34",
                "total_return_pct": "0.2123",
            }
        return {
            "holdings": [Payloads.holding()] if holdings is None else holdings,
            "totals": totals,
        }

    @staticmethod
    def value_point(day: str, market_value_eur: str = "1000.00") -> dict[str, Any]:
        return {
            "price_date": day,
            "market_value_eur": market_value_eur,
            "cost_basis_eur": "900.00",
            "dividends_received_eur": "0.00",
            "total_return_eur": "100.00",
            "total_return_pct": "0.1111",
        }

    @staticmethod
    def returns(days: list[str] | None = None) -> dict[str, Any]:
        days = ["2026-01-02", "2026-01-30", "2026-02-27"] if days is None else days
        return {"series": [Payloads.value_point(d) for d in days]}

    @staticmethod
    def excluded(ticker: str = "XYZ.L", status: str = "not_tracked") -> dict[str, Any]:
        return {"ticker": ticker, "status": status, "reason": "not tracked"}

    @staticmethod
    def twr(days: list[str] | None = None, excluded: list[dict] | None = None) -> dict[str, Any]:
        days = ["2026-01-02", "2026-01-30", "2026-02-27"] if days is None else days
        excluded = [] if excluded is None else excluded
        return {
            "base_date": days[0] if days else None,
            "points": [
                {"price_date": d, "twr_return": "0.0010", "twr_growth": "1.0500"} for d in days
            ],
            "n_gaps": 0,
            "n_excluded": len(excluded),
            "excluded": excluded,
        }

    @staticmethod
    def window(label: str = "3Y", **overrides) -> dict[str, Any]:
        names = (
            "cumulative_return",
            "cagr",
            "volatility",
            "downside_deviation",
            "sharpe",
            "sortino",
            "max_drawdown",
            "calmar",
            "var_95",
            "cvar_95",
            "var_99",
            "cvar_99",
        )
        window = {name: _figure() for name in names}
        window.update(
            {
                "label": label,
                "start": "2023-11-30",
                "end": "2026-11-27",
                "covered": True,
                "peak_date": "2025-02-14",
                "trough_date": "2025-04-08",
                "recovery_date": None,
                "max_days_under_water": 120,
                "relative": {
                    name: _figure(0.9, frequency="weekly", q=52.0, n_obs=156)
                    for name in ("beta", "correlation", "tracking_error", "information_ratio")
                },
            }
        )
        window.update(overrides)
        return window

    @staticmethod
    def ex_post(windows: list[dict] | None = None, excluded: list[dict] | None = None):
        windows = (
            [Payloads.window(label) for label in ("1Y", "3Y", "5Y", "10Y", "Max")]
            if windows is None
            else windows
        )
        excluded = [] if excluded is None else excluded
        return {
            "label": "ex-post · invested assets",
            "base_date": "2019-03-01",
            "end_date": "2026-11-27",
            "rf_available": True,
            "benchmark": {
                "ticker": "VWCE.DE",
                "available": True,
                "reason": None,
                "first_date": "2019-07-25",
            },
            "windows": windows,
            "n_excluded": len(excluded),
            "excluded": excluded,
            "rolling": {"window": "1Y", "step": "monthly", "volatility": [], "sharpe": []},
            "regimes": {
                "available": False,
                "reason": "no regimes loaded",
                "total_loaded": 0,
                "rows": [],
            },
        }


@pytest.fixture
def payloads() -> type[Payloads]:
    return Payloads


@pytest.fixture
def tool_ctx() -> ToolContext:
    return ToolContext(user_id=USER_ID, token=SecretStr(TOKEN))
