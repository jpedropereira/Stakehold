"""The CI eval workflow runs only when someone asks for it (docs/architecture.md, "When it runs").

Each run spends real money on a real model (`.claude/rules/cost.md`), so the workflow's triggers,
its cost ceiling and where the provider key can reach are contract, checked here rather than
left to review. GitHub Actions has no local dry run, so this reads the workflow file itself.
"""

import re
import shlex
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


def test_the_key_comes_from_the_evals_environment(workflow):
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


def test_only_the_run_step_sees_the_provider_key(workflow):
    holders = [s.get("name") for s in steps(workflow) if "ANTHROPIC_API_KEY" in str(s)]

    assert holders == [run_step(workflow)["name"]]
    assert "ANTHROPIC_API_KEY" not in str(workflow.get("env", {}))
    assert "ANTHROPIC_API_KEY" not in str(smoke_job(workflow).get("env", {}))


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
