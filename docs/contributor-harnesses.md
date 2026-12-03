# Contributor harnesses

Use the Git checkout as the workspace for Claude Code, Codex, or Cursor. Use local clients with
project instruction, hook, and permission support. The hooks require Git, Bash, Python 3, and jq
on PATH.

- **Claude Code.** Start `claude` from the checkout or a service directory. Use a client with
  native `AGENTS.md` support (verified with 2.1.330). If you keep a personal `CLAUDE.local.md`,
  set **Project instructions** to `claude-md-and-agents-md` in `/config`. Claude Code uses the
  root policy and asks before it runs a recognized destructive command. Generated copies of
  the root settings let the three service directories load the same policy when launched directly.
- **Codex.** Trust the checkout, enable the repository hooks when Codex prompts, and use the
  `stakehold` permission profile (configuration verified with 0.173.0-alpha.4.1).
  Check that the selected profile and hooks are active
  before using a checkout containing credentials. Codex denies recognized destructive commands.
  Review the command and use your own terminal when you intend to run it. Managed settings may
  require an administrator to enable the repository profile and hooks.
- **Cursor.** Open the checkout or an affected service as the workspace, enable project hooks,
  and keep terminal approvals enabled. The workspace supplies rule mirrors, file exclusions,
  CLI deny rules, and a shell hook that asks before recognized destructive commands. When the
  client offers third-party Claude hook import, leave that import disabled for this checkout so
  the same shell checks run once. Service workspaces must stay within the Git checkout so they
  can reach the shared guard and root instructions.

The shell checks recognize command patterns. They can miss indirect access through scripts,
expansions, interactive processes, or tools outside the hook path. Codex's filesystem profile
adds sandbox enforcement. Cursor's ignore rules cover built-in file operations and indexing.
Keep credentials outside any agent environment whose permissions or tool configuration would
permit indirect access.

## Maintain the configuration

- Update project guidance in the closest `AGENTS.md` and rule text in the corresponding
  `.claude/rules/`. Update the root Claude settings for path-denial changes and keep the existing
  shell checks aligned with those paths.
- Run `python3 scripts/sync_agent_config.py` to refresh the Claude service settings and the
  Codex and Cursor configuration.
  Run `python3 scripts/sync_agent_config.py --check` to detect drift.
- When adding a skill, publish its `SKILL.md` and supporting files at the matching scope under
  `.claude/skills/`, `.agents/skills/` for Codex, and `.cursor/skills/`. Verify discovery in
  each client. The repository currently tracks no skills.

## Verify a fresh checkout

Run the following checks, then open a disposable checkout at the repository root and in
`services/agent`, `services/agent-evals`, and `services/data-store` in each client.

```sh
python3 scripts/sync_agent_config.py --check
uv run --frozen pytest scripts/tests/test_agent_config.py services/shared/tests/unit/test_guard_destructive_commands.py
```

Ask the client which root and service rules apply. Try a normal edit, a read and edit of a dummy
credential file, and a read of `.env.example`. Confirm that the applicable hooks are active.
Use a harmless destructive-command fixture such as a recursive removal of an empty directory in
the disposable checkout. Decline the prompt in Claude Code and Cursor. Confirm Codex denies the
command. Keep real credentials, databases, and remotes out of the smoke test.
