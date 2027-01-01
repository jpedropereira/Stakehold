"""The CI eval workflow runs only when someone asks for it (docs/architecture.md, "When it runs").

Each run spends real money on a real model (`.claude/rules/cost.md`), so the workflow's triggers,
its cost ceiling and how it signs in to the provider are contract, checked here rather than
left to review. GitHub Actions has no local dry run, so this reads the workflow file itself.
"""

import os
import re
import shlex
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from agent_evals.cost import DEFAULT_MAX_COST_USD

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github" / "workflows" / "evals.yml"
LABEL = "run-evals"


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def triggers(workflow: dict) -> dict:
    # YAML 1.1 reads the bare key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def smoke_job(workflow: dict) -> dict:
    return workflow["jobs"]["smoke"]


def steps(workflow: dict) -> list[dict]:
    return smoke_job(workflow)["steps"]


def run_step(workflow: dict) -> dict:
    [step] = [s for s in steps(workflow) if "agent-evals run" in s.get("run", "")]
    return step


def run_args(workflow: dict) -> list[str]:
    command = " ".join(run_step(workflow)["run"].split("\\\n"))
    return shlex.split(command)


def option(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def test_only_manual_dispatch_and_a_pr_label_start_it(workflow):
    on = triggers(workflow)

    assert set(on) == {"workflow_dispatch", "pull_request"}
    assert on["pull_request"] == {"types": ["labeled"]}


def test_a_pr_event_runs_only_for_the_eval_label(workflow):
    condition = smoke_job(workflow)["if"]

    assert "github.event_name == 'workflow_dispatch'" in condition
    assert f"github.event.label.name == '{LABEL}'" in condition


def test_it_runs_in_the_environment_the_federation_rule_trusts(workflow):
    assert smoke_job(workflow)["environment"] == "evals"


def test_the_workflow_token_is_read_only_by_default(workflow):
    assert workflow["permissions"] == {"contents": "read"}


def test_it_runs_the_smoke_suite_on_the_baselines_model(workflow):
    args = run_args(workflow)

    assert option(args, "--suite") == "smoke"
    assert option(args, "--model") == "anthropic:claude-haiku-5-5"


def test_its_ceiling_is_no_higher_than_the_default(workflow):
    ceiling = Decimal(option(run_args(workflow), "--max-cost"))

    assert 0 < ceiling <= DEFAULT_MAX_COST_USD


def test_no_stored_credential_is_used(workflow):
    # A set ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN would also outrank federation in the SDK.
    assert "secrets." not in str(workflow)
    assert "ANTHROPIC_API_KEY" not in str(workflow)
    assert "ANTHROPIC_AUTH_TOKEN" not in str(workflow)


def test_the_job_may_request_an_identity_token(workflow):
    assert smoke_job(workflow)["permissions"]["id-token"] == "write"


def test_the_run_step_signs_in_by_federation(workflow):
    env = run_step(workflow)["env"]

    assert env["ANTHROPIC_FEDERATION_RULE_ID"] == "${{ vars.ANTHROPIC_FEDERATION_RULE_ID }}"
    assert env["ANTHROPIC_ORGANIZATION_ID"] == "${{ vars.ANTHROPIC_ORGANIZATION_ID }}"
    assert env["ANTHROPIC_IDENTITY_TOKEN_FILE"]


def test_the_identity_token_is_fetched_just_before_the_run(workflow):
    # GitHub's token expires about 5 minutes after it's issued, so nothing slow may come between.
    position = steps(workflow).index(run_step(workflow))

    assert "ACTIONS_ID_TOKEN_REQUEST_URL" in steps(workflow)[position - 1]["run"]


def test_a_failed_run_is_not_hidden_by_the_pipe_to_tee(workflow):
    # GitHub's default shell has no pipefail; naming bash explicitly turns it on.
    assert workflow["defaults"]["run"]["shell"] == "bash"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_the_run_step_passes_on_the_exit_code_and_the_reports_directory(
    workflow, tmp_path, exit_code
):
    # The later steps need the directory most when the run failed: its summary says why.
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        f"#!/bin/sh\necho /reports/run-1\necho /reports/summary.md\nexit {exit_code}\n"
    )
    fake_uv.chmod(0o755)
    output = tmp_path / "output"

    # `shell: bash` in a workflow means exactly these flags.
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run_step(workflow)["run"]],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "REPEATS": "3",
        },
        capture_output=True,
        timeout=30,
    )

    assert done.returncode == exit_code
    assert output.read_text() == "run_dir=/reports/run-1\n"


def test_a_regression_against_the_baseline_does_not_fail_the_job(workflow):
    [compare] = [s for s in steps(workflow) if "agent-evals compare" in s.get("run", "")]

    assert compare["continue-on-error"] is True


def test_the_reports_are_uploaded_even_when_the_run_fails(workflow):
    [upload] = [
        s for s in steps(workflow) if s.get("uses", "").startswith("actions/upload-artifact")
    ]

    assert upload["if"] == "always()"


def test_the_label_is_removed_so_adding_it_again_starts_another_run(workflow):
    [remove] = [
        s for s in steps(workflow) if re.search(rf"--remove-label {LABEL}\b", s.get("run", ""))
    ]

    assert "github.event_name == 'pull_request'" in remove["if"]
