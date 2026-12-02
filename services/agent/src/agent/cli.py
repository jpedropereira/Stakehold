"""The `agent` command: `agent db init` and `agent serve`.

Results go to stdout and everything else to stderr (`shared.logging_config`). A configuration
error is one line on stderr and exit code 1, not a traceback.
"""

import argparse
import sys

from agent.settings import SettingsError


def _db_init(_args: argparse.Namespace) -> int:
    from agent.db.init import UnsafeRole, run_db_init

    try:
        result = run_db_init()
    except UnsafeRole as exc:
        print(f"agent db init: {exc}", file=sys.stderr)
        return 1
    role = result["role"]
    if result["role_created"]:
        print(f"role and schema '{role}' created")
    elif result["schema_created"]:
        print(f"schema '{role}' created (role already existed)")
    else:
        print(f"role and schema '{role}' already present")
    if result["tables_created"]:
        print(f"{result['tables_created']} table(s) created")
    else:
        print(f"all {result['tables_total']} tables already present")
    if result["columns_added"]:
        added = result["columns_added"]
        print(f"{len(added)} column(s) added: {', '.join(added)}")
    cross_user = result["cross_user_role"]
    if cross_user is None:
        print("cross-user role skipped: AGENT_CROSS_USER_DATABASE_URL is not set")
    elif result["cross_user_created"]:
        print(f"cross-user role '{cross_user}' created")
    else:
        print(f"cross-user role '{cross_user}' already present")
    return 0


def _serve(_args: argparse.Namespace) -> int:
    # Imported lazily so `agent db init` doesn't pay for importing FastAPI and uvicorn.
    import uvicorn
    from agent.api import app as app_module
    from agent.settings import load_settings

    settings = load_settings()
    uvicorn.run(app_module.create_app(settings), host=settings.api_host, port=settings.api_port)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    db_parser = subparsers.add_parser("db", help="Database maintenance commands")
    db_subparsers = db_parser.add_subparsers(dest="db_command", required=True)
    init_parser = db_subparsers.add_parser("init", help="Create agent's roles, schema and tables")
    init_parser.set_defaults(handler=_db_init)

    serve_parser = subparsers.add_parser("serve", help="Run the HTTP API")
    serve_parser.set_defaults(handler=_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except SettingsError as exc:
        print(f"agent {args.command}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
