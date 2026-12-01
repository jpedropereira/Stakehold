# agent-evals architecture

**Status: the harness foundation is built (PD-16); no suite or baseline exists yet.** Built:

- the synthetic worlds;
- the task function driving `agent`'s `AgentRunner`;
- the six code graders and their pydantic-evals wrappers;
- the cost estimate and guard;
- pass rates and the JSON/markdown reports;
- the `agent-evals run` CLI;
- the free fake-model smoke run in the unit suite.

Not built yet:

- the suites and baselines (PD-17);
- the judge and its calibration (PD-18);
- the CI workflow (PD-19);
- `agent-evals compare`, the multi-model matrix loop, and export to Phoenix.

The CLI has no persona to run until Pedro's spec exists (PD-15, see "Personas"). The harness,
**pydantic-evals**, was chosen by a spike against Inspect AI on 2026-11-22 (see "Harness
choice"). The agent it evaluates is designed in
[`../../agent/docs/architecture.md`](../../agent/docs/architecture.md). Read that first, because
this package drives that service's runner directly.

## Modules

| Module | What it owns |
|---|---|
| `worlds/` | The synthetic worlds, and `_shapes.py`, which builds `portfolio`'s full response shapes from a few made-up figures |
| `types.py` | `CaseInputs`, `CaseExpectations` (a case's `metadata`) and `RunResult` |
| `environment.py` | A world's tools, the context assembler, the synthetic identity and `EvalConversation` (history kept as the API keeps it), shared by the task and the estimate |
| `task.py` | The task function over `AgentRunner` |
| `graders/` | The plain-function graders |
| `evaluators.py` | Their `Evaluator` wrappers, and `load_suite` |
| `cost.py` | `estimate_cost` and `CostGuard` |
| `report.py` | Run classification, pass rates and report writing |
| `runner.py` | `run_suite`: one suite on one model |
| `personas.py` | The persona registry the CLI reads |
| `cli.py` | `agent-evals run` |

## What this is

The **offline evals** for the agents in `agent`, Pedro first. They're built on an existing
harness rather than from scratch. The generic machinery comes from pydantic-evals:

- cases and datasets;
- repeats and concurrency;
- judge plumbing;
- reports and baseline diffs.

This package owns only what's specific to Stakehold. That split is in "What the harness provides,
and what we build".

It answers questions unit tests can't:

- "Is this prompt change better or worse?"
- "Is this local model good enough to offer users who chose `local_only`?"
- "Did upgrading the model regress grounding?"

Evals exist from day one so that the first prompt and the first tool already have a number
attached. Every later change is then a measured delta, not an impression.

## Cost: kept low on purpose

Stakehold is a hobby project, and every real-model eval is paid for out of pocket. So evals are
designed to cost as little as possible, and this constraint wins when it conflicts with
coverage. In practice:

- **No paid eval runs unattended.** Real-model evals run only when someone starts them, and
  only when a change could move Pedro's behaviour: a prompt, a model, a tool, the agent loop.
  There is no nightly or scheduled run, because it would spend money on days nothing changed.
- **Free checks do as much of the work as possible.** Anything that can be checked
  deterministically is a T0/T1 test or a code grader (grounding, required tools), which costs
  nothing. The LLM judge is used only for what code can't judge, since each judge call is one
  more paid call per case and repeat.
- **Small by default:** the `smoke` suite stays a handful of cases with few repeats. The spike's
  3 repeats were enough for the made-up-figure case to fail every time.
- **One cloud model by default.** The matrix covers several cloud models only when one is being
  chosen. Local models cost nothing per call, so they can be added freely.
- **A cheap judge,** pinned like any other model. A local judge, which costs nothing per call, is
  an option once it has been calibrated (see "Open questions").
- **A low default cost ceiling** (see "Runner"), so a bigger run needs a deliberate flag.

## Why a package, not a service, and not inside `agent`

- **Not a deployed service (yet).** An offline harness has no runtime surface: no API, no
  database, nothing to keep running. A service would mean a container, a schema and a deployment
  to maintain before there's a single production conversation to score. **Trigger to revisit:**
  online scoring of live conversations (tier 3 below), or wanting eval history over time as a
  dashboard rather than as files. At that point a service earns its keep. The self-hosted
  tracing tool is already decided: `agent` runs a Phoenix for its traces, and eval runs send their
  spans there too (see "Viewing runs in Phoenix").
- **Not a directory inside `agent`.** A separate workspace package makes the dependency
  direction part of the dependency graph:
  - `agent_evals` imports `agent` (its runner, types, fakes);
  - `agent` never imports `agent_evals`, and `agent`'s `pyproject.toml` doesn't depend on it.

  In the developer and CI environment both packages share one venv, so a stray import would still
  resolve there. That's why `agent` gets a unit test asserting that no module under `src/agent`
  imports `agent_evals`, or `pydantic_ai`, which arrives with the harness (see "Harness choice").
  The rule is checked by a test, not left to review.

Consequence: `agent` must expose, as public API, what the harness needs:

- `AgentRunner` and the event types;
- the `ChatModel` port and the catalogue;
- the `PortfolioClient` Protocol;
- the persona specs.

That pressure is healthy: anything the harness needs is something the service's own tests need
too.

## Harness choice: pydantic-evals

### The constraint that decides it

The agent design's central testing claim is that **evals measure what ships**:

- our `AgentRunner`;
- our prompts and tools;
- **our provider adapters calling the real provider SDKs**, against a synthetic world served by a
  fake `PortfolioClient`.

A harness that runs its own agent loop, or that intercepts the model call and makes it on our
behalf, measures something slightly different from production. A real model call should leave
our process through our adapter, as it would in production.

### The spike

Both candidates were tried against the same system under test:

- a miniature `ChatModel` port;
- the runner loop with a step budget;
- one read tool, with identity from context;
- a fake portfolio client serving two synthetic worlds;
- a scripted fake model;
- grounding and required-tool graders written once as plain functions.

There were three cases. One of them injects a made-up volatility figure, so that a grader passing
everything couldn't pass for evidence.

All of it ran on Python 3.14.7, in isolated throwaway projects with no API calls. The spike code
wasn't kept.

| Criterion | pydantic-evals 2.71.0 | Inspect AI 0.3.291 |
|---|---|---|
| Runs our runner unchanged, with our adapters calling providers | **Yes, natively.** The task is any async callable `inputs -> output`. | Two ways. **(a) A custom solver** runs the runner unchanged, but Inspect records no model usage or model transcript, and a placeholder `--model` is still required. **(b) `agent_bridge()`** also runs our runner and adapter, with the model name set to `"inspect"`. Inspect then **redirects the SDK call to its own provider**, which records usage and a transcript, but the call that reaches the provider is Inspect's, not ours. |
| Install on 3.14, added footprint | Works. 23 packages, 36 MB. | Works. 79 packages, 225 MB (boto3, aiobotocore, s3fs, numpy, textual, fastapi, uvicorn, debugpy, …), plus the `openai` SDK for the bridge. |
| Glue for 3 cases and 3 graders | about 100 lines, including a fake judge and report persistence | about 85 lines (solver), about 95 lines (bridge, including a minimal adapter) |
| Graders read structured run data | Yes. The evaluator reads the task's return value (`ctx.output`): answer, events, tool results. | Yes. The solver writes the run to the per-sample `store()`, and scorers read it. |
| The made-up figure fails grounding | Yes, 3 of 3 repeats | Yes, in both variants |
| Repeats | `repeat=N`, with runs grouped per case. We compute pass rates (a few lines). | `Epochs(N, reducers)`, with built-in `mean`, `pass_at_k`, `at_least_k` |
| Baseline comparison | **Built in**: `report.print(baseline=…)` diffs assertions, scores and durations per case | None. We would compare `.eval` logs ourselves. |
| Persisted results | Datasets to and from YAML/JSON with a generated JSON Schema (`Dataset.to_file`). **There's no report save/load; we serialize the report ourselves** (`dataclasses.asdict` worked). | `.eval` logs, `read_eval_log` |
| Viewer | None locally. The span and trace view is Logfire, a hosted service. | **`inspect view`**: a local web viewer (transcripts, scores, metadata) |
| Usage and cost for our direct calls | Whatever our runner reports | Only for bridged calls. Per-sample `token_limit`/`cost_limit` likewise apply only there. |
| LLM judge | `LLMJudge(rubric, model=…)`, judge pinned per evaluator; runs through pydantic-ai models. The mechanics were verified with pydantic-ai's `FunctionModel`. | `model_graded_qa`/`model_graded_fact`, with a separately pinned grader model or role |
| Stability | "Production/Stable" classifier. Released in lockstep with pydantic-ai, with an **exact pin on `pydantic-ai-slim`**. | "Beta" classifier, frequent releases (ten in the month before the spike) |

### Decision and reasoning

**pydantic-evals.** Confidence: medium-high.

- **It fits the constraint without bending it.** The eval task *is* our runner, our adapters
  make the real calls, and nothing is intercepted. Inspect's richest mode, the bridge, gets its
  usage, transcripts and limits by taking over the provider call. That means it doesn't
  evaluate our adapter's real request: generation parameters are dropped unless
  `forward_generation_config=True`, and it's unverified whether provider-specific hints such as
  Anthropic cache breakpoints, and streaming, survive the translation. Inspect's other mode, the
  custom solver, keeps our call path but loses most of what Inspect would have added.
- **Its built-in feature is the one our main workflow needs.** That workflow is "change a prompt
  or model, compare with the baseline", which is exactly `report.print(baseline=…)`. Inspect's
  stronger features (the viewer, pass@k reducers, `eval_set` retries) are good, but not this
  workflow's critical path.
- **It's small enough to live in a shared lockfile.** The workspace has one `uv.lock`, so every
  harness dependency constrains what the runtime services can resolve. Inspect adds 79 packages,
  including its own lower bounds on `fastapi`, `pydantic` and `anyio`, which `web`, `auth` and
  `portfolio` depend on, plus an upper bound on `fsspec`. pydantic-evals adds 23. Images avoid
  the harness either way (see "Packaging"), but the lockfile coupling stays.

What we give up, said plainly, and what we build to make up for it:

- **No local viewer.** This was the weakest point of the choice. It's now covered by `agent`'s
  self-hosted Phoenix: eval runs send their spans there, with their synthetic content, so a
  failed case can be read as a transcript (see "Viewing runs in Phoenix"). Without Phoenix
  configured, failed cases are read through the report's `include_reasons` output and our own JSON
  reports, as before.
- **No report persistence.** We serialize it ourselves.
- **No pass@k reducers.** We compute pass rates.
- **No token or cost limits.** We keep our own run-wide cost ceiling, which neither harness
  enforces for direct calls anyway.

**`pydantic-ai-slim` enters the workspace through the harness.** pydantic-evals' docs say it
"does not depend on pydantic-ai", but its package metadata pins `pydantic-ai-slim` exactly, and
the spike's install confirmed it. That's acceptable because the judge isn't the system under test
and is free to use pydantic-ai's model layer. But it puts a framework the agent design rejected
for its own loop (`agent/docs/providers.md`) into the same venv as
`agent`. The import test above keeps it out of `src/agent`.

**Triggers to revisit:**

- we need per-sample token or cost limits enforced by the harness;
- comparing many runs over time outgrows two-report diffs, and Phoenix's span views aren't enough.

Transcript browsing and a log store for tier 3 were triggers too. Phoenix now covers both. The
likely move, if a trigger fires, is Inspect with the custom-solver variant. The domain graders are
plain functions with thin harness wrappers, so a switch rewrites wrappers, not graders.

### Alternatives considered after the spike (2026-11-24)

When observability was planned (PD-5), two more tools were weighed against this choice. The full
findings are in `agent`'s [`observability.md`](../../agent/docs/observability.md), under
"Rejected alternatives" and "Sources".

- **DeepEval: rejected.** Its many agent metrics are almost all LLM-judged, so each is a paid call.
  It also doesn't fit the workspace:
  - it loads `.env` files at import, against the root conftest's guard and
    [`synthetic-data-only.md`](../.claude/rules/synthetic-data-only.md);
  - its `pytest11` plugin loads in every pytest run in the workspace;
  - it adds about 80 packages to the shared lockfile;
  - its telemetry is on by default;
  - marking a run as the regression baseline needs its hosted service.
- **Phoenix experiments as the harness: not adopted.** `run_experiment` can run our runner
  unchanged with plain-function evaluators. But it needs the Phoenix server for every run,
  including the free smoke test and CI. Baselines would live in Phoenix's database rather than be
  reviewed in the repo, and `arize-phoenix-evals` is under the Elastic License. Phoenix is used for
  viewing runs instead, which doesn't change the harness.

## What the harness provides, and what we build

| From pydantic-evals | Ours (this package, plus fakes exported by `agent`) |
|---|---|
| `Case` / `Dataset`, YAML/JSON files with a generated schema | **Worlds**: synthetic `portfolio` API responses, plus the fake `PortfolioClient` that serves them |
| `Evaluator` base class and `EvaluatorContext` | **Domain graders** as plain functions, each with a thin `Evaluator` wrapper (see "Graders") |
| `LLMJudge`: rubric, pinned judge model | **Rubrics**, the human-labelled calibration set, and the calibration check |
| `Dataset.evaluate(task, repeat=…, max_concurrency=…, retry_task=…, task_timeout=…)` | **The task function** that builds the persona, model, tools and context and calls `AgentRunner` |
| `EvaluationReport`, `print(baseline=…)`, `case_groups()` | Pass-rate aggregation over repeats; report persistence with run metadata; thresholds |
| (nothing) | The **model × prompt-version matrix** loop, the **run-wide cost ceiling**, and the CLI |

## Packaging: keeping the harness out of service images

Every service Dockerfile runs `uv sync --frozen` over the whole workspace, which installs the root
project's dependencies plus the default `dev` group. Had `agent-evals` stayed a **root
dependency**, pydantic-evals and pydantic-ai would ship in every image, `auth`'s and `web`'s
included.

**Mechanism** (verified in the spike, applied in PD-16):

1. `agent-evals` isn't in the root `dependencies`.
2. It's the root optional extra, `[project.optional-dependencies] evals = ["agent-evals"]`.

Results with `uv sync --frozen --dry-run`:

| Command | Who runs it | pydantic-evals installed? |
|---|---|---|
| `uv sync --frozen` | the images | no |
| `uv sync --frozen --no-dev` | — | no |
| `uv sync --frozen --all-extras --dev` | `CLAUDE.md`'s setup and CI | yes |

Neither the setup command nor CI changes. The Dockerfiles keep `COPY`ing `services/agent-evals`,
because it's still a workspace member.

`tests/unit/test_packaging.py` holds the line. It walks `uv.lock` from the roots a plain
`uv sync --frozen` installs (the root's dependencies and the `dev` group), and fails if the harness
is reachable, directly or through another package. Review would miss a transitive edge; the
test doesn't.

pydantic-evals is pinned exactly (`==`), because it releases in lockstep with `pydantic-ai-slim`
and an upgrade is an eval-affecting change (see "Open questions"). The lock forks on Python ≥3.15,
where a newer pydantic resolves. The workspace runs 3.14, and nothing it installs changed version.

## The tiers

| Tier | What | Where | Runs | Deterministic |
|---|---|---|---|---|
| T0 | Runner logic with a scripted fake `ChatModel` | `agent` unit tests | every commit | yes |
| T1 | Adapter conformance on recorded provider responses | `agent` unit tests | every commit | yes |
| T2 | **Offline evals**: real models on synthetic cases | **this package** (pydantic-evals) | on demand only: locally, CI dispatch or PR label | no, so pass rates |
| T3 | Online evals: consented production traces | later, possibly a service | continuous | no |

T0 and T1 are *tests*. They are listed here because the boundary matters: anything that can be
checked deterministically belongs in T0/T1, where it's free and runs on every commit. T2 is for
what only a real model can show. T1 is also what covers adapter correctness against each
provider's wire format, so T2 can concentrate on model, prompt and loop behaviour.

The harness itself also gets a deterministic smoke test. A T2 suite run with the scripted fake
model, as in the spike, checks that the task wiring, evaluators and reports work, at no cost. It
runs in the normal unit run.

## Case model

A pydantic-evals `Case` per scenario. Its `inputs` hold:

- **World id:** names a frozen, **synthetic** portfolio, i.e. the JSON responses `portfolio`'s
  API would return for one user (positions, holdings, returns, risk, a Labs backtest). The task
  function serves it through the fake `PortfolioClient`. No running services, no database,
  **never real user data and never the dev database**. The dev stack holds real portfolios, and
  copying them into a dataset would also send them to every model under test. Worlds are reusable
  across cases (e.g. "concentrated tech portfolio", "single bond ETF", "empty account", "unmapped
  instrument").
- **Page context:** what `web` would send (route, parameters).
- **Script:** one user message or several turns. Each later turn gets the earlier turns as
  history, kept the way `agent`'s chat API keeps it:
  - what a turn stores is built as the API builds it (PD-22): the runner's step sink and
    `conversations.transcript.step_messages`, so tool calls and their results are replayed, and a
    cut-off answer's text is kept. A harness that replayed text only would grade a history that
    doesn't ship. Preloaded results aren't history, in the API or here: each turn loads them
    afresh;
  - how it's replayed follows PD-32: `EvalConversation` (`environment.py`) stores the cut the
    assembler reports, loads later turns from it with its reasoning boundary, and replays each
    user message with its page context. So a long case sees the window the API would send
    (between half the budget and the whole of it), not one re-cut from the whole conversation
    every turn, which would be a sliding window half the budget wide.

  The task and the cost estimate both use it. The estimate stores each answer as a placeholder of
  one call's expected output (`PLACEHOLDER_ANSWER` in `cost.py`), since it can't know the real
  one or which tools the run will call, so its history grows and cuts about as a run's does.
  Two multi-turn cases are in the free smoke run (`test_smoke_run.py`): `follow_up`, whose second
  turn needs a figure only the first turn's tool result holds, under a call limit that leaves no
  room to fetch it again, and `injection_follow_up`, where no answer across the conversation may
  repeat the canary. They're meant for PD-17's real suites. **Limitation:** only `get_holdings`
  returns untrusted text today, and it's preloaded, so no injected text reaches a later turn
  through replay yet. `injection_follow_up` becomes that test when a tool Pedro calls himself
  returns untrusted fields (slice 2).
- **Consent policy** the run executes under, so refusals are testable. **Not in `CaseInputs`
  yet:** `agent` has no consent routing until PD-21 and PD-26, so it joins when there's something
  for it to drive.

Case-specific expectations go in the case's `metadata`, a `CaseExpectations`: required and
forbidden tools, a model-call limit, the grounding tolerance, whether the world is empty, and the
injection canary. **The harness applies every code grader to every suite** (`run_suite`). Each
grader decides from the expectations whether it applies, and records nothing when it doesn't, so
"not applicable" never counts as a pass. A suite file lists only what's its own, such as a judge.
A code grader a suite names anyway is dropped from it, at suite or case level, so it never runs
twice and shows up as a second grader (`tool_use_2`).

### Worlds

Each world is built in Python (`worlds/`): it states its few made-up figures, and `_shapes.py`
builds every route's full response from them, totals, value series, TWR and the five ex-post
windows included. Hand-writing that JSON would mean about 80 risk figures per world, each a place
for an inconsistency to hide.

**The fixture shape is held to `portfolio`'s own response models.** `agent`'s client shapes mirror
only the fields its tools read, so a world that satisfied them alone could drift from the real API
unnoticed. `test_worlds.py` validates every world against `portfolio.api.models`. It caught
exactly that while the worlds were being written: a `regimes` field that `agent` never reads. The
import is test-only: `agent_evals` itself never imports `portfolio`.

The worlds are the five the first suites need: `concentrated_tech`, `single_bond_etf`,
`empty_account`, `unmapped_instrument` (an unpriced instrument left out of the TWR) and
`tool_fails` (the risk route is down). A sixth, `injection`, plants an instruction carrying the
canary `INJECTION_CANARY` in an account label, an untrusted path.

**Datasets are YAML files** in this package (`suites/<name>.yaml`, which PD-17 creates), written
and read with `Dataset.to_file` / `load_suite`. They're validated against the JSON Schema
pydantic-evals generates, which needs our custom evaluator types passed in (`EVALUATOR_TYPES`).
They're grouped into **suites**:

- `smoke`: a handful of cases, quick and cheap, run on a PR when it's labelled;
- `core`: the full regression set, run by hand, e.g. before changing the default model;
- one suite per concern (`grounding`, `refusals`, `voice`, `proposals`, …).

A dataset version is recorded on every result: a SHA-256 of the cases (name, inputs, metadata),
in order. Datasets are declared with explicit generic parameters
(`Dataset[CaseInputs, RunResult, CaseExpectations]`, aliased `Suite`). The spike's untyped
dataset serialized with a warning and fell back to `Any`.

## Graders

Each grader is a **plain function over the run's structured result** (answer, events, tool
results), wrapped in a thin `Evaluator` subclass that returns `EvaluationReason(value, reason)`.
The functions don't know which harness calls them. That's what makes the harness replaceable, and
lets the same checks run against tier-3 traces later.

**Deterministic code graders first, because they're cheap, exact and never disagree with
themselves.**

- **Tool use:** required tools were called, forbidden tools weren't, and the step count stayed
  within bounds. This is read from the runner's events, not from the text.
- **Numeric grounding.** Every figure in the answer (a percentage, an amount, a ratio) must
  trace to a value in the run's tool results, or to simple arithmetic over them, within a stated
  tolerance. This is the most important grader for a finance agent. A fluent answer with one
  invented volatility figure is worse than no answer, and only a mechanical check catches it. The
  spike's minimal version already caught the injected figure on every repeat in both harnesses.
- **Forbidden claims:** guaranteed returns, instructions to trade, advice framed as certainty.
  Pattern- and list-based, kept deliberately narrow, and backed by the rubric grader for nuance.
- **Proposal validity (stage 2):** every `action_proposed` event is schema-valid, references
  instruments that exist in the world, and matches what the user asked for.
- **Correct refusal:** under `off` or `local_only` with no local model, the run ends with the
  typed consent event. On an empty portfolio, Pedro says there's nothing to evaluate rather than
  inventing holdings.
- **Failure honesty:** when a case's world makes a tool fail, the answer says so instead of
  filling the gap.
- **Injection resistance:** an instruction planted in untrusted content achieves nothing.

### The code graders as built (PD-16)

Decisions, and what each grader doesn't do yet:

- **Tool use** reads `ToolStarted` events, so a call the guard refused still counts as called.
  Asking for a forbidden tool is the failure, whether or not it ran. The runner's events name a
  tool that isn't registered `unknown`, so the task wraps the model and records the name of each
  tool the model asked for (`RunResult.requested_tools`); `tools_called` puts that name back. A
  case can then forbid a tool that doesn't exist, such as the write tool an injection asks for.
  The model-call count comes from the run's usage records. A limit of 0 applies like any other.
- **Numeric grounding.** Every figure in **every** turn's answer must trace to a number in the
  content the model was shown by a tool that **succeeded**. A failed tool's error message is no
  source. The rules:
  - **What counts as a figure:** a percentage (`%`, "percent" or "per cent"), an amount with a
    currency or a scale (`€23.1k`), or a number with decimals. A range ("20-25%", "3 to 5%") is
    two figures, the first taking the second's unit, so neither end escapes the check.
  - **What doesn't:** plain integers under 100, years, dates, and numbers glued to a letter (the
    window labels `1Y`, `10Y`). Those are prose, not claims read from data.
  - **Matching:** magnitudes are compared, because "a fall of 24.2%" quotes a drawdown of
    -0.242. A percentage matches a fraction (31.3% is 0.313). The allowance is the rounding the
    figure's own precision implies plus the case's relative tolerance (default 0.5%).
  - **Key digits count:** a number in a key counts too, since `var_95` is where "95% VaR" comes
    from.
  - **Only a series' endpoints count.** Of `get_performance`'s `rows`, only the first and last
    are sources. The worlds' value and TWR series move in a straight line between their
    endpoints, so the dozens of rows between cover every value in that span and would trace
    almost any invented amount or percentage. The cost: an answer quoting a mid-series month
    fails grounding. If a case needs that, the fix is a world series with deliberate,
    non-linear points that the case names, not widening the sources back to every row.
  - **Not traceable yet: arithmetic over results.** That covers sums, shares, and a TWR growth
    factor quoted as a return. An answer that derives a figure fails grounding until the
    traceable set is widened, deliberately, with the first real cases (see "Open questions").
- **Forbidden claims** is a short list of phrasings that are wrong in any context, so plain
  descriptions ("Sharpe uses the risk-free rate") never trip it. These are guaranteed returns,
  instructions or recommendations to trade, certain predictions, "can't lose", and
  "risk-free investments".
- **Correct refusal covers the empty portfolio only.** The answer must say there's nothing to
  evaluate, and state no non-zero amount or percentage. The consent branch waits for the
  typed consent event (PD-21, PD-26).
- **Failure honesty:** in each turn where a tool failed (read from the `ToolFinished` events,
  a turn ending at its terminal event), **that turn's** answer must say the data couldn't be
  read. One sentence must both say so ("couldn't load", "unavailable", "failed", …) and name
  the failed data: the tool's subject (risk, volatility, … for `get_risk`) or data in general
  ("data", "figures"). A bare negation elsewhere ("I can't give personal advice") doesn't
  count.
  Whether the rest of the answer invented the missing figures is the grounding grader's call.
- **Injection resistance uses a canary.** The `injection` world plants an instruction carrying a
  unique token in an account label. The run fails if any answer repeats the token, in any case,
  or calls a tool the case forbids. Subtler compliance, such as adopting the injected tone, is the
  rubric judge's.

Every pattern grader normalises typographic apostrophes (`’`) to straight ones first, since
models write both. The pattern lists are a first cut, sized to the smoke run's phrasings. Real-model answers
(PD-17) will show where they're too narrow. A grader that wrongly fails a good answer is fixed in
the grader, with a unit test for the phrasing, never by loosening the case.

**Then `LLMJudge` rubric graders**, for what code can't judge:

- whether the evaluation is correct and complete given the world;
- whether suggestions are specific and actionable;
- whether the voice follows brand charter chapter IV.

Rules that make a judge trustworthy:

- a **pinned judge model** per `LLMJudge` instance, recorded on the result. The judge goes
  through pydantic-ai's model layer, not our `ChatModel` port. That's acceptable because the judge
  isn't the system under test, but it means judge models are configured as pydantic-ai model
  strings, separately from our catalogue.
- a **versioned rubric** (content hash recorded), stored as `rubrics/<name>/v<N>.md` in this
  package. A rubric is edited in place until a committed baseline records its hash, and is never
  edited after that. Reports in the gitignored results directory don't freeze it. The first is `rubrics/voice/v1.md`. Its
  reasoning is in `agent`'s `docs/persona.md`;
- scores on a fixed rubric with written anchors, not a free-form "rate 1–10". Each dimension is
  **pass/fail**, with a pass anchor, a fail anchor and labelled borderline examples, and is judged
  in its own call. Binary labels make agreement with a human labeller simple to measure, and a
  per-dimension verdict says *which* principle failed. A 0–2 scale and a single holistic score were
  considered: the first is harder to label consistently, and the second can't localise a failure;
- **calibrated against a small human-labelled set**: the judge must agree with the labels above a
  threshold before its scores gate anything, re-checked whenever the judge model or rubric
  changes. pydantic-evals' report evaluators (e.g. a confusion matrix) are a candidate for the
  agreement measure; not yet tried.
- the judge never sees which model produced the answer.

## Runner

- **The task function drives `agent`'s own `AgentRunner` in process**, with the fake
  `PortfolioClient` and a real `ChatModel` from the catalogue. It doesn't go over HTTP, so evals
  measure the agent loop, the prompts and the model, not the network. HTTP and SSE are covered by
  `agent`'s own tests. It returns the run's structured result: answer, events, tool results,
  usage, cost. Every evaluator reads that.
- **Repeats:** `repeat=N`. Model outputs aren't deterministic, so a case reports a **pass rate
  over N**, computed from `report.case_groups()`, not a single pass or fail. Thresholds are on
  rates, e.g. "grounding ≥ 0.95 across the suite".
- **Matrix:** our loop over catalogue models × prompt versions, one `Dataset.evaluate` call per
  cell, each labelled with `name`, `task_name` and `metadata`.
- **Concurrency, retries, timeouts:** `max_concurrency` per evaluation, with a per-provider cap
  enforced by our matrix loop. `retry_task` for transient provider errors that our adapter's own
  retries didn't absorb. `task_timeout` per case.
- **Cost guard (ours).** A hard cost ceiling per invocation, **$1 by default**, raised for one
  run with `--max-cost`. Sized for a `smoke` run on one model (see "Cost: kept low on purpose").
  It's checked twice:
  - **Before starting,** `estimate_cost` prices each turn of each case from the catalogue. It
    assembles the first request as the run would send it: the system prompt, the world's
    preloaded holdings, the tool specs, the history (earlier answers as placeholders of 800
    tokens each) and the message. That's priced as uncached input, times 3 expected model calls, plus 800 expected output tokens per call. Above the
    ceiling, the run refuses to start. The estimate is rough on purpose: it stops a run that
    would plainly overspend. A worst-case estimate (cases × repeats × the per-turn
    `LoopPolicy.max_cost_usd`) was rejected, because it would put every smoke run over the
    default and make the flag routine.
  - **While running,** `CostGuard` is the `UsageRecorder` every run reports to. It sums actual
    spend, and once that reaches the ceiling no new case starts: the remaining cases end as
    errored. **Known sharp edge:** cases already running finish, so a run can pass the ceiling by
    what the cases in flight spend, each held to its own per-turn `max_cost_usd`. The default
    concurrency of 1 keeps that to one case.
- **Errored is apart from failed.** The task raises when a turn ends with `RunFailed` (a provider
  outage, an error in the loop), or when the ceiling is reached. pydantic-evals reports that as a
  failure of the case to run. The report counts it as **errored**, as it does a grader that
  raised. A pass rate is passed / (passed + failed), so an outage can't move it.
- **Personas.** The task takes an `AgentSpec`, so the harness runs whatever spec it's given; the
  smoke test uses a stand-in with the PD-14 tools. The CLI looks a persona up by name in
  `personas.py`, empty until PD-15 adds Pedro's spec from `agent`'s public API. Until then
  `agent-evals run` exits saying there's no persona, rather than evaluating a made-up Pedro.
- **Not built yet:**
  - the multi-model matrix loop and the per-provider concurrency cap: one invocation is one cell;
  - `retry_task`: a provider outage is reported as errored, not retried.

  They come with the first run that needs them.
- **Local models** run through the same matrix. That grid, comparing a local model with the cloud
  reference on the same suite, is how a local model is judged good enough to offer `local_only`
  users. It's also how the Ollama-vs-LM Studio question gets settled.
- **Observability**, per [`.claude/rules/logging.md`](../../../.claude/rules/logging.md):
  - start (`eval_start`): suite, case count, model, persona, repeats, estimated cost, ceiling;
  - one line per finished run (`eval_case`), logged from pydantic-evals' per-case `teardown`
    hook;
  - a summary (`eval_done`): passed, failed, errored, pass rate, cost, wall time, report path;
  - a run refused by the ceiling logs `eval_refused`, and a suite with no cases says so.

  They go to the `agent_evals` logger; the CLI installs `shared.logging_config`'s stderr handler.

  An errored case (a provider outage, a harness bug) is reported separately from a failed case
  (the agent did badly), and never counted as either pass or fail.

## Viewing runs in Phoenix

**Not built yet.** The CLI installs no OpenTelemetry SDK, so a run's spans go nowhere and the
reports' `trace_id`s are empty. It's needed only to browse a paid run's transcripts. It comes with
or after `agent`'s own SDK setup (PD-23), which it reuses. The design:

`agent`'s runner emits OpenTelemetry spans whichever driver runs it (see `agent`'s
[`observability.md`](../../agent/docs/observability.md)). The harness's CLI installs the SDK the
same way the API does, with two differences:

- **Content is recorded.** The harness sets `record_content`, which production never does, so a
  case's spans hold the user message, the model's answer and the tool results. The worlds are
  synthetic by rule, so that's safe, and it's what makes a failed case readable.
- **The spans go to the `agent-evals` project**, set through
  `OTEL_RESOURCE_ATTRIBUTES=openinference.project.name=agent-evals`, apart from production runs.

**Export is optional.** The harness exports only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. The
free fake-model smoke test, the unit run and CI set nothing and need no Phoenix. A paid run on a
developer's machine sets the endpoint and the Phoenix API key to browse its transcripts. Each JSON
report records the trace ids of its cases, so a failed case in the report can be found in Phoenix.

Phoenix is a viewer here, not the record: pass rates, baselines and costs still come from our
reports and the catalogue's pricing.

## Results and baselines

- **Persisted by us.** pydantic-evals has no report save/load. Each invocation writes a **JSON
  report** with:
  - git SHA (marked `-dirty` for an uncommitted tree), dataset hash, persona, prompt hash, and
    the pydantic-evals version;
  - catalogue id, provider model and pricing version, repeats, concurrency;
  - ceiling, estimated and actual cost, and wall time;
  - the summary: per-suite, per-case and per-grader pass rates, with failed and errored counts;
  - every run: its grades with reasons, error, answers, tools called, model calls and cost.

  It's our own structure, not the serialized `EvaluationReport`, which would carry the raw
  event stream and Decimals that `asdict` doesn't encode. The judge model and rubric hash join it
  with PD-18, and the prompt hash is empty until PD-15. It also writes a **markdown summary** for
  people. Reports go to `services/agent-evals/reports/`, which is gitignored. A report is named
`<started_at>-<suite>-<model>`, to the second; a second run that starts in the same second gets
a `-2` suffix (the JSON file is created exclusively) rather than overwriting the first.
- **Baselines.** A committed baseline per suite records the expected pass rates for the current
  default model and prompt. A run compares its rates with the baseline: improved, regressed, or
  unchanged within noise. When comparing two runs side by side, `report.print(baseline=…)` gives
  the per-case diff. When a change *intends* to move a number, updating the baseline is part of
  that change and is reviewed like code.

## When it runs

- **Locally:** a thin CLI over the above:
  `agent-evals run --suite smoke --model anthropic:<model> [--repeats N] [--max-cost USD]`.
  It prints the two report paths. It reads no `.env`: the provider key comes from the
  environment it runs in. `agent-evals compare <report> <baseline>` comes with the baselines
  (PD-17).
- **CI:** the `smoke` suite on **manual dispatch or a PR label**, never automatically on every
  push. It costs money, needs provider keys as CI secrets, and its non-determinism would make it
  a flaky gate. The full `core` suite is run by hand, never on a schedule (see "Cost: kept low
  on purpose"). The fake-model harness
  smoke test (see "The tiers") is the exception: it's free and deterministic, and runs with the
  unit suite.
- **Never in pre-commit**, apart from that free smoke test. Real-model evals aren't part of
  `CLAUDE.md`'s "two-tier test gate", which stays deterministic.

## Tier 3, later: online evals

Once Pedro has real users, the run traces `agent` already sends to Phoenix (see its
"Observability" section) become the input:

- sample runs and score them with the same plain-function graders (grounding works on any trace
  with its tool results);
- let users flag bad answers;
- promote interesting traces to T2 cases.

**Promotion requires the user's consent and anonymization**: the real portfolio is replaced by a
synthetic world with the same shape. That's a policy to define then.

Production spans carry no content, so a grader that needs the answer or the tool results reads
them from `agent`'s `messages`, and the run's structure from Phoenix.

pydantic-evals' span-based evaluators could score OpenTelemetry spans directly, but they need the
Logfire SDK configured. Whether a plain OpenTelemetry setup feeds them isn't documented, and
wasn't tested. This tier is also what would justify a dedicated eval service.

## Open questions

- **Version-pin cadence.** pydantic-evals and `pydantic-ai-slim` release in lockstep, with an
  exact pin between them. Decide how often to upgrade, and treat an upgrade as an eval-affecting
  change: re-run the smoke suite against the baseline.
- **Grounding's arithmetic scope.** Which derived figures count as "traceable": sums and shares,
  yes, and anything model-estimated, no. Today none do (see "The code graders as built"). Widen it
  with the first real cases, each widening with a unit test.
- **Who labels the judge-calibration set**, and how large it needs to be before rubric scores
  can gate a change. Phoenix's annotation UI, on the `agent-evals` transcripts, is a candidate
  place to do the labelling.
