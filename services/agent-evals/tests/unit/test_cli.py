"""The `agent-evals` command. Nothing here reaches a real model: every path stops before one."""

import json

import pytest
from agent_evals import cli, personas


def test_run_help_lists_the_options(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["run", "--help"])

    assert exited.value.code == 0
    out = capsys.readouterr().out
    for option in ("--suite", "--model", "--persona", "--repeats", "--max-cost", "--out"):
        assert option in out


def test_pedro_is_registered_as_agent_ships_him():
    from agent.personas.pedro import pedro_spec

    built = personas.PERSONAS["pedro"]()

    assert built == pedro_spec()
    assert built.prompt_hash is not None


def test_run_without_a_registered_persona_exits_saying_so(capsys, monkeypatch):
    monkeypatch.setattr(personas, "PERSONAS", {})

    code = cli.main(["run", "--suite", "smoke", "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    err = capsys.readouterr().err
    assert "pedro" in err
    assert "agent_evals.personas" in err


def test_run_with_an_unknown_suite_exits_naming_it(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    missing = tmp_path / "missing.yaml"

    code = cli.main(["run", "--suite", str(missing), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    assert "missing.yaml" in capsys.readouterr().err


def test_run_with_an_unknown_model_exits_naming_it(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    suite = tmp_path / "s.yaml"
    suite.write_text("name: s\ncases: []\n")

    code = cli.main(["run", "--suite", str(suite), "--model", "nobody:no-such-model"])

    assert code == 1
    assert "nobody:no-such-model" in capsys.readouterr().err


def test_run_with_a_malformed_suite_exits_with_one_line(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    suite = tmp_path / "bad.yaml"
    suite.write_text("name: s\ncases:\n  - name: a\n    inputs: {world: 3, nonsense: true}\n")

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    err = capsys.readouterr().err
    assert "bad.yaml" in err
    assert "Traceback" not in err


def test_run_with_a_case_on_an_unknown_world_exits_naming_it(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    suite = tmp_path / "s.yaml"
    suite.write_text(
        "name: s\ncases:\n  - name: a\n    inputs: {world: concentrated-tech, messages: [Hi]}\n"
    )

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    assert "concentrated-tech" in capsys.readouterr().err


def test_run_with_a_broken_catalogue_exits_with_one_line(capsys, monkeypatch, spec, tmp_path):
    from agent.models import catalogue

    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    broken = tmp_path / "models.yaml"
    broken.write_text("not: [a, catalogue\n")
    monkeypatch.setattr(catalogue, "DEFAULT_CATALOGUE_PATH", broken)
    suite = tmp_path / "s.yaml"
    suite.write_text("name: s\ncases: []\n")

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-sonnet-5-5"])

    assert code == 1
    assert "catalogue" in capsys.readouterr().err


def test_max_cost_must_be_a_positive_amount(capsys):
    with pytest.raises(SystemExit):
        cli.main(["run", "--suite", "smoke", "--model", "m", "--max-cost", "-1"])

    assert "--max-cost" in capsys.readouterr().err


def _report_file(tmp_path, *, case_passed: int, name="report.json"):
    report = {
        "metadata": {
            "suite": "smoke",
            "dataset_hash": "d" * 64,
            "persona": "pedro",
            "prompt_hash": "p" * 64,
            "catalogue_id": "anthropic:claude-sonnet-5-5",
            "provider_model": "claude-sonnet-5-5",
            "pricing_version": "v",
            "repeats": 3,
            "git_sha": "abc",
            "pydantic_evals_version": "2.71.0",
            "started_at": "2026-12-02T10:00:00Z",
        },
        "summary": {
            "runs": 3,
            "passed": case_passed,
            "failed": 3 - case_passed,
            "errored": 0,
            "pass_rate": case_passed / 3,
            "cost_usd": "0.1",
            "graders": {},
            "cases": [
                {
                    "name": "a",
                    "runs": 3,
                    "passed": case_passed,
                    "failed": 3 - case_passed,
                    "errored": 0,
                    "pass_rate": case_passed / 3,
                    "graders": {},
                }
            ],
        },
        "runs": [],
    }
    path = tmp_path / name
    path.write_text(__import__("json").dumps(report))
    return path


def test_baseline_writes_the_suite_s_baseline_and_prints_its_path(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)

    code = cli.main(["baseline", str(report), "--out", str(tmp_path / "baselines")])

    assert code == 0
    assert capsys.readouterr().out.strip() == str(tmp_path / "baselines" / "smoke.json")


def test_compare_exits_0_when_nothing_regressed(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)
    cli.main(["baseline", str(report), "--out", str(tmp_path)])
    capsys.readouterr()

    code = cli.main(["compare", str(report), "--baseline", str(tmp_path / "smoke.json")])

    assert code == 0
    assert "unchanged" in capsys.readouterr().out


def test_compare_exits_1_when_a_rate_regressed(capsys, tmp_path):
    cli.main(["baseline", str(_report_file(tmp_path, case_passed=3)), "--out", str(tmp_path)])
    worse = _report_file(tmp_path, case_passed=0, name="worse.json")
    capsys.readouterr()

    code = cli.main(["compare", str(worse), "--baseline", str(tmp_path / "smoke.json")])

    assert code == 1
    assert "regressed" in capsys.readouterr().out


def test_compare_without_a_baseline_exits_naming_the_file(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)

    code = cli.main(["compare", str(report), "--baseline", str(tmp_path / "none.json")])

    assert code == 1
    assert "none.json" in capsys.readouterr().err


def test_run_on_a_model_outside_pedro_s_policy_exits_before_any_model_call(
    capsys, monkeypatch, tmp_path
):
    import agent.models.adapters as adapters

    def no_model(_entry):
        raise AssertionError("no model is built for a run that's refused")

    monkeypatch.setattr(adapters, "build_chat_model", no_model)
    suite = tmp_path / "s.yaml"
    suite.write_text(
        "name: s\ncases:\n  - name: a\n    inputs: {world: concentrated_tech, messages: [Hi]}\n"
    )

    code = cli.main(["run", "--suite", str(suite), "--model", "anthropic:claude-haiku-5-5"])

    assert code == 1
    err = capsys.readouterr().err
    assert "anthropic:claude-haiku-5-5" in err
    assert "--off-policy-model" in err


def test_suite_all_names_every_suite_file():
    paths = cli._suite_paths(["all"])

    assert [p.stem for p in paths] == sorted(p.stem for p in cli.SUITES_DIR.glob("*.yaml"))


def test_a_suite_named_twice_runs_once():
    paths = cli._suite_paths(["smoke", "smoke", "all"])

    assert len(paths) == len(set(paths))
    assert paths[0].stem == "smoke"


def test_run_takes_several_suites(capsys, monkeypatch, spec, tmp_path):
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    good = tmp_path / "good.yaml"
    good.write_text("name: good\ncases: []\n")
    missing = tmp_path / "missing.yaml"

    code = cli.main(
        ["run", "--suite", str(good), "--suite", str(missing), "--model", "nobody:no-model"]
    )

    # The second suite is read too: it's missing, so the run never starts.
    assert code == 1
    assert "missing.yaml" in capsys.readouterr().err


def test_run_refuses_suites_whose_reports_would_share_a_file(capsys, monkeypatch, spec, tmp_path):
    import agent.models.adapters as adapters

    def no_model(_entry):
        raise AssertionError("no model is built for a run that's refused")

    monkeypatch.setattr(adapters, "build_chat_model", no_model)
    monkeypatch.setattr(personas, "PERSONAS", {"pedro": lambda: spec})
    paths = []
    for file, name in (("one.yaml", "my suite"), ("two.yaml", "my_suite")):
        path = tmp_path / file
        path.write_text(
            f"name: {name}\ncases:\n  - name: a\n"
            "    inputs: {world: concentrated_tech, messages: [Hi]}\n"
        )
        paths += ["--suite", str(path)]

    code = cli.main(["run", *paths, "--model", "nobody:no-model", "--out", str(tmp_path / "r")])

    assert code == 1
    err = capsys.readouterr().err
    assert "my suite" in err and "my_suite" in err
    assert len(err.strip().splitlines()) == 1
    assert not (tmp_path / "r").exists()


@pytest.mark.parametrize("command", ["baseline", "compare"])
@pytest.mark.parametrize(
    "content",
    [
        "[]",
        '{"summary": {}}',
        '{"metadata": {"suite": "smoke"}}',
        '{"metadata": {"suite": "smoke"}, "summary": {"passed": 1}}',
    ],
)
def test_a_file_that_is_not_a_run_report_exits_with_one_line(capsys, tmp_path, command, content):
    path = tmp_path / "summary.json"
    path.write_text(content)

    code = cli.main(
        [
            command,
            str(path),
            "--out" if command == "baseline" else "--baseline",
            str(tmp_path / ("b" if command == "baseline" else "b.json")),
        ]
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "isn't a run report" in err
    assert len(err.strip().splitlines()) == 1


def test_compare_with_a_baseline_that_is_not_one_exits_with_one_line(capsys, tmp_path):
    report = _report_file(tmp_path, case_passed=3)
    bad = tmp_path / "bad.json"
    bad.write_text('{"metadata": {}}')

    code = cli.main(["compare", str(report), "--baseline", str(bad)])

    assert code == 1
    err = capsys.readouterr().err
    assert "bad.json" in err
    assert len(err.strip().splitlines()) == 1


def _off_policy_report(tmp_path):
    path = _report_file(tmp_path, case_passed=3)
    report = json.loads(path.read_text())
    report["metadata"]["off_policy_model"] = True
    path.write_text(json.dumps(report))
    return path


def test_baseline_refuses_an_off_policy_report(capsys, tmp_path):
    code = cli.main(["baseline", str(_off_policy_report(tmp_path)), "--out", str(tmp_path / "b")])

    assert code == 1
    assert "off policy" in capsys.readouterr().err
    assert not (tmp_path / "b").exists()


def test_baseline_writes_an_off_policy_report_only_when_asked(capsys, tmp_path):
    code = cli.main(
        [
            "baseline",
            str(_off_policy_report(tmp_path)),
            "--out",
            str(tmp_path / "b"),
            "--off-policy-model",
        ]
    )

    assert code == 0
    assert (tmp_path / "b" / "smoke.json").exists()


def test_a_suite_named_by_name_and_by_path_runs_once(monkeypatch, tmp_path):
    monkeypatch.chdir(cli.PACKAGE_ROOT)

    paths = cli._suite_paths(["smoke", "suites/smoke.yaml", "./suites/../suites/smoke.yaml"])

    assert len(paths) == 1
