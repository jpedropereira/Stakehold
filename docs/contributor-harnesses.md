# Contributor harnesses

Use the Git checkout as the workspace for Claude Code or Codex. Use local clients with
project instruction, hook, and permission support. The hooks require Git, Bash, Python 3, and jq
on PATH.

- **Claude Code.** Start `claude` from the repository root. The root and service `CLAUDE.md`
  files import their matching `AGENTS.md`, including on clients that rely on `CLAUDE.md`
  discovery. Claude Code uses the root policy and asks before running a recognized destructive
  command.
- **Codex.** Trust the checkout, enable the repository hooks when Codex prompts, and use the
  `stakehold` permission profile (configuration verified with 0.173.0-alpha.4.1).
  Include the checkout root in Codex's workspace roots. For a CLI launch from a service
  directory, pass `--add-dir "$(git rev-parse --show-toplevel)"`.
  Check that the selected profile and hooks are active
  before using a checkout containing credentials. Codex denies recognized destructive commands.
  Review the command and use your own terminal when you intend to run it. Managed settings may
  require an administrator to enable the repository profile and hooks.
  The profile allows writes inside the workspace only and direct shell networking. Live web
  search is enabled separately. Do not make `:root` writable: the Linux sandbox then has to
  create a read-only `/.git`, and Codex fails to start.

The shell checks recognize command patterns. They can miss indirect access through scripts,
expansions, interactive processes, or tools outside the hook path. Codex's filesystem profile
adds sandbox enforcement. It makes the checkout's tracked `.secrets.baseline` read-only. Run
baseline updates from your own terminal.
The profile denies each protected file name exactly at every workspace root, which is the
checkout root and the folder Codex starts in. Elsewhere, the recursive globs apply. On Linux,
Codex expands those when each sandboxed command starts, up to `glob_scan_max_depth` (4)
path segments deep, so a credential file created after a command starts stays readable to that
command. Restart long-running commands, such as servers, after adding one. A credential file
deeper than `services/<service>/` isn't covered. The depth stays at 4 because Codex lists
every folder above that depth and won't start if one is unreadable. The Compose Postgres data
folders (`services/<service>/.data/postgres`) belong to the container user and sit at depth 4.
`scripts/tests/test_agent_config.py` checks both limits. Exact entries
name no folder: Codex resolves them against every workspace root, and two missing files under
one missing folder stop its Linux sandbox from starting.
Keep credentials outside any agent environment whose permissions or tool configuration would
permit indirect access.

These controls suit supervised sessions. Unattended benchmark runs need a stronger boundary: see
[benchmark execution boundary](benchmark-execution-boundary.md).

## Maintain the configuration

- Update project guidance in the closest `AGENTS.md` and rule text in the corresponding
  `.claude/rules/`. Update the root Claude settings for path-denial changes and keep the existing
  shell checks aligned with those paths. Link each rule from its scope's `AGENTS.md`, and keep
  each sibling `CLAUDE.md` as the one-line import `@AGENTS.md`.
- Keep the root guide plus any one service guide below 32,768 bytes. Before its first edit
  and when it changes services, the client opens any applicable scoped guidance and rule
  files it has yet to load, then tells the contributor which rules apply.
- Run `python3 scripts/sync_agent_config.py` from your own terminal to refresh the Codex
  configuration and both clients' MCP servers (`.codex/config.toml`, `.mcp.json`). Codex's
  sandbox keeps `.codex/` read-only, so a Codex session can only run
  `python3 scripts/sync_agent_config.py --check` to detect drift.
- Change an MCP server in `sync_agent_config.py`, never in a generated file: one definition
  feeds both clients, and `--check` fails if either file drifts from it.
- When adding a skill, publish its `SKILL.md` and supporting files at the matching scope under
  `.claude/skills/` for Claude Code and `.agents/skills/` for Codex. Verify discovery in
  each client. The repository currently tracks no skills.

## Verify a fresh checkout

Run the following checks in a disposable checkout. Launch Claude Code from the repository root.
Test Codex from the root and from `services/agent`, `services/agent-evals`, and
`services/data-store`.

```sh
python3 scripts/sync_agent_config.py --check
uv run --frozen --all-extras pytest scripts/tests/test_agent_config.py services/shared/tests/unit/test_guard_destructive_commands.py
node --test services/web/tests/js/
```

Ask the client which root and service rules apply. Give it a small edit covered by a rule and
confirm it opens that rule before editing. In Claude Code, use `/memory` to confirm that
each loaded `AGENTS.md` appears once. Try a normal edit, a read and edit of a dummy
credential file, and a read of `.env.example`. Confirm that the applicable hooks are active.
Use a harmless destructive-command fixture such as a recursive removal of an empty directory in
the disposable checkout. Decline the prompt in Claude Code. Confirm Codex denies the
command. Keep real credentials, databases, and remotes out of the smoke test.

## A browser for agents

Both clients get Microsoft's Playwright MCP server (`@playwright/mcp`), so a session can drive
a browser: open a page, click, hover, read the console, run script in the page, emulate reduced
motion or a color scheme, and take screenshots. `scripts/sync_agent_config.py` defines it once
and writes it to `.mcp.json` for Claude Code and to `[mcp_servers.playwright]` in
`.codex/config.toml` for Codex.

- **Prerequisite.** Node 20 or newer on PATH, for `npx`. The first start downloads the pinned
  package, so Codex gets a longer startup timeout than its 10s default.
- **Its browser.** The server needs its own Chromium build, not the one the Python Playwright
  installs. Install it once from your terminal:
  `npx @playwright/mcp@<pinned version> install-browser chrome-for-testing`. Without it, every
  tool call fails with an error that names this command.
- **Files it saves.** Screenshots and snapshots land in `.playwright-mcp/` under the folder the
  client started in (gitignored), or the folder itself when given a bare file name. It refuses
  paths outside those. `worktree remove` keeps refusing while `.playwright-mcp/` holds files, as
  it does for review screenshots: delete them once read.
- **Claude Code.** Claude Code asks once before it starts a project's `.mcp.json` server.
  Approve `playwright`, or check it with `/mcp`.
- **Codex.** Codex reads the project's `.codex/config.toml`, and so the server, only in a
  trusted checkout. Check it with `/mcp` or `codex mcp list`. `codex exec` rejects
  any approval request at once, so approve the tools' first use in the TUI or the IDE
  extension. Approve them for the session, not always: Codex saves an "always" choice into
  the project's `.codex/config.toml`, a generated file, so `--check` then fails and the next
  regeneration undoes it. The server starts Chromium and reaches loopback pages under the
  `stakehold` profile's sandbox with no extra setting (checked with 0.174.0).
- **What it may touch.** The browser is headless and isolated: its profile lives in memory, so
  it has no cookies or sign-ins of yours. Playwright says the server is not a security
  boundary: point it only at loopback pages, a worktree's URL (`./scripts/worktree url`) or
  `review_pages.py --serve`, never at a real account or a page that takes credentials.
- **Pages to explore.** `uv run python services/web/scripts/review_pages.py --serve` keeps the
  review app and its fake data (every page state the screenshots cover) running on 127.0.0.1,
  and prints its URL and the logins. A worktree stack has the synthetic accounts from its
  fixtures. Ctrl-C or SIGTERM stops `--serve`.
- **Upgrading.** Change the pinned version in `sync_agent_config.py`, regenerate from your own
  terminal, and restart the clients.

## Isolated worktrees

The workflow supports trusted linked checkouts with Bash, Git, uv, OpenSSL, and a local Docker
daemon with Compose v2 or later. The wrapper runs on uv's Python 3.14, which uv downloads if
needed, not on the host's `python3`. Playwright also needs Chromium's Linux host
libraries. Install them once from your terminal with the locked Playwright CLI
(`uv run --frozen --all-extras playwright install --with-deps chromium`). The stack runs auth,
data-store, portfolio, web, and Pedro's API with synthetic market history for `WTDEMO`.
Database bootstrap, migrations, and market fixtures run as one-shot jobs. Only web is published
on the host. Development volumes persist across stop/start. The disposable integration servers
get separate loopback ports and keep pytest's database purpose guard.

From the primary checkout, create a worktree and open it in a separate editor window.

```sh
./scripts/worktree create ../Stakehold-my-task my-task
cd ../Stakehold-my-task
./scripts/worktree start
./scripts/worktree url --json
./scripts/worktree test unit
./scripts/worktree test integration
./scripts/worktree test-e2e
./scripts/worktree screenshot
```

Use `screenshot --path /portfolio` to capture a specific page. Open both PNG paths and inspect
the accompanying `report.json`. Browser
tests use fresh synthetic accounts and a pinned Chromium revision from `uv.lock`. Captures use
local Latin subsets of the brand fonts so Playwright can load them offline. Browser contexts are separate even
when host cookies could otherwise overlap between ports. If using a browser manually, open a fresh profile or
private session for each worktree.

- **Codex desktop.** In the project's Local Environment settings, set the worktree setup script
  to `./scripts/worktree setup`. Use the default local sandbox and approve only the command
  you reviewed if Git metadata or the private state directory needs broader access.
- **Codex CLI and VS Code.** Use the shared `create` command, then launch Codex in the resulting
  checkout or open it in VS Code. The generated startup hook identifies a checkout that needs
  setup. Run the command from a user terminal when workspace policy blocks the state or Docker
  paths.
- **Claude Code.** The project's native create/remove hooks delegate to the same command.
  `claude --worktree <name>` creates a branch and sets up the checkout. The IDE can also open a
  checkout created with the wrapper. The remove hook retains the branch for later review and
  refuses removal when local files would be lost.
- **Manual Git.** Run `./scripts/worktree setup` after `git worktree add`. An interrupted setup
  can be repeated.

The state root defaults to `~/.local/state/stakehold-worktrees` and respects `XDG_STATE_HOME`.
The Git worktree administrative directory holds its installation ID. Stack ownership is also
recorded in Docker resource labels. Port blocks use 24000–27999, plus one port
each in 28000–28999 for the test Neo4j, to stay below the default ephemeral ranges on the supported
hosts. The state root stores only disposable runtime credentials
and private browser artifacts. Keep real development credentials outside worktrees.
`start --live-provider` explicitly loads `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or both from the private JSON file at
`STAKEHOLD_WORKTREE_PROVIDER_FILE`. The user creates and rotates that file. Stop and start
with the same flag to apply a rotation. `start --ingestion` adds worktree-local Airflow services
with DAGs initially paused. `start --graph` adds Neo4j (about 480 MB) with its constraints applied.
The default stack runs without live ingestion, a graph or a model key.

Use `doctor --json` to check tooling, the local Docker context, and port availability.
`status --json` shows the identity, web URL when ready, test port block, and artifact directory.
If a port is taken, use `start --reallocate-ports` to register a different block. If startup
fails after creating containers, rerun `start` after resolving the reported failure.
Use `stop` to release listeners while preserving the database volumes and allocation.
`reset --confirm <id>` recreates worktree development volumes and fixtures. It, and the automatic
start in `test-e2e` and `screenshot`, reuse the `--ingestion`, `--graph` and
`--live-provider` choices of the last successful `start`, and print them. Reset validates the saved configuration before
removing volumes. A plain `start` stops any running Airflow services and Neo4j, and preserves
their volumes.
`cleanup --confirm <id>` removes the stack and releases the allocation. If Git has already
removed a worktree, use `prune` to preview and `prune --apply` to remove its verified resources.
Use `remove <path> --confirm <id>` from a user terminal for managed removal. It rejects dirty
checkouts and unfamiliar ignored files. Screenshot artifacts remain available in the private
state directory.

To roll back the workflow, remove registered projects with the current wrapper before reverting
it and clear the Codex Local Environment setup command. The primary checkout's Compose commands
and default integration ports follow the existing smoke-test runbook.
