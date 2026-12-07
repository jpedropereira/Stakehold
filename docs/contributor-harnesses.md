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
Codex expands those when each sandboxed command starts, up to `glob_scan_max_depth` (8)
directories deep, so a credential file created after a command starts stays readable to that
command. Restart long-running commands, such as servers, after adding one. Exact entries
name no folder: Codex resolves them against every workspace root, and two missing files under
one missing folder stop its Linux sandbox from starting.
Keep credentials outside any agent environment whose permissions or tool configuration would
permit indirect access.

## Maintain the configuration

- Update project guidance in the closest `AGENTS.md` and rule text in the corresponding
  `.claude/rules/`. Update the root Claude settings for path-denial changes and keep the existing
  shell checks aligned with those paths. Link each rule from its scope's `AGENTS.md`, and keep
  each sibling `CLAUDE.md` as the one-line import `@AGENTS.md`.
- Keep the root guide plus any one service guide below 32,768 bytes. Before its first edit
  and when it changes services, the client opens any applicable scoped guidance and rule
  files it has yet to load, then tells the contributor which rules apply.
- Run `python3 scripts/sync_agent_config.py` from your own terminal to refresh the Codex
  configuration. Codex's sandbox keeps `.codex/` read-only, so a Codex session can only run
  `python3 scripts/sync_agent_config.py --check` to detect drift.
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
```

Ask the client which root and service rules apply. Give it a small edit covered by a rule and
confirm it opens that rule before editing. In Claude Code, use `/memory` to confirm that
each loaded `AGENTS.md` appears once. Try a normal edit, a read and edit of a dummy
credential file, and a read of `.env.example`. Confirm that the applicable hooks are active.
Use a harmless destructive-command fixture such as a recursive removal of an empty directory in
the disposable checkout. Decline the prompt in Claude Code. Confirm Codex denies the
command. Keep real credentials, databases, and remotes out of the smoke test.
