# agent: the model port, adapters and catalogue

How `agent` talks to model providers: the `ChatModel` port it owns, the adapters that wrap each
provider's official SDK, the model catalogue, and the conformance suite every adapter passes.
PD-11 built the port, and PD-13 built the `anthropic` adapter and the catalogue. This was split
out of [`architecture.md`](architecture.md) to keep that file under the repo's 64 KB limit
(`.claude/rules/context-management.md`). That document's "Provider abstraction" keeps the summary,
and references elsewhere to "`architecture.md`, Provider abstraction" mean this file.

## Provider abstraction

### Decision: `agent` owns a thin port; adapters wrap official SDKs

```text
ChatModel (Protocol)
    capabilities: ModelCapabilities
    stream(request: ModelRequest) -> AsyncIterator[ModelEvent]

ModelRequest      system blocks, messages, tool specs (JSON Schema), sampling params,
                  optional hints (cache breakpoints, reasoning budget)
Message           role + ordered content blocks: text | tool_call | tool_result | reasoning
ModelEvent        text_delta | tool_call (complete, parsed args) | reasoning (opaque, per provider)
                  | usage(attempt, status, counts, final) | stop(reason, response id/model)
ModelCapabilities tool_calling, parallel_tool_calls, streaming, context_window,
                  max_output_tokens, prompt_caching, reasoning
```

**Built (PD-11):** the port and its types (`models/port.py`, `models/types.py`), with
`ProviderUnavailable` and `ModelCallFailed`, the typed errors an adapter raises once its retries
are spent. They carry a code and an HTTP status, never the provider's message. Also built:
`ModelRef`, the resolved catalogue entry the runner reports against (`models/binding.py`),
`Pricing` and `cost_usd` (`models/pricing.py`), and `ScriptedChatModel` (`models/scripted.py`).
**Built (PD-13):** the `anthropic` adapter (`models/adapters/anthropic.py`), the adapter registry
(`models/adapters/__init__.py`), the catalogue file and its loader (`config/models.yaml`,
`models/catalogue.py`), and the conformance suite. **Built (PD-42):** the `openai` Responses
adapter and its synthetic conformance fixtures. **Built (PD-43):** GPT-6 Luna, GPT-6.1 Terra and GPT-6.2 Sol with Standard pricing.
The local-runtime adapter is still planned.

**Reasoning blocks (PD-13).** Claude Sonnet 5.5, Haiku 5.5 and Opus 5.5 all think adaptively,
and Opus 5.5 can't turn it off. Their thinking blocks are signed, must be sent back unchanged on
later requests (tool-use continuations included), and are bound to the conversation: editing
earlier history invalidates them. The port's first version had no type for them, so a thinking
block would have been dropped between steps. `ReasoningBlock(provider, payload)` carries one
through the port as opaque, JSON-able data that only the adapter that produced it reads:
- the adapter streams one per thinking or redacted-thinking block, signature included;
- the runner keeps it in order on the `Step` (see `architecture.md`, "Internal layering");
- the assembler replays it in place, and the adapter sends the payload back as received;
- an adapter drops another provider's reasoning, since it can't read it.

Two things follow. History must stay append-only, and persisted conversations must keep
reasoning blocks if a later turn is to replay them. The assembler's fixed order alone didn't give
the first: a sliding history window, and a live turn rendered differently from its replay, both
edited earlier messages. PD-32 made replay append-only, with rare stored cuts that leave the kept
turns' reasoning out (see `architecture.md`, "History replay"). The second holds since PD-21:
`messages` stores a `reasoning` block with the payload as received (`schema.md`, "The
`reasoning` block").
The rejected alternative was to turn thinking off. That can't be done on Opus 5.5, and on the other
two models it would trade answer quality for a simpler port.

**The usage contract.** The adapter reports every attempt it makes, retries included:
- each attempt ends with one `usage` event with `final` set, carrying its status (`ok`, `error`,
  `aborted`) and counts;
- a successful attempt sends its `stop` first, so the record can carry the stop reason;
- before that, an adapter may send non-final `usage` events with the counts so far. They're
  cumulative, and the last one wins. The runner keeps the latest, so a stream it cuts off
  (wall clock, client gone) is recorded with what the provider had reported;
- an attempt that fails before reporting anything is recorded with zeros;
- once its last retry fails, the adapter raises.

All of these are `agent`'s own types, and no vendor type crosses the port. Adapters translate both
ways: request out, stream in. They own everything provider-specific:

- the SDK client;
- authentication;
- the provider's tool-call wire format, such as Anthropic's `tool_use` blocks and
  OpenAI Responses' `function_call` items;
- reassembling streamed tool-call argument fragments into one parsed call;
- mapping stop reasons and usage;
- **retries with backoff on transient errors** (rate limits, 5xx, dropped streams before the
  first token).

Provider-specific features enter as **optional hints** on the request: prompt-cache breakpoints
for Anthropic, a reasoning budget. An adapter whose model lacks the capability ignores the hint.
The runner never branches on the provider; it reads `capabilities`, e.g. to cap the history it
sends to the context window.

**How the `anthropic` adapter is built (PD-13)**, where the design left a choice:
- **It streams the raw Messages API events** (`messages.create(stream=True)`) and assembles tool
  arguments and thinking blocks itself, rather than using the SDK's accumulating stream helper.
  The port needs each event as it arrives, and owning the assembly keeps one place that can fail
  a call whose arguments aren't a JSON object (`invalid_tool_arguments`, not retried).
- **Retries are the adapter's, and the SDK's are off** (`max_retries=0`). The SDK would retry
  inside one call and hide the attempts, but every attempt must be reported and recorded
  (`.claude/rules/consumption.md`). It retries 408, 409, 429 and 5xx (529 included), connection
  errors, timeouts, an `overloaded_error`, `api_error`, `rate_limit_error` or `timeout_error`
  event inside a stream, and a stream that ends without `message_stop`. It makes up to 3
  attempts, with exponential backoff from 0.5 s, jittered between half and all of each delay. A
  longer `retry-after` wins, up to 8 s, because the turn's wall clock is short. A `retry-after`
  over 8 s fails the call at once (`ProviderUnavailable`) rather than retrying into a window the
  provider has said it will refuse: each such attempt is recorded and may be billed. A connection
  lost mid-stream reaches it as an `httpx2` transport error, not an SDK one, so it handles both,
  and `httpx2` is a declared dependency rather than reached through `anthropic`'s.
- **A tool call cut off by the output limit isn't an error.** Tool arguments that aren't JSON
  fail the call with `invalid_tool_arguments`, except when the stop reason is `max_tokens`: then
  the limit landed inside the arguments, the half-written call is dropped, and the call stops
  with `StopReason.MAX_TOKENS` like any other, so the runner ends the run incomplete. The stop
  reason arrives after the block ends, so the check waits for `message_stop`.
- **Messages it can't send are left out.** A message with no block Anthropic accepts (only
  another provider's reasoning) is not sent, since the API refuses empty content. A cache
  breakpoint on a message with no block that can carry one (thinking blocks can't) moves to the
  closest earlier block that can: a shorter cached prefix still hits. With none, it is dropped
  and logged (`cache_breakpoint_dropped`).
- **An abandoned call closes its response.** When the caller closes the stream (wall clock,
  client disconnect), the attempt's generator is closed with it rather than left to the garbage
  collector, so the HTTP response, and the generation it bills, ends at once.
- **Never after content.** Once a text delta, tool call or reasoning block has gone up the port,
  a failure raises `ProviderUnavailable` instead of retrying. The user has seen the partial text,
  and a retry would show different text after it.
- **What it doesn't send.** No `temperature`/`top_p`: these models refuse non-default values (and
  every model does on API version 2026-10-21). No thinking budget: `budget_tokens` is refused, so
  `reasoning_budget_tokens` is ignored and depth is set by `effort`. It sends `effort` only when
  the catalogue entry's options set it, otherwise the model's own default applies. No
  `eager_input_streaming`, because v1's tool arguments are small enums and dates, and without it
  the API validates them.
- **Refusals stop; there's no server-side fallback.** A `refusal` stop becomes
  `StopReason.REFUSAL`. Anthropic's `fallbacks` parameter, which re-runs a refused request on
  another model in the same call, stays off. It bills that model's rates inside one call, which
  one catalogue entry's pricing can't price, and it would be a fallback no persona declared (see
  "No automatic cross-provider fallback"). Revisit it as a persona-declared fallback, with
  per-model pricing of each iteration.
- **Output limit.** `max_tokens` is the request's own limit, else the entry's
  `default_max_output_tokens`, else the model's maximum, and never above the model's maximum.
  The shipped entries set 8,000, the loop's per-turn output budget. Otherwise an unset limit would
  allow 128K output tokens on one call, about $2.56 on Opus 5.5 against a $0.25 turn budget, and
  the runner's cost estimate before a call covers input only.

**OpenAI Responses (PD-42).** The registered `openai` adapter uses the official async SDK and
the app's lazy model cache. `OPENAI_API_KEY` enables the OpenAI options at startup. The adapter
reads the key from the process environment when it builds a client. The app
closes the client's pool on shutdown.

- Requests use `store=false` and `service_tier=default` (Standard pricing), and send the ordered input on every call. Instructions go in
  `instructions`. User text and tool results retain the assembler's labels. Calls and results
  share a `call_id`. Function schemas are sent with `strict=false` so tool input stays under the
  existing runner validation. Output caps follow the catalogue and request. The optional
  `effort` option uses the SDK's documented values and requires `capabilities.reasoning: true`.
  Set it to a value supported by the model in the entry. Failed tool results carry an explicit
  failure marker before their content.
- The adapter saves encrypted reasoning and original completed Responses message and function-call
  items in the existing opaque replay payload. It preserves provider IDs, assistant phase, and item
  order on continuation and stored replay. Original output items replay only alongside their
  corresponding normalized text or call for the same model. Earlier history without original items,
  cross-model history, and history cuts can still replay as normalized text, calls, and results.
  Reasoning is omitted when its original following output is unavailable.
- Text streams in output order. Parallel tool items are kept in provider output order even when
  argument fragments or completion events interleave. The final function item supplies the
  complete JSON arguments. Blank arguments mean an empty object. Tool calls are exposed only
  after a completed response. An output cap
  or a refusal ends the step without executing pending calls.
- The adapter reports each attempt and owns retries with the same backoff policy as Anthropic.
  A valid `retry-after-ms` takes precedence over `Retry-After`. It closes every stream, including
  when a turn is cancelled. It subtracts cache reads and writes from total input. Output already
  includes reasoning tokens. Responses usage reports 30-minute and 12-hour cache writes, which
  occupy the existing short and long retention accounting slots. An abort keeps the latest reported counts, or zero when none arrived.
  A typed failure exposes a sanitized code and optional HTTP status.

**Model catalogue.** This is a config file, not code (`config/models.yaml`, loaded by
`models/catalogue.py`). It maps a catalogue id (e.g. `anthropic:<model>`) to:

- an adapter name;
- the provider (reported on spans) and the provider's model name;
- capabilities;
- per-token pricing (for budgets and cost reports), optionally with a long-context tier;
- a **residency class**, `cloud` or `local`, which consent routing depends on;
- a default output limit, and options only its adapter reads (e.g. Anthropic's `effort`).

An adapter registry maps adapter names to factories and to each adapter's options model, so a
bad option fails when the catalogue loads, not mid-turn. A persona names catalogue ids, never
adapter classes. The registry also exposes each adapter's input-token estimator, bound to the
selected model through `ModelRef`. It measures the input fields built by the same serializer
as the actual request (four characters per token), without constructing a provider client.
The history window and input-cost estimates share this projection so stored replay copies
and incompatible reasoning are counted only when sent.

How it's built:
- **One `pricing_version` for the whole file**, copied into every entry's `Pricing`. Any price
  edit bumps it, and every `model_calls` row snapshots it.
- **Prices are quoted strings**, and the loader refuses a YAML float, which is already
  binary-rounded by the time it's read.
- **Entries are a list with an `id` field**, not a mapping keyed by id. PyYAML silently keeps the
  last of two duplicate keys, so a mapping can't catch a duplicate; a list can.
- **The loader takes a path.** `DEFAULT_CATALOGUE_PATH` is the service's own `config/models.yaml`,
  found from the source tree as data-store's config is, and it ships in the image because the
  Dockerfile copies all of `services/agent`. `create_app` loads it at startup (PD-22), from
  `AGENT_MODEL_CATALOGUE` when that's set (a relative value is resolved against the service root,
as the default is, not the working directory), and refuses to start if a persona names a model the
  catalogue lacks.
- **Long-context tier.** Claude Haiku 5.5 charges more for a prompt over 100,000 tokens, counting
  cached input, and the higher rates then cover the whole call. `Pricing.long_context` holds the
  threshold and those rates, and `cost_usd` picks the tier from the call's total input. Sonnet
  5.5 and Opus 5.5 have no tier. The GPT-6 entries have a tier above 272,000 total input
  tokens, at twice the input and cache rates and 1.5 times the output rate.

The catalogue ships Claude Haiku 5.5 (the default), Sonnet 5.5 and Opus 5.5, priced from
[Anthropic](https://platform.claude.com/docs/en/about-claude/pricing) on 2026-11-30, and GPT-6
Luna, GPT-6.1 Terra and GPT-6.2 Sol, priced from [OpenAI](https://developers.openai.com/api/docs/pricing)
on 2026-12-19 (`pricing_version: 2026-12-19`). All six cap output at 8,000 tokens.

**Adding a provider is three steps, by design:**

1. Write one adapter module implementing `ChatModel`.
2. Add catalogue entries for its models.
3. Pass the **adapter conformance suite**. These are shared, parametrized tests every adapter
   runs against *recorded* provider responses, asserting identical normalized output:
   - a plain answer;
   - one tool call;
   - parallel tool calls;
   - a tool call whose arguments stream in fragments;
   - a refusal or stop by length;
   - each transient-error class and its retry.

A provider isn't supported until it passes. That turns "relatively easy to add" from a hope into
a checklist.

**Rollout order.**

1. `anthropic` (official `anthropic` SDK, async client).
2. `openai` (official `openai` SDK).
3. A local runtime. Both candidates, Ollama and LM Studio, document OpenAI-compatible HTTP
   endpoints. Verify support for Responses, tool calling, and streaming in the conformance
   suite when step 3 starts. Chat Completions compatibility alone does not establish Responses
   compatibility.

**No automatic cross-provider fallback.** If the configured provider is down, the turn fails
with a typed `provider_unavailable` event. It doesn't retry on another provider. Silent fallback
from a local model to a cloud model would send a user's portfolio to a third party they didn't
consent to (see `architecture.md`, "Consent and model routing"). Fallback is allowed only *within* the set of models the user's
consent permits, and only when a persona declares an ordered fallback list.

**Rejected alternatives:**

- *pydantic-ai* (agent loop, tools, providers and a companion eval library). This is the
  least code. But the core loop, the part every eval and every stage-2 behaviour depends on,
  would follow a fast-moving framework's release cadence. Provider features would be available
  only when and as the framework exposes them.

  This rejection covers the *runtime loop* only. The eval harness, pydantic-evals, pins
  `pydantic-ai-slim` exactly and uses it for its LLM judge, so pydantic-ai is in the workspace's
  shared venv. A unit test asserts that no module under `src/agent` imports `pydantic_ai` (or
  `agent_evals`), so the port can't quietly start depending on it. See the eval doc's "Harness
  choice".
- *LiteLLM plus our own loop.* It covers many providers at once, but it's a heavy dependency that
  normalizes everything to the OpenAI wire shape. That's exactly where provider differences
  (Anthropic's content blocks, prompt caching) get flattened.

The cost of owning the port is real, and the trade-off is named. Adapter code to write and
maintain is roughly one module per provider. Conformance cases must be re-recorded when a
provider changes its API. Confidence: medium. The thing that would change this call is if the
adapters end up reimplementing most of a framework (e.g. we need ten providers, not three).
