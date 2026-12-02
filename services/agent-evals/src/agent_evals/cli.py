"""The `agent-evals` command: `run` a suite, write its `baseline`, `compare` a run with it.

A real-model run costs money (.claude/rules/cost.md): it's started by hand, refused when its
estimate is over the ceiling, and stops starting cases once actual spend reaches it. The report
paths go to stdout; progress and errors go to stderr (`shared.logging_config`). A setup error is
one line on stderr and exit code 1, not a traceback.

No `.env` is read. The provider key comes from the environment the user runs this in.

`baseline` and `compare` read reports only: they're free and call no model.
"""

import argparse
import json
import sys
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
    `suites/`. A suite named twice runs once."""
    paths: list[Path] = []
    for suite in suites:
        expanded = sorted(SUITES_DIR.glob("*.yaml")) if suite == "all" else [_suite_path(suite)]
        paths.extend(p for p in expanded if p not in paths)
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
    from agent_evals.evaluators import load_suite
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
        unknown = sorted({c.inputs.world for c in dataset.cases} - set(WORLDS))
        if unknown:
            print(
                f"agent-evals run: suite {suite_path}: no world named {', '.join(unknown)}",
                file=sys.stderr,
            )
            return 1
        datasets.append(dataset)
    names = [d.name for d in datasets]
    if len(set(names)) != len(names):
        print(
            f"agent-evals run: two suite files share a name ({', '.join(names)}); a run's "
            "reports are named after their suites",
            file=sys.stderr,
        )
        return 1
    try:
        entry = catalogue.load_catalogue(catalogue.DEFAULT_CATALOGUE_PATH).get(args.model)
    except catalogue.UnknownModel:
        print(f"agent-evals run: no model {args.model!r} in the catalogue", file=sys.stderr)
        return 1
    except catalogue.CatalogueError as exc:
        print(f"agent-evals run: the model catalogue is invalid: {exc}", file=sys.stderr)
        return 1

    spec = build_spec()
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

    # One client for the whole run: the adapter holds no per-conversation state.
    model = build_chat_model(entry)

    async def run():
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
        )

    try:
        result = anyio.run(run)
    except OverCeiling as exc:
        print(f"agent-evals run: {exc}", file=sys.stderr)
        return 1
    except UnknownWorld as exc:
        print(f"agent-evals run: {exc.args[0]}", file=sys.stderr)
        return 1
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
    return 0


def _read_json(path: Path, what: str) -> dict | None:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        print(f"agent-evals: no {what} at {path}", file=sys.stderr)
    except json.JSONDecodeError as exc:
        print(f"agent-evals: {what} {path} isn't JSON: {exc}", file=sys.stderr)
    return None


def _baseline(args: argparse.Namespace) -> int:
    from agent_evals.baseline import write_baseline

    report = _read_json(args.report, "report")
    if report is None:
        return 1
    print(write_baseline(report, args.out))
    return 0


def _compare(args: argparse.Namespace) -> int:
    from agent_evals.baseline import compare, render_comparison

    report = _read_json(args.report, "report")
    if report is None:
        return 1
    baseline_path = args.baseline or BASELINES_DIR / f"{report['metadata']['suite']}.json"
    baseline = _read_json(baseline_path, "baseline")
    if baseline is None:
        return 1
    comparison = compare(report, baseline)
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
        required=True,
        action="append",
        help="a suite name in suites/, a suite file, or `all`; repeat it to run several suites "
        "as one run, sharing one cost ceiling and one reports directory",
    )
    run.add_argument("--model", required=True, help="a catalogue id, e.g. anthropic:<model>")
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

    baseline = subparsers.add_parser(
        "baseline", help="Write a run's report as its suite's baseline. Free: reads files only."
    )
    baseline.add_argument("report", type=Path, help="a run's JSON report")
    baseline.add_argument(
        "--out", type=Path, default=BASELINES_DIR, help=f"directory (default: {BASELINES_DIR})"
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
