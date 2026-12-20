"""The `agent-evals` command: `run` a suite, write its `baseline`, `compare` a run with it,
`calibrate` the voice judge against its human labels, `calibrate-pairwise` the pairwise voice
judge against its labelled pairs, and compare the voice of two run reports with `pairwise`.

A real-model run costs money (.claude/rules/cost.md): it's started by hand, refused when its
estimate is over the ceiling, and stops starting cases once actual spend reaches it. The report
paths go to stdout; progress and errors go to stderr (`shared.logging_config`). A setup error is
one line on stderr and exit code 1, not a traceback. So is a run where every case errored, after
its report paths: nothing was graded, so it mustn't look like a run that worked.

No `.env` is read. Ordinary runs use provider and OTLP settings from the environment.
Phoenix mode uses a dedicated local settings file and saves a bundle for `publish`.

`baseline` and `compare` read reports only: they're free and call no model. `calibrate` calls the
judge model, so it's paid like `run`, under the same kind of ceiling, and so are
`calibrate-pairwise` and `pairwise`.
"""

import argparse
import json
import os
import shlex
import sys
from contextlib import AsyncExitStack, nullcontext
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path

import anyio
from agent_evals import personas
from agent_evals.cost import DEFAULT_MAX_COST_USD

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
SUITES_DIR = PACKAGE_ROOT / "suites"
REPORTS_DIR = PACKAGE_ROOT / "reports"
BASELINES_DIR = PACKAGE_ROOT / "baselines"


def _suite_path(suite: str) -> Path:
    """A suite by name (`suites/<name>.yaml`), or a path to a suite file."""
    path = Path(suite)
    if path.suffix in (".yaml", ".yml", ".json"):
        return path
    return SUITES_DIR / f"{suite}.yaml"


def _suite_paths(suites: list[str]) -> list[Path]:
    """Each `--suite`, in the order given: a name, a file, or `all` for every suite in
    `suites/`. A suite named twice runs once, however each time spells its file."""
    paths: list[Path] = []
    seen: set[Path] = set()
    for suite in suites:
        expanded = sorted(SUITES_DIR.glob("*.yaml")) if suite == "all" else [_suite_path(suite)]
        for path in expanded:
            if path.resolve() not in seen:
                seen.add(path.resolve())
                paths.append(path)
    return paths


def _run(args: argparse.Namespace) -> int:
    build_spec = personas.PERSONAS.get(args.persona)
    if build_spec is None:
        print(
            f"agent-evals run: no persona named {args.persona!r} is registered in "
            "agent_evals.personas",
            file=sys.stderr,
        )
        return 1

    import yaml
    from agent.models import catalogue
    from agent.models.adapters import build_chat_model
    from agent.observability.tracing import otlp_provider
    from agent_evals.evaluators import load_suite
    from agent_evals.report import colliding_suites
    from agent_evals.runner import OverCeiling, run_suites
    from agent_evals.worlds import WORLDS, UnknownWorld
    from shared.logging_config import configure_logging

    configure_logging()
    # Every suite is read and checked before anything runs: one bad file stops the whole run.
    datasets = []
    for suite_path in _suite_paths(args.suite):
        try:
            dataset = load_suite(suite_path)
        except FileNotFoundError as exc:
            print(f"agent-evals run: {exc}", file=sys.stderr)
            return 1
        except (ValueError, yaml.YAMLError) as exc:
            # A pydantic ValidationError is a ValueError: a case that doesn't fit the case model.
            reason = " ".join(str(exc).split())
            print(f"agent-evals run: suite {suite_path} is invalid: {reason}", file=sys.stderr)
            return 1
        unknown = sorted({w for c in dataset.cases for w in c.inputs.worlds} - set(WORLDS))
        if unknown:
            print(
                f"agent-evals run: suite {suite_path}: no world named {', '.join(unknown)}",
                file=sys.stderr,
            )
            return 1
        datasets.append(dataset)
    names = [d.name for d in datasets]
    colliding = colliding_suites(names)
    if colliding:
        print(
            "agent-evals run: suites whose report files would share a name "
            f"({', '.join(repr(n) for n in colliding)}); a run's reports are named after their "
            "suites",
            file=sys.stderr,
        )
        return 1
    spec = build_spec()
    if args.model is None:
        args.model = spec.model_policy.models[0]
    try:
        entry = catalogue.load_catalogue(catalogue.DEFAULT_CATALOGUE_PATH).get(args.model)
    except catalogue.UnknownModel:
        print(f"agent-evals run: no model {args.model!r} in the catalogue", file=sys.stderr)
        return 1
    except catalogue.CatalogueError as exc:
        print(f"agent-evals run: the model catalogue is invalid: {exc}", file=sys.stderr)
        return 1

    listed = spec.model_policy.models
    if listed and entry.id not in listed and not args.off_policy_model:
        # Refused here, before any model is built: the runner would refuse every case anyway.
        print(
            f"agent-evals run: {entry.id} is not in {spec.name}'s model policy "
            f"({', '.join(listed)}); pass --off-policy-model to evaluate {spec.name} on it "
            "anyway, recorded as off policy",
            file=sys.stderr,
        )
        return 1

    # A suite that names the judge needs the judge's catalogue entry and a passing calibration,
    # both checked before any model is built.
    from agent_evals import calibration
    from agent_evals.calibration import CalibrationError, Uncalibrated
    from agent_evals.evaluators import VoiceJudge
    from agent_evals.judge import JudgeConfig
    from agent_evals.rubrics import RubricError
    from agent_evals.runner import judge_for

    judge_models = sorted(
        {e.model for d in datasets for e in d.evaluators if isinstance(e, VoiceJudge)}
    )
    judge = None
    if len(judge_models) > 1:
        print(
            f"agent-evals run: the suites name different judges ({', '.join(judge_models)}); "
            "run them separately",
            file=sys.stderr,
        )
        return 1
    if judge_models:
        try:
            judge_entry = catalogue.load_catalogue(catalogue.DEFAULT_CATALOGUE_PATH).get(
                judge_models[0]
            )
        except catalogue.UnknownModel:
            print(
                f"agent-evals run: no judge model {judge_models[0]!r} in the catalogue",
                file=sys.stderr,
            )
            return 1
        judge = JudgeConfig.for_ref(judge_entry.model_ref)
    calibration_dir = calibration.CALIBRATION_DIR
    try:
        for dataset in datasets:
            judge_for(dataset, judge, calibration_dir)
    except (Uncalibrated, CalibrationError, RubricError, ValueError) as exc:
        print(f"agent-evals run: {exc}", file=sys.stderr)
        return 1

    from agent_evals.phoenix import (
        Capture,
        PhoenixError,
        Publisher,
        Settings,
        phoenix_client,
    )

    settings = None
    capture = None
    if args.phoenix:
        try:
            settings = Settings.load(
                running=True, provider=entry.adapter, anthropic_judge=judge is not None
            )
            with phoenix_client(settings) as client:
                Publisher(settings, client).check()
        except PhoenixError as exc:
            print(f"agent-evals run: {exc}", file=sys.stderr)
            return 1
        capture = Capture(settings)
    else:
        if entry.adapter == "openai" and not os.getenv("OPENAI_API_KEY", "").strip():
            print("agent-evals run: set OPENAI_API_KEY to run OpenAI models", file=sys.stderr)
            return 1
        if (entry.adapter == "anthropic" or judge is not None) and not any(
            os.getenv(name, "").strip() for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
        ):
            print(
                "agent-evals run: set ANTHROPIC_API_KEY to run Anthropic models or the voice judge",
                file=sys.stderr,
            )
            return 1

    async def evaluate():
        if settings is None:
            return await run(build_chat_model(entry), judge)

        from anthropic import AsyncAnthropic
        from openai import AsyncOpenAI
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        async with AsyncExitStack() as stack:
            anthropic_client = None
            if entry.adapter == "anthropic" or judge is not None:
                anthropic_client = await stack.enter_async_context(
                    AsyncAnthropic(
                        api_key=settings.anthropic_key,
                        base_url="https://api.anthropic.com",
                        max_retries=0,
                    )
                )
            if entry.adapter == "openai":
                client = await stack.enter_async_context(
                    AsyncOpenAI(
                        api_key=settings.openai_key,
                        base_url="https://api.openai.com/v1",
                        max_retries=0,
                    )
                )
            else:
                client = anthropic_client
            configured_judge = judge
            if judge is not None:
                configured_judge = replace(
                    judge,
                    model=AnthropicModel(
                        judge.model_ref.model_name,
                        provider=AnthropicProvider(anthropic_client=anthropic_client),
                    ),
                )
            return await run(build_chat_model(entry, client=client), configured_judge)

    traces = capture.provider if capture is not None else otlp_provider("agent-evals")
    print(
        (
            "agent-evals run: saving synthetic traces for Phoenix"
            if capture is not None
            else _tracing_line(traces is not None)
        ),
        file=sys.stderr,
    )

    async def run(model, configured_judge):
        return await run_suites(
            datasets,
            spec=spec,
            off_policy_model=args.off_policy_model,
            model_factory=lambda _inputs: model,
            model_ref=entry.model_ref,
            out_dir=args.out,
            repeats=args.repeats,
            max_cost_usd=args.max_cost,
            max_concurrency=args.max_concurrency,
            judge=configured_judge,
            calibration_dir=calibration_dir,
            tracer=None if traces is None else traces.get_tracer("agent.runtime"),
            capture=capture,
        )

    try:
        with capture.redacted_logs() if capture is not None else nullcontext():
            result = anyio.run(evaluate)
        if capture is not None and result.run_dir is not None:
            try:
                capture.save(result)
            except OSError:
                print(
                    f"agent-evals run: could not save traces. Reports: {result.run_dir}",
                    file=sys.stderr,
                )
                return 1
    except OverCeiling as exc:
        print(f"agent-evals run: {exc}", file=sys.stderr)
        return 1
    except UnknownWorld as exc:
        print(f"agent-evals run: {exc.args[0]}", file=sys.stderr)
        return 1
    finally:
        if traces is not None:
            traces.shutdown()
    if result.run_dir is None:
        print(f"agent-evals run: no cases in {', '.join(names)}; nothing run")
        return 0
    # The run's directory first, then its summary and each suite's reports.
    print(result.run_dir)
    print(result.summary_path)
    for suite in result.suites:
        if suite.json_path is not None:
            print(suite.json_path)
            print(suite.markdown_path)
    code = 0
    runs = sum(suite.summary.runs for suite in result.suites)
    if runs and runs == sum(suite.summary.errored for suite in result.suites):
        print(
            "agent-evals run: every case errored, so nothing was graded; the reasons are in "
            f"{result.summary_path.parent}",
            file=sys.stderr,
        )
        code = 1
    if settings is not None:
        return max(code, _publish_run(result.run_dir, settings))
    return code


def _publish_run(directory, settings=None) -> int:
    import httpx
    from agent_evals.phoenix import PhoenixError, Settings, publish_saved
    from google.protobuf.message import DecodeError

    try:
        publish_saved(directory, settings or Settings.load(running=False))
    except (PhoenixError, ValueError, KeyError, TypeError, DecodeError, httpx.InvalidURL) as exc:
        reason = str(exc) if isinstance(exc, PhoenixError) else "Invalid bundle or Phoenix response"
        retry = shlex.quote(str(directory))
        print(
            f"agent-evals publish: {reason}. Reports: {directory}\n"
            f"Retry: uv run --extra evals agent-evals publish {retry}",
            file=sys.stderr,
        )
        return 1
    return 0


def _publish(args: argparse.Namespace) -> int:
    from shared.logging_config import configure_logging

    configure_logging()
    return _publish_run(args.run_dir)


def _tracing_line(exporting: bool) -> str:
    """Where this run's spans go. No dotenv file is read, so a key set only in
    services/agent's one never reaches this process: say so rather than lose every span to a 401.
    Names the endpoint, never the headers, which hold the key."""
    if not exporting:
        return "agent-evals run: tracing off (no OTEL_EXPORTER_OTLP_ENDPOINT, or OTEL_SDK_DISABLED)"
    endpoint = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.getenv(
        "OTEL_EXPORTER_OTLP_ENDPOINT"
    )
    line = f"agent-evals run: tracing to {endpoint}, project agent-evals"
    if not (
        os.getenv("OTEL_EXPORTER_OTLP_HEADERS") or os.getenv("OTEL_EXPORTER_OTLP_TRACES_HEADERS")
    ):
        line += (
            "; no OTEL_EXPORTER_OTLP_HEADERS in this shell, so a Phoenix with auth on refuses "
            "every span"
        )
    return line


def _calibrate(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from agent.models import catalogue
    from agent_evals import calibration
    from agent_evals.cost import CostGuard
    from agent_evals.judge import Judge, JudgeConfig, estimate_call_cost
    from agent_evals.rubrics import RubricError, load_rubric
    from shared.logging_config import configure_logging

    configure_logging()
    root = calibration.CALIBRATION_DIR
    name, _, version = args.rubric.partition("/v")
    try:
        rubric = load_rubric(name, int(version) if version.isdigit() else 0)
        cal_set = calibration.load_set(rubric, root=root)
    except (RubricError, calibration.CalibrationError) as exc:
        print(f"agent-evals calibrate: {exc}", file=sys.stderr)
        return 1
    try:
        entry = catalogue.load_catalogue(catalogue.DEFAULT_CATALOGUE_PATH).get(args.judge)
    except catalogue.UnknownModel:
        print(f"agent-evals calibrate: no model {args.judge!r} in the catalogue", file=sys.stderr)
        return 1

    dimensions = {d.slug: d for d in rubric.dimensions}
    estimate = args.repeats * sum(
        (
            estimate_call_cost(
                rubric, dimensions[i.dimension], i.message, i.reply, model_ref=entry.model_ref
            )
            for i in cal_set.items
        ),
        Decimal(0),
    )
    if estimate > args.max_cost:
        print(
            f"agent-evals calibrate: estimated cost ${estimate:.4f} is over the ${args.max_cost} "
            "ceiling; raise it for this run with --max-cost",
            file=sys.stderr,
        )
        return 1

    judge = Judge(rubric, JudgeConfig.for_ref(entry.model_ref), guard=CostGuard(args.max_cost))
    started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = anyio.run(
        lambda: calibration.calibrate(
            judge, cal_set, repeats=args.repeats, started_at=started_at, estimate_usd=estimate
        )
    )
    path = calibration.write_record(record, root=root)

    def pct(agreement):
        rate = agreement.rate
        return "n/a" if rate is None else f"{rate:.0%} ({agreement.agreed}/{agreement.total})"

    print(path)
    print(f"held-out agreement: {pct(record.held_out)}")
    for slug, agreement in record.held_out_by_dimension.items():
        print(f"  {slug}: {pct(agreement)}")
    print(f"rubric examples (not gating): {pct(record.rubric_examples)}")
    print(f"cost: ${record.cost_usd:.4f}")
    if not record.passed:
        print(
            f"agent-evals calibrate: {args.judge} agreed below the threshold "
            f"({calibration.THRESHOLD_OVERALL:.0%} overall, "
            f"{calibration.THRESHOLD_DIMENSION:.0%} per dimension); its verdicts gate nothing. "
            f"The disagreements are in {path}",
            file=sys.stderr,
        )
        return 1
    print(f"passed: {args.judge} may grade {rubric.ref}")
    return 0


def _pairwise_setup(args: argparse.Namespace, command: str):
    """The voice rubric, the pairwise preamble and the judge's catalogue entry, or None after
    saying why on stderr."""
    from agent.models import catalogue
    from agent_evals.pairwise import load_preamble
    from agent_evals.rubrics import RubricError, load_rubric

    try:
        rubric, preamble = load_rubric("voice", 1), load_preamble(1)
    except RubricError as exc:
        print(f"agent-evals {command}: {exc}", file=sys.stderr)
        return None
    try:
        entry = catalogue.load_catalogue(catalogue.DEFAULT_CATALOGUE_PATH).get(args.judge)
    except catalogue.UnknownModel:
        print(f"agent-evals {command}: no model {args.judge!r} in the catalogue", file=sys.stderr)
        return None
    return rubric, preamble, entry


def _calibrate_pairwise(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from agent_evals import calibration, pairwise_calibration
    from agent_evals.cost import CostGuard
    from agent_evals.judge import JudgeConfig
    from agent_evals.pairwise import PairwiseJudge
    from shared.logging_config import configure_logging

    configure_logging()
    setup = _pairwise_setup(args, "calibrate-pairwise")
    if setup is None:
        return 1
    rubric, preamble, entry = setup
    root = calibration.CALIBRATION_DIR
    try:
        pair_set = pairwise_calibration.load_pair_set(rubric, preamble, root=root)
    except pairwise_calibration.PairCalibrationError as exc:
        print(f"agent-evals calibrate-pairwise: {exc}", file=sys.stderr)
        return 1
    estimate = pairwise_calibration.estimate_pair_set_cost(
        pair_set, rubric, preamble, entry.model_ref, repeats=args.repeats
    )
    if estimate > args.max_cost:
        print(
            f"agent-evals calibrate-pairwise: estimated cost ${estimate:.4f} is over the "
            f"${args.max_cost} ceiling; raise it for this run with --max-cost",
            file=sys.stderr,
        )
        return 1

    judge = PairwiseJudge(
        rubric, preamble, JudgeConfig.for_ref(entry.model_ref), guard=CostGuard(args.max_cost)
    )
    started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = anyio.run(
        lambda: pairwise_calibration.calibrate_pairwise(
            judge, pair_set, repeats=args.repeats, started_at=started_at, estimate_usd=estimate
        )
    )
    path = pairwise_calibration.write_pair_record(record, root=root)
    agreement = record.agreement
    rate = "n/a" if agreement.rate is None else f"{agreement.rate:.0%}"
    print(path)
    print(f"agreement: {rate} ({agreement.agreed}/{agreement.total})")
    print(f"flipped with the order: {record.flipped} of {agreement.total}")
    print(f"cost: ${record.cost_usd:.4f}")
    if not record.passed:
        print(
            f"agent-evals calibrate-pairwise: {args.judge} agreed below the threshold "
            f"({pairwise_calibration.THRESHOLD:.0%}); its comparisons count for nothing. "
            f"The disagreements are in {path}",
            file=sys.stderr,
        )
        return 1
    print(f"passed: {args.judge} may compare replies on {rubric.ref}")
    return 0


def _pairwise(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from agent_evals import calibration, pairwise_calibration
    from agent_evals.judge import JudgeConfig
    from agent_evals.pairwise_report import ReportMismatch, compare_reports
    from agent_evals.runner import OverCeiling
    from shared.logging_config import configure_logging

    configure_logging()
    reports = [_read_report(path, "report") for path in (args.report_a, args.report_b)]
    if any(r is None for r in reports):
        return 1
    for path, document in zip((args.report_a, args.report_b), reports):
        if not isinstance(document.get("runs"), list):
            print(f"agent-evals pairwise: {path} has no runs to compare", file=sys.stderr)
            return 1
    setup = _pairwise_setup(args, "pairwise")
    if setup is None:
        return 1
    rubric, preamble, entry = setup
    try:
        record = pairwise_calibration.require_pairwise_calibrated(
            rubric, preamble, args.judge, root=calibration.CALIBRATION_DIR
        )
    except (calibration.Uncalibrated, pairwise_calibration.PairCalibrationError) as exc:
        print(f"agent-evals pairwise: {exc}", file=sys.stderr)
        return 1

    started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        result = anyio.run(
            lambda: compare_reports(
                reports[0],
                reports[1],
                labels=(str(args.report_a), str(args.report_b)),
                rubric=rubric,
                preamble=preamble,
                judge_config=JudgeConfig.for_ref(entry.model_ref),
                calibration_agreement=record.agreement.rate,
                max_cost_usd=args.max_cost,
                out_dir=args.out,
                started_at=started_at,
            )
        )
    except (ReportMismatch, OverCeiling) as exc:
        print(f"agent-evals pairwise: {exc}", file=sys.stderr)
        return 1
    overall = result.overall
    for warning in result.warnings:
        print(f"agent-evals pairwise: warning: {warning}", file=sys.stderr)
    print(result.run_dir)
    print(result.markdown_path)
    print(result.json_path)
    print(
        f"A wins {overall.a}, tie {overall.tie}, B wins {overall.b} of {overall.units} units "
        f"({overall.flipped} flipped with the order, {overall.skipped} skipped)"
    )
    print(f"cost: ${result.cost_usd:.4f} (estimated ${result.estimated_cost_usd:.4f})")
    return 0


def _read_json(path: Path, what: str) -> dict | None:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        print(f"agent-evals: no {what} at {path}", file=sys.stderr)
    except json.JSONDecodeError as exc:
        print(f"agent-evals: {what} {path} isn't JSON: {exc}", file=sys.stderr)
    return None


def _shape_error(document: object) -> str | None:
    """Why `document` isn't a run report or a baseline, or None if it has what `baseline` and
    `compare` read: the suite's name and the summary's counts."""
    if not isinstance(document, dict):
        return "it isn't a JSON object"
    metadata, summary = document.get("metadata"), document.get("summary")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("suite"), str):
        return "it has no metadata.suite"
    if not isinstance(summary, dict):
        return "it has no summary"
    missing = [
        key
        for key, kind in (("passed", int), ("failed", int), ("graders", dict), ("cases", list))
        if not isinstance(summary.get(key), kind)
    ]
    if missing:
        return f"its summary has no {', '.join(missing)}"
    return None


def _read_report(path: Path, what: str) -> dict | None:
    document = _read_json(path, what)
    if document is None:
        return None
    reason = _shape_error(document)
    if reason is not None:
        print(f"agent-evals: {path} isn't a run {what}: {reason}", file=sys.stderr)
        return None
    return document


def _baseline(args: argparse.Namespace) -> int:
    from agent_evals.baseline import write_baseline

    report = _read_report(args.report, "report")
    if report is None:
        return 1
    if report["metadata"].get("off_policy_model") and not args.off_policy_model:
        # Baselines are for the model the persona ships on; another model's rates would pass for
        # the persona's in every later compare.
        print(
            f"agent-evals baseline: {args.report} is a run off policy, on a model the persona "
            "doesn't ship on; pass --off-policy-model to write it anyway",
            file=sys.stderr,
        )
        return 1
    print(write_baseline(report, args.out))
    return 0


def _compare(args: argparse.Namespace) -> int:
    from agent_evals.baseline import compare, render_comparison

    report = _read_report(args.report, "report")
    if report is None:
        return 1
    baseline_path = args.baseline or BASELINES_DIR / f"{report['metadata']['suite']}.json"
    baseline = _read_report(baseline_path, "baseline")
    if baseline is None:
        return 1
    try:
        comparison = compare(report, baseline)
    except (KeyError, TypeError, ZeroDivisionError) as exc:
        # A case or grader entry deeper than the shape check looks.
        print(
            f"agent-evals compare: {args.report} or {baseline_path} has a malformed summary "
            f"entry ({type(exc).__name__}: {exc})",
            file=sys.stderr,
        )
        return 1
    print(render_comparison(comparison), end="")
    return 1 if comparison.regressed else 0


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _usd(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("must be an amount in USD, e.g. 1.50") from None
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError("must be a positive amount in USD")
    return amount


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-evals")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser(
        "run",
        help="Run suites on one model. Costs money on a cloud model: start it by hand only.",
    )
    run.add_argument(
        "--suite",
        action="append",
        help="a suite name in suites/, a suite file, or `all`; repeat it to run several suites "
        "as one run, sharing one cost ceiling and one reports directory",
    )
    run.add_argument("--phoenix", action="store_true", help="save and publish a Phoenix experiment")
    run.add_argument("--model", help="a catalogue id, e.g. anthropic:<model>")
    run.add_argument("--persona", default="pedro", help="the persona to evaluate (default: pedro)")
    run.add_argument(
        "--off-policy-model",
        action="store_true",
        help="run the persona on a model its policy doesn't list; reports and baselines say so",
    )
    run.add_argument("--repeats", type=_positive_int, default=1, help="runs per case (default: 1)")
    run.add_argument(
        "--max-cost",
        type=_usd,
        default=DEFAULT_MAX_COST_USD,
        help=f"the run's cost ceiling in USD (default: {DEFAULT_MAX_COST_USD})",
    )
    run.add_argument(
        "--max-concurrency",
        type=_positive_int,
        default=1,
        help="cases run at once (default: 1)",
    )
    run.add_argument(
        "--out", type=Path, default=REPORTS_DIR, help=f"reports directory (default: {REPORTS_DIR})"
    )
    run.set_defaults(handler=_run)

    publish = subparsers.add_parser("publish", help="Upload or resume a saved Phoenix run")
    publish.add_argument("run_dir", type=Path)
    publish.set_defaults(handler=_publish)

    baseline = subparsers.add_parser(
        "baseline", help="Write a run's report as its suite's baseline. Free: reads files only."
    )
    baseline.add_argument("report", type=Path, help="a run's JSON report")
    baseline.add_argument(
        "--out", type=Path, default=BASELINES_DIR, help=f"directory (default: {BASELINES_DIR})"
    )
    baseline.add_argument(
        "--off-policy-model",
        action="store_true",
        help="write it even though the run was on a model outside the persona's policy",
    )
    baseline.set_defaults(handler=_baseline)

    compare = subparsers.add_parser(
        "compare",
        help="Compare a run's report with its suite's baseline; exits 1 if a rate regressed.",
    )
    compare.add_argument("report", type=Path, help="a run's JSON report")
    compare.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help=f"the baseline file (default: {BASELINES_DIR}/<suite>.json)",
    )
    compare.set_defaults(handler=_compare)

    from agent_evals.judge import JUDGE_MODEL

    calibrate = subparsers.add_parser(
        "calibrate",
        help="Run the judge over its rubric's human-labelled calibration set and record how "
        "often it agrees. Paid: calls the judge model.",
    )
    calibrate.add_argument(
        "--rubric", default="voice/v1", help="the rubric, as <name>/v<N> (default: voice/v1)"
    )
    calibrate.add_argument(
        "--judge", default=JUDGE_MODEL, help=f"the judge's catalogue id (default: {JUDGE_MODEL})"
    )
    calibrate.add_argument(
        "--repeats",
        type=_positive_int,
        default=3,
        help="times each item is judged; the judge isn't deterministic (default: 3)",
    )
    calibrate.add_argument(
        "--max-cost",
        type=_usd,
        default=DEFAULT_MAX_COST_USD,
        help=f"the cost ceiling in USD (default: {DEFAULT_MAX_COST_USD})",
    )
    calibrate.set_defaults(handler=_calibrate)

    calibrate_pairwise = subparsers.add_parser(
        "calibrate-pairwise",
        help="Run the pairwise voice judge over its human-labelled pairs, in both orders, and "
        "record how often it agrees. Paid: calls the judge model.",
    )
    calibrate_pairwise.add_argument(
        "--judge", default=JUDGE_MODEL, help=f"the judge's catalogue id (default: {JUDGE_MODEL})"
    )
    calibrate_pairwise.add_argument(
        "--repeats",
        type=_positive_int,
        default=3,
        help="times each pair is judged; the judge isn't deterministic (default: 3)",
    )
    calibrate_pairwise.add_argument(
        "--max-cost",
        type=_usd,
        default=DEFAULT_MAX_COST_USD,
        help=f"the cost ceiling in USD (default: {DEFAULT_MAX_COST_USD})",
    )
    calibrate_pairwise.set_defaults(handler=_calibrate_pairwise)

    pairwise = subparsers.add_parser(
        "pairwise",
        help="Compare the voice of two run reports of one suite, pair by pair, with the "
        "calibrated pairwise judge. Paid: calls the judge model; start it by hand only.",
    )
    pairwise.add_argument("report_a", type=Path, help="side A's JSON report, e.g. voice.json")
    pairwise.add_argument("report_b", type=Path, help="side B's JSON report, of the same suite")
    pairwise.add_argument(
        "--judge", default=JUDGE_MODEL, help=f"the judge's catalogue id (default: {JUDGE_MODEL})"
    )
    pairwise.add_argument(
        "--max-cost",
        type=_usd,
        default=DEFAULT_MAX_COST_USD,
        help=f"the cost ceiling in USD (default: {DEFAULT_MAX_COST_USD})",
    )
    pairwise.add_argument(
        "--out", type=Path, default=REPORTS_DIR, help=f"reports directory (default: {REPORTS_DIR})"
    )
    pairwise.set_defaults(handler=_pairwise)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        if args.phoenix:
            if args.persona != "pedro":
                parser.error("run --phoenix supports the pedro persona")
            args.suite = args.suite or ["smoke"]
        elif args.suite is None or args.model is None:
            parser.error("run requires --suite and --model unless --phoenix is given")
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
