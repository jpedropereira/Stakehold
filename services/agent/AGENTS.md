# AGENTS.md (agent)

Follow the task-based rule guide in the repository root `AGENTS.md`. If it is missing from
the session, locate the checkout root with `git rev-parse --show-toplevel` and read it before
working.

The `agent` package hosts Stakehold's conversational agents. The first is **Pedro**, who reads a
user's portfolio through `portfolio`'s HTTP API and evaluates it. Built so far: the service
skeleton (settings, `agent serve`, `agent db init`, `/health`, the auth dependency, the
containers), the runtime core (the `ChatModel` port, the `Tool` protocol and registry, the
context and usage ports, and `AgentRunner`), the `anthropic` adapter, the model catalogue
(`config/models.yaml`), the context assembler that labels outside content, Pedro's read tools
(holdings, performance, ex-post and ex-ante risk, look-through concentration and backtest) over
the `PortfolioClient` port (`clients/`: the HTTP client and an in-package fake),
Pedro's `AgentSpec` (`personas/`: the versioned prompt, its hash, his tools and model policy),
persistence (`db/`, `conversations/`, `consent/` and the Postgres `UsageRecorder`; see
[`docs/schema.md`](docs/schema.md)), and the chat API (`api/`: the conversation routes, SSE, and
the turn driver that resolves consent and records every turn), which `web`'s chat panel calls, and
the consent routes (`GET`/`PUT /consent`) and Pedro's model preference routes
(`GET`/`PUT /pedro/model-preference`). Read
[`docs/architecture.md`](docs/architecture.md) before changing anything structural, and update it
in the same change (root `.claude/rules/architecture.md`). Pedro's tools, the loop's budgets, the
pre-tool guard and his reach are in [`docs/tools-and-loop.md`](docs/tools-and-loop.md). The model port, the
adapters and the model catalogue are in [`docs/providers.md`](docs/providers.md).

## What it owns, and what it doesn't

- Owns conversations, messages, runs, their traces and per-call consumption, and each user's
  AI-processing consent and Pedro model preference.
- Owns **no financial data**. Pedro never computes a return, a volatility or a backtest. It reads
  the figures `portfolio` computes, fetched *as the user* with the delegated token.
- Never writes. Actions are proposals that the user applies through `web`.

## Layering and the dependency rule

```text
api/ -> runtime/ -> context/ -> personas/
                 -> tools/ -> clients/
                 -> models/ -> models/adapters/
                 -> observability/
api/ -> conversations/, consent/, model_preferences/, models/ (the catalogue, for routing)
context/ -> tools/          (tools/base.py's result types only: ToolResult, ToolStatus, and
                            labelled_content)
personas/ -> models/        (models/types.py's Sampling only)
```

Arrows point inward. `runtime/` (`AgentRunner`) doesn't know HTTP, SSE or Postgres exist: it
receives a `ChatModel`, a toolset and an assembled context, and yields `AgentEvent`s. Two drivers
run the same runner, the API and the eval harness, so a loop that depended on the transport would
make the evals test something other than what ships.

- `context/` takes `labelled_content`, which wraps each untrusted field with its provenance, from
  `tools/` rather than owning it. The size cap is measured on the labelled form, and a tool
  shaping its rows (`tools/shaping.py`) has to measure it too, so owning it in `context/` would
  make `tools/` import `context/`. The path syntax is `ToolResult`'s contract already: it refuses
  a malformed path when it's built. `test_import_boundary.py` checks the list above.
- No vendor type crosses the `ChatModel` port. Within `src/agent`, only `models/adapters/`
  imports a provider SDK (`tests/unit/test_import_boundary.py`). Tests and
  `scripts/record_anthropic_conformance.py` may import one to build a client for an adapter or
  record its responses: they sit outside the package and nothing in it imports them.
- `agent` never imports `agent_evals` (the dependency runs the other way), nor `pydantic_ai`.
- Only `observability/` imports the OpenTelemetry SDK. `runtime/` and `models/adapters/` use the
  OpenTelemetry API, which is a no-op until a driver installs the SDK. Span attribute names come
  from `observability/`'s constants, never from `opentelemetry-semantic-conventions`. See
  [`docs/observability.md`](docs/observability.md).
- Spans go over OTLP to a self-hosted Phoenix, with `gen_ai.*` attributes only. Don't add a
  Phoenix or OpenInference package to `agent`. Production spans carry no content: content
  attributes are written only when `record_content` is on, and only the eval driver sets it.
- Persistence modules split into a domain model, a repository that only executes SQL, and a
  service that owns the transaction boundary. Every service method opens
  `db.session.user_transaction`, which sets `app.user_id` for that transaction only. Never set it
  at session level: the connections are pooled.
- `api/` is `async def` throughout. Don't call the sync `shared.db.pool` from a route.

## Rules

Read the rule that matches the change:

- Prompts, personas, model policy, tools, the loop, or context assembly → [eval requirements](.claude/rules/evals-required.md).
- Tool definitions or execution → [tools](.claude/rules/tools.md).
- External content or context assembly → [prompt injection](.claude/rules/prompt-injection.md).
- Usage, pricing, or cost accounting → [consumption](.claude/rules/consumption.md).
- Conversation persistence or recorded test fixtures → [recording](.claude/rules/conversation-recording.md).

## Tests

```bash
uv run pytest services/agent                      # unit tests
uv run pytest services/agent -m integration       # needs docker-compose.test.yml, see root AGENTS.md
```

- Unit tests live in `services/agent/tests/unit/`, with **no `__init__.py`** (root `AGENTS.md`).
- Integration tests live in `services/agent/tests/integration/`. Their autouse fixture runs
  `agent db init` and truncates every agent table.
- Drive the runner with the scripted fake `ChatModel` (`agent.models.scripted`), so loop
  behaviour is deterministic and free. `tests/unit/conftest.py` has the fake tools, assembler,
  clock and in-memory span exporter.
- Adapters are tested by the conformance suite on recorded responses
  (`tests/unit/recordings/`, see its `README.md`). Never edit a recording by hand to make a test
  pass, and don't let a formatter touch one: they're replayed byte for byte. Re-recording costs
  money, so don't run `scripts/record_anthropic_conformance.py` yourself; ask the user to.
- A price in `config/models.yaml` is a quoted string from the provider's pricing page, and any
  price change bumps `pricing_version` (`.claude/rules/consumption.md`).
- Tests never call a real model. Evals are not tests: they live in `agent-evals`, cost money, and
  run only by hand.
