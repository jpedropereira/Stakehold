"""The `agent-evals` command. Nothing here reaches a real model: every path stops before one."""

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
