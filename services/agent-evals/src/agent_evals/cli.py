"""The `agent-evals` command: `agent-evals run`.

A real-model run costs money (.claude/rules/cost.md): it's started by hand, refused when its
estimate is over the ceiling, and stops starting cases once actual spend reaches it. The report
paths go to stdout; progress and errors go to stderr (`shared.logging_config`). A setup error is
one line on stderr and exit code 1, not a traceback.

No `.env` is read. The provider key comes from the environment the user runs this in.
"""

import argparse
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import anyio
from agent_evals import personas
from agent_evals.cost import DEFAULT_MAX_COST_USD

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
SUITES_DIR = PACKAGE_ROOT / "suites"
REPORTS_DIR = PACKAGE_ROOT / "reports"


def _suite_path(suite: str) -> Path:
    """A suite by name (`suites/<name>.yaml`), or a path to a suite file."""
    path = Path(suite)
    if path.suffix in (".yaml", ".yml", ".json"):
        return path
    return SUITES_DIR / f"{suite}.yaml"


def _run(args: argparse.Namespace) -> int:
    build_spec = personas.PERSONAS.get(args.persona)
    if build_spec is None:
        print(
            f"agent-evals run: no persona named {args.persona!r} is registered in "
            "agent_evals.personas (Pedro's spec arrives with PD-15)",
            file=sys.stderr,
        )
        return 1

    import yaml
    from agent.models import catalogue
    from agent.models.adapters import build_chat_model
    from agent_evals.evaluators import load_suite
    from agent_evals.runner import OverCeiling, run_suite
    from agent_evals.worlds import UnknownWorld
    from shared.logging_config import configure_logging

    configure_logging()
    suite_path = _suite_path(args.suite)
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
    try:
        entry = catalogue.load_catalogue(catalogue.DEFAULT_CATALOGUE_PATH).get(args.model)
    except catalogue.UnknownModel:
        print(f"agent-evals run: no model {args.model!r} in the catalogue", file=sys.stderr)
        return 1
    except catalogue.CatalogueError as exc:
        print(f"agent-evals run: the model catalogue is invalid: {exc}", file=sys.stderr)
        return 1

    # One client for the whole run: the adapter holds no per-conversation state.
    model = build_chat_model(entry)

    async def run():
        return await run_suite(
            dataset,
            spec=build_spec(),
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
        print(f"agent-evals run: suite {suite_path}: {exc.args[0]}", file=sys.stderr)
        return 1
    if result.json_path is None:
        print(f"agent-evals run: suite {dataset.name!r} has no cases; nothing run")
        return 0
    print(result.json_path)
    print(result.markdown_path)
    return 0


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
        help="Run one suite on one model. Costs money on a cloud model: start it by hand only.",
    )
    run.add_argument("--suite", required=True, help="a suite name in suites/, or a suite file")
    run.add_argument("--model", required=True, help="a catalogue id, e.g. anthropic:<model>")
    run.add_argument("--persona", default="pedro", help="the persona to evaluate (default: pedro)")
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
