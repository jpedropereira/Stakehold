# AGENTS.md (agent-evals)

Follow the task-based rule guide in the repository root `AGENTS.md`. If it is missing from
the session, locate the checkout root with `git rev-parse --show-toplevel` and read it before
working.

The `agent_evals` package is the offline eval harness for the agents in `agent`, Pedro first. It
answers questions unit tests can't: is this prompt change better or worse, is this local model good
enough, did a model upgrade regress grounding. Built: the synthetic worlds, the task over
`AgentRunner`, the code graders, the cost guard, the reports, the CLI (`run`, `baseline`,
`compare`), Pedro as the persona, five suites in `suites/`, and their committed baselines in
`baselines/` (PD-16 to PD-18). The voice judge (PD-18): rubric `rubrics/voice/v1.md`, the judge
over pydantic-ai, the calibration set in `calibration/`, `agent-evals calibrate`, and the
`voice` suite. Its committed baseline froze that rubric: write `v2.md`, don't edit `v1.md`. The
pairwise voice judge (PD-29): preamble `rubrics/pairwise/v1.md`, its labelled pairs in
`calibration/pairwise/`, and `agent-evals calibrate-pairwise` and `pairwise`, which compares the
voice of two existing run reports. The CI workflow (PD-19): `.github/workflows/evals.yml` runs
`smoke` on a PR labelled `run-evals` or by hand, held to its triggers and ceiling by
`tests/unit/test_ci_workflow.py`. Read
[`docs/architecture.md`](docs/architecture.md) before changing anything structural, and update it
in the same change (root `.claude/rules/architecture.md`).

## What it is, and what it isn't

- A library, not a service: no API, no database, no container, no schema.
- Built on pydantic-evals, which provides cases, datasets, repeats, judges and reports. This
  package owns only what's specific to Stakehold: the synthetic worlds and the fake
  `PortfolioClient`, the graders, the model × prompt matrix, the cost guard, baselines and the CLI.
- Kept out of service images: it's the root `evals` extra, not a root dependency, and
  `tests/unit/test_packaging.py` fails if a plain `uv sync --frozen` could reach it (see
  "Packaging" in the architecture doc).

## Dependency direction

`agent_evals` imports `agent`: its `AgentRunner`, event types, `ChatModel` port and catalogue,
`PortfolioClient` Protocol and persona specs. `agent` never imports `agent_evals`, and a test in
`agent` enforces it. If the harness needs something `agent` doesn't expose, make it public API in
`agent`; don't reach into its internals.

## How it runs

The task function drives `agent`'s own `AgentRunner` in process, with the fake `PortfolioClient`
serving a synthetic world and a real `ChatModel` from the catalogue. No HTTP, no running services.
A case reports a pass rate over N repeats, never a single pass or fail. An errored case (provider
outage, harness bug) is reported apart from a failed one.

## Evals are not tests

- **Tests (free, deterministic):** the runner logic and adapter conformance live in `agent`'s unit
  tests (T0/T1). The one eval-side test is the harness smoke test, which runs a suite with the
  scripted fake model and checks the wiring at no cost. It runs with the normal unit suite.
- **Evals (paid, statistical, T2):** real models on synthetic cases. Started by hand only, never in
  pre-commit, pre-push or on a schedule; in CI only on manual dispatch or a PR label. See
  `.claude/rules/cost.md`.

Anything that can be checked deterministically belongs in a test or a code grader, not a judge.
A judge gates nothing until `require_calibrated` finds a passing record for its rubric, set and
model. Never write or edit a calibration label or rationale yourself: they are the human side of the
agreement. Draft unlabelled items (`label: null`) and let the user label them.

```bash
uv run pytest services/agent-evals                 # free: unit tests and the fake-model smoke test
```

The paid commands are `agent-evals run --suite <name or file> --model <catalogue id>`,
`agent-evals calibrate`, `agent-evals calibrate-pairwise` and `agent-evals pairwise`. Don't run them yourself: say which suite and model, and the estimated
cost, and let the user start it. How a person runs them and reads the reports is in
[`README.md`](README.md); keep that file current when the CLI, the suites or the graders change. `agent-evals baseline` and `agent-evals compare`
read reports only and are free to run.

Pedro defaults to `anthropic:claude-haiku-5-5`. His model policy also lists Sonnet 5.5
and Opus 5.5, plus GPT-6 Luna, GPT-6.1 Terra and GPT-6.2 Sol. `run` refuses models outside
the policy unless given `--off-policy-model`.
Keep the committed baselines on Haiku, and use the Sonnet and Opus reports for comparisons. A suite's cases are held to `tests/unit/test_suites.py`: each read
tool needs a case that requires it and one where it fails, and the injection suite one case per
untrusted source the harness can reach. A new tool or data source extends those, per `agent`'s
`evals-required.md`.

Worlds live in `src/agent_evals/worlds/`. A new one is built with `_shapes.py`'s helpers, and
`tests/unit/test_worlds.py` validates it against `portfolio`'s own response models. A world that
fails there would have drifted from the real API.

## Results

A run's reports (`summary.md`, and each suite's JSON and markdown) go to one directory,
`reports/<time>-<model>/`, which is gitignored. A run with `OTEL_EXPORTER_OTLP_ENDPOINT` set sends its spans,
with their synthetic content, to `agent`'s self-hosted Phoenix under the `agent-evals` project,
for reading transcripts. That's optional: the smoke test and CI never need Phoenix, and Phoenix
is never the record of a result. Baselines are committed, one per suite, in `baselines/`, written
from a report with `agent-evals baseline`. A change that intends to move a number updates the
baseline in the same change.

## Rules

For eval data and fixtures, read [Synthetic data only](.claude/rules/synthetic-data-only.md).
Before running or changing eval execution, read [Cost](.claude/rules/cost.md).
